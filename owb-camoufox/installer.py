#!/usr/bin/env python3
"""Cross-platform Camoufox + GeoIP installer with mirror acceleration.

Works identically on macOS (arm64/x86_64), Linux (x86_64/arm64), and Windows (x86_64).
Supports `--mirror https://gh-proxy.com/` (or `OWB_GITHUB_MIRROR`) so machines on
mainland China networks can pull the Camoufox release zip quickly without stalling.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from typing import Optional


def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _patch_mirror(mirror: str) -> None:
    mirror = mirror.rstrip("/") + "/"
    import requests
    import camoufox.pkgman as pkgman

    orig_webdl = pkgman.webdl
    orig_requests_get = requests.get

    def _should_mirror(url: str) -> bool:
        return isinstance(url, str) and url.startswith("https://github.com/") and not url.startswith(mirror)

    def mirrored_webdl(url: str, *args, **kwargs):
        if _should_mirror(url):
            mirrored = mirror + url
            print(f"[owb-camoufox] using mirror: {mirrored}", flush=True)
            try:
                return orig_webdl(mirrored, *args, **kwargs)
            except Exception as exc:
                print(f"[owb-camoufox] mirror failed ({exc}), falling back to direct GitHub...", flush=True)
        return orig_webdl(url, *args, **kwargs)

    def mirrored_requests_get(url: str, *args, **kwargs):
        # Covers camoufox.pkgman.release_interface() fetching manifest.json directly via requests.get
        if _should_mirror(url):
            mirrored = mirror + url
            last_exc: Optional[Exception] = None
            for attempt in range(2):
                try:
                    resp = orig_requests_get(mirrored, *args, **kwargs)
                    if resp.status_code < 400:
                        return resp
                except Exception as exc:
                    last_exc = exc
                    time.sleep(0.8 * (attempt + 1))
            if last_exc:
                print(f"[owb-camoufox] manifest mirror retry fell back to direct ({last_exc})", flush=True)
        last_exc = None
        for attempt in range(3):
            try:
                return orig_requests_get(url, *args, **kwargs)
            except Exception as exc:
                last_exc = exc
                time.sleep(1.0 * (attempt + 1))
        assert last_exc is not None
        raise last_exc

    pkgman.webdl = mirrored_webdl
    pkgman.requests.get = mirrored_requests_get
    try:
        import camoufox.multiversion as mv
        if hasattr(mv, "webdl"):
            mv.webdl = mirrored_webdl
    except Exception:
        pass
    try:
        import camoufox.geolocation as geo
        if hasattr(geo, "webdl"):
            geo.webdl = mirrored_webdl
    except Exception:
        pass
    try:
        import camoufox.fpgen_model as fpmod
        if hasattr(fpmod, "webdl"):
            fpmod.webdl = mirrored_webdl
    except Exception:
        pass


def main() -> int:
    _ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="Fetch Camoufox browser binary and GeoIP database.")
    parser.add_argument(
        "--mirror",
        default=os.environ.get("OWB_GITHUB_MIRROR", ""),
        help="Optional GitHub release mirror prefix (e.g. https://gh-proxy.com/)",
    )
    parser.add_argument(
        "--proxy",
        default=os.environ.get("OWB_INSTALL_PROXY", ""),
        help="Optional HTTP/SOCKS5 proxy URL for downloading Camoufox/GeoIP/fpgen (e.g. socks5h://127.0.0.1:2080)",
    )
    parser.add_argument("--skip-geoip", action="store_true", help="Skip GeoIP database download")
    args = parser.parse_args()

    if args.proxy:
        os.environ["HTTP_PROXY"] = args.proxy
        os.environ["HTTPS_PROXY"] = args.proxy
        os.environ["ALL_PROXY"] = args.proxy
        print(f"[owb-camoufox] using proxy: {args.proxy}", flush=True)

    if args.mirror:
        _patch_mirror(args.mirror)

    from camoufox.pkgman import CamoufoxFetcher, installed_verstr
    from camoufox.geolocation import download_mmdb

    try:
        ver = installed_verstr()
        print(f"[owb-camoufox] Camoufox browser already installed: {ver}", flush=True)
    except Exception:
        print("[owb-camoufox] Fetching Camoufox browser binary for current OS/arch...", flush=True)
        fetcher = CamoufoxFetcher()
        fetcher.install()
        print(f"[owb-camoufox] Installed Camoufox: {installed_verstr()}", flush=True)

    try:
        from camoufox.fpgen_model import ensure_fpgen_model
        print("[owb-camoufox] Ensuring fpgen fingerprint model is installed...", flush=True)
        ensure_fpgen_model()
    except Exception as exc:
        print(f"[owb-camoufox] Warning: fpgen model prefetch skipped/failed: {exc}", file=sys.stderr)

    if not args.skip_geoip:
        try:
            print("[owb-camoufox] Ensuring GeoIP database is installed...", flush=True)
            download_mmdb()
        except Exception as exc:
            print(f"[owb-camoufox] Warning: GeoIP DB download skipped/failed: {exc}", file=sys.stderr)

    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        if not shutil.which("Xvfb"):
            print(
                "[owb-camoufox] Note (Linux headless server): install `xvfb` "
                "(e.g. `sudo apt-get install -y xvfb libgtk-3-0 libasound2t64 libx11-xcb1`) "
                "to enable Camoufox virtual headed anti-detect mode (`headless='virtual'`).",
                flush=True,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
