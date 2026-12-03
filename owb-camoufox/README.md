# Open Web Bridge — Camoufox Anti-Detect Edition (`owb-camoufox`)

Adapts [Open Web Bridge (`owb`)](https://github.com/Hakureirm/open-web-bridge) to drive [Camoufox](https://github.com/daijro/camoufox) (C++-patched Firefox anti-detect browser) across **macOS (`arm64` / `x86_64`)**, **Linux (`x86_64` / `arm64`)**, and **Windows (`x86_64`)** while coexisting peacefully alongside your regular Chrome `owb` session.

## Why `owb-camoufox`?

1. **Zero DOM / Window Fingerprint Leakage**:
   - Unlike Chrome MV3 extensions that stamp `data-owb-ref="e1"` onto live DOM elements or inject cursor overlay `<div>`s, `owb-camoufox` holds `@e1..@eN` mappings as Playwright `ElementHandle` references on the Python side inside Camoufox's isolated C++ Juggler sandbox (`main_world_eval=False`).
   - `MutationObserver`, `el.attributes`, and `Object.getOwnPropertyNames(window)` on the target website see **zero** trace of OWB.
2. **Native C++ Humanized Input & GeoIP Alignment**:
   - Uses Camoufox's C++ Bezier cursor trajectories (`humanize=True`) on `click` / `mouse_click`.
   - Supports `--proxy` (automatically enabling `network.proxy.socks_remote_dns=true` for SOCKS5 to prevent DNS leaks) and `--geoip true` to match timezone, locale, WebRTC IP, and geolocation to your residential proxy IP.
3. **Persistent Multi-Persona Profiles (Open-Source AdsPower Replacement)**:
   - `--profile <name>` stores cookies, IndexedDB, localStorage, and a **pinned hardware fingerprint preset** under `~/.owb-camoufox/profiles/<name>/` (`%USERPROFILE%\.owb-camoufox\profiles\<name>\` on Windows), so each Persona (`emily`, `brand`, etc.) keeps the exact same device identity across restarts.
4. **Side-by-Side Coexistence with Chrome OWB**:
   - Chrome OWB stays on `127.0.0.1:43917` (`owb ...`).
   - Camoufox OWB defaults to `127.0.0.1:43918` (`owb --cfx ...` or `owb-cfx ...`), or any custom `--port <N>` for running multiple Personas concurrently.

## Quick Install (macOS / Linux x86_64 / Windows x86_64)

### macOS & Linux (`x86_64` / `arm64`)
```bash
bash scripts/install-camoufox.sh
# On mainland China networks, pass a GitHub release mirror:
bash scripts/install-camoufox.sh --mirror https://gh-proxy.com/
npm link
```

### Windows (`x86_64` PowerShell)
```powershell
powershell -ExecutionPolicy ByPass -File .\scripts\install-camoufox.ps1
# With mirror:
powershell -ExecutionPolicy ByPass -File .\scripts\install-camoufox.ps1 -Mirror "https://gh-proxy.com/"
npm link
```

## Usage

```bash
# 1. Start Camoufox with a persistent Persona profile (and optional residential proxy + GeoIP)
owb camoufox start --profile emily
# Or with residential proxy + automatic GeoIP timezone/locale alignment:
owb camoufox start --profile emily --proxy socks5://127.0.0.1:2080 --geoip true

# 2. Drive Camoufox with any standard owb command via `owb-cfx` (or `owb --cfx`)
owb-cfx open https://www.reddit.com
owb-cfx page
owb-cfx click @e3
owb-cfx fill @e5 "cat travel carrier"
owb-cfx shot --out /tmp/reddit.png
owb-cfx env compare

# 3. Run multiple Persona browsers in parallel on distinct ports
owb camoufox start --profile agent-01 --port 43921 --proxy socks5://127.0.0.1:2081 --geoip true
owb camoufox start --profile agent-02 --port 43922 --proxy socks5://127.0.0.1:2082 --geoip true
owb --port 43921 open https://www.instagram.com
owb --port 43922 open https://www.facebook.com

# 4. Inspect profiles / status / stop
owb camoufox profiles
owb camoufox status
owb camoufox stop
```
