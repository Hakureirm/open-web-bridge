# Driving Camoufox (Anti-Detect Browser Mode)

Open Web Bridge supports driving [Camoufox](https://github.com/daijro/camoufox) (C++-patched Firefox anti-detect browser) on **macOS (`arm64`/`x86_64`)**, **Linux (`x86_64`/`arm64`)**, and **Windows (`x86_64`)** alongside your regular Chrome `owb` session.

## Key Properties

- **Port isolation**: Chrome stays on `127.0.0.1:43917` (`owb ...`); Camoufox defaults to `127.0.0.1:43918` (`owb --cfx ...` or `owb-cfx ...`). Multiple Persona browsers can run in parallel via `--port <N>`.
- **Zero DOM / window trace**: `@e1..@eN` refs are backed by Python `ElementHandle` mappings inside Camoufox's isolated C++ Juggler sandbox (`main_world_eval=False`), never writing `data-owb-ref` attributes or `window.__owb*` globals.
- **Persistent Persona profiles**: `--profile <name>` stores cookies, IndexedDB, localStorage, and a pinned hardware fingerprint under `~/.owb-camoufox/profiles/<name>/`.

## Lifecycle Commands

```bash
owb camoufox setup
owb camoufox start --profile emily
owb camoufox start --profile emily --proxy socks5://127.0.0.1:2080 --geoip true
owb camoufox status
owb camoufox profiles
owb camoufox stop
```

## Driving Camoufox Tabs

Add `--cfx` (or invoke `owb-cfx`) on any standard `owb` command:

```bash
owb --cfx open https://example.com
owb --cfx page
owb --cfx click @e1 --mouse true
owb --cfx fill @e2 "search query"
owb --cfx shot --out /tmp/cfx.png
owb --cfx env compare
```
