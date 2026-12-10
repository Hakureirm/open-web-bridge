#!/usr/bin/env python3
"""Open Web Bridge — Camoufox Stealth Browser Bridge (`owb-camoufox`).

Connects a real C++-patched Camoufox (Firefox/Gecko) anti-detect browser instance
to `owb-daemon` over `ws://127.0.0.1:<port>/ws` (or `wss://<relay>/<token>?role=extension`),
exposing the full `owb` CLI toolset with **zero DOM/window fingerprint leakage**:

- Zero `data-owb-ref` attributes mutated onto live DOM nodes (`ElementHandle` map in Python).
- Zero `<div id="__owb-cursor-layer">` or `window.__owb*` globals injected into pages.
- Native C++ humanized Bezier mouse movement (`humanize=True`).
- Optional persistent profiles (`~/.owb-camoufox/profiles/<name>`) with pinned OS/GPU/screen
  identity across restarts + SOCKS5 remote-DNS leak prevention + automatic GeoIP alignment.
- Cross-platform: macOS (`arm64` / `x86_64`), Linux (`x86_64` / `arm64` + auto `Xvfb` virtual display),
  and Windows (`x86_64`).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import datetime as dt
import json
import os
import platform
import re
import shutil
import signal
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import unquote, urlsplit

import websockets

# Allow running directly as `python3 owb-camoufox/bridge.py`
THIS_DIR = Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from har_recorder import TabNetworkTracker  # noqa: E402
from snapshots import (  # noqa: E402
    ARTICLE_EXTRACT_FN,
    DEEP_QUERY_HANDLE_FN,
    ENV_FINGERPRINT_FN,
    SNAPSHOT_COLLECT_FN,
    STORAGE_EXPORT_FN,
    STORAGE_IMPORT_FN,
    TEXT_EXTRACT_FN,
    THIN_PAGE_TRIAGE_FN,
)

BRIDGE_VERSION = "1.3.0"
OWB_TEMP_GROUP = "OWB scratch"
OWB_HANDOFF_GROUP = "✋ OWB handoff"
SLUG_RE = re.compile(r"[^a-zA-Z0-9._-]+")


class ToolError(Exception):
    def __init__(self, code: str, message: str, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


def home_state_dir() -> Path:
    base = os.environ.get("OWB_CAMOUFOX_HOME")
    return Path(base).expanduser().resolve() if base else (Path.home() / ".owb-camoufox")


def safe_slug(name: str) -> str:
    s = SLUG_RE.sub("-", str(name or "").strip()).strip("-.")
    return s[:64] or "default"


def default_host_os() -> str:
    sysname = platform.system().lower()
    if sysname == "darwin":
        return "macos"
    if sysname == "windows":
        return "windows"
    return "linux"


def parse_proxy_url(raw: str) -> Tuple[Dict[str, str], bool]:
    """Parse proxy URL into Playwright proxy dict + whether it is SOCKS5."""
    u = urlsplit(raw.strip())
    if not u.scheme or not u.hostname:
        raise ValueError(f"Invalid --proxy URL: {raw!r} (expected e.g. socks5://127.0.0.1:2080 or http://user:pass@host:port)")
    scheme = u.scheme.lower()
    is_socks = scheme in ("socks5", "socks5h", "socks4")
    norm_scheme = "socks5" if scheme == "socks5h" else scheme
    port_part = f":{u.port}" if u.port else ""
    proxy: Dict[str, str] = {"server": f"{norm_scheme}://{u.hostname}{port_part}"}
    if u.username is not None:
        proxy["username"] = unquote(u.username)
    if u.password is not None:
        proxy["password"] = unquote(u.password)
    return proxy, is_socks


def resolve_headless_mode(raw: Optional[str]) -> Any:
    if raw is None or raw == "" or raw.lower() == "auto":
        if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            return "virtual" if shutil.which("Xvfb") else True
        return False
    low = raw.lower()
    if low in ("1", "true", "yes"):
        return True
    if low in ("0", "false", "no", "headed"):
        return False
    if low in ("virtual", "virtual-gpu"):
        return low
    raise ValueError(f"Invalid --headless={raw!r} (expected true|false|virtual|virtual-gpu|auto)")


def fit_saved_window(user_data_dir: Path, screen: Any) -> Optional[str]:
    """Start the browser maximized when the window size Firefox saved for this profile (xulstore.json) does not fit
    the available screen area the profile's preset reports. Firefox restores a saved size as it is, even when it
    runs past the screen's edges. Returns a note for the log when it changed the saved state, else None."""
    if not isinstance(screen, dict):
        return None
    try:
        avail_w, avail_h = int(screen.get("availWidth") or 0), int(screen.get("availHeight") or 0)
    except (TypeError, ValueError):
        return None
    store = user_data_dir / "xulstore.json"
    if avail_w <= 0 or avail_h <= 0 or not store.is_file():
        return None
    try:
        data = json.loads(store.read_text("utf-8"))
        win = data["chrome://browser/content/browser.xhtml"]["main-window"]
        if win.get("sizemode") in ("maximized", "fullscreen"):
            return None
        width, height = int(win.get("width") or 0), int(win.get("height") or 0)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    if width <= avail_w and height <= avail_h:
        return None
    win["sizemode"] = "maximized"
    store.write_text(json.dumps(data, separators=(",", ":")), "utf-8")
    return f"saved window {width}x{height} does not fit the available screen {avail_w}x{avail_h}; starting maximized"


@dataclass
class ManagedTab:
    tab_id: int
    page: Any
    tracker: TabNetworkTracker
    group: Optional[str] = None
    sandbox_state: Optional[Any] = None
    last_snapshot: Dict[str, int] = field(default_factory=dict)
    emulation: Dict[str, Any] = field(default_factory=dict)

    async def ensure_sandbox_state(self) -> Any:
        if self.sandbox_state is not None:
            try:
                ok = await self.sandbox_state.evaluate("st => Boolean(st && st.elemToRef)")
                if ok:
                    return self.sandbox_state
            except Exception:
                try:
                    await self.sandbox_state.dispose()
                except Exception:
                    pass
                self.sandbox_state = None
        self.sandbox_state = await self.page.evaluate_handle(
            "() => ({ elemToRef: new WeakMap(), refToElem: new Map(), next: 1 })"
        )
        return self.sandbox_state

    async def clear_refs(self) -> None:
        if self.sandbox_state is not None:
            try:
                await self.sandbox_state.dispose()
            except Exception:
                pass
            self.sandbox_state = None
        self.last_snapshot.clear()


class CamoufoxOwbBridge:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.port: int = int(args.port)
        self.ws_url: str = args.ws_url or f"ws://127.0.0.1:{self.port}/ws"
        self.relay_url: str = args.relay_url or os.environ.get("OWB_RELAY_URL", "")
        self.relay_token: str = args.relay_token or os.environ.get("OWB_RELAY_TOKEN", "")
        self.profile_name: Optional[str] = safe_slug(args.profile) if args.profile else None

        self.ws: Optional[ Any ] = None
        self.hello_acked = False
        self.stop_event = asyncio.Event()
        # Non-zero once the daemon refuses this bridge for good; main() exits with it.
        self.exit_code = 0

        self.context: Any = None
        self.browser_cm: Any = None
        self.tabs: Dict[int, ManagedTab] = {}
        self.page_to_tab_id: Dict[Any, int] = {}
        self.active_tab_id: Optional[int] = None
        self._tab_seq = 0
        self.current_task: Optional[Dict[str, Any]] = None

    def _emit_event(self, source: str, data: Dict[str, Any]) -> None:
        if not self.ws or not self.hello_acked:
            return
        msg = json.dumps({"type": "event", "payload": {"source": source, "data": data}})
        asyncio.create_task(self._safe_send_raw(msg))

    async def _safe_send_raw(self, raw: str) -> None:
        try:
            if self.ws:
                await self.ws.send(raw)
        except Exception:
            pass

    async def _send(self, obj: Dict[str, Any]) -> None:
        if self.ws:
            await self.ws.send(json.dumps(obj))

    def _register_page(self, page: Any, group: Optional[str] = None, make_active: bool = True) -> ManagedTab:
        if page in self.page_to_tab_id:
            return self.tabs[self.page_to_tab_id[page]]
        self._tab_seq += 1
        tid = self._tab_seq
        tracker = TabNetworkTracker(tid, page, self._emit_event)
        mt = ManagedTab(tab_id=tid, page=page, tracker=tracker, group=group)
        self.tabs[tid] = mt
        self.page_to_tab_id[page] = tid
        if make_active or self.active_tab_id is None:
            self.active_tab_id = tid

        def _on_close(_p: Any = None) -> None:
            self.page_to_tab_id.pop(page, None)
            self.tabs.pop(tid, None)
            if self.active_tab_id == tid:
                self.active_tab_id = next(reversed(self.tabs), None)

        def _on_framenav(frame: Any) -> None:
            if frame == page.main_frame:
                asyncio.create_task(mt.clear_refs())

        page.on("close", _on_close)
        page.on("framenavigated", _on_framenav)
        return mt

    def _resolve_tab(self, args: Dict[str, Any]) -> ManagedTab:
        raw_id = args.get("tabId")
        if raw_id is not None and raw_id != "":
            try:
                tid = int(raw_id)
            except (TypeError, ValueError):
                raise ToolError("BAD_TAB", f"Invalid tabId: {raw_id!r}", False)
            mt = self.tabs.get(tid)
            if not mt or mt.page.is_closed():
                raise ToolError("BAD_TAB", f"No open tab with tabId={tid}; call list_tabs", False)
            return mt

        # Prune closed pages
        for tid in list(self.tabs.keys()):
            if self.tabs[tid].page.is_closed():
                self.tabs.pop(tid, None)

        if self.active_tab_id and self.active_tab_id in self.tabs:
            return self.tabs[self.active_tab_id]
        if self.tabs:
            self.active_tab_id = next(reversed(self.tabs))
            return self.tabs[self.active_tab_id]
        raise ToolError("NO_TAB", "No open tabs in Camoufox; call `owb open <url>` first", False)

    async def _resolve_element(self, mt: ManagedTab, args: Dict[str, Any], tool_name: str, required: bool = True) -> Tuple[Optional[Any], str, Optional[str]]:
        ref = args.get("ref")
        selector = args.get("selector")
        if ref:
            clean_ref = str(ref).lstrip("@")
            if mt.sandbox_state is None:
                raise ToolError(
                    "REF_STALE",
                    f"{tool_name}: @{clean_ref} is stale or unknown on tab {mt.tab_id} — run `owb page` to refresh refs",
                    False,
                )
            try:
                js_handle = await mt.sandbox_state.evaluate_handle(
                    "(st, r) => { const w = st.refToElem.get(r); const el = w ? w.deref() : null; return (el && el.isConnected) ? el : null; }",
                    clean_ref,
                )
                elem = js_handle.as_element()
            except Exception:
                elem = None
            if not elem:
                raise ToolError(
                    "REF_STALE",
                    f"{tool_name}: @{clean_ref} is stale or detached on tab {mt.tab_id} — run `owb page` to refresh refs",
                    False,
                )
            return elem, f"@{clean_ref}", f"@{clean_ref}"

        if selector:
            sel_str = str(selector)
            js_handle = await mt.page.evaluate_handle(DEEP_QUERY_HANDLE_FN, sel_str)
            elem = js_handle.as_element()
            if not elem:
                try:
                    await js_handle.dispose()
                except Exception:
                    pass
                raise ToolError("NOT_FOUND", f"{tool_name}: selector not found: {sel_str}", True)
            return elem, sel_str, None

        if required:
            raise ToolError("BAD_ARGS", f"{tool_name}: pass @ref or selector", False)
        return None, "", None

    def _prepare_launch_kwargs(self) -> Tuple[Dict[str, Any], Optional[Path]]:
        target_os = self.args.os or default_host_os()
        headless = resolve_headless_mode(self.args.headless)
        ff_prefs: Dict[str, Any] = {}

        proxy_dict = None
        if self.args.proxy:
            proxy_dict, is_socks = parse_proxy_url(self.args.proxy)
            if is_socks:
                # Guarantee zero local DNS leaks over SOCKS5 in Gecko
                ff_prefs["network.proxy.socks_remote_dns"] = True

        kwargs: Dict[str, Any] = {
            "os": target_os,
            "headless": headless,
            "humanize": False if self.args.no_humanize else (float(self.args.humanize_max) if self.args.humanize_max else True),
            "firefox_user_prefs": ff_prefs,
        }
        if self.args.allow_main_world:
            kwargs["main_world_eval"] = True
        if proxy_dict:
            kwargs["proxy"] = proxy_dict
        if self.args.geoip:
            low_geo = str(self.args.geoip).strip().lower()
            if low_geo not in ("", "false", "0", "no", "off", "none"):
                kwargs["geoip"] = True if low_geo in ("true", "1", "yes", "on") else str(self.args.geoip).strip()
        if self.args.locale:
            kwargs["locale"] = self.args.locale
        if self.args.block_webrtc:
            kwargs["block_webrtc"] = True
        if self.args.window:
            m = re.match(r"^(\d+)x(\d+)$", self.args.window.strip(), flags=re.IGNORECASE)
            if not m:
                raise ValueError(f"Invalid --window={self.args.window!r} (expected WxH, e.g. 1440x900)")
            kwargs["window"] = (int(m.group(1)), int(m.group(2)))

        profile_dir: Optional[Path] = None
        if self.profile_name:
            profile_dir = home_state_dir() / "profiles" / self.profile_name
            user_data_dir = profile_dir / "user-data"
            user_data_dir.mkdir(parents=True, exist_ok=True)
            meta_file = profile_dir / "profile.json"

            # Persist a stable preset dictionary per profile so hardware identity stays identical across restarts
            preset_dict = None
            if meta_file.is_file():
                try:
                    saved = json.loads(meta_file.read_text("utf-8"))
                    preset_dict = saved.get("fingerprint_preset")
                    if not self.args.os and saved.get("os"):
                        kwargs["os"] = saved["os"]
                except Exception:
                    preset_dict = None

            if not preset_dict:
                try:
                    from camoufox.fingerprints import get_random_preset
                    preset_dict = get_random_preset(kwargs["os"])
                except Exception:
                    preset_dict = None
                meta_payload = {
                    "profile": self.profile_name,
                    "os": kwargs["os"],
                    "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                    "proxy": proxy_dict["server"] if proxy_dict else None,
                    "locale": self.args.locale or None,
                    "fingerprint_preset": preset_dict,
                }
                meta_file.write_text(json.dumps(meta_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

            if isinstance(preset_dict, dict):
                kwargs["fingerprint_preset"] = preset_dict

            kwargs["persistent_context"] = True
            kwargs["user_data_dir"] = str(user_data_dir)

            if headless is False and isinstance(preset_dict, dict):
                note = fit_saved_window(user_data_dir, preset_dict.get("screen"))
                if note:
                    print(f"[owb-camoufox] {note}", flush=True)

        # A headful window is the page's real window. With Playwright's default 1280x720 viewport, Juggler sizes the
        # window around that content whatever the screen: on a 1366x768 preset the window came out 1296x801, taller
        # than the screen the page reports. With no viewport, pages measure the window as it is. Camoufox sets this
        # itself only when the identity spoofs window dimensions, which a preset without window values does not.
        if headless is False and "no_viewport" not in kwargs:
            kwargs["no_viewport"] = True

        return kwargs, profile_dir

    def _write_run_file(self, profile_dir: Optional[Path]) -> Path:
        run_dir = home_state_dir() / "run"
        run_dir.mkdir(parents=True, exist_ok=True)
        run_file = run_dir / f"port-{self.port}.json"
        payload = {
            "pid": os.getpid(),
            "port": self.port,
            "ws_url": self.ws_url,
            "profile": self.profile_name,
            "profile_dir": str(profile_dir) if profile_dir else None,
            "proxy": self.args.proxy or None,
            "os": self.args.os or default_host_os(),
            "headless": str(resolve_headless_mode(self.args.headless)),
            "started_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        }
        run_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return run_file

    async def start(self) -> None:
        from camoufox.async_api import AsyncCamoufox

        launch_kwargs, profile_dir = self._prepare_launch_kwargs()
        is_persistent = bool(launch_kwargs.get("persistent_context"))

        print(
            f"[owb-camoufox] launching Camoufox (os={launch_kwargs.get('os')}, "
            f"headless={launch_kwargs.get('headless')}, profile={self.profile_name or 'ephemeral'})...",
            flush=True,
        )

        self.browser_cm = AsyncCamoufox(**launch_kwargs)
        launched = await self.browser_cm.__aenter__()
        run_file = self._write_run_file(profile_dir)

        try:
            if is_persistent:
                self.context = launched
            else:
                self.context = await launched.new_context()

            self.context.on("page", lambda p: self._register_page(p, group=None, make_active=True))
            existing = list(self.context.pages)
            if existing:
                for p in existing:
                    self._register_page(p, group=None, make_active=True)
            else:
                first = await self.context.new_page()
                self._register_page(first, group=None, make_active=True)

            if self.args.start_url:
                mt = self._resolve_tab({})
                try:
                    await mt.page.goto(self.args.start_url, wait_until="domcontentloaded", timeout=30000)
                except Exception as exc:
                    # A profile that restores its last session is still loading its own first page, which
                    # interrupts this navigation; the browser is usable either way.
                    print(f"[owb-camoufox] start page {self.args.start_url} not opened: {exc}", file=sys.stderr, flush=True)

            await self._ws_loop()
        finally:
            try:
                run_file.unlink(missing_ok=True)
            except Exception:
                pass
            for mt in list(self.tabs.values()):
                await mt.clear_refs()
            try:
                if not is_persistent and self.context:
                    await self.context.close()
            except Exception:
                pass
            try:
                if self.browser_cm:
                    await self.browser_cm.__aexit__(None, None, None)
            except Exception:
                pass

    def _target_ws_endpoint(self) -> Tuple[str, bool]:
        if self.relay_url and self.relay_token:
            base = self.relay_url.rstrip("/")
            return f"{base}/{self.relay_token}?role=extension", True
        return self.ws_url, False

    async def _ws_loop(self) -> None:
        backoff = 1.0
        while not self.stop_event.is_set():
            url, relay_mode = self._target_ws_endpoint()
            try:
                async with websockets.connect(
                    url,
                    max_size=64 * 1024 * 1024,
                    ping_interval=None,
                ) as ws:
                    self.ws = ws
                    self.hello_acked = False
                    backoff = 1.0
                    paired = not relay_mode
                    if not relay_mode:
                        await self._send_hello()

                    async for raw in ws:
                        if self.stop_event.is_set():
                            break
                        try:
                            msg = json.loads(raw)
                        except Exception:
                            continue
                        if relay_mode and not paired:
                            if msg.get("type") == "relay_paired":
                                paired = True
                                await self._send_hello()
                            continue
                        asyncio.create_task(self._handle_message(msg))
                    if self._refused(getattr(ws, "close_code", None), getattr(ws, "close_reason", None)):
                        break
            except asyncio.CancelledError:
                break
            except Exception as exc:
                if self.stop_event.is_set():
                    break
                rcvd = getattr(exc, "rcvd", None)
                if rcvd is not None and self._refused(rcvd.code, rcvd.reason):
                    break
                print(f"[owb-camoufox] ws disconnected ({exc}); reconnecting in {backoff:.1f}s...", file=sys.stderr, flush=True)
            finally:
                self.ws = None
                self.hello_acked = False

            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=backoff)
            except asyncio.TimeoutError:
                backoff = min(backoff * 2.0, 15.0)

    def _refused(self, code: Optional[int], reason: Optional[str]) -> bool:
        """Stop for good when the daemon refuses the hello (close 4400).

        Reconnecting cannot succeed: the daemon on this port does not accept Camoufox bridges.
        A daemon older than the Camoufox edition only accepts the Chrome extension's client id.
        """
        if code != 4400:
            return False
        print(
            f"[owb-camoufox] owb-daemon on port {self.port} refused this bridge ({reason or 'no reason'}). "
            "It is not a Camoufox-capable owb-daemon: stop it, or start Camoufox on another port.",
            file=sys.stderr,
            flush=True,
        )
        self.exit_code = 3
        self.stop_event.set()
        return True

    async def _send_hello(self) -> None:
        await self._send({
            "type": "hello",
            "payload": {
                # Distinct from the Chrome extension's "open-web-bridge-extension": a daemon that
                # predates Camoufox support refuses this bridge instead of replacing the
                # extension that is connected to it.
                "client": "open-web-bridge-camoufox",
                "driver": "camoufox",
                "profile": self.profile_name or "ephemeral",
                "version": BRIDGE_VERSION,
                "pid": os.getpid(),
            },
        })

    async def _handle_message(self, msg: Dict[str, Any]) -> None:
        mtype = msg.get("type")
        if mtype == "hello_ack":
            self.hello_acked = True
            print(f"[owb-camoufox] connected & paired with owb-daemon ({self.ws_url})", flush=True)
            return
        if mtype == "ping":
            await self._send({"type": "pong", "payload": msg.get("payload") or {}})
            return
        if mtype != "tool_call":
            return

        req_id = msg.get("requestId")
        payload = msg.get("payload") or {}
        name = payload.get("name") or ""
        args = payload.get("args") or {}

        handler = getattr(self, f"tool_{name}", None)
        if not handler:
            await self._send({
                "type": "tool_result",
                "requestId": req_id,
                "payload": {
                    "ok": False,
                    "error": {
                        "code": "UNSUPPORTED_IN_CAMOUFOX",
                        "message": f"tool '{name}' is CDP/Chrome-specific and not applicable to Camoufox (Firefox/Gecko)",
                        "retryable": False,
                    },
                },
            })
            return

        try:
            data = await handler(args)
            await self._send({
                "type": "tool_result",
                "requestId": req_id,
                "payload": {"ok": True, "data": data},
            })
        except ToolError as te:
            await self._send({
                "type": "tool_result",
                "requestId": req_id,
                "payload": {
                    "ok": False,
                    "error": {"code": te.code, "message": te.message, "retryable": te.retryable},
                },
            })
        except Exception as exc:
            await self._send({
                "type": "tool_result",
                "requestId": req_id,
                "payload": {
                    "ok": False,
                    "error": {"code": "INTERNAL", "message": f"{name}: {exc}", "retryable": False},
                },
            })

    # -------------------------------------------------------------------------
    # OWB Tool Implementations (100% schema-compatible with owb CLI & daemon)
    # -------------------------------------------------------------------------

    async def tool_status(self, _args: Dict[str, Any]) -> Dict[str, Any]:
        open_ids = [tid for tid, mt in self.tabs.items() if not mt.page.is_closed()]
        net_ids = [tid for tid, mt in self.tabs.items() if not mt.page.is_closed() and mt.tracker.capture_enabled]
        con_ids = [tid for tid, mt in self.tabs.items() if not mt.page.is_closed() and mt.tracker.console_enabled]
        return {
            "driver": "camoufox",
            "profile": self.profile_name or "ephemeral",
            "ws": 1 if self.ws else -1,
            "helloAcked": self.hello_acked,
            "tabs": open_ids,
            "attachedTabs": open_ids,
            "networkEnabledTabs": net_ids,
            "debuggerEnabledTabs": [],
            "pausedTabs": [],
            "consoleStreamTabs": con_ids,
            "version": BRIDGE_VERSION,
        }

    async def tool_list_tabs(self, _args: Dict[str, Any]) -> Dict[str, Any]:
        out = []
        for tid, mt in list(self.tabs.items()):
            if mt.page.is_closed():
                continue
            try:
                title = await mt.page.title()
            except Exception:
                title = ""
            out.append({
                "tabId": tid,
                "url": mt.page.url,
                "title": title,
                "active": tid == self.active_tab_id,
                "windowId": 1,
                "attached": True,
                "group": mt.group,
            })
        return {"tabs": out, "count": len(out)}

    async def tool_find_tab(self, args: Dict[str, Any]) -> Dict[str, Any]:
        pat = args.get("url_pattern")
        if not pat:
            raise ToolError("BAD_ARGS", "find_tab: url_pattern is required", False)
        re_pat = re.compile(str(pat))
        hits = []
        for tid, mt in list(self.tabs.items()):
            if mt.page.is_closed():
                continue
            if re_pat.search(mt.page.url or ""):
                try:
                    title = await mt.page.title()
                except Exception:
                    title = ""
                hits.append({"tabId": tid, "url": mt.page.url, "title": title})
        return {"tabs": hits, "count": len(hits)}

    async def tool_navigate(self, args: Dict[str, Any]) -> Dict[str, Any]:
        url = args.get("url")
        if not url:
            raise ToolError("BAD_ARGS", "navigate: url is required", False)
        raw_wait = args.get("wait_until") or args.get("waitUntil") or "load"
        if raw_wait not in ("load", "domcontentloaded", "complete"):
            raise ToolError("BAD_ARGS", f"navigate: bad wait_until: {raw_wait} (valid: load|domcontentloaded|complete)", False)
        pw_wait = "load" if raw_wait == "complete" else raw_wait
        timeout_ms = int(args.get("timeout_ms") or 30000)

        created = False
        if args.get("new_tab") or not self.tabs:
            page = await self.context.new_page()
            grp = f"task: {self.current_task['title']}" if self.current_task else OWB_TEMP_GROUP
            make_active = args.get("active") is not False
            mt = self._register_page(page, group=grp, make_active=make_active)
            created = True
        else:
            mt = self._resolve_tab(args)
            if args.get("active") is not False:
                self.active_tab_id = mt.tab_id

        if self.current_task:
            self.current_task["tab_ids"].add(mt.tab_id)

        await mt.clear_refs()
        load_completed = True
        nav_error = None
        try:
            await mt.page.goto(str(url), wait_until=pw_wait, timeout=timeout_ms)
        except Exception as exc:
            err_s = str(exc)
            if "Timeout" in err_s:
                load_completed = False
            else:
                load_completed = False
                nav_error = err_s.splitlines()[0][:200]

        try:
            title = await mt.page.title()
        except Exception:
            title = ""

        out: Dict[str, Any] = {
            "tabId": mt.tab_id,
            "url": mt.page.url,
            "title": title,
            "loadCompleted": load_completed,
            "group": mt.group,
        }
        if nav_error:
            out["navigationError"] = nav_error
        if created and args.get("active") is False:
            out["backgroundTabHint"] = f"opened in background: pass --tab {mt.tab_id} on follow-up commands"
        return out

    async def tool_history(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        action = args.get("action") or "back"
        if action not in ("back", "forward", "reload"):
            raise ToolError("BAD_ARGS", f"history: bad action: {action} (valid: back|forward|reload)", False)
        before_url = mt.page.url
        timeout_ms = min(int(args.get("timeout_ms") or 15000), 60000)
        await mt.clear_refs()
        try:
            if action == "reload":
                await mt.page.reload(wait_until="domcontentloaded", timeout=timeout_ms)
            elif action == "back":
                await mt.page.go_back(wait_until="domcontentloaded", timeout=timeout_ms)
            else:
                await mt.page.go_forward(wait_until="domcontentloaded", timeout=timeout_ms)
            completed = True
        except Exception:
            completed = False
        title = await mt.page.title()
        return {
            "tabId": mt.tab_id,
            "action": action,
            "url": mt.page.url,
            "title": title,
            "changed": mt.page.url != before_url,
            "loadCompleted": completed,
        }

    async def _thin_page_triage(self, mt: ManagedTab) -> Optional[str]:
        try:
            t = await mt.page.evaluate(THIN_PAGE_TRIAGE_FN)
        except Exception:
            return None
        if not isinstance(t, dict):
            return None
        if t.get("botWall"):
            return (
                "page looks like a bot-check interstitial (Cloudflare/captcha marker present) — "
                "do NOT attempt to solve it automatically; use `owb handoff` so the human can complete it"
            )
        if t.get("readyState") != "complete" or (t.get("pendingResources") or 0) > 0:
            return f"page is still loading (readyState={t.get('readyState')}) — run `owb wait --network-idle` then re-read"
        if t.get("spaShell"):
            return "SPA root is mounted but empty — wait on a content selector or check `owb net list`"
        return None

    async def tool_read_page(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        mode = args.get("mode") or "snapshot"
        if mode not in ("snapshot", "article", "text"):
            raise ToolError("BAD_ARGS", f"read_page: bad mode: {mode} (valid: snapshot|article|text)", False)
        max_chars = max(int(args.get("max_chars") or 20000), 100)

        if mode == "text":
            v = await mt.page.evaluate(TEXT_EXTRACT_FN, max_chars)
            text = (v or {}).get("text") or ""
            raw_len = (v or {}).get("rawLen") or 0
            raw_text = (v or {}).get("rawText") or ""
            starved = raw_len > 500 and raw_len > len(text) * 3 and (raw_len - len(text)) > 1500
            text_source = None
            if starved and raw_text:
                text = raw_text
                text_source = "textContent-fallback"
            thin_hint = await self._thin_page_triage(mt) if len(re.sub(r"\s+", "", text)) < 120 else None
            out: Dict[str, Any] = {
                "tabId": mt.tab_id,
                "mode": mode,
                "text": text[:max_chars],
                "truncated": len(text) > max_chars,
            }
            if text_source:
                out["textSource"] = text_source
            if thin_hint:
                out["_hint"] = thin_hint
            return out

        if mode == "article":
            v = await mt.page.evaluate(ARTICLE_EXTRACT_FN) or {}
            full = v.get("content") or ""
            thin_hint = await self._thin_page_triage(mt) if len(re.sub(r"\s+", "", full)) < 120 else None
            clipped = full[:max_chars]
            out = {
                "tabId": mt.tab_id,
                "mode": mode,
                "title": v.get("title") or "",
                "content": clipped,
                "text": clipped,
                "length": len(full),
                "truncated": len(full) > max_chars,
                "root": v.get("root"),
                "reason": v.get("reason"),
            }
            if len(full) > max_chars:
                out["omitted"] = len(full) - max_chars
            if thin_hint:
                out["_hint"] = thin_hint
            return out

        # Snapshot mode with zero DOM attribute mutation
        max_nodes = min(max(int(args.get("max_nodes") or 400), 1), 2000)
        sb_state = await mt.ensure_sandbox_state()
        v = await sb_state.evaluate(SNAPSHOT_COLLECT_FN, max_nodes)

        all_nodes = v.get("nodes") or []
        prev = mt.last_snapshot
        cur: Dict[str, int] = {}
        for n in all_nodes:
            key = n.get("ref") or f"#{n.get('hash')}"
            cur[key] = int(n.get("hash") or 0)

        nodes = all_nodes
        stats = None
        if args.get("since_last"):
            stats = {"added": 0, "changed": 0, "removed": 0, "unchanged": 0}
            kept_nodes = []
            for n in all_nodes:
                key = n.get("ref") or f"#{n.get('hash')}"
                old = prev.get(key)
                if old is None:
                    stats["added"] += 1
                    kept_nodes.append(n)
                elif old != n.get("hash"):
                    stats["changed"] += 1
                    kept_nodes.append(n)
                else:
                    stats["unchanged"] += 1
            for k in prev:
                if k not in cur:
                    stats["removed"] += 1
            nodes = kept_nodes

        mt.last_snapshot = cur
        lines = "\n".join(n["line"] for n in nodes)
        truncated = bool(v.get("truncated"))
        if len(lines) > max_chars:
            lines = lines[:max_chars]
            truncated = True

        res: Dict[str, Any] = {
            "tabId": mt.tab_id,
            "mode": mode,
            "url": v.get("url") or mt.page.url,
            "title": v.get("title") or "",
            "lines": lines,
            "text": lines,
            "nodes": nodes,
            "count": len(nodes),
            "truncated": truncated,
            "totalNodes": len(all_nodes),
            "refsAssigned": v.get("refsAssigned") or 0,
        }
        if v.get("shadowRoots"):
            res["shadowRoots"] = v["shadowRoots"]
        if v.get("iframes"):
            res["iframes"] = v["iframes"]
        if stats:
            res["stats"] = stats
            res.update(stats)
        return res

    async def tool_screenshot(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        fmt = str(args.get("format") or "png").lower()
        if fmt not in ("png", "jpeg"):
            raise ToolError("BAD_ARGS", f"screenshot: format must be 'png' or 'jpeg' (got: {args.get('format')})", False)
        shot_kwargs: Dict[str, Any] = {"type": fmt}
        if fmt == "jpeg":
            shot_kwargs["quality"] = min(max(int(args.get("quality") or 80), 1), 100)

        elem, label, _ = await self._resolve_element(mt, args, "screenshot", required=False)
        if elem:
            box = await elem.bounding_box()
            if not box or box["width"] <= 0 or box["height"] <= 0:
                raise ToolError("ELEMENT_NOT_VISIBLE", f"screenshot: {label} has zero bounding box", True)
            raw = await elem.screenshot(**shot_kwargs)
        else:
            shot_kwargs["full_page"] = bool(args.get("full_page"))
            raw = await mt.page.screenshot(**shot_kwargs)

        b64 = base64.b64encode(raw).decode("ascii")
        return {
            "tabId": mt.tab_id,
            "format": fmt,
            "data": b64,
            "dataLength": len(b64),
            "encoding": "base64",
        }

    async def tool_click(self, args: Dict[str, Any]) -> Dict[str, Any]:
        return await self._do_click(args, force_mouse=False)

    async def tool_mouse_click(self, args: Dict[str, Any]) -> Dict[str, Any]:
        return await self._do_click(args, force_mouse=True)

    async def _do_click(self, args: Dict[str, Any], force_mouse: bool) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        url_before = mt.page.url
        button = args.get("button") or "left"
        click_count = int(args.get("click_count") or 1)

        if args.get("x") is not None and args.get("y") is not None and not args.get("ref") and not args.get("selector"):
            x, y = float(args["x"]), float(args["y"])
            await mt.page.mouse.click(x, y, button=button, click_count=click_count)
            await asyncio.sleep(0.15)
            navigated = mt.page.url != url_before
            return {"tabId": mt.tab_id, "clicked": f"({x},{y})", "navigated": navigated, "url": mt.page.url}

        elem, label, ref_tag = await self._resolve_element(mt, args, "mouse_click" if force_mouse else "click", required=True)
        info = await elem.evaluate(
            """el => ({
                disabled: Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true'),
                tag: el.tagName,
                text: String(el.innerText || el.value || '').trim().slice(0, 80)
            })"""
        )
        if info.get("disabled"):
            raise ToolError("ELEMENT_DISABLED", f"click: {label} is disabled", True)

        # Use Playwright/Camoufox native click so Camoufox's C++ humanize Bezier engine drives real mouse events
        await elem.scroll_into_view_if_needed(timeout=5000)
        await elem.click(button=button, click_count=click_count, timeout=10000)
        await asyncio.sleep(0.15)
        navigated = mt.page.url != url_before
        out: Dict[str, Any] = {
            "tabId": mt.tab_id,
            "clicked": label,
            "tag": info.get("tag"),
            "text": info.get("text"),
            "navigated": navigated,
            "url": mt.page.url,
        }
        if ref_tag:
            out["ref"] = ref_tag
        if not navigated:
            out["_hint"] = "click dispatched (with Camoufox native humanized input); URL did not change"
        return out

    async def tool_fill(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        if "value" not in args or args["value"] is None:
            raise ToolError("BAD_ARGS", "fill: value is required", False)
        val = str(args["value"])
        elem, label, ref_tag = await self._resolve_element(mt, args, "fill", required=True)
        meta = await elem.evaluate(
            """el => ({
                tag: el.tagName,
                type: (el.getAttribute('type') || '').toLowerCase(),
                role: el.getAttribute('role') || '',
                editable: Boolean(el.isContentEditable)
            })"""
        )
        tag = meta.get("tag") or ""
        if tag == "SELECT":
            selected = await elem.select_option(value=val)
            actual = await elem.evaluate("el => el.value")
            if not selected and actual != val:
                raise ToolError("FILL_REJECTED", f"fill: <select> {label} has no option value={val!r}", False)
        elif tag in ("INPUT", "TEXTAREA") or meta.get("editable"):
            await elem.scroll_into_view_if_needed(timeout=5000)
            await elem.fill(val, timeout=10000)
            actual = await elem.evaluate("el => el.isContentEditable ? el.innerText : el.value")
        else:
            raise ToolError("NOT_FILLABLE", f"fill: {label} is <{tag.lower()}> — not fillable", False)

        out: Dict[str, Any] = {
            "tabId": mt.tab_id,
            "filled": label,
            "tag": tag,
            "type": meta.get("type"),
            "value": val,
            "actual": actual,
        }
        if ref_tag:
            out["ref"] = ref_tag
        return out

    async def tool_send_keys(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        has_text = args.get("text") is not None and args.get("text") != ""
        has_keys = args.get("keys") is not None and str(args.get("keys")).strip() != ""
        if has_text and has_keys:
            raise ToolError("BAD_ARGS", "send_keys: pass either text or keys, not both", False)
        if has_text:
            s = str(args["text"])
            await mt.page.keyboard.insert_text(s)
            return {"tabId": mt.tab_id, "inserted": len(s)}
        if not has_keys:
            raise ToolError("BAD_ARGS", "send_keys: text or keys is required", False)

        mod_alias = {"cmd": "Meta", "command": "Meta", "meta": "Meta", "ctrl": "Control", "control": "Control", "alt": "Alt", "shift": "Shift"}
        pressed = []
        for combo in str(args["keys"]).strip().split():
            parts = combo.split("+")
            key = parts[-1]
            mods = []
            for m in parts[:-1]:
                mapped = mod_alias.get(m.lower())
                if not mapped:
                    raise ToolError("BAD_ARGS", f"send_keys: unknown modifier {m!r}", False)
                mods.append(mapped)
            norm = "+".join([*mods, key])
            await mt.page.keyboard.press(norm)
            pressed.append(combo)
        return {"tabId": mt.tab_id, "pressed": pressed}

    async def tool_scroll(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        elem, _, _ = await self._resolve_element(mt, args, "scroll", required=False)
        if elem:
            await elem.scroll_into_view_if_needed(timeout=5000)
            pos = await mt.page.evaluate(
                "() => ({ scrolledToElement: true, x: scrollX, y: scrollY, maxY: Math.max(document.body ? document.body.scrollHeight : 0, document.documentElement.scrollHeight) - innerHeight })"
            )
        else:
            to = args.get("to")
            dx = float(args.get("x") if args.get("x") is not None else (args.get("dx") or 0))
            dy_raw = args.get("y") if args.get("y") is not None else args.get("dy")
            dy = float(600 if dy_raw is None else dy_raw)
            absolute = bool(args.get("absolute"))
            pos = await mt.page.evaluate(
                """(cfg) => {
                    if (cfg.to === 'bottom') scrollTo({ top: document.documentElement.scrollHeight, left: 0, behavior: 'instant' });
                    else if (cfg.to === 'top') scrollTo({ top: 0, left: 0, behavior: 'instant' });
                    else if (cfg.absolute) scrollTo({ left: cfg.dx, top: cfg.dy, behavior: 'instant' });
                    else scrollBy({ left: cfg.dx, top: cfg.dy, behavior: 'instant' });
                    return {
                        x: scrollX,
                        y: scrollY,
                        maxY: Math.max(document.body ? document.body.scrollHeight : 0, document.documentElement.scrollHeight) - innerHeight
                    };
                }""",
                {"to": to, "dx": dx, "dy": dy, "absolute": absolute},
            )
        await asyncio.sleep(min(float(args.get("settle_ms") or 300) / 1000.0, 5.0))
        return {
            "tabId": mt.tab_id,
            **pos,
            "atBottom": pos["y"] >= pos["maxY"] - 2 if pos.get("maxY") is not None else False,
        }

    async def tool_evaluate(self, args: Dict[str, Any]) -> Dict[str, Any]:
        expr = args.get("expression")
        if not expr:
            raise ToolError("BAD_ARGS", "evaluate: expression is required", False)
        mt = self._resolve_tab(args)
        target_frame = mt.page.main_frame
        if args.get("frame_pattern"):
            re_f = re.compile(str(args["frame_pattern"]))
            matched = next((f for f in mt.page.frames if f != mt.page.main_frame and re_f.search(f.url or "")), None)
            if not matched:
                raise ToolError("FRAME_NOT_FOUND", f"no iframe matching {args['frame_pattern']!r}", False)
            target_frame = matched

        code = str(expr).strip()
        if code.startswith("mw:") and not self.args.allow_main_world:
            raise ToolError(
                "MAIN_WORLD_DISABLED",
                "main-world evaluation ('mw:') is disabled by default for anti-detect safety; pass --allow-main-world on `owb camoufox start` if needed",
                False,
            )

        # Wrap expression cleanly so both expressions (`1 + 1`, `document.title`) and IIFEs evaluate identically to CDP Runtime.evaluate
        prefix = ""
        if code.startswith("mw:"):
            prefix = "mw:"
            code = code[3:].lstrip()

        try:
            val = await target_frame.evaluate(f"{prefix}(() => (\n{code}\n))()")
        except Exception as first_err:
            # Fallback if caller passed statements with explicit `return` or multi-statement script
            try:
                val = await target_frame.evaluate(f"{prefix}(() => {{\n{code}\n}})()")
            except Exception:
                raise ToolError("EVAL_EXCEPTION", str(first_err), False)

        vtype = "undefined" if val is None else ("boolean" if isinstance(val, bool) else ("number" if isinstance(val, (int, float)) else ("string" if isinstance(val, str) else "object")))
        return {"value": val, "type": vtype}

    async def tool_list_frames(self, _args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(_args)
        frames = [
            {
                "url": f.url,
                "name": f.name,
                "isMain": f == mt.page.main_frame,
            }
            for f in mt.page.frames
        ]
        return {"tabId": mt.tab_id, "frames": frames, "count": len(frames)}

    async def tool_wait_for(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        kinds = [k for k in ("selector", "text", "url_pattern", "network_idle") if args.get(k) not in (None, False, "")]
        if len(kinds) != 1:
            raise ToolError("BAD_ARGS", "wait_for: pass exactly one of selector|text|url_pattern|network_idle", False)
        kind = kinds[0]
        timeout_ms = min(int(args.get("timeout_ms") or 10000), 110000)
        t0 = time.perf_counter()

        try:
            if kind == "network_idle":
                await mt.page.wait_for_load_state("networkidle", timeout=timeout_ms)
                return {"tabId": mt.tab_id, "condition": kind, "elapsedMs": round((time.perf_counter() - t0) * 1000)}
            if kind == "url_pattern":
                re_u = re.compile(str(args["url_pattern"]))
                deadline = time.time() + timeout_ms / 1000.0
                while time.time() < deadline:
                    if re_u.search(mt.page.url or ""):
                        return {"tabId": mt.tab_id, "condition": kind, "url": mt.page.url, "elapsedMs": round((time.perf_counter() - t0) * 1000)}
                    await asyncio.sleep(0.2)
                raise TimeoutError("url_pattern timeout")
            if kind == "selector":
                state = args.get("state") or "visible"
                if state not in ("visible", "attached"):
                    raise ToolError("BAD_ARGS", f"wait_for: bad state: {state} (valid: visible|attached)", False)
                loc = mt.page.locator(str(args["selector"])).first
                await loc.wait_for(state=state, timeout=timeout_ms)
                return {"tabId": mt.tab_id, "condition": kind, "selector": args["selector"], "elapsedMs": round((time.perf_counter() - t0) * 1000)}
            if kind == "text":
                needle = str(args["text"])
                deadline = time.time() + timeout_ms / 1000.0
                while time.time() < deadline:
                    try:
                        found = await mt.page.evaluate("(t) => Boolean(document.body && document.body.innerText.includes(t))", needle)
                        if found:
                            return {"tabId": mt.tab_id, "condition": kind, "text": needle, "elapsedMs": round((time.perf_counter() - t0) * 1000)}
                    except Exception:
                        pass
                    await asyncio.sleep(0.25)
                raise TimeoutError("text timeout")
        except ToolError:
            raise
        except Exception:
            raise ToolError("TIMEOUT", f"wait_for: {kind} condition not met within {timeout_ms}ms", True)
        raise ToolError("TIMEOUT", f"wait_for: {kind} timed out", True)

    # ---- Cookies & Session State ----

    async def tool_cookie_get(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        urls = args.get("urls")
        if not urls:
            urls = [mt.page.url] if mt.page.url and mt.page.url.startswith("http") else None
        cookies = await self.context.cookies(urls) if urls else await self.context.cookies()
        return {"tabId": mt.tab_id, "urls": urls, "cookies": cookies}

    async def tool_cookie_set(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        if not args.get("name") or args.get("value") is None:
            raise ToolError("BAD_ARGS", "cookie_set: name and value are required", False)
        c: Dict[str, Any] = {"name": str(args["name"]), "value": str(args["value"])}
        if args.get("domain"):
            c["domain"] = str(args["domain"])
            c["path"] = str(args.get("path") or "/")
        else:
            c["url"] = str(args.get("url") or mt.page.url)
        if args.get("secure") is not None:
            c["secure"] = bool(args["secure"])
        http_only = args.get("httpOnly") if args.get("httpOnly") is not None else args.get("http_only")
        if http_only is not None:
            c["httpOnly"] = bool(http_only)
        same_site = args.get("sameSite") or args.get("same_site")
        if same_site:
            if same_site not in ("Strict", "Lax", "None"):
                raise ToolError("BAD_ARGS", f"cookie_set: bad sameSite: {same_site} (valid: Strict|Lax|None)", False)
            c["sameSite"] = same_site
        exp = args.get("expires") if args.get("expires") is not None else args.get("expirationDate")
        if exp is not None:
            c["expires"] = float(exp)
        await self.context.add_cookies([c])
        return {"tabId": mt.tab_id, "success": True}

    async def tool_cookie_delete(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        name = args.get("name")
        if not name:
            raise ToolError("BAD_ARGS", "cookie_delete: name is required", False)
        kw: Dict[str, Any] = {"name": str(name)}
        if args.get("domain"):
            kw["domain"] = str(args["domain"]).lstrip(".")
        if args.get("path"):
            kw["path"] = str(args["path"])
        await self.context.clear_cookies(**kw)
        return {"tabId": mt.tab_id, "deleted": name, "verified": True}

    async def tool_export_state(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        u = urlsplit(mt.page.url)
        if u.scheme not in ("http", "https"):
            raise ToolError("BAD_TAB", f"tab has no http(s) url: {mt.page.url}", False)
        origin = f"{u.scheme}://{u.netloc}"
        cookies = await self.context.cookies([origin, mt.page.url])
        storage = await mt.page.evaluate(STORAGE_EXPORT_FN)
        return {
            "tabId": mt.tab_id,
            "url": mt.page.url,
            "origin": origin,
            "cookies": cookies,
            "storage": storage,
            "exportedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
        }

    async def tool_import_state(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        state = args.get("state")
        if not isinstance(state, dict):
            raise ToolError("BAD_ARGS", "import_state: state object is required", False)
        cookies_set = 0
        cookies_failed = 0
        for c in state.get("cookies") or []:
            try:
                entry: Dict[str, Any] = {"name": c["name"], "value": str(c.get("value", ""))}
                if c.get("domain"):
                    entry["domain"] = c["domain"]
                    entry["path"] = c.get("path") or "/"
                elif state.get("origin"):
                    entry["url"] = state["origin"].rstrip("/") + "/"
                if c.get("secure") is not None:
                    entry["secure"] = bool(c["secure"])
                if c.get("httpOnly") is not None:
                    entry["httpOnly"] = bool(c["httpOnly"])
                if c.get("sameSite") in ("Strict", "Lax", "None"):
                    entry["sameSite"] = c["sameSite"]
                if c.get("expires") and float(c["expires"]) > 0:
                    entry["expires"] = float(c["expires"])
                await self.context.add_cookies([entry])
                cookies_set += 1
            except Exception:
                cookies_failed += 1
        st_res = await mt.page.evaluate(STORAGE_IMPORT_FN, state.get("storage") or {})
        return {"tabId": mt.tab_id, "cookiesSet": cookies_set, "cookiesFailed": cookies_failed, "storage": st_res}

    # ---- Network & HAR ----

    async def tool_network_start(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        if args.get("clear"):
            mt.tracker.buffer.clear()
        mt.tracker.capture_enabled = True
        return {"tabId": mt.tab_id, "capturing": True, "buffered": len(mt.tracker.buffer)}

    async def tool_network_stop(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        mt.tracker.capture_enabled = False
        return {"tabId": mt.tab_id, "capturing": False, "buffered": len(mt.tracker.buffer)}

    async def tool_network_list(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        re_u = re.compile(str(args["url_pattern"])) if args.get("url_pattern") else None
        limit = min(max(int(args.get("limit") or 100), 1), 500)
        items = []
        for rec in mt.tracker.buffer.values():
            if re_u and not re_u.search(rec["url"]):
                continue
            items.append({
                "requestId": rec["requestId"],
                "method": rec["method"],
                "url": rec["url"],
                "type": rec["type"],
                "status": rec["status"],
                "mimeType": rec["mimeType"],
                "size": rec["size"],
                "durationMs": rec["durationMs"],
                "failed": rec["failed"],
            })
        sort_by = args.get("sort_by")
        if sort_by == "duration":
            items.sort(key=lambda x: x.get("durationMs") or 0, reverse=True)
        elif sort_by == "size":
            items.sort(key=lambda x: x.get("size") or 0, reverse=True)
        elif args.get("newest"):
            items.reverse()
        return {"tabId": mt.tab_id, "count": min(len(items), limit), "total": len(items), "requests": items[:limit]}

    async def tool_network_detail(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        rid = str(args.get("request_id") or args.get("requestId") or "")
        if not rid:
            raise ToolError("BAD_ARGS", "network_detail: request_id is required", False)
        rec = mt.tracker.buffer.get(rid)
        if not rec:
            raise ToolError("NOT_FOUND", f"network_detail: request {rid} not in buffer", False)
        out = {
            "requestId": rid,
            "url": rec["url"],
            "method": rec["method"],
            "type": rec["type"],
            "status": rec["status"],
            "requestHeaders": rec["requestHeaders"],
            "responseHeaders": rec["responseHeaders"],
            "postData": rec["postData"],
            "durationMs": rec["durationMs"],
        }
        if args.get("include_body", True) is not False and rec.get("_resp"):
            max_b = int(args.get("max_body") or 100_000)
            try:
                raw = await rec["_resp"].body()
                out["bodySize"] = len(raw)
                out["body"] = raw[:max_b].decode("utf-8", errors="replace")
                out["bodyTruncated"] = len(raw) > max_b
            except Exception as exc:
                out["bodyError"] = str(exc)
        return out

    async def tool_capture_request(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        pat = args.get("url_pattern")
        if not pat:
            raise ToolError("BAD_ARGS", "capture_request: url_pattern is required", False)
        re_u = re.compile(str(pat))
        timeout_ms = int(args.get("timeout_ms") or 15000)
        async with mt.page.expect_response(lambda r: bool(re_u.search(r.url)), timeout=timeout_ms) as resp_info:
            trig = args.get("trigger")
            if isinstance(trig, dict) and trig.get("tool"):
                t_handler = getattr(self, f"tool_{trig['tool']}", None)
                if t_handler:
                    await t_handler({**(trig.get("args") or {}), "tabId": mt.tab_id})
            elif isinstance(trig, str) and trig.strip():
                await mt.page.evaluate(trig)
        resp = await resp_info.value
        req = resp.request
        body_txt = None
        try:
            body_txt = (await resp.text())[:100_000]
        except Exception:
            pass
        return {
            "tabId": mt.tab_id,
            "url": resp.url,
            "method": req.method,
            "status": resp.status,
            "requestHeaders": await req.all_headers(),
            "postData": req.post_data,
            "responseHeaders": await resp.all_headers(),
            "responseBody": body_txt,
        }

    async def tool_record_start(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        return mt.tracker.start_har(args)

    async def tool_record_stop(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        try:
            return mt.tracker.stop_har(title=str(args.get("title") or ""))
        except ValueError:
            raise ToolError("NOT_RECORDING", f"tab {mt.tab_id} is not recording HAR — call `owb har start` first", False)

    async def tool_record_status(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        r = mt.tracker.recorder
        return {
            "tabId": mt.tab_id,
            "recording": r is not None,
            "entriesSeen": r["seen"] if r else 0,
            "bodyBytes": r["body_bytes"] if r else 0,
        }

    # ---- Files, Env, Tasks & Human Handoff ----

    async def tool_upload(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        files = args.get("files")
        if not files:
            raise ToolError("BAD_ARGS", "upload: files is required (path or array of paths)", False)
        file_list = [files] if isinstance(files, (str, dict)) else list(files)
        payloads = []
        for f in file_list:
            if isinstance(f, str):
                p = Path(f).expanduser().resolve()
                if not p.is_file():
                    raise ToolError("NOT_FOUND", f"upload: file does not exist: {f}", False)
                payloads.append(str(p))
            elif isinstance(f, dict) and f.get("name") and f.get("base64"):
                payloads.append({
                    "name": f["name"],
                    "mimeType": f.get("mimeType") or "application/octet-stream",
                    "buffer": base64.b64decode(f["base64"]),
                })
            else:
                raise ToolError("BAD_ARGS", f"upload: unsupported file spec {f!r}", False)

        elem, label, _ = await self._resolve_element(mt, args, "upload", required=True)
        await elem.set_input_files(payloads)
        return {"tabId": mt.tab_id, "uploaded": len(payloads), "target": label}

    async def tool_download(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        timeout_ms = int(args.get("timeout_ms") or 60000)
        save_dir = Path(args.get("save_path") or (Path.home() / "Downloads")).expanduser().resolve()
        save_dir.mkdir(parents=True, exist_ok=True)

        async with mt.page.expect_download(timeout=timeout_ms) as dl_info:
            if args.get("selector") or args.get("ref"):
                elem, _, _ = await self._resolve_element(mt, args, "download", required=True)
                await elem.click()
            elif args.get("url"):
                await mt.page.evaluate("(u) => { const a = document.createElement('a'); a.href = u; a.download = ''; a.click(); }", str(args["url"]))
            else:
                raise ToolError("BAD_ARGS", "download: pass selector/@ref or url", False)

        dl = await dl_info.value
        fname = args.get("filename") or dl.suggested_filename
        dest = save_dir / fname
        await dl.save_as(str(dest))
        return {"tabId": mt.tab_id, "filename": fname, "path": str(dest), "receivedBytes": dest.stat().st_size}

    async def tool_print_pdf(self, args: Dict[str, Any]) -> Dict[str, Any]:
        raise ToolError(
            "UNSUPPORTED_IN_CAMOUFOX",
            "print_pdf is only supported by Chromium headless/CDP, not Firefox/Camoufox; use `owb shot --full-page` instead",
            False,
        )

    async def tool_env_compare(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        fp = await mt.page.evaluate(ENV_FINGERPRINT_FN)
        return {"tabId": mt.tab_id, "driver": "camoufox", "fingerprint": fp}

    async def tool_emulate(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        applied: Dict[str, Any] = {}
        w = args.get("width")
        h = args.get("height")
        if isinstance(args.get("viewport"), dict):
            w = args["viewport"].get("width", w)
            h = args["viewport"].get("height", h)
        if w and h:
            await mt.page.set_viewport_size({"width": int(w), "height": int(h)})
            applied["viewport"] = {"width": int(w), "height": int(h)}
        if isinstance(args.get("geolocation"), dict):
            await self.context.set_geolocation(args["geolocation"])
            await self.context.grant_permissions(["geolocation"])
            applied["geolocation"] = args["geolocation"]
        mt.emulation.update(applied)
        return {
            "tabId": mt.tab_id,
            "applied": applied,
            "_note": "In Camoufox, core anti-detect traits (OS/UA/timezone/locale/WebGL) are locked at C++ launch time via `owb camoufox start` so runtime JS checks never detect inconsistencies.",
        }

    async def tool_emulate_reset(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        mt.emulation.clear()
        return {"tabId": mt.tab_id, "reset": True}

    async def tool_console_stream(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        mt.tracker.console_enabled = args.get("enabled", True) is not False
        return {"tabId": mt.tab_id, "consoleStream": mt.tracker.console_enabled}

    async def tool_task_context(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if args.get("action") == "clear":
            if not self.current_task:
                return {"cleared": False}
            expect_id = str(args["expected_task_id"]) if args.get("expected_task_id") is not None else None
            if expect_id and self.current_task.get("task_id") and self.current_task["task_id"] != expect_id:
                return {
                    "cleared": False,
                    "reason": "not_current",
                    "actual_task_id": self.current_task["task_id"],
                    "actual_title": self.current_task["title"],
                }
            t = self.current_task
            self.current_task = None
            open_ids = [tid for tid in t["tab_ids"] if tid in self.tabs and not self.tabs[tid].page.is_closed()]
            recorders_out = [tid for tid, mt in self.tabs.items() if mt.tracker.recorder is not None and tid not in t["tab_ids"]]
            return {
                "cleared": True,
                "tabs_closed": False,
                "title": t["title"],
                "task_id": t["task_id"],
                "groupId": 1,
                "tabIds": open_ids,
                "tabCount": len(open_ids),
                "recordersOutsideTask": recorders_out,
            }
        title = args.get("title")
        if not title:
            raise ToolError("BAD_ARGS", "task_context: title is required", False)
        self.current_task = {
            "title": str(title),
            "task_id": str(args["task_id"]) if args.get("task_id") is not None else None,
            "tab_ids": set(),
        }
        return {"taskSet": True, "title": self.current_task["title"]}

    async def tool_close_tab(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        managed = bool(mt.group and (mt.group == OWB_TEMP_GROUP or mt.group == OWB_HANDOFF_GROUP or mt.group.startswith("task: ")))
        if not args.get("force") and not managed and len(self.tabs) <= 1:
            raise ToolError(
                "FORBIDDEN",
                f"close_tab: tab {mt.tab_id} is the primary tab and not in an OWB scratch/task group; pass --force true to close",
                False,
            )
        await mt.clear_refs()
        await mt.page.close()
        return {"tabId": mt.tab_id, "closed": True}

    async def tool_close_group(self, args: Dict[str, Any]) -> Dict[str, Any]:
        inc_tasks = args.get("include_tasks") is not False
        inc_handoff = args.get("include_handoff") is True
        closed = 0
        by_group: Dict[str, int] = {}
        for tid, mt in list(self.tabs.items()):
            g = mt.group or ""
            should = (g == OWB_TEMP_GROUP) or (inc_tasks and g.startswith("task: ")) or (inc_handoff and g == OWB_HANDOFF_GROUP)
            if should and not mt.page.is_closed():
                # Keep at least 1 blank page alive so BrowserContext doesn't exit unexpectedly
                if len(self.tabs) == 1:
                    blank = await self.context.new_page()
                    self._register_page(blank, group=None, make_active=True)
                await mt.clear_refs()
                await mt.page.close()
                closed += 1
                by_group[g] = by_group.get(g, 0) + 1
        return {"closed": closed, "groups": [{"title": k, "tabs": v} for k, v in by_group.items()]}

    async def tool_handoff(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        mt.group = OWB_HANDOFF_GROUP
        try:
            await mt.page.bring_to_front()
        except Exception:
            pass
        return {
            "tabId": mt.tab_id,
            "url": mt.page.url,
            "group": OWB_HANDOFF_GROUP,
            "reason": args.get("reason") or "human action requested",
        }

    async def tool_wait_user(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mt = self._resolve_tab(args)
        cond = args.get("condition") or "url_change"
        timeout_ms = min(int(args.get("timeout_ms") or 280000), 290000)
        start_url = mt.page.url
        t0 = time.perf_counter()
        deadline = time.time() + timeout_ms / 1000.0
        while time.time() < deadline:
            if cond == "url_change" and mt.page.url != start_url:
                if args.get("clear") is not False and mt.group == OWB_HANDOFF_GROUP:
                    mt.group = None
                return {"tabId": mt.tab_id, "condition": cond, "url": mt.page.url, "elapsedMs": round((time.perf_counter() - t0) * 1000)}
            if cond == "selector" and args.get("selector"):
                cnt = await mt.page.locator(str(args["selector"])).count()
                if cnt > 0:
                    return {"tabId": mt.tab_id, "condition": cond, "url": mt.page.url, "elapsedMs": round((time.perf_counter() - t0) * 1000)}
            if cond == "text" and args.get("text"):
                ok = await mt.page.evaluate("(t) => Boolean(document.body && document.body.innerText.includes(t))", str(args["text"]))
                if ok:
                    return {"tabId": mt.tab_id, "condition": cond, "url": mt.page.url, "elapsedMs": round((time.perf_counter() - t0) * 1000)}
            await asyncio.sleep(0.5)
        raise ToolError("TIMEOUT", f"wait_user timed out after {timeout_ms}ms", True)

    async def tool_reload_extension(self, _args: Dict[str, Any]) -> Dict[str, Any]:
        return {"reloading": False, "driver": "camoufox", "note": "Camoufox bridge runs natively without a Chrome extension"}


def parse_cli_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Open Web Bridge — Camoufox anti-detect browser bridge")
    p.add_argument("--port", type=int, default=int(os.environ.get("OWB_PORT", "43918")), help="Local owb-daemon port (default: 43918)")
    p.add_argument("--ws-url", default="", help="Explicit daemon WS URL override")
    p.add_argument("--relay-url", default="", help="Optional OWB relay wss:// URL")
    p.add_argument("--relay-token", default="", help="Optional OWB relay room token")
    p.add_argument("--profile", default="", help="Persistent Persona profile name under ~/.owb-camoufox/profiles/<name>")
    p.add_argument("--proxy", default="", help="Proxy URL (e.g. socks5://127.0.0.1:2080 or http://user:pass@host:port)")
    p.add_argument("--geoip", default="", help="Auto-align timezone/locale/WebRTC/geolocation to IP ('true' or explicit IP)")
    p.add_argument("--os", choices=["macos", "windows", "linux"], default=None, help="Target OS fingerprint (defaults to host OS)")
    p.add_argument("--locale", default="", help="Locale override (e.g. en-US)")
    p.add_argument("--window", default="", help="Fixed window WxH (e.g. 1440x900)")
    p.add_argument("--headless", default="auto", help="false | true | virtual | virtual-gpu | auto (default: auto)")
    p.add_argument("--no-humanize", action="store_true", help="Disable Camoufox C++ humanized cursor trajectories")
    p.add_argument("--humanize-max", type=float, default=None, help="Max cursor travel duration in seconds (e.g. 1.2)")
    p.add_argument("--block-webrtc", action="store_true", help="Disable WebRTC completely")
    p.add_argument("--allow-main-world", action="store_true", help="Allow 'mw:' prefixed evaluate expressions")
    p.add_argument("--start-url", default="", help="Optional initial URL to open on launch")
    return p.parse_args()


def main() -> int:
    args = parse_cli_args()
    bridge = CamoufoxOwbBridge(args)

    def _request_stop(*_a: Any) -> None:
        bridge.stop_event.set()

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _request_stop)
            except Exception:
                pass

    try:
        asyncio.run(bridge.start())
    except KeyboardInterrupt:
        pass
    return bridge.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
