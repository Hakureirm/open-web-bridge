/**
 * Real Camoufox Anti-Detect E2E Verification (`npm run test:camoufox`).
 *
 * Verifies against a live local anti-bot trap page that:
 * 1. `owb camoufox start` launches Camoufox + pairs with an isolated owb-daemon.
 * 2. `navigator.webdriver === false`.
 * 3. `owb --cfx page` produces stable `@eN` refs across repeated snapshots with
 *    ZERO DOM attribute mutations (`data-owb-ref` absent) and ZERO injected nodes
 *    detected by an active page `MutationObserver`.
 * 4. `owb --cfx fill @e1` + `owb --cfx click @e2` + `owb --cfx shot` + `owb --cfx har`
 *    all work end-to-end.
 * 5. Persistent profile fingerprint stays identical across `camoufox stop` -> `camoufox start`.
 */
import { spawn } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { makeChecker } from "./kit.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const CLI_PATH = path.resolve(__dirname, "../src/cli.js");
const { check, summarize } = makeChecker();

const TRAP_HTML = `<!doctype html>
<html>
<head><meta charset="utf-8"><title>Camoufox Anti-Detect Trap</title></head>
<body>
  <h1>Stealth Verification</h1>
  <label for="q">Search Box</label>
  <input id="q" name="q" type="text" placeholder="Type query" />
  <button id="go" type="button">Run Action</button>
  <p id="out">idle</p>
  <script>
    window.__trapLog = { attrMutations: [], addedNodes: [], owbGlobals: [] };
    const obs = new MutationObserver((list) => {
      for (const m of list) {
        if (m.type === "attributes" && String(m.attributeName).includes("owb")) {
          window.__trapLog.attrMutations.push(m.attributeName);
        }
        if (m.type === "childList") {
          for (const n of m.addedNodes) {
            if (n.id && String(n.id).includes("owb")) {
              window.__trapLog.addedNodes.push(n.id);
            }
          }
        }
      }
    });
    obs.observe(document.documentElement, { attributes: true, childList: true, subtree: true });

    document.getElementById("go").addEventListener("click", (ev) => {
      const val = document.getElementById("q").value;
      const owbKeys = Object.getOwnPropertyNames(window).filter((k) => k.toLowerCase().includes("owb"));
      const hasDataRef = Boolean(document.querySelector("[data-owb-ref]"));
      document.getElementById("out").textContent = JSON.stringify({
        trusted: ev.isTrusted,
        val,
        webdriver: navigator.webdriver,
        hasDataRef,
        attrMutations: window.__trapLog.attrMutations.length,
        addedNodes: window.__trapLog.addedNodes.length,
        owbGlobals: owbKeys.length
      });
    });
  </script>
</body>
</html>`;

const server = http.createServer((req, res) => {
  res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
  res.end(TRAP_HTML);
});

await new Promise((r) => server.listen(0, "127.0.0.1", r));
const trapPort = server.address().port;
const trapUrl = `http://127.0.0.1:${trapPort}/`;

const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "owb-cfx-e2e-"));
const testPort = 44931;

function owb(args) {
  return new Promise((resolve) => {
    const child = spawn(process.execPath, [CLI_PATH, "--port", String(testPort), ...args], {
      env: { ...process.env, OWB_CAMOUFOX_HOME: tmpHome },
      stdio: ["ignore", "pipe", "pipe"],
    });
    let stdout = "";
    let stderr = "";
    child.stdout.on("data", (d) => { stdout += d.toString(); });
    child.stderr.on("data", (d) => { stderr += d.toString(); });
    child.on("close", (status) => resolve({ status, stdout, stderr }));
  });
}

try {
  // 1. Start Camoufox with persistent profile 'emily-test'
  const start1 = await owb(["camoufox", "start", "--profile", "emily-test", "--headless", "true"]);
  check("camoufox start succeeds", start1.status === 0, start1.stderr || start1.stdout);

  // 2. Navigate & start HAR recording
  const harStart = await owb(["har", "start"]);
  check("har start succeeds", harStart.status === 0, harStart.stderr);

  const nav = await owb(["open", trapUrl]);
  const navJson = JSON.parse(nav.stdout || "{}");
  check("open trap page succeeds", nav.status === 0 && navJson.loadCompleted === true, nav.stdout);

  // 3. Read page twice -> refs stay stable (@e1, @e2)
  const snap1 = JSON.parse((await owb(["page"])).stdout);
  const snap2 = JSON.parse((await owb(["page"])).stdout);
  check(
    "snapshot assigns @e1 textbox and @e2 button stably across calls",
    snap1.lines.includes('@e1 textbox "Search Box"') &&
      snap1.lines.includes('@e2 button "Run Action"') &&
      snap2.lines === snap1.lines &&
      snap2.refsAssigned === 0,
    snap2.lines,
  );

  // 4. Fill @e1 + humanized click @e2
  const filled = JSON.parse((await owb(["fill", "@e1", "Emily Mabel"])).stdout);
  check("fill @e1 updates input value", filled.actual === "Emily Mabel", JSON.stringify(filled));

  const clicked = JSON.parse((await owb(["click", "@e2", "--mouse", "true"])).stdout);
  check("click @e2 --mouse dispatches cleanly", clicked.ref === "@e2", JSON.stringify(clicked));

  // 5. Read trap report from #out: verify trusted click, webdriver===false, ZERO DOM/window leaks!
  const textPage = JSON.parse((await owb(["page", "--mode", "text"])).stdout);
  const m = textPage.text.match(/\{.*"owbGlobals":\d+\}/);
  const report = m ? JSON.parse(m[0]) : {};
  check("click event isTrusted === true", report.trusted === true, JSON.stringify(report));
  check("navigator.webdriver === false", report.webdriver === false, JSON.stringify(report));
  check(
    "ZERO DOM attribute mutations, ZERO injected nodes, ZERO window globals",
    report.hasDataRef === false &&
      report.attrMutations === 0 &&
      report.addedNodes === 0 &&
      report.owbGlobals === 0,
    JSON.stringify(report),
  );

  // 6. Screenshot + env compare + HAR save
  const shotPath = path.join(tmpHome, "shot.png");
  const shot = JSON.parse((await owb(["shot", "--out", shotPath])).stdout);
  check("screenshot saved non-empty PNG", fs.existsSync(shotPath) && shot.bytes > 1000, JSON.stringify(shot));

  const fp1 = JSON.parse((await owb(["env", "compare"])).stdout);
  check("env compare returns Camoufox fingerprint", fp1.driver === "camoufox" && fp1.fingerprint.webdriver === false);

  const harSaved = JSON.parse((await owb(["har", "save", "--filename", "trap"])).stdout);
  check("har save writes valid HAR 1.2 file", harSaved.entries >= 1 && fs.existsSync(harSaved.path), JSON.stringify(harSaved));

  // 7. Stop and relaunch same profile -> verify fingerprint UA & screen stay 100% identical!
  await owb(["camoufox", "stop"]);
  const start2 = await owb(["camoufox", "start", "--profile", "emily-test", "--headless", "true"]);
  check("camoufox restart with persistent profile succeeds", start2.status === 0, start2.stderr);
  await owb(["open", trapUrl]);
  const fp2 = JSON.parse((await owb(["env", "compare"])).stdout);
  check(
    "persistent profile preserves exact User-Agent and screen dimensions across restarts",
    fp2.fingerprint.userAgent === fp1.fingerprint.userAgent &&
      fp2.fingerprint.screen.width === fp1.fingerprint.screen.width &&
      fp2.fingerprint.screen.height === fp1.fingerprint.screen.height,
    JSON.stringify({ ua1: fp1.fingerprint.userAgent, ua2: fp2.fingerprint.userAgent }),
  );
} finally {
  await owb(["camoufox", "stop", "--all", "true"]);
  server.close();
  fs.rmSync(tmpHome, { recursive: true, force: true, maxRetries: 10, retryDelay: 250 });
}

process.exit(summarize());
