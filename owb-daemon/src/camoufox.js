/**
 * Cross-platform Camoufox lifecycle, declarative seat config, and profile manager
 * for `owb camoufox ...` (macOS arm64/x86_64, Linux x86_64/arm64, Windows x86_64).
 */
import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "../..");
const BRIDGE_PY = path.join(REPO_ROOT, "owb-camoufox", "bridge.py");
const INSTALLER_PY = path.join(REPO_ROOT, "owb-camoufox", "installer.py");

export const DEFAULT_CAMOUFOX_PORT = parseInt(process.env.OWB_CAMOUFOX_PORT || "43918", 10);

export function camoufoxHomeDir(overrideDir = "") {
  if (overrideDir) {
    return path.resolve(overrideDir);
  }
  if (process.env.OWB_CAMOUFOX_HOME) {
    return path.resolve(process.env.OWB_CAMOUFOX_HOME);
  }
  return path.join(os.homedir(), ".owb-camoufox");
}

export function camoufoxWorkDir(port, homeDir = "") {
  return path.join(camoufoxHomeDir(homeDir), `work-${port}`);
}

/**
 * Resolve optional declarative seat config (`camoufox-seat.json`).
 * Precedence:
 *   1. Explicit `--config <path>` (fails if file does not exist)
 *   2. `OWB_CAMOUFOX_CONFIG` env var (fails if set and missing)
 *   3. If `allowAutoDiscover` is true (used by `ensure` / `health`):
 *      - `<camoufoxHomeDir>/seat.json`
 *      - System seat default (only when `OWB_CAMOUFOX_HOME` is unset):
 *        Windows: `C:\psh\camoufox-seat.json`, POSIX: `/etc/owb-camoufox/seat.json`
 */
export function loadSeatConfig(args = {}, { allowAutoDiscover = false } = {}) {
  const explicit = args.config || process.env.OWB_CAMOUFOX_CONFIG || "";
  if (explicit) {
    const resolved = path.resolve(String(explicit));
    if (!fs.existsSync(resolved)) {
      throw new Error(`CONFIG_NOT_FOUND: Camoufox seat config not found: ${resolved}`);
    }
    const raw = JSON.parse(fs.readFileSync(resolved, "utf8"));
    return { path: resolved, data: raw && typeof raw === "object" ? raw : {} };
  }

  if (allowAutoDiscover) {
    const candidates = [path.join(camoufoxHomeDir(), "seat.json")];
    if (!process.env.OWB_CAMOUFOX_HOME) {
      candidates.push(
        process.platform === "win32"
          ? "C:\\psh\\camoufox-seat.json"
          : "/etc/owb-camoufox/seat.json",
      );
    }
    for (const c of candidates) {
      if (fs.existsSync(c)) {
        const raw = JSON.parse(fs.readFileSync(c, "utf8"));
        return { path: c, data: raw && typeof raw === "object" ? raw : {} };
      }
    }
  }
  return { path: null, data: {} };
}

/** Merge CLI overrides on top of declarative seat config. */
export function resolveEffectiveOptions(args = {}, cli = {}, cfg = {}) {
  const pick = (cliVal, cfgVal) => (cliVal !== undefined && cliVal !== null && cliVal !== "" ? cliVal : cfgVal);
  const pickBool = (cliVal, cfgVal, fallback = undefined) => {
    if (cliVal !== undefined) return cliVal;
    if (cfgVal !== undefined) return cfgVal;
    return fallback;
  };

  const port = cli.portExplicit
    ? cli.port
    : (Number.isInteger(Number(cfg.port)) && Number(cfg.port) > 0 ? Number(cfg.port) : DEFAULT_CAMOUFOX_PORT);

  const dataDir = pick(args.data_dir, cfg.dataDir || cfg.data_dir || "");
  const homeDir = camoufoxHomeDir(dataDir);

  let noHumanize = Boolean(args.no_humanize);
  if (args.no_humanize === undefined && cfg.humanize === false) {
    noHumanize = true;
  }

  return {
    port,
    homeDir,
    profile: pick(args.profile, cfg.profile),
    proxy: pick(args.proxy, cfg.proxy),
    geoip: pickBool(args.geoip, cfg.geoip, undefined),
    os: pick(args.os, cfg.os),
    locale: pick(args.locale, cfg.locale),
    window: pick(args.window, cfg.window),
    headless: args.headless !== undefined ? args.headless : cfg.headless,
    noHumanize,
    humanizeMax: args.humanize_max !== undefined ? args.humanize_max : (cfg.humanizeMax ?? cfg.humanize_max),
    blockWebrtc: Boolean(pickBool(args.block_webrtc, cfg.blockWebrtc ?? cfg.block_webrtc, false)),
    allowMainWorld: Boolean(pickBool(args.allow_main_world, cfg.allowMainWorld ?? cfg.allow_main_world, false)),
    startUrl: pick(args.start_url || args.url, cfg.startUrl || cfg.start_url),
    mirror: pick(args.mirror, cfg.installMirror || cfg.mirror),
    installProxy: pick(args.install_proxy || args.proxy, cfg.installProxy || cfg.install_proxy),
    waitSeconds: Number(pick(args.wait_s, cfg.waitSeconds || cfg.wait_s)) || 35,
  };
}

/** Locate the Python interpreter that has `camoufox` + `websockets` installed across macOS/Linux/Windows. */
export function findCamoufoxPython(homeDir = "") {
  if (process.env.OWB_CAMOUFOX_PYTHON && fs.existsSync(process.env.OWB_CAMOUFOX_PYTHON)) {
    return { cmd: process.env.OWB_CAMOUFOX_PYTHON, prefixArgs: [] };
  }

  const home = os.homedir();
  const isWin = process.platform === "win32";
  const resolvedHome = camoufoxHomeDir(homeDir);
  const candidates = isWin
    ? [
        path.join(resolvedHome, "venv", "Scripts", "python.exe"),
        process.env.APPDATA ? path.join(process.env.APPDATA, "uv", "tools", "camoufox", "Scripts", "python.exe") : "",
        process.env.LOCALAPPDATA ? path.join(process.env.LOCALAPPDATA, "uv", "tools", "camoufox", "Scripts", "python.exe") : "",
        path.join(home, ".local", "share", "uv", "tools", "camoufox", "Scripts", "python.exe"),
      ]
    : [
        path.join(resolvedHome, "venv", "bin", "python"),
        path.join(home, ".local", "share", "uv", "tools", "camoufox", "bin", "python"),
        process.env.XDG_DATA_HOME ? path.join(process.env.XDG_DATA_HOME, "uv", "tools", "camoufox", "bin", "python") : "",
      ];

  for (const c of candidates) {
    if (c && fs.existsSync(c)) {
      return { cmd: c, prefixArgs: [] };
    }
  }

  const fallbacks = isWin
    ? [
        { cmd: "python", prefixArgs: [] },
        { cmd: "py", prefixArgs: ["-3"] },
      ]
    : [
        { cmd: "python3", prefixArgs: [] },
        { cmd: "python", prefixArgs: [] },
      ];

  for (const fb of fallbacks) {
    const chk = spawnSync(fb.cmd, [...fb.prefixArgs, "-c", "import camoufox, websockets"], {
      stdio: "ignore",
      windowsHide: true,
    });
    if (chk.status === 0) return fb;
  }

  return null;
}

export function isPidAlive(pid) {
  if (!Number.isInteger(pid) || pid <= 0) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch (e) {
    return e && e.code === "EPERM";
  }
}

export async function stopPid(pid) {
  if (!isPidAlive(pid)) return false;
  if (process.platform === "win32") {
    spawnSync("taskkill", ["/PID", String(pid), "/T", "/F"], {
      stdio: "ignore",
      windowsHide: true,
    });
    for (let i = 0; i < 15; i++) {
      if (!isPidAlive(pid)) break;
      await new Promise((r) => setTimeout(r, 200));
    }
    // Give Windows a brief moment to release Firefox SQLite profile handles.
    await new Promise((r) => setTimeout(r, 250));
    return true;
  }
  try {
    process.kill(pid, "SIGTERM");
  } catch {
    return false;
  }
  for (let i = 0; i < 20; i++) {
    await new Promise((r) => setTimeout(r, 200));
    if (!isPidAlive(pid)) return true;
  }
  try {
    process.kill(pid, "SIGKILL");
  } catch {}
  return true;
}

export function listRunEntries(homeDir = "") {
  const runDir = path.join(camoufoxHomeDir(homeDir), "run");
  if (!fs.existsSync(runDir)) return [];
  const entries = [];
  for (const name of fs.readdirSync(runDir).sort()) {
    if (!name.endsWith(".json")) continue;
    const fp = path.join(runDir, name);
    try {
      const meta = JSON.parse(fs.readFileSync(fp, "utf8"));
      const alive = isPidAlive(Number(meta.pid));
      if (!alive) {
        try { fs.unlinkSync(fp); } catch {}
        continue;
      }
      entries.push({ ...meta, alive, runFile: fp });
    } catch {}
  }
  return entries;
}

export function listProfiles(homeDir = "") {
  const profRoot = path.join(camoufoxHomeDir(homeDir), "profiles");
  if (!fs.existsSync(profRoot)) return [];
  const out = [];
  for (const ent of fs.readdirSync(profRoot, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))) {
    if (!ent.isDirectory()) continue;
    const dir = path.join(profRoot, ent.name);
    const metaPath = path.join(dir, "profile.json");
    let meta = {};
    if (fs.existsSync(metaPath)) {
      try { meta = JSON.parse(fs.readFileSync(metaPath, "utf8")); } catch {}
    }
    const fp = meta.fingerprint_preset || {};
    out.push({
      profile: ent.name,
      os: meta.os || null,
      proxy: meta.proxy || null,
      locale: meta.locale || null,
      created_at: meta.created_at || null,
      userAgent: fp["navigator.userAgent"] || null,
      screen: fp["screen.width"] && fp["screen.height"] ? `${fp["screen.width"]}x${fp["screen.height"]}` : null,
      path: dir,
    });
  }
  return out;
}

function tailFile(filePath, maxLines = 25) {
  try {
    const txt = fs.readFileSync(filePath, "utf8").trim();
    if (!txt) return "";
    return txt.split(/\r?\n/).slice(-maxLines).join("\n");
  } catch {
    return "";
  }
}

async function probePortStatus(createCtl, port) {
  let daemonOk = false;
  let bridgeStatus = null;
  const ctl = createCtl(port);
  try {
    const dRes = await ctl.call("daemon.status", {}, 3).catch(() => null);
    daemonOk = Boolean(dRes && dRes.ok);
    if (daemonOk) {
      const sRes = await ctl.call("status", {}, 4).catch(() => null);
      if (sRes && sRes.ok) bridgeStatus = sRes.data;
    }
  } finally {
    ctl.close();
  }
  return {
    daemonRunning: daemonOk,
    connected: Boolean(bridgeStatus && bridgeStatus.helloAcked),
    isCamoufox: Boolean(bridgeStatus && bridgeStatus.helloAcked && bridgeStatus.driver === "camoufox"),
    bridge: bridgeStatus,
  };
}

function buildBridgeArgs(py, opts) {
  const bridgeArgs = [...py.prefixArgs, BRIDGE_PY, "--port", String(opts.port)];
  if (opts.profile) bridgeArgs.push("--profile", String(opts.profile));
  if (opts.proxy) bridgeArgs.push("--proxy", String(opts.proxy));
  if (opts.geoip && !["false", "0", "no", "off"].includes(String(opts.geoip).toLowerCase())) {
    bridgeArgs.push("--geoip", String(opts.geoip));
  }
  if (opts.os) bridgeArgs.push("--os", String(opts.os));
  if (opts.locale) bridgeArgs.push("--locale", String(opts.locale));
  if (opts.window) bridgeArgs.push("--window", String(opts.window));
  if (opts.headless !== undefined && opts.headless !== null && opts.headless !== "") {
    bridgeArgs.push("--headless", String(opts.headless));
  }
  if (opts.noHumanize) bridgeArgs.push("--no-humanize");
  if (opts.humanizeMax !== undefined && opts.humanizeMax !== null) {
    bridgeArgs.push("--humanize-max", String(opts.humanizeMax));
  }
  if (opts.blockWebrtc) bridgeArgs.push("--block-webrtc");
  if (opts.allowMainWorld) bridgeArgs.push("--allow-main-world");
  if (opts.startUrl) bridgeArgs.push("--start-url", String(opts.startUrl));
  return bridgeArgs;
}

async function launchCamoufox(opts, args, cli, { createCtl, ensureDaemon, configPath }) {
  const py = findCamoufoxPython(opts.homeDir);
  if (!py) {
    process.stderr.write(
      "error CAMOUFOX_NOT_INSTALLED: Python `camoufox` + `websockets` not found.\n" +
      "  Run: owb camoufox setup\n",
    );
    process.exitCode = 1;
    return null;
  }

  const workDir = camoufoxWorkDir(opts.port, opts.homeDir);
  const daemonUp = await ensureDaemon(opts.port, workDir);
  if (!daemonUp) {
    process.stderr.write(`error DAEMON_START_FAILED: could not start owb-daemon on port ${opts.port}\n`);
    process.exitCode = 1;
    return null;
  }

  const bridgeArgs = buildBridgeArgs(py, opts);
  const childEnv = {
    ...process.env,
    OWB_CAMOUFOX_HOME: opts.homeDir,
    PYTHONUNBUFFERED: "1",
    PYTHONUTF8: "1",
    PYTHONIOENCODING: "utf-8",
  };

  if (args.foreground) {
    const fg = spawnSync(py.cmd, bridgeArgs, { stdio: "inherit", windowsHide: false, env: childEnv });
    if (fg.status !== 0) process.exitCode = fg.status || 1;
    return { foreground: true };
  }

  const logDir = path.join(opts.homeDir, "logs");
  fs.mkdirSync(logDir, { recursive: true });
  const logPath = path.join(logDir, `port-${opts.port}.log`);
  const logFd = fs.openSync(logPath, "a");

  const child = spawn(py.cmd, bridgeArgs, {
    detached: true,
    stdio: ["ignore", logFd, logFd],
    windowsHide: true,
    env: childEnv,
  });
  child.unref();
  fs.closeSync(logFd);

  const ctl = createCtl(opts.port);
  let ready = null;
  try {
    const waitLoops = Math.max(20, Math.ceil(opts.waitSeconds * 4));
    for (let i = 0; i < waitLoops; i++) {
      await new Promise((r) => setTimeout(r, 250));
      if (!isPidAlive(child.pid)) break;
      const st = await ctl.call("status", {}, 3).catch(() => null);
      if (st && st.ok && st.data && st.data.helloAcked && st.data.driver === "camoufox") {
        ready = st.data;
        break;
      }
    }
  } finally {
    ctl.close();
  }

  if (!ready) {
    const tail = tailFile(logPath, 20);
    process.stderr.write(
      `error CAMOUFOX_LAUNCH_FAILED: Camoufox bridge (pid=${child.pid}) did not connect on port ${opts.port}.\n` +
      (tail ? `--- ${logPath} ---\n${tail}\n` : `See log: ${logPath}\n`),
    );
    process.exitCode = 1;
    return null;
  }

  const nextPrefix = opts.port === 43917 ? "owb" : "owb --cfx";
  return {
    ok: true,
    driver: "camoufox",
    pid: child.pid,
    port: opts.port,
    ctlUrl: `ws://127.0.0.1:${opts.port}/ctl`,
    profile: ready.profile,
    dataDir: opts.homeDir,
    configPath: configPath || null,
    openTabs: (ready.tabs || []).length,
    logPath,
    next: `${nextPrefix} open https://example.com`,
  };
}

export async function cmdCamoufox(sub, args, cli, { createCtl, ensureDaemon }) {
  const action = sub || "status";

  if (action === "init-config") {
    const isWin = process.platform === "win32";
    const isLinux = process.platform === "linux";
    const defaultOut = isWin
      ? path.join(camoufoxHomeDir(args.data_dir || ""), "seat.json")
      : path.join(camoufoxHomeDir(args.data_dir || ""), "seat.json");
    const outPath = path.resolve(String(args.out || cli.out || args.config || defaultOut));
    if (fs.existsSync(outPath) && !args.force) {
      process.stderr.write(`error CONFIG_EXISTS: ${outPath} already exists (pass --force true to overwrite)\n`);
      process.exitCode = 1;
      return;
    }
    const defaultOs = isWin ? "windows" : (process.platform === "darwin" ? "macos" : "linux");
    const defaultHeadless = isLinux ? "virtual" : false;
    const seatPort = cli.portExplicit ? cli.port : (args.replace_default ? 43917 : DEFAULT_CAMOUFOX_PORT);
    const seatCfg = {
      schemaVersion: 1,
      profile: String(args.profile || "default-seat"),
      port: seatPort,
      dataDir: args.data_dir ? path.resolve(String(args.data_dir)) : "",
      os: String(args.os || defaultOs),
      headless: args.headless !== undefined ? args.headless : defaultHeadless,
      locale: String(args.locale || "en-US"),
      window: String(args.window || "1440x900"),
      proxy: String(args.proxy || ""),
      geoip: args.geoip !== undefined ? Boolean(args.geoip) : Boolean(args.proxy),
      humanize: args.no_humanize ? false : true,
      humanizeMax: args.humanize_max !== undefined ? Number(args.humanize_max) : 1.6,
      blockWebrtc: Boolean(args.block_webrtc),
      startUrl: String(args.start_url || "about:blank"),
      installMirror: String(args.mirror || "https://gh-proxy.com/"),
      installProxy: String(args.install_proxy || ""),
    };
    fs.mkdirSync(path.dirname(outPath), { recursive: true });
    fs.writeFileSync(outPath, JSON.stringify(seatCfg, null, 2) + "\n", "utf8");
    process.stdout.write(JSON.stringify({ ok: true, configPath: outPath, config: seatCfg }, null, cli.compact ? 0 : 2) + "\n");
    return;
  }

  let loaded;
  try {
    loaded = loadSeatConfig(args, { allowAutoDiscover: action === "ensure" || action === "health" || action === "up" });
  } catch (e) {
    process.stderr.write(`error ${e.message}\n`);
    process.exitCode = 1;
    return;
  }
  const opts = resolveEffectiveOptions(args, cli, loaded.data);

  if (action === "profiles") {
    const profiles = listProfiles(opts.homeDir);
    process.stdout.write(JSON.stringify({ profiles, count: profiles.length, dataDir: opts.homeDir }, null, cli.compact ? 0 : 2) + "\n");
    return;
  }

  if (action === "status") {
    const running = listRunEntries(opts.homeDir);
    const probe = await probePortStatus(createCtl, opts.port);
    process.stdout.write(
      JSON.stringify(
        {
          port: opts.port,
          configPath: loaded.path,
          dataDir: opts.homeDir,
          daemonRunning: probe.daemonRunning,
          connected: probe.connected,
          bridge: probe.bridge,
          instances: running,
        },
        null,
        cli.compact ? 0 : 2,
      ) + "\n",
    );
    return;
  }

  if (action === "health") {
    const probe = await probePortStatus(createCtl, opts.port);
    let stealth = null;
    let stealthOk = true;
    if (probe.isCamoufox && args.verify_stealth) {
      const ctl = createCtl(opts.port);
      try {
        const cmp = await ctl.call("env_compare", {}, 15).catch(() => null);
        if (cmp && cmp.ok && cmp.data && cmp.data.fingerprint) {
          stealth = cmp.data.fingerprint;
          stealthOk = stealth.webdriver === false;
        } else {
          stealthOk = false;
        }
      } finally {
        ctl.close();
      }
    }
    const profileMatches = !opts.profile || !probe.bridge || probe.bridge.profile === opts.profile;
    const healthy = Boolean(probe.daemonRunning && probe.isCamoufox && profileMatches && stealthOk);
    const out = {
      ok: healthy,
      port: opts.port,
      configPath: loaded.path,
      expectedProfile: opts.profile || null,
      activeProfile: probe.bridge ? probe.bridge.profile || null : null,
      daemonRunning: probe.daemonRunning,
      camoufoxConnected: probe.isCamoufox,
      profileMatches,
      openTabs: probe.bridge && Array.isArray(probe.bridge.tabs) ? probe.bridge.tabs.length : 0,
      ...(stealth ? { stealth: { webdriver: stealth.webdriver, userAgent: stealth.userAgent, platform: stealth.platform, webgl: stealth.webgl, screen: stealth.screen, timezone: stealth.timezone } } : {}),
    };
    process.stdout.write(JSON.stringify(out, null, cli.compact ? 0 : 2) + "\n");
    if (!healthy) process.exitCode = 1;
    return;
  }

  if (action === "stop" || action === "down") {
    const entries = listRunEntries(opts.homeDir);
    const targets = args.all ? entries : entries.filter((e) => Number(e.port) === opts.port);
    const stopped = [];
    for (const t of targets) {
      await stopPid(Number(t.pid));
      try { fs.unlinkSync(t.runFile); } catch {}
      stopped.push({ pid: t.pid, port: t.port, profile: t.profile });
    }
    if (args.stop_daemon || args.all || action === "down") {
      const ports = args.all ? [...new Set([opts.port, ...targets.map((t) => Number(t.port))])] : [opts.port];
      for (const p of ports) {
        const ctl = createCtl(p);
        try { await ctl.call("daemon.shutdown", {}, 3).catch(() => null); } finally { ctl.close(); }
      }
    }
    process.stdout.write(JSON.stringify({ stopped, count: stopped.length, port: opts.port }, null, cli.compact ? 0 : 2) + "\n");
    return;
  }

  if (action === "setup") {
    const isWin = process.platform === "win32";
    const script = isWin
      ? path.join(REPO_ROOT, "scripts", "install-camoufox.ps1")
      : path.join(REPO_ROOT, "scripts", "install-camoufox.sh");
    const cmd = isWin ? "powershell" : "bash";
    const cmdArgs = isWin
      ? [
          "-ExecutionPolicy",
          "ByPass",
          "-File",
          script,
          ...(opts.mirror ? ["-Mirror", String(opts.mirror)] : []),
          ...(opts.installProxy ? ["-Proxy", String(opts.installProxy)] : []),
        ]
      : [
          script,
          ...(opts.mirror ? ["--mirror", String(opts.mirror)] : []),
          ...(opts.installProxy ? ["--proxy", String(opts.installProxy)] : []),
        ];
    const res = spawnSync(cmd, cmdArgs, { stdio: "inherit", windowsHide: true });
    if (res.status !== 0) process.exitCode = res.status || 1;
    return;
  }

  if (action === "fetch") {
    const py = findCamoufoxPython(opts.homeDir);
    if (!py) {
      process.stderr.write("error CAMOUFOX_NOT_INSTALLED: run `owb camoufox setup` first to install camoufox\n");
      process.exitCode = 1;
      return;
    }
    const fetchArgs = [...py.prefixArgs, INSTALLER_PY];
    if (opts.mirror) fetchArgs.push("--mirror", String(opts.mirror));
    if (opts.installProxy) fetchArgs.push("--proxy", String(opts.installProxy));
    if (args.skip_geoip) fetchArgs.push("--skip-geoip");
    const res = spawnSync(py.cmd, fetchArgs, { stdio: "inherit", windowsHide: true });
    if (res.status !== 0) process.exitCode = res.status || 1;
    return;
  }

  if (action === "ensure" || action === "up") {
    const probe = await probePortStatus(createCtl, opts.port);
    const profileMatches = !opts.profile || !probe.bridge || probe.bridge.profile === opts.profile;
    if (probe.daemonRunning && probe.isCamoufox && profileMatches && !args.restart) {
      process.stdout.write(
        JSON.stringify(
          {
            ok: true,
            action: "noop",
            driver: "camoufox",
            port: opts.port,
            profile: probe.bridge.profile,
            openTabs: (probe.bridge.tabs || []).length,
            configPath: loaded.path,
          },
          null,
          cli.compact ? 0 : 2,
        ) + "\n",
      );
      return;
    }
    // Clean any dead/stale/mismatched Camoufox entry on this port before relaunching
    const existing = listRunEntries(opts.homeDir).filter((e) => Number(e.port) === opts.port);
    for (const e of existing) {
      await stopPid(Number(e.pid));
      try { fs.unlinkSync(e.runFile); } catch {}
    }
    const started = await launchCamoufox(opts, args, cli, { createCtl, ensureDaemon, configPath: loaded.path });
    if (started && !started.foreground) {
      process.stdout.write(JSON.stringify({ ...started, action: "started" }, null, cli.compact ? 0 : 2) + "\n");
    }
    return;
  }

  if (action === "start") {
    const existing = listRunEntries(opts.homeDir).find((e) => Number(e.port) === opts.port);
    if (existing) {
      if (args.restart) {
        await stopPid(Number(existing.pid));
        try { fs.unlinkSync(existing.runFile); } catch {}
      } else {
        process.stdout.write(
          JSON.stringify(
            {
              alreadyRunning: true,
              pid: existing.pid,
              port: opts.port,
              profile: existing.profile,
              hint: `Use \`owb${opts.port === 43917 ? "" : " --cfx"} page\` to control it, or pass --restart true to relaunch.`,
            },
            null,
            cli.compact ? 0 : 2,
          ) + "\n",
        );
        return;
      }
    }
    const started = await launchCamoufox(opts, args, cli, { createCtl, ensureDaemon, configPath: loaded.path });
    if (started && !started.foreground) {
      process.stdout.write(JSON.stringify(started, null, cli.compact ? 0 : 2) + "\n");
    }
    return;
  }

  process.stderr.write(
    `usage error: owb camoufox: unknown subcommand ${action} (available: start | stop | ensure | health | status | profiles | init-config | setup | fetch | up | down)\n`,
  );
  process.exitCode = 2;
}
