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
from typing import Optional


def _patch_mirror(mirror: str) -> None:
    mirror = mirror.rstrip("/") + "/"
    import camoufox.pkgman as pkgman

    orig_webdl = pkgman.webdl

    def mirrored_webdl(url: str, *args, **kwargs):
        if url.startswith("https://github.com/") and not url.startswith(mirror):
            mirrored = mirror + url
            print(f"[owb-camoufox] using mirror: {mirrored}", flush=True)
            try:
                return orig_webdl(mirrored, *args, **kwargs)
            except Exception as exc:
                print(f"[owb-camoufox] mirror failed ({exc}), falling back to direct GitHub...", flush=True)
        return orig_webdl(url, *args, **kwargs)

    pkgman.webdl = mirrored_webdl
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


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch Camoufox browser binary and GeoIP database.")
    parser.add_argument(
        "--mirror",
        default=os.environ.get("OWB_GITHUB_MIRROR", ""),
        help="Optional GitHub release mirror prefix (e.g. https://gh-proxy.com/)",
    )
    parser.add_argument("--skip-geoip", action="store_true", help="Skip GeoIP database download")
    args = parser.parse_args()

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
