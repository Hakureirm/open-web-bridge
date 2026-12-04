/**
 * Unit tests for Camoufox CLI routing (`--cfx`, `--port`, `owb-cfx` alias,
 * `owb camoufox profiles/status`, and Python syntax validation).
 */
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { parseArgv } from "../src/cli.js";
import { DEFAULT_CAMOUFOX_PORT } from "../src/camoufox.js";
import { makeChecker } from "./kit.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "../..");
const CLI_PATH = path.resolve(__dirname, "../src/cli.js");

const { check, summarize } = makeChecker();

// 1. CLI flag & binary-name routing
{
  const pDefault = parseArgv(["page"], "owb");
  check("owb default port is 43917", pDefault.cli.port === 43917 && !pDefault.cli.camoufox);

  const pCfxFlag = parseArgv(["--cfx", "open", "https://example.com"], "owb");
  check(
    "--cfx switches port to DEFAULT_CAMOUFOX_PORT and preserves positionals",
    pCfxFlag.cli.camoufox === true &&
      pCfxFlag.cli.port === DEFAULT_CAMOUFOX_PORT &&
      pCfxFlag.positionals[0] === "open" &&
      pCfxFlag.positionals[1] === "https://example.com",
    JSON.stringify(pCfxFlag),
  );

  const pCfxBin = parseArgv(["tab", "list"], "owb-cfx");
  check(
    "invoking via owb-cfx binary auto-enables camoufox port",
    pCfxBin.cli.camoufox === true && pCfxBin.cli.port === DEFAULT_CAMOUFOX_PORT,
  );

  const pExplicitPort = parseArgv(["--cfx", "--port", "44999", "status"], "owb");
  check(
    "explicit --port overrides default camoufox port",
    pExplicitPort.cli.port === 44999 && pExplicitPort.cli.portExplicit === true,
  );
}

// 2. `owb camoufox profiles` & `owb camoufox status` in isolated temp home
{
  const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "owb-cfx-test-"));
  try {
    const profDir = path.join(tmpHome, "profiles", "emily");
    fs.mkdirSync(profDir, { recursive: true });
    fs.writeFileSync(
      path.join(profDir, "profile.json"),
      JSON.stringify({
        profile: "emily",
        os: "macos",
        proxy: "socks5://127.0.0.1:2080",
        fingerprint_preset: { "navigator.userAgent": "Mozilla/5.0 Firefox/158.0", "screen.width": 1440, "screen.height": 900 },
      }),
    );

    const profRes = spawnSync(process.execPath, [CLI_PATH, "camoufox", "profiles"], {
      env: { ...process.env, OWB_CAMOUFOX_HOME: tmpHome },
      encoding: "utf8",
    });
    const profJson = JSON.parse(profRes.stdout);
    check(
      "camoufox profiles lists persistent Persona profiles",
      profRes.status === 0 && profJson.count === 1 && profJson.profiles[0].profile === "emily" && profJson.profiles[0].screen === "1440x900",
      profRes.stdout,
    );

    const stRes = spawnSync(process.execPath, [CLI_PATH, "camoufox", "status", "--port", "44998"], {
      env: { ...process.env, OWB_CAMOUFOX_HOME: tmpHome },
      encoding: "utf8",
    });
    const stJson = JSON.parse(stRes.stdout);
    check(
      "camoufox status reports clean disconnected state on unused port",
      stRes.status === 0 && stJson.port === 44998 && stJson.connected === false,
      stRes.stdout,
    );

    // Declarative seat config: init-config -> status/health via --config
    const cfgPath = path.join(tmpHome, "custom-seat.json");
    const initRes = spawnSync(
      process.execPath,
      [
        CLI_PATH,
        "camoufox",
        "init-config",
        "--out",
        cfgPath,
        "--profile",
        "mkt-03-emily",
        "--port",
        "44997",
        "--proxy",
        "socks5://127.0.0.1:2080",
        "--data-dir",
        tmpHome,
      ],
      { env: { ...process.env, OWB_CAMOUFOX_HOME: tmpHome }, encoding: "utf8" },
    );
    const initJson = JSON.parse(initRes.stdout || "{}");
    check(
      "camoufox init-config writes valid declarative seat.json to exact --out path",
      initRes.status === 0 &&
        fs.existsSync(cfgPath) &&
        initJson.configPath === cfgPath &&
        initJson.config &&
        initJson.config.port === 44997 &&
        initJson.config.profile === "mkt-03-emily" &&
        initJson.config.geoip === true,
      initRes.stdout || initRes.stderr,
    );

    const hlRes = spawnSync(process.execPath, [CLI_PATH, "camoufox", "health", "--config", cfgPath], {
      env: { ...process.env, OWB_CAMOUFOX_HOME: tmpHome },
      encoding: "utf8",
    });
    const hlJson = JSON.parse(hlRes.stdout || "{}");
    check(
      "camoufox health reads --config port/profile and exits 1 when disconnected",
      hlRes.status === 1 && hlJson.ok === false && hlJson.port === 44997 && hlJson.expectedProfile === "mkt-03-emily",
      hlRes.stdout || hlRes.stderr,
    );
  } finally {
    fs.rmSync(tmpHome, { recursive: true, force: true });
  }
}

// 3. Python syntax check on owb-camoufox/*.py (if python3/python present)
{
  const pyCmd = process.platform === "win32" ? "python" : "python3";
  const pyCheck = spawnSync(
    pyCmd,
    [
      "-m",
      "py_compile",
      path.join(REPO_ROOT, "owb-camoufox", "snapshots.py"),
      path.join(REPO_ROOT, "owb-camoufox", "har_recorder.py"),
      path.join(REPO_ROOT, "owb-camoufox", "bridge.py"),
      path.join(REPO_ROOT, "owb-camoufox", "installer.py"),
    ],
    { encoding: "utf8" },
  );
  if (pyCheck.error && pyCheck.error.code === "ENOENT") {
    check("python py_compile skipped (no python in PATH)", true);
  } else {
    check("owb-camoufox/*.py passes py_compile syntax gate", pyCheck.status === 0, pyCheck.stderr);
  }
}

process.exit(summarize());
