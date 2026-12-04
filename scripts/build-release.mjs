#!/usr/bin/env node
/**
 * Build portable, zero-npm-install distribution archives for Open Web Bridge (Camoufox Edition).
 *
 * Usage:
 *   node scripts/build-release.mjs --target linux-x64
 *   node scripts/build-release.mjs --target win32-x64
 *   node scripts/build-release.mjs --target darwin-arm64
 *   node scripts/build-release.mjs --all
 *
 * Output goes to dist/open-web-bridge-<version>-camoufox-<target>.(tar.gz|zip)
 */
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "..");
const DIST_DIR = path.join(REPO_ROOT, "dist");
const pkg = JSON.parse(fs.readFileSync(path.join(REPO_ROOT, "package.json"), "utf8"));
const VERSION = pkg.version || "1.3.0";

const ALL_TARGETS = ["linux-x64", "win32-x64", "darwin-arm64"];

function parseArgs(argv) {
  const targets = [];
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === "--target" && argv[i + 1]) {
      targets.push(argv[++i]);
    } else if (argv[i] === "--all") {
      targets.push(...ALL_TARGETS);
    }
  }
  if (targets.length === 0) {
    const def = `${process.platform}-${process.arch}`;
    targets.push(def);
  }
  return [...new Set(targets)];
}

function copyFiltered(src, dst) {
  fs.cpSync(src, dst, {
    recursive: true,
    filter: (p) => {
      const base = path.basename(p);
      if (base === "__pycache__" || base === ".git" || base === ".DS_Store") return false;
      if (base.endsWith(".pyc") || base.endsWith(".pyo")) return false;
      return true;
    },
  });
}

function writeExecutable(filePath, content) {
  fs.writeFileSync(filePath, content, "utf8");
  try {
    fs.chmodSync(filePath, 0o755);
  } catch {}
}

function buildTarget(target) {
  const isWin = target.startsWith("win32");
  const bundleName = `open-web-bridge-${VERSION}-camoufox-${target}`;
  const stageDir = path.join(DIST_DIR, bundleName);
  fs.rmSync(stageDir, { recursive: true, force: true });
  fs.mkdirSync(stageDir, { recursive: true });

  const copyPaths = [
    "package.json",
    "package-lock.json",
    "LICENSE",
    "README.md",
    "README.zh-CN.md",
    "owb-daemon",
    "owb-camoufox",
    "owb-extension",
    "owb-skills",
    "deploy",
    "scripts",
    "node_modules",
  ];

  for (const rel of copyPaths) {
    const src = path.join(REPO_ROOT, rel);
    if (!fs.existsSync(src)) continue;
    copyFiltered(src, path.join(stageDir, rel));
  }

  // Strip daemon test work dirs if any exist
  fs.rmSync(path.join(stageDir, "owb-daemon", "work"), { recursive: true, force: true });

  if (isWin) {
    fs.writeFileSync(
      path.join(stageDir, "owb.cmd"),
      `@echo off\r\nsetlocal\r\nnode "%~dp0owb-daemon\\src\\cli.js" %*\r\n`,
      "utf8",
    );
    fs.writeFileSync(
      path.join(stageDir, "owb-cfx.cmd"),
      `@echo off\r\nsetlocal\r\nset OWB_CAMOUFOX=1\r\nnode "%~dp0owb-daemon\\src\\cli.js" --cfx %*\r\n`,
      "utf8",
    );
    fs.writeFileSync(
      path.join(stageDir, "setup-camoufox.cmd"),
      `@echo off\r\nsetlocal\r\npowershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\\install-camoufox.ps1" %*\r\n`,
      "utf8",
    );
    fs.writeFileSync(
      path.join(stageDir, "QUICKSTART-WIN.txt"),
      [
        `Open Web Bridge ${VERSION} (Camoufox Windows x86_64 Portable Edition)`,
        `================================================================`,
        `Prerequisites: Node.js >= 18 (already pre-bundled node_modules; no npm install required)`,
        ``,
        `1. First-time Camoufox browser + GeoIP + fpgen install:`,
        `   .\\setup-camoufox.cmd -Mirror https://gh-proxy.com/`,
        `   (or with proxy: .\\setup-camoufox.cmd -Proxy http://127.0.0.1:7890)`,
        ``,
        `2. Launch Camoufox anti-detect browser (isolated port 43918):`,
        `   .\\owb-cfx.cmd camoufox start --profile emily --proxy socks5://127.0.0.1:2080 --geoip true`,
        ``,
        `3. Drive with standard OWB commands:`,
        `   .\\owb-cfx.cmd open https://bot.sannysoft.com/`,
        `   .\\owb-cfx.cmd page`,
        `   .\\owb-cfx.cmd shot --out shot.png`,
        `   .\\owb-cfx.cmd camoufox stop`,
        ``,
      ].join("\r\n"),
      "utf8",
    );
  } else {
    const binDir = path.join(stageDir, "bin");
    fs.mkdirSync(binDir, { recursive: true });
    writeExecutable(
      path.join(binDir, "owb"),
      `#!/usr/bin/env bash\nDIR="$(cd "$(dirname "\${BASH_SOURCE[0]}")/.." && pwd)"\nexec node "$DIR/owb-daemon/src/cli.js" "$@"\n`,
    );
    writeExecutable(
      path.join(binDir, "owb-cfx"),
      `#!/usr/bin/env bash\nDIR="$(cd "$(dirname "\${BASH_SOURCE[0]}")/.." && pwd)"\nexec node "$DIR/owb-daemon/src/cli.js" --cfx "$@"\n`,
    );
    writeExecutable(
      path.join(stageDir, "setup-camoufox.sh"),
      `#!/usr/bin/env bash\nDIR="$(cd "$(dirname "\${BASH_SOURCE[0]}")" && pwd)"\nexec bash "$DIR/scripts/install-camoufox.sh" "$@"\n`,
    );
    fs.writeFileSync(
      path.join(stageDir, "QUICKSTART.txt"),
      [
        `Open Web Bridge ${VERSION} (Camoufox ${target} Portable Edition)`,
        `================================================================`,
        `Prerequisites: Node.js >= 18 (node_modules pre-bundled; no npm install required)`,
        ``,
        `1. First-time Camoufox browser + GeoIP + fpgen install:`,
        `   ./setup-camoufox.sh --mirror https://gh-proxy.com/`,
        `   (or with proxy: ./setup-camoufox.sh --proxy socks5h://127.0.0.1:2080)`,
        ``,
        `2. Launch Camoufox anti-detect browser (isolated port 43918; Linux auto-uses Xvfb):`,
        `   ./bin/owb-cfx camoufox start --profile emily --proxy socks5://127.0.0.1:2080 --geoip true`,
        ``,
        `3. Drive with standard OWB commands:`,
        `   ./bin/owb-cfx open https://bot.sannysoft.com/`,
        `   ./bin/owb-cfx page`,
        `   ./bin/owb-cfx shot --out shot.png`,
        `   ./bin/owb-cfx camoufox stop`,
        ``,
      ].join("\n"),
      "utf8",
    );
  }

  let archivePath;
  if (isWin) {
    archivePath = path.join(DIST_DIR, `${bundleName}.zip`);
    fs.rmSync(archivePath, { force: true });
    if (process.platform === "win32") {
      const r = spawnSync(
        "powershell",
        ["-NoProfile", "-Command", `Compress-Archive -Path '${stageDir}' -DestinationPath '${archivePath}' -Force`],
        { stdio: "inherit" },
      );
      if (r.status !== 0) throw new Error(`Compress-Archive failed for ${target}`);
    } else {
      const r = spawnSync("zip", ["-rq", archivePath, bundleName], { cwd: DIST_DIR, stdio: "inherit" });
      if (r.status !== 0) throw new Error(`zip failed for ${target}`);
    }
  } else {
    archivePath = path.join(DIST_DIR, `${bundleName}.tar.gz`);
    fs.rmSync(archivePath, { force: true });
    const tarArgs = process.platform === "darwin" ? ["--no-xattrs", "-czf", archivePath, bundleName] : ["-czf", archivePath, bundleName];
    const r = spawnSync("tar", tarArgs, {
      cwd: DIST_DIR,
      stdio: "inherit",
      env: { ...process.env, COPYFILE_DISABLE: "1" },
    });
    if (r.status !== 0) throw new Error(`tar failed for ${target}`);
  }

  fs.rmSync(stageDir, { recursive: true, force: true });
  const sizeKb = (fs.statSync(archivePath).size / 1024).toFixed(1);
  console.log(`Built ${path.basename(archivePath)} (${sizeKb} KB)`);
  return archivePath;
}

fs.mkdirSync(DIST_DIR, { recursive: true });
const targets = parseArgs(process.argv.slice(2));
for (const t of targets) {
  buildTarget(t);
}
