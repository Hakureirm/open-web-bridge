# Seat Deployment & Migration Kit (Camoufox + Open Web Bridge)

Turnkey, config-driven replacement for legacy **Chrome for Testing (`9224`) + old OWB / `browser-use`** across Windows desktop seats (`C:\psh\seat\session.ps1`, template `693`, `mkt-01..10`) and Linux `x86_64` headless seats (`pw-desk-*`).

## Architecture: Drop-In Replacement on Port `43917`

```text
Existing Agent / Harness (owb CLI — ZERO caller changes)
        │
        │  ws://127.0.0.1:43917/ctl   (or 43918 for side-by-side dual mode)
        ▼
  owb-daemon (Node.js)
        │
        │  ws://127.0.0.1:43917/ws
        ▼
  owb-camoufox/bridge.py  ◄── reads declarative seat config (camoufox-seat.json)
        │
        │  C++-patched Juggler sandbox (0 DOM mutations, 0 window globals, C++ humanize)
        ▼
  Camoufox (Firefox 158)  ──► visible desktop window on Windows (Selkies :3000)
                          ──► auto Xvfb virtual display on headless Linux x86_64
```

## Declarative Seat Config (`camoufox-seat.json`)

Every seat is controlled by ONE reusable JSON file (templates in [`configs/`](configs/)):

| Field | Example | Meaning |
| --- | --- | --- |
| `profile` | `"mkt-03-emily"` | Persistent Persona profile name (locks UA, screen, WebGL, cookies across restarts) |
| `port` | `43917` | `43917` = drop-in default `owb` replacement; `43918` = side-by-side alongside Chrome |
| `dataDir` | `"C:\\psh\\camoufox-data"` | Stores `profiles/`, `logs/`, `run/`, `work-<port>/` in one portable directory |
| `os` | `"windows"` / `"linux"` | Target fingerprint OS matching host |
| `headless` | `false` (Win desktop) / `"virtual"` (Linux) | `false` renders visible window for Selkies handoff; `"virtual"` auto-uses `Xvfb` |
| `proxy` | `"socks5://127.0.0.1:2080"` | Residential proxy (SOCKS5 remote DNS enforced automatically) |
| `geoip` | `true` | Auto-aligns timezone, locale, and geolocation to proxy exit IP |
| `installMirror` | `"https://gh-proxy.com/"` | Accelerates GitHub releases (`manifest.json`, browser zip, `fpgen`, GeoIP) |
| `installProxy` | `""` | Optional HTTP/SOCKS5 proxy during installation |

## Quick Deploy: Windows `x86_64` Seat (`mkt-03` / Template `693`)

1. Download & unpack `open-web-bridge-<ver>-camoufox-win32-x64.zip` (from Releases — pre-bundled `node_modules`, no `npm install` needed).
2. Run the 1-command idempotent seat installer:
   ```powershell
   pwsh -ExecutionPolicy Bypass -File .\deploy\seat\windows\install-seat-camoufox.ps1 `
     -Profile "mkt-03-emily" `
     -Proxy "socks5://127.0.0.1:2080" `
     -GeoIP `
     -Port 43917 `
     -Headless false `
     -Mirror "https://gh-proxy.com/" `
     -ReplaceSession
   ```
3. Stop legacy Chrome-for-Testing (`chrome.exe` on `9224`) + old `owb-daemon`, then restart scheduled task `psh-seat-session` (keeps Selkies `:3000` and `cua-driver` untouched, replaces Chrome + old OWB with `owb camoufox ensure --config C:\psh\camoufox-seat.json`).
4. Verify:
   ```powershell
   owb
   owb camoufox health --config C:\psh\camoufox-seat.json --verify-stealth true
   ```
5. Instant rollback (if ever needed):
   ```powershell
   pwsh -ExecutionPolicy Bypass -File C:\psh\owb-camoufox\deploy\seat\windows\rollback-seat-chrome.ps1
   ```

## Quick Deploy: Linux `x86_64` Seat (`pw-desk-*` / Headless Ubuntu/Debian)

```bash
tar -xzf open-web-bridge-1.3.0-camoufox-linux-x64.tar.gz
cd open-web-bridge-1.3.0-camoufox-linux-x64
bash deploy/seat/linux/install-seat-camoufox.sh \
  --profile pw-desk-01 \
  --port 43917 \
  --proxy socks5://127.0.0.1:2080 \
  --geoip \
  --mirror https://gh-proxy.com/ \
  --install-systemd
```

## Watchdog & Health Primitives

```bash
# Generate a seat config
owb camoufox init-config --out ./seat.json --profile emily --replace-default true --proxy socks5://127.0.0.1:2080

# Idempotent watchdog (noop in <150ms if healthy; restarts if crashed)
owb camoufox ensure --config ./seat.json

# Machine-readable readiness & anti-detect verification (exit 0 = healthy, 1 = unhealthy)
owb camoufox health --config ./seat.json --verify-stealth true

# Clean shutdown of browser + daemon
owb camoufox down --config ./seat.json
```

See [`agent-migration.md`](agent-migration.md) for replacing `browser-use` / Chrome-CDP prompts and tool calls.
