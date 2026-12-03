"""Network traffic ring-buffer & HAR 1.2 recorder for OWB Camoufox tabs."""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import re
import time
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import parse_qsl, urlsplit

MAX_NETWORK_BUFFER = 500


def _iso_utc(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).isoformat().replace("+00:00", "Z")


def _headers_list(headers: Dict[str, str]) -> List[Dict[str, str]]:
    return [{"name": k, "value": v} for k, v in (headers or {}).items()]


class TabNetworkTracker:
    """Per-tab passive network inspector & HAR 1.2 recorder attached to a Playwright Page."""

    def __init__(self, tab_id: int, page: Any, emit_event: Callable[[str, Dict[str, Any]], None]):
        self.tab_id = tab_id
        self.page = page
        self._emit = emit_event
        self.capture_enabled = False
        self.console_enabled = False
        self._seq = 0
        self._req_to_id: Dict[Any, str] = {}
        self.buffer: Dict[str, Dict[str, Any]] = {}
        self.recorder: Optional[Dict[str, Any]] = None
        self._attach()

    def _attach(self) -> None:
        self.page.on("request", self._on_request)
        self.page.on("response", lambda resp: asyncio.create_task(self._on_response(resp)))
        self.page.on("requestfailed", self._on_failed)
        self.page.on("console", self._on_console)

    def _next_id(self) -> str:
        self._seq += 1
        return f"cfx-{self.tab_id}-{self._seq}"

    def _on_console(self, msg: Any) -> None:
        entry = {
            "tabId": self.tab_id,
            "type": msg.type,
            "text": msg.text,
            "ts": time.time(),
        }
        if self.console_enabled:
            self._emit("console", entry)
        if self.recorder and self.recorder.get("capture_console"):
            self.recorder["console"].append(entry)

    def _on_request(self, req: Any) -> None:
        if not self.capture_enabled and not self.recorder:
            return
        rid = self._next_id()
        self._req_to_id[req] = rid
        now = time.time()
        post_data = None
        try:
            post_data = req.post_data
        except Exception:
            post_data = None

        rec = {
            "requestId": rid,
            "tabId": self.tab_id,
            "url": req.url,
            "method": req.method,
            "type": req.resource_type,
            "requestHeaders": dict(req.headers or {}),
            "postData": post_data,
            "startedAt": now,
            "finished": False,
            "failed": False,
            "status": None,
            "mimeType": "",
            "responseHeaders": {},
            "size": 0,
            "durationMs": None,
            "_req": req,
            "_resp": None,
        }

        if self.capture_enabled:
            if len(self.buffer) >= MAX_NETWORK_BUFFER:
                oldest = next(iter(self.buffer))
                self.buffer.pop(oldest, None)
            self.buffer[rid] = rec
            self._emit("network", {
                "event": "request",
                "tabId": self.tab_id,
                "requestId": rid,
                "url": req.url,
                "method": req.method,
                "resourceType": req.resource_type,
            })

        if self.recorder and self._recorder_accepts(req.url, req.resource_type):
            self.recorder["seen"] += 1
            self.recorder["items"][rid] = rec

    def _recorder_accepts(self, url: str, resource_type: str) -> bool:
        r = self.recorder
        if not r:
            return False
        if r["url_re"] and not r["url_re"].search(url):
            return False
        if r["exclude_re"] and r["exclude_re"].search(url):
            return False
        if r["types"] and str(resource_type or "").lower() not in r["types"]:
            return False
        return True

    async def _on_response(self, resp: Any) -> None:
        req = resp.request
        rid = self._req_to_id.get(req)
        if not rid:
            return
        now = time.time()
        rec = self.buffer.get(rid) or (self.recorder["items"].get(rid) if self.recorder else None)
        if not rec:
            return

        headers = {}
        try:
            headers = await resp.all_headers()
        except Exception:
            headers = dict(resp.headers or {})

        rec["status"] = resp.status
        rec["statusText"] = resp.status_text
        rec["responseHeaders"] = headers
        rec["mimeType"] = headers.get("content-type", "")
        rec["durationMs"] = round((now - rec["startedAt"]) * 1000.0, 2)
        rec["finished"] = True
        rec["_resp"] = resp

        try:
            cl = headers.get("content-length")
            if cl and cl.isdigit():
                rec["size"] = int(cl)
        except Exception:
            pass

        if self.recorder and rid in self.recorder["items"] and self.recorder["include_bodies"] and not self.recorder["body_capped"]:
            try:
                raw_body = await resp.body()
                rec["size"] = len(raw_body)
                if len(raw_body) <= self.recorder["max_body_bytes"]:
                    if self.recorder["body_bytes"] + len(raw_body) <= self.recorder["max_total_body_bytes"]:
                        rec["_body_bytes"] = raw_body
                        self.recorder["body_bytes"] += len(raw_body)
                    else:
                        self.recorder["body_capped"] = True
            except Exception:
                pass

        if self.capture_enabled:
            self._emit("network", {
                "event": "response",
                "tabId": self.tab_id,
                "requestId": rid,
                "url": req.url,
                "status": resp.status,
                "mimeType": rec["mimeType"],
                "durationMs": rec["durationMs"],
            })

    def _on_failed(self, req: Any) -> None:
        rid = self._req_to_id.get(req)
        if not rid:
            return
        now = time.time()
        rec = self.buffer.get(rid) or (self.recorder["items"].get(rid) if self.recorder else None)
        if not rec:
            return
        rec["failed"] = True
        rec["errorText"] = req.failure or "request failed"
        rec["durationMs"] = round((now - rec["startedAt"]) * 1000.0, 2)
        if self.capture_enabled:
            self._emit("network", {
                "event": "failed",
                "tabId": self.tab_id,
                "requestId": rid,
                "url": req.url,
                "errorText": rec["errorText"],
            })

    def start_har(self, args: Dict[str, Any]) -> Dict[str, Any]:
        url_re = re.compile(args["url_pattern"]) if args.get("url_pattern") else None
        excl_re = re.compile(args["exclude_pattern"]) if args.get("exclude_pattern") else None
        rtypes = args.get("resource_types")
        types_set = {str(t).lower() for t in rtypes} if isinstance(rtypes, list) and rtypes else None
        self.recorder = {
            "started_at": time.time(),
            "include_bodies": args.get("include_bodies", True) is not False,
            "max_body_bytes": int(args.get("max_body_bytes") or 2 * 1024 * 1024),
            "max_total_body_bytes": int(args.get("max_total_body_bytes") or 30 * 1024 * 1024),
            "capture_console": bool(args.get("capture_console", True)),
            "url_re": url_re,
            "exclude_re": excl_re,
            "types": types_set,
            "items": {},
            "console": [],
            "seen": 0,
            "body_bytes": 0,
            "body_capped": False,
        }
        return {"tabId": self.tab_id, "recording": True, "startedAt": _iso_utc(self.recorder["started_at"])}

    def stop_har(self, title: str = "") -> Dict[str, Any]:
        rec = self.recorder
        self.recorder = None
        if not rec:
            raise ValueError("NOT_RECORDING")

        page_id = f"page_{self.tab_id}"
        entries: List[Dict[str, Any]] = []
        for item in rec["items"].values():
            if not item.get("finished") or item.get("status") is None:
                continue
            parsed = urlsplit(item["url"])
            qlist = [{"name": k, "value": v} for k, v in parse_qsl(parsed.query, keep_blank_values=True)]
            req_entry: Dict[str, Any] = {
                "method": item["method"],
                "url": item["url"],
                "httpVersion": "HTTP/2.0",
                "cookies": [],
                "headers": _headers_list(item["requestHeaders"]),
                "queryString": qlist,
                "headersSize": -1,
                "bodySize": len(item["postData"].encode("utf-8")) if isinstance(item.get("postData"), str) else 0,
            }
            if isinstance(item.get("postData"), str):
                req_entry["postData"] = {
                    "mimeType": item["requestHeaders"].get("content-type", "application/octet-stream"),
                    "text": item["postData"],
                }

            content_obj: Dict[str, Any] = {
                "size": item.get("size") or 0,
                "mimeType": item.get("mimeType") or "application/octet-stream",
            }
            raw_b: Optional[bytes] = item.get("_body_bytes")
            if raw_b is not None:
                try:
                    content_obj["text"] = raw_b.decode("utf-8")
                except UnicodeDecodeError:
                    content_obj["text"] = base64.b64encode(raw_b).decode("ascii")
                    content_obj["encoding"] = "base64"

            dur = float(item.get("durationMs") or 0.0)
            entries.append({
                "pageref": page_id,
                "startedDateTime": _iso_utc(item["startedAt"]),
                "time": dur,
                "request": req_entry,
                "response": {
                    "status": item["status"],
                    "statusText": item.get("statusText") or "",
                    "httpVersion": "HTTP/2.0",
                    "cookies": [],
                    "headers": _headers_list(item.get("responseHeaders") or {}),
                    "content": content_obj,
                    "redirectURL": item.get("responseHeaders", {}).get("location", ""),
                    "headersSize": -1,
                    "bodySize": item.get("size") or 0,
                },
                "cache": {},
                "timings": {"send": 0, "wait": dur, "receive": 0},
            })

        har = {
            "log": {
                "version": "1.2",
                "creator": {"name": "open-web-bridge-camoufox", "version": "1.3.0"},
                "pages": [{
                    "startedDateTime": _iso_utc(rec["started_at"]),
                    "id": page_id,
                    "title": title or self.page.url or page_id,
                    "pageTimings": {"onContentLoad": -1, "onLoad": -1},
                    "_recording": {
                        "tabId": self.tab_id,
                        "startedAt": _iso_utc(rec["started_at"]),
                        "endedAt": _iso_utc(time.time()),
                        "bodyBytes": rec["body_bytes"],
                        "bodyCapped": rec["body_capped"],
                        "console": rec["console"] if rec["capture_console"] else None,
                    },
                }],
                "entries": entries,
            }
        }
        dropped = max(0, rec["seen"] - len(entries))
        out: Dict[str, Any] = {
            "har": har,
            "entries": len(entries),
            "entriesSeen": rec["seen"],
            "bodyBytes": rec["body_bytes"],
            "tabIds": [self.tab_id],
        }
        if dropped > 0:
            out["entriesDropped"] = dropped
            out["entriesDroppedNote"] = f"{dropped} in-flight or failed request(s) omitted from HAR entries"
        return out
