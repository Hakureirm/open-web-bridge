# Agent & Harness Migration Guide: Replacing Chrome-for-Testing & `browser-use` with Camoufox + `owb`

When a seat runs Camoufox on the default `owb-daemon` port **`43917`** (via `camoufox-seat.json`), **all existing `owb` commands automatically drive Camoufox** with zero flag changes.

## 1. Replacing `browser-use` / Raw Playwright / CDP `9224`

| Legacy Tool / Pattern | Replacement Command (`owb` -> Camoufox) | Why Better |
| --- | --- | --- |
| `browser-use` Python agent loop / Playwright CDP `http://127.0.0.1:9224` | `owb open <url>` + `owb page` + `owb click @eN --mouse true` + `owb fill @eN "..."` | Zero `chrome.debugger` / `--remote-debugging-port` detection; zero `data-owb-ref` DOM mutation; 10x fewer tokens via `@eN` semantic snapshot + `--since-last true` |
| `browser-use` vision screenshot-click loops | `owb page` (structured `@eN` tree) + `owb shot --out shot.png` only when visual inspection is needed | Deterministic refs inside Camoufox's C++ Juggler sandbox (`WeakMap`), no coordinate drift |
| `chrome.exe --user-data-dir=C:\psh\browser` | Persistent Persona profile in `camoufox-seat.json` (`profile` + `dataDir`) | Pinned OS/GPU/WebGL/Screen/UA fingerprint survives restarts; cookies & localStorage persist cleanly |
| `browser-use` proxy flags (DNS leaks via Chrome) | `"proxy": "socks5://127.0.0.1:2080", "geoip": true` in `camoufox-seat.json` | Forces `network.proxy.socks_remote_dns=True` and auto-aligns timezone, locale, and geolocation to the residential IP |
| Human login / 2FA / CAPTCHA | `owb handoff --reason "complete login"` + `owb wait-user --url-contains dashboard` | Operator sees live Camoufox window over Selkies (`:3000`), completes auth, agent resumes seamlessly |

## 2. Drop-In Agent System Prompt / Tool Policy Snippet

Add (or replace old `browser-use` / Chrome instructions with) this snippet in your harness / agent prompt:

```markdown
## Browser Automation Policy (Camoufox + OWB)
- Always drive the web through the `owb` CLI (`owb open`, `owb page`, `owb click @eN --mouse true`, `owb fill @eN "<text>"`, `owb shot`, `owb state save/load`).
- Do NOT launch standalone Chrome, Playwright, Puppeteer, or `browser-use` — the seat already maintains a persistent, residential-proxy-bound Camoufox anti-detect browser on `owb` (`127.0.0.1:43917`).
- Before starting a session, you may verify readiness with `owb` (or `owb camoufox health`).
- Prefer `owb page --since-last true` on multi-step flows to save tokens, and `owb click @eN --mouse true` for natural C++ humanized mouse clicks.
- Never attempt to bypass CAPTCHAs or 2FA; call `owb handoff --reason "..."` so a human operator completes verification in the visible desktop session.
```

## 3. Syncing the Bundled Agent Skill

Run once per seat/user after installing the new `open-web-bridge`:

```bash
owb skill install
```

This updates the local agent skill (`SKILL.md` + `references/camoufox.md`) for Claude Code / Codex / Antigravity automatically.
