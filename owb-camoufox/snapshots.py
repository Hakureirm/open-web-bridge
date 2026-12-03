"""Zero-DOM-mutation page inspection & state helpers for OWB Camoufox.

All JavaScript functions here run inside Camoufox's isolated C++ Juggler sandbox
(never in the page's main world unless the user explicitly prefixes `mw:` with
`--allow-main-world`). Crucially:
- NO attributes (such as `data-owb-ref`) are ever written onto DOM elements.
- NO globals (such as `window.__owbCursor`) are ever defined on `window`.
- `MutationObserver` and anti-bot scripts on the target site see zero trace.
"""

# Collects semantic accessibility-like snapshot nodes + returns live interactive
# DOM elements in `refs` so Python holds ElementHandles directly without touching DOM attributes.
SNAPSHOT_COLLECT_FN = r"""(state, maxNodes) => {
  const knownMap = state.elemToRef;
  const refMap = state.refToElem;

  const INTERACTIVE = {
    link: 1, button: 1, textbox: 1, checkbox: 1, radio: 1, combobox: 1,
    listbox: 1, option: 1, menuitem: 1, tab: 1, switch: 1, slider: 1,
    spinbutton: 1, searchbox: 1
  };
  const SEL = "a[href], button, input, select, textarea, summary, [role], " +
    "[contenteditable='true'], h1, h2, h3, h4, h5, h6, img[alt]";

  const hashOf = (s) => {
    let h = 0;
    for (let i = 0; i < s.length; i++) {
      h = (h * 31 + s.charCodeAt(i)) | 0;
    }
    return h;
  };

  const roleOf = (el) => {
    const r = el.getAttribute("role");
    if (r) return r;
    const tag = el.tagName.toLowerCase();
    if (tag === "a") return "link";
    if (tag === "button") return "button";
    if (tag === "input") {
      const t = (el.getAttribute("type") || "text").toLowerCase();
      if (t === "checkbox") return "checkbox";
      if (t === "radio") return "radio";
      if (t === "button" || t === "submit" || t === "reset" || t === "image") return "button";
      return "textbox";
    }
    if (tag === "select") return "combobox";
    if (tag === "textarea") return "textbox";
    if (tag === "summary") return "button";
    if (tag === "img") return "img";
    if (/^h[1-6]$/.test(tag)) return "heading";
    return "generic";
  };

  const nameOf = (el) => {
    let v = el.getAttribute("aria-label") || "";
    if (!v && el.id) {
      try {
        const lab = (el.getRootNode() || document).querySelector(
          'label[for="' + CSS.escape(el.id) + '"]'
        );
        if (lab) v = (lab.innerText || "").trim();
      } catch (e) {}
    }
    if (!v && el.closest) {
      const wrap = el.closest("label");
      if (wrap) v = (wrap.innerText || "").trim();
    }
    if (!v) {
      v = el.getAttribute("alt") || el.getAttribute("placeholder") || "";
    }
    if (!v && el.tagName === "INPUT") {
      const bt = (el.getAttribute("type") || "").toLowerCase();
      if (bt === "submit" || bt === "button" || bt === "reset") v = el.value || "";
    }
    if (!v) v = el.getAttribute("name") || el.getAttribute("title") || "";
    if (!v) v = (el.value || el.innerText || "").trim();
    if (!v) v = (el.textContent || "").trim();
    if (!v && el.querySelector) {
      const im = el.querySelector("img[alt], img[title], [aria-label]");
      if (im) {
        v = im.getAttribute("alt") || im.getAttribute("title") ||
          im.getAttribute("aria-label") || "";
      }
    }
    if (!v) v = el.id ? "#" + el.id : "";
    return String(v).replace(/\s+/g, " ").trim().slice(0, 80);
  };

  let shadowRoots = 0;
  const collect = (root, acc) => {
    for (const el of root.querySelectorAll(SEL)) acc.push(el);
    for (const el of root.querySelectorAll("*")) {
      if (el.shadowRoot) {
        shadowRoots++;
        collect(el.shadowRoot, acc);
      }
    }
    return acc;
  };

  const els = collect(document, []);
  let next = state.next || 1;
  for (const el of els) {
    const existing = knownMap.get(el);
    if (existing) {
      const n = parseInt(String(existing).slice(1), 10);
      if (!isNaN(n) && n >= next) next = n + 1;
    }
  }

  let skippedNoRect = 0;
  let skippedHidden = 0;
  let skippedAriaHidden = 0;

  const isAriaHidden = (el) => {
    for (let n = el; n && n !== document.documentElement; n = n.parentElement || (n.getRootNode && n.getRootNode().host)) {
      if (n.getAttribute && n.getAttribute("aria-hidden") === "true") return true;
    }
    return false;
  };

  const nodes = [];
  let assigned = 0;
  let truncated = false;

  for (const el of els) {
    if (nodes.length >= maxNodes) {
      truncated = true;
      break;
    }
    const rect = el.getBoundingClientRect();
    if (!rect || !(rect.width > 0 && rect.height > 0)) {
      skippedNoRect++;
      continue;
    }
    if (typeof el.checkVisibility === "function" &&
        !el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) {
      skippedHidden++;
      continue;
    }
    if (isAriaHidden(el)) {
      skippedAriaHidden++;
      continue;
    }

    const role = roleOf(el);
    const name = nameOf(el);
    let ref = null;
    if (INTERACTIVE[role] || el.isContentEditable) {
      ref = knownMap.get(el) || null;
      if (!ref) {
        ref = "e" + next++;
        knownMap.set(el, ref);
        assigned++;
      }
      refMap.set(ref, new WeakRef(el));
    }

    let line = (ref ? "@" + ref + " " : "") + role + ' "' + name.replace(/"/g, "'") + '"';
    if (role === "heading") line += " level=" + el.tagName.toLowerCase().charAt(1);
    try {
      if (role === "checkbox" || role === "radio" || role === "switch") {
        line += el.checked ? " checked" : " unchecked";
      }
      if (el.tagName === "INPUT") {
        const t = (el.getAttribute("type") || "text").toLowerCase();
        if (t !== "text" && role === "textbox") line += " type=" + t;
        if (el.required) line += " required";
      }
      if (el.tagName === "SELECT" && el.options && el.options.length) {
        const opts = Array.from(el.options).slice(0, 12).map((o) => o.value);
        if (opts.length) line += " values=[" + opts.join(",") + "]";
        if (el.options.length > 12) line += "+" + (el.options.length - 12);
      }
      if (role === "link" && el.getAttribute("href")) {
        let href = el.getAttribute("href");
        try { href = new URL(href, location.href).href; } catch (e) {}
        line += " href=" + href.slice(0, 200);
      }
      if (el.disabled || el.getAttribute("aria-disabled") === "true") line += " disabled";
    } catch (e) {}

    nodes.push({ ref, role, name, line, hash: hashOf(line) });
  }

  state.next = next;
  const iframes = [...document.querySelectorAll("iframe")]
    .map((f) => ({ src: f.getAttribute("src") || "", name: f.name || "" }))
    .filter((f) => f.src || f.name)
    .slice(0, 20);

  return {
    url: location.href,
    title: document.title,
    nodes,
    nextRef: next,
    refsAssigned: assigned,
    truncated,
    shadowRoots,
    iframes,
    skippedNoRect,
    skippedHidden,
    skippedAriaHidden,
    candidates: els.length
  };
}"""

TEXT_EXTRACT_FN = r"""(maxChars) => {
  const body = document.body;
  const text = String((body && body.innerText) || "");
  let rawLen = 0;
  let rawText = "";
  try {
    const clone = body ? body.cloneNode(true) : null;
    if (clone) {
      clone.querySelectorAll("script, style, noscript, template, svg").forEach((n) => n.remove());
      rawLen = String(clone.textContent || "").replace(/\s+/g, " ").trim().length;
      clone.querySelectorAll(
        "p, div, section, article, header, footer, li, br, tr, h1, h2, h3, h4, h5, h6"
      ).forEach((n) => { try { n.insertAdjacentText("beforebegin", "\n"); } catch (e) {} });
      rawText = String(clone.textContent || "")
        .replace(/[ \t\u00a0]+/g, " ")
        .replace(/\n[ ]*/g, "\n")
        .replace(/\n{3,}/g, "\n\n")
        .trim()
        .slice(0, maxChars);
    }
  } catch (e) {}
  let imgAltLen = 0;
  try {
    for (const img of body ? body.querySelectorAll("img[alt]") : []) {
      const alt = (img.getAttribute("alt") || "").trim();
      if (!alt) continue;
      const r = img.getBoundingClientRect();
      if (!(r.width > 0 && r.height > 0)) continue;
      if (typeof img.checkVisibility === "function" &&
          !img.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) continue;
      imgAltLen += alt.length;
    }
  } catch (e) {}
  return { text, rawLen, rawText, imgAltLen };
}"""

ARTICLE_EXTRACT_FN = r"""() => {
  const BOILER = "nav, header, footer, aside, form, [role='navigation'], " +
    "[role='banner'], [role='contentinfo'], [role='search'], [role='complementary'], " +
    "[role='alert'], [role='dialog'], [aria-hidden='true'], " +
    ".nav, .navbar, .menu, .sidebar, .footer, .header, " +
    ".breadcrumb, .toc, .comment, .comments, .advert, .ads, " +
    "[class*='sitenotice' i], [class*='site-notice' i], [class*='dismissable' i], " +
    "[class*='dismissible' i], [class*='cookie' i], [class*='consent' i], " +
    "[class*='newsletter' i], [class*='subscribe' i], [class*='paywall' i], " +
    "[class*='promo-banner' i], [class*='banner' i], " +
    "[id*='sitenotice' i], [id*='centralnotice' i], [id*='cookie' i], [id*='banner' i]";
  const inBoiler = (el) => !!(el.closest && el.closest(BOILER));
  const textLen = (root) => {
    let n = 0;
    for (const p of root.querySelectorAll("p")) {
      if (inBoiler(p)) continue;
      n += String(p.innerText || "").trim().length;
    }
    return n;
  };
  const semantic = [...document.querySelectorAll(
    "article, main, [role='main'], [itemprop='articleBody'], " +
    ".article, .article-body, .post-content, .entry-content, .markdown-body, " +
    ".content, .post, .rich-content"
  )];
  let best = null, bestScore = -1;
  for (const root of semantic) {
    const score = textLen(root) * 1.25;
    if (score > bestScore) { bestScore = score; best = root; }
  }
  if (!best || bestScore <= 0) {
    const bodyScore = document.body ? textLen(document.body) : 0;
    if (bodyScore > bestScore) { best = document.body; bestScore = bodyScore; }
  }
  if (!best || bestScore <= 0) {
    return {
      title: document.title,
      content: "",
      reason: "no article-like content found (page is an app/listing/index, not a document) — use mode:snapshot for interactive elements or mode:text for raw text"
    };
  }
  const fence = "```";
  const parts = [];
  const CONTENT_SEL = "h1, h2, h3, h4, h5, h6, p, li, blockquote, pre";
  for (const el of best.querySelectorAll(CONTENT_SEL)) {
    if (inBoiler(el)) continue;
    let nestedInMatch = false;
    for (let p = el.parentElement; p && p !== best; p = p.parentElement) {
      if (p.matches(CONTENT_SEL)) { nestedInMatch = true; break; }
    }
    if (nestedInMatch) continue;
    const tag = el.tagName.toLowerCase();
    const text = String(el.innerText || "").trim();
    if (!text) continue;
    if (tag === "pre") parts.push(fence + "\n" + text + "\n" + fence);
    else if (tag === "blockquote") parts.push("> " + text.replace(/\n/g, "\n> "));
    else if (tag === "li") parts.push("- " + text);
    else if (/^h[1-6]$/.test(tag)) parts.push("#".repeat(Number(tag.charAt(1))) + " " + text);
    else parts.push(text);
  }
  const content = parts.join("\n\n");
  return {
    title: document.title,
    content,
    root: best.tagName.toLowerCase() + (best.className ? "." + String(best.className).split(/\s+/)[0] : ""),
    reason: content ? undefined : "matched a container but it had no prose — try mode:text"
  };
}"""

THIN_PAGE_TRIAGE_FN = r"""() => {
  const out = { readyState: document.readyState };
  const q = (s) => { try { return !!document.querySelector(s); } catch (e) { return false; } };
  let bodyChars = 0;
  try {
    const clone = document.body ? document.body.cloneNode(true) : null;
    if (clone) {
      clone.querySelectorAll("script, style, noscript, template, svg").forEach((n) => n.remove());
      bodyChars = String(clone.textContent || "").replace(/\s+/g, "").length;
    }
  } catch (e) {}
  out.bodyChars = bodyChars;
  out.botWall =
    q('#challenge-running, .cf-browser-verification, [id^="cf-chl"], #px-captcha') ||
    q('iframe[src*="challenges.cloudflare.com"], iframe[src*="/recaptcha/"], iframe[src*="hcaptcha.com"], iframe[src*="geo.captcha-delivery.com"]') ||
    /just a moment|checking your browser|verify you are human|attention required|请稍候|安全验证/i.test(String(document.title || ""));
  const root = document.querySelector("#root, #app, #__next, #__nuxt, [data-reactroot]");
  out.spaShell = !!root && String(root.textContent || "").replace(/\s+/g, "").length < 40;
  let pending = 0;
  try {
    pending = performance.getEntriesByType("resource").filter((e) => !e.responseEnd).length;
  } catch (e) {}
  out.pendingResources = pending;
  return out;
}"""

DEEP_QUERY_HANDLE_FN = r"""(selector) => {
  const findIn = (root) => {
    try {
      const hit = root.querySelector(selector);
      if (hit) return hit;
    } catch (e) {}
    for (const el of root.querySelectorAll("*")) {
      if (el.shadowRoot) {
        const sub = findIn(el.shadowRoot);
        if (sub) return sub;
      }
    }
    return null;
  };
  return findIn(document);
}"""

STORAGE_EXPORT_FN = r"""async () => {
  const out = { localStorage: {}, sessionStorage: {}, indexedDB: {} };
  try {
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i);
      out.localStorage[k] = localStorage.getItem(k);
    }
  } catch (e) {}
  try {
    for (let i = 0; i < sessionStorage.length; i++) {
      const k = sessionStorage.key(i);
      out.sessionStorage[k] = sessionStorage.getItem(k);
    }
  } catch (e) {}
  return out;
}"""

STORAGE_IMPORT_FN = r"""async (storage) => {
  const s = storage || {};
  let lsSet = 0, ssSet = 0;
  try {
    localStorage.clear();
    for (const [k, v] of Object.entries(s.localStorage || {})) {
      localStorage.setItem(k, String(v));
      lsSet++;
    }
  } catch (e) {}
  try {
    sessionStorage.clear();
    for (const [k, v] of Object.entries(s.sessionStorage || {})) {
      sessionStorage.setItem(k, String(v));
      ssSet++;
    }
  } catch (e) {}
  return { localStorageSet: lsSet, sessionStorageSet: ssSet };
}"""

ENV_FINGERPRINT_FN = r"""() => ({
  userAgent: navigator.userAgent,
  platform: navigator.platform,
  language: navigator.language,
  languages: navigator.languages,
  webdriver: navigator.webdriver,
  hardwareConcurrency: navigator.hardwareConcurrency,
  deviceMemory: navigator.deviceMemory ?? null,
  maxTouchPoints: navigator.maxTouchPoints,
  cookieEnabled: navigator.cookieEnabled,
  doNotTrack: navigator.doNotTrack,
  timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
  locale: Intl.DateTimeFormat().resolvedOptions().locale,
  screen: {
    width: screen.width,
    height: screen.height,
    availWidth: screen.availWidth,
    availHeight: screen.availHeight,
    colorDepth: screen.colorDepth,
    pixelDepth: screen.pixelDepth,
    devicePixelRatio: window.devicePixelRatio
  },
  viewport: {
    innerWidth: window.innerWidth,
    innerHeight: window.innerHeight,
    outerWidth: window.outerWidth,
    outerHeight: window.outerHeight
  },
  webgl: (() => {
    try {
      const c = document.createElement("canvas");
      const gl = c.getContext("webgl") || c.getContext("experimental-webgl");
      if (!gl) return null;
      const dbg = gl.getExtension("WEBGL_debug_renderer_info");
      return {
        vendor: dbg ? gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL) : gl.getParameter(gl.VENDOR),
        renderer: dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER)
      };
    } catch (e) {
      return null;
    }
  })()
})"""
