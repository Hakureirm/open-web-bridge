/**
 * Cross-platform Camoufox lifecycle & profile manager for `owb camoufox ...`
 * (macOS arm64/x86_64, Linux x86_64/arm64, Windows x86_64).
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

export function camoufoxHomeDir() {
  if (process.env.OWB_CAMOUFOX_HOME) {
    return path.resolve(process.env.OWB_CAMOUFOX_HOME);
  }
  return path.join(os.homedir(), ".owb-camoufox");
}

export function camoufoxWorkDir(port) {
  return path.join(camoufoxHomeDir(), `work-${port}`);
}

/** Locate the Python interpreter that has `camoufox` + `websockets` installed across macOS/Linux/Windows. */
export function findCamoufoxPython() {
  if (process.env.OWB_CAMOUFOX_PYTHON && fs.existsSync(process.env.OWB_CAMOUFOX_PYTHON)) {
    return { cmd: process.env.OWB_CAMOUFOX_PYTHON, prefixArgs: [] };
  }

  const home = os.homedir();
  const isWin = process.platform === "win32";
  const candidates = isWin
    ? [
        path.join(camoufoxHomeDir(), "venv", "Scripts", "python.exe"),
        process.env.APPDATA ? path.join(process.env.APPDATA, "uv", "tools", "camoufox", "Scripts", "python.exe") : "",
        process.env.LOCALAPPDATA ? path.join(process.env.LOCALAPPDATA, "uv", "tools", "camoufox", "Scripts", "python.exe") : "",
        path.join(home, ".local", "share", "uv", "tools", "camoufox", "Scripts", "python.exe"),
      ]
    : [
        path.join(camoufoxHomeDir(), "venv", "bin", "python"),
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

export function listRunEntries() {
  const runDir = path.join(camoufoxHomeDir(), "run");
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

export function listProfiles() {
  const profRoot = path.join(camoufoxHomeDir(), "profiles");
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

export async function cmdCamoufox(sub, args, cli, { createCtl, ensureDaemon }) {
  const action = sub || "status";
  const targetPort = cli.portExplicit ? cli.port : DEFAULT_CAMOUFOX_PORT;

  if (action === "profiles") {
    const profiles = listProfiles();
    process.stdout.write(JSON.stringify({ profiles, count: profiles.length }, null, cli.compact ? 0 : 2) + "\n");
    return;
  }

  if (action === "status") {
    const running = listRunEntries();
    let daemonOk = false;
    let bridgeStatus = null;
    const ctl = createCtl(targetPort);
    try {
      const dRes = await ctl.call("daemon.status", {}, 3).catch(() => null);
      daemonOk = Boolean(dRes && dRes.ok);
      if (daemonOk) {
        const sRes = await ctl.call("status", {}, 3).catch(() => null);
        if (sRes && sRes.ok) bridgeStatus = sRes.data;
      }
    } finally {
      ctl.close();
    }
    process.stdout.write(
      JSON.stringify(
        {
          port: targetPort,
          daemonRunning: daemonOk,
          connected: Boolean(bridgeStatus && bridgeStatus.helloAcked),
          bridge: bridgeStatus,
          instances: running,
        },
        null,
        cli.compact ? 0 : 2,
      ) + "\n",
    );
    return;
  }

  if (action === "stop") {
    const entries = listRunEntries();
    const targets = args.all ? entries : entries.filter((e) => Number(e.port) === targetPort);
    const stopped = [];
    for (const t of targets) {
      await stopPid(Number(t.pid));
      try { fs.unlinkSync(t.runFile); } catch {}
      stopped.push({ pid: t.pid, port: t.port, profile: t.profile });
    }
    if (args.stop_daemon || args.all) {
      const ports = args.all ? [...new Set([targetPort, ...targets.map((t) => Number(t.port))])] : [targetPort];
      for (const p of ports) {
        const ctl = createCtl(p);
        try { await ctl.call("daemon.shutdown", {}, 3).catch(() => null); } finally { ctl.close(); }
      }
    }
    process.stdout.write(JSON.stringify({ stopped, count: stopped.length }, null, cli.compact ? 0 : 2) + "\n");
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
          ...(args.mirror ? ["-Mirror", String(args.mirror)] : []),
          ...(args.proxy ? ["-Proxy", String(args.proxy)] : []),
        ]
      : [
          script,
          ...(args.mirror ? ["--mirror", String(args.mirror)] : []),
          ...(args.proxy ? ["--proxy", String(args.proxy)] : []),
        ];
    const res = spawnSync(cmd, cmdArgs, { stdio: "inherit", windowsHide: true });
    if (res.status !== 0) process.exitCode = res.status || 1;
    return;
  }

  if (action === "fetch") {
    const py = findCamoufoxPython();
    if (!py) {
      process.stderr.write("error CAMOUFOX_NOT_INSTALLED: run `owb camoufox setup` first to install camoufox\n");
      process.exitCode = 1;
      return;
    }
    const fetchArgs = [...py.prefixArgs, INSTALLER_PY];
    if (args.mirror) fetchArgs.push("--mirror", String(args.mirror));
    if (args.proxy) fetchArgs.push("--proxy", String(args.proxy));
    if (args.skip_geoip) fetchArgs.push("--skip-geoip");
    const res = spawnSync(py.cmd, fetchArgs, { stdio: "inherit", windowsHide: true });
    if (res.status !== 0) process.exitCode = res.status || 1;
    return;
  }

  if (action === "start") {
    const py = findCamoufoxPython();
    if (!py) {
      process.stderr.write(
        "error CAMOUFOX_NOT_INSTALLED: Python `camoufox` + `websockets` not found.\n" +
        "  Run: owb camoufox setup\n",
      );
      process.exitCode = 1;
      return;
    }

    const existing = listRunEntries().find((e) => Number(e.port) === targetPort);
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
              port: targetPort,
              profile: existing.profile,
              hint: `Use \`owb --cfx page\` (or \`owb-cfx page\`) to control it, or pass --restart true to relaunch.`,
            },
            null,
            cli.compact ? 0 : 2,
          ) + "\n",
        );
        return;
      }
    }

    const workDir = camoufoxWorkDir(targetPort);
    const daemonUp = await ensureDaemon(targetPort, workDir);
    if (!daemonUp) {
      process.stderr.write(`error DAEMON_START_FAILED: could not start owb-daemon on port ${targetPort}\n`);
      process.exitCode = 1;
      return;
    }

    const bridgeArgs = [...py.prefixArgs, BRIDGE_PY, "--port", String(targetPort)];
    if (args.profile) bridgeArgs.push("--profile", String(args.profile));
    if (args.proxy) bridgeArgs.push("--proxy", String(args.proxy));
    if (args.geoip) bridgeArgs.push("--geoip", String(args.geoip));
    if (args.os) bridgeArgs.push("--os", String(args.os));
    if (args.locale) bridgeArgs.push("--locale", String(args.locale));
    if (args.window) bridgeArgs.push("--window", String(args.window));
    if (args.headless !== undefined) bridgeArgs.push("--headless", String(args.headless));
    if (args.no_humanize) bridgeArgs.push("--no-humanize");
    if (args.humanize_max !== undefined) bridgeArgs.push("--humanize-max", String(args.humanize_max));
    if (args.block_webrtc) bridgeArgs.push("--block-webrtc");
    if (args.allow_main_world) bridgeArgs.push("--allow-main-world");
    if (args.start_url || args.url) bridgeArgs.push("--start-url", String(args.start_url || args.url));

    if (args.foreground) {
      const fg = spawnSync(py.cmd, bridgeArgs, { stdio: "inherit", windowsHide: false });
      if (fg.status !== 0) process.exitCode = fg.status || 1;
      return;
    }

    const logDir = path.join(camoufoxHomeDir(), "logs");
    fs.mkdirSync(logDir, { recursive: true });
    const logPath = path.join(logDir, `port-${targetPort}.log`);
    const logFd = fs.openSync(logPath, "a");

    const child = spawn(py.cmd, bridgeArgs, {
      detached: true,
      stdio: ["ignore", logFd, logFd],
      windowsHide: true,
      env: { ...process.env, PYTHONUNBUFFERED: "1", PYTHONUTF8: "1", PYTHONIOENCODING: "utf-8" },
    });
    child.unref();
    fs.closeSync(logFd);

    const ctl = createCtl(targetPort);
    let ready = null;
    try {
      const waitLoops = Math.max(20, Math.ceil((Number(args.wait_s) || 30) * 4));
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
        `error CAMOUFOX_LAUNCH_FAILED: Camoufox bridge (pid=${child.pid}) did not connect on port ${targetPort}.\n` +
        (tail ? `--- ${logPath} ---\n${tail}\n` : `See log: ${logPath}\n`),
      );
      process.exitCode = 1;
      return;
    }

    process.stdout.write(
      JSON.stringify(
        {
          ok: true,
          driver: "camoufox",
          pid: child.pid,
          port: targetPort,
          ctlUrl: `ws://127.0.0.1:${targetPort}/ctl`,
          profile: ready.profile,
          openTabs: (ready.tabs || []).length,
          logPath,
          next: `owb --cfx open https://example.com  (or: owb-cfx open https://example.com)`,
        },
        null,
        cli.compact ? 0 : 2,
      ) + "\n",
    );
    return;
  }

  process.stderr.write(
    `usage error: owb camoufox: unknown subcommand ${action} (available: start | stop | status | profiles | setup | fetch)\n`,
  );
  process.exitCode = 2;
}
