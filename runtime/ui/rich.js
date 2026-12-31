"use strict";
// Keep the original text for storage, copy and fallback. See vendor/README.md for containment limits.
// Loaded before ui.js: what is here is called while ui.js draws, and uses its h(), sideways(), copyCode() and BOTTOM_SLOP.
const RICH = {
  tex: 512, formulas: 40, // characters of one formula, and formulas in one message
  svg: 16_000, svgParts: 120, // an SVG somebody wrote
  diagram: 1500, lines: 40, // a Mermaid diagram as written; its edges are limited in diagram.js
  drawn: 250_000, drawnParts: 1500, // the SVG made of it
  figures: 6, kept: 64, // pictures in one message, and results remembered
  load: 30_000, draw: 8000, // ms for the frame to come, and for one diagram
};
let richFormulas = 0, richFigures = 0; // what is left for the message being drawn
// Charge the whole synchronous redraw, including cards. Independent incremental draws get a fresh budget.
let richBudget, richOwner;
function richScreen() {
  richBudget = { tex: 12000, nodes: 4000, formulas: 320, pictures: 32, svgCost: 240000, pixels: 6000000, occurrences: new Map(), autoDiagrams: 2 };
  queueMicrotask(() => { richBudget = null; });
}
function richMessage(owner) {
  if (!richBudget) richScreen();
  richOwner = owner;
  richFormulas = RICH.formulas; richFigures = RICH.figures;
}

/* ---------- mathematics ---------- */

// What could make a link, a picture or an attribute of its own is not drawn at all, although Temml would not trust it either.
const TEX_NOT = /\\(?:href|url|includegraphics|html[A-Za-z]*|class|style|id|data|label|ref|eqref|cancelto|rule|raisebox|kern|mkern|hskip|mskip|hspace|vspace|def|gdef|edef|let|newcommand|renewcommand|providecommand|expandafter|csname)(?![A-Za-z])/;

/** TeX -> an element with the formula, or null where it is not drawn. */
function richMath(tex, display) {
  if (typeof temml === "undefined" || richFormulas <= 0 || !tex.trim() || tex.length > RICH.tex || TEX_NOT.test(tex)) return null;
  if (!richBudget) richScreen();
  if (!richBudget.formulas || tex.length > richBudget.tex || richBudget.nodes <= 0) return null;
  let depth = 0;
  for (const c of tex) {
    if (c === "{" && ++depth > 12) return null;
    if (c === "}" && --depth < 0) return null;
  }
  if (depth || /\\!|\\neg(?:thin|med|thick)space|\\\\\s*\[/.test(tex) || (tex.match(/\\[A-Za-z]+/g) || []).length > 32) return null;
  richFormulas -= 1;
  richBudget.formulas -= 1;
  richBudget.tex -= tex.length;
  const box = h("span", { class: `tex ${display ? "display" : tex.length > 40 ? "long" : ""}`.trim() });
  try {
    temml.render(tex, box, { displayMode: display, throwOnError: true, trust: false, strict: false, annotate: true, maxSize: [20, 200], maxExpand: 200, macros: {} });
  } catch { return null; }
  const nodes = box.querySelectorAll("*");
  richBudget.nodes -= nodes.length;
  if (nodes.length > 400 || richBudget.nodes < 0) return null;
  for (const node of nodes) {
    let level = 0;
    for (let n = node; n !== box; n = n.parentElement) if (++level > 24) return null;
  }
  return box.querySelector("a, img, script, style, iframe, [href], [src]") ? null : box;
}

/** Mathematics within a line, where one of $ or \( is at i: { tex, to } where it is closed, { to } past what only looks like it. */
function richTexAt(text, i) {
  const next = (mark, from) => { const at = text.slice(from, from + RICH.tex + mark.length).indexOf(mark); return at < 0 ? -1 : from + at; };
  if (text[i] === "\\") {
    const end = next("\\)", i + 2), tex = end < 0 ? "" : text.slice(i + 2, end);
    return tex.trim() && !/\n[ \t\r]*\n/.test(tex) ? { tex, to: end + 2 } : { to: i + 2 };
  }
  let n = 1;
  while (text[i + n] === "$") n += 1;
  const none = { to: i + n };
  // "$5 and $10", "$HOME:$PATH" and "$(date)" are not mathematics: a mark that opens has no letter or digit before it and no space after it,
  // and the next one closes only with no space before it and no letter, digit or bracket of a shell after it.
  if (n > 2 || /[A-Za-z0-9_\\]/.test(text[i - 1] || "") || /^(?:\s|$)/.test(text[i + n] || "")) return none;
  const mark = "$".repeat(n);
  let end = next(mark, i + n);
  while (end > 0 && text[end - 1] === "\\") end = end - i > RICH.tex ? -1 : next(mark, end + 1); // \$ within it is the sign itself
  if (end < 0) return none;
  const tex = text.slice(i + n, end), after = text[end + n] || "";
  if (/\s$/.test(tex) || /[\n`]/.test(tex) || /[A-Za-z0-9_$({]/.test(after)) return none;
  return { tex, to: end + n };
}

/** Mathematics on lines of its own, $$ … $$ or \[ … \]: [element, the line after it], or null. */
function richMathBlock(lines, i) {
  const open = /^ {0,3}(\$\$|\\\[)/.exec(lines[i]);
  if (!open) return null;
  const close = open[1] === "$$" ? "$$" : "\\]", body = [];
  let line = lines[i].slice(open[0].length), size = 0;
  for (let to = i; ; line = lines[to]) {
    const end = line.trimEnd().endsWith(close), part = end ? line.trimEnd().slice(0, -close.length) : line;
    if (part.includes(close) || (to > i && !line.trim())) return null;
    body.push(part);
    size += part.length;
    if (end) {
      const tex = body.join("\n").trim();
      // "\[참고\]" on a line of its own is a word in brackets, not a formula
      if (close === "\\]" && !/[\\^_=+<>{}]|[A-Za-z0-9)]\s*[-*/]\s*[A-Za-z0-9(]/.test(tex)) return null;
      const node = richMath(tex, true);
      return node && [sideways("md-math", "수식", node), to + 1];
    }
    to += 1;
    if (to >= lines.length || size > RICH.tex) return null;
  }
}

/* ---------- SVG ---------- */

const SVG_NS = "http://www.w3.org/2000/svg", XLINK_NS = "http://www.w3.org/1999/xlink", XML_NS = "http://www.w3.org/XML/1998/namespace", XMLNS_NS = "http://www.w3.org/2000/xmlns/";
const SVG_TAGS = new Set("svg g defs title desc path rect circle ellipse line polyline polygon text tspan marker linearGradient radialGradient stop clipPath use style".split(" "));
const SHAPE = /^(path|rect|circle|ellipse|line|polyline|polygon)$/;
const NUMBER = /^-?(?:\d+(?:\.\d*)?|\.\d+)$/;
const LOCAL = /^#[\p{L}\p{N}_.:-]+$/u;
const PAINT = /^(?:#[a-f\d]{3,8}|[a-z]+)$/i;

// Written styles are limited to these declarations. A class rule cannot install a reference or geometry.
function richSimpleStyle(name, value) {
  if (name === "font-family") {
    const names = value.split(",");
    return value.length <= 96 && names.length <= 4 && names.every((n) => /^[a-z][a-z0-9 -]{0,39}$/i.test(n.trim()));
  }
  if (/^(fill|stroke|stop-color)$/.test(name)) return PAINT.test(value);
  if (/^(fill-opacity|stroke-opacity|opacity)$/.test(name)) return NUMBER.test(value) && +value >= 0 && +value <= 1;
  if (/^(stroke-width|font-size)$/.test(name)) {
    const n = value.replace(/px$/, "");
    return NUMBER.test(n) && +n >= 0 && +n <= (name === "font-size" ? 48 : 12);
  }
  return /^(stroke-linecap|stroke-linejoin|fill-rule|text-anchor|font-weight|dominant-baseline)$/.test(name) && /^[\w-]+$/.test(value);
}

// Mermaid's static theme is produced locally after refusing user styling and removing effects in diagram.js.
function richTheme(value) {
  return !/\\|@|\/\*|expression|javascript:|image(-set)?\s*\(|cross-fade|element\s*\(|src\s*\(|url\s*\((?!\s*["']?#[\w.-]+-gradient["']?\s*\))|\b(?:filter|animat[\w-]*|transition|marker[\w-]*|mask|clip-path|transform|pathLength|d)\s*:/i.test(value)
    && [...value.matchAll(/stroke-dasharray\s*:\s*([^;}]+)/gi)].every(([, v]) => richDash(v.trim(), true));
}

function richDash(value, generated) {
  if (value === "none") return true;
  const parts = value.split(/[\s,]+/);
  return parts.length <= 8 && parts.every((n) => NUMBER.test(n) && ((generated && +n === 0) || (+n >= (generated ? 1 : 2) && +n <= 100)));
}

/** Bound the work even after expansion. Written references go only to leaves or small, reference-free
 * definitions. No cascaded markers, mid markers, relative paths, general transforms, filters or masks. */
function richChecked(root, own) {
  const ids = new Map(), refs = [], costs = new Map();
  let count = 0, numbers = 0, distance = 0, uses = 0;
  // WebKit can spend excessive time laying out capped dashes. Account for
  // inheritance, class rules and reuse without attempting to resolve the cascade.
  let dashed = false, capped = false;
  function strokes(css) {
    if (/stroke-linecap\s*:\s*(round|square)\b/i.test(css)) capped = true;
    if (/stroke-dasharray\s*:(?!\s*none\b)/i.test(css)) dashed = true;
  }
  function check(el, depth, inside) {
    const tag = el.localName;
    if (++count > (own ? RICH.drawnParts : RICH.svgParts) || depth > (own ? 32 : 12) || el.namespaceURI !== SVG_NS
        || !(SVG_TAGS.has(tag) || (own && tag === "symbol")) || (tag === "svg" && depth)) return false;
    if (el.id) {
      if (!LOCAL.test("#" + el.id) || (!own && ids.has(el.id))) return false;
      // Some Mermaid nodes share an id. Never resolve an ambiguous reference.
      ids.set(el.id, ids.has(el.id) ? null : el);
    }
    const definition = /^(marker|clipPath|linearGradient|radialGradient)$/.test(tag);
    if (inside && !(SHAPE.test(tag) || tag === "stop" || (own && tag === "g"))) return false;
    if (definition && el.getElementsByTagName("*").length > (own ? 16 : 6)) return false;
    if (tag === "use" && (own || ++uses > 12 || el.childElementCount)) return false;
    if (tag === "style") {
      const css = el.textContent.trim();
      if (el.firstElementChild || css.length > (own ? 60000 : 512)) return false;
      strokes(css);
      if (own && !richTheme(css)) return false;
      if (!own) {
        if (!/^\.[\w-]+\s*\{[^{}]+\}$/.test(css)) return false;
        if (!style(css.slice(css.indexOf("{") + 1, -1), true)) return false;
      }
    }
    function style(css, sheet) {
      return css.split(";").every((part) => {
        if (!part.trim()) return true;
        const [key, v, extra] = part.split(":").map((s) => s.trim());
        return v && extra === undefined && (richSimpleStyle(key, v) || (!sheet && reference(key, v)));
      });
    }
    function reference(name, value) {
      if (inside || definition || !SHAPE.test(tag)) return false;
      const expected = /^(fill|stroke)$/.test(name) ? /^(linearGradient|radialGradient)$/ :
        name === "clip-path" ? /^clipPath$/ : /^marker-(start|end)$/.test(name) ? /^marker$/ : null;
      const target = /^url\(#([\w.:-]+)\)$/.exec(value);
      if (!expected || !target) return false;
      refs.push([target[1], expected]);
      return true;
    }
    const start = [count, numbers, distance];
    for (const a of el.attributes) {
      const name = a.localName, v = a.value.trim();
      if (a.namespaceURI === XMLNS_NS) continue;
      if (a.namespaceURI === XML_NS && /^(lang|space)$/.test(name)) continue;
      if (name === "href" && tag === "use" && (!a.namespaceURI || a.namespaceURI === XLINK_NS) && LOCAL.test(v)) {
        refs.push([v.slice(1), SHAPE]);
        continue;
      }
      if (a.namespaceURI || /^(on|src|href|filter|mask|pathLength|animation|marker-mid)/i.test(name)) return false;
      if (/^(id|class)$/.test(name) || /^(aria-|data-(?!gs$))/.test(name)) continue;
      if (name === "data-gs") {
        strokes(v);
        if (!(own ? richTheme(v) : style(v, false))) return false;
      } else if (name === "stroke-dasharray") {
        if (v !== "none") dashed = true;
        if (!richDash(v, own) || (!own && !SHAPE.test(tag))) return false;
      } else if (name === "stroke-linecap") {
        if (!/^(butt|round|square|inherit|initial|unset)$/i.test(v)) return false;
        if (/^(round|square)$/i.test(v)) capped = true;
      } else if (!own && !depth && name === "role") {
        if (!/^(img|presentation|none)$/.test(v)) return false;
      } else if (!own && !depth && name === "preserveAspectRatio") {
        if (!/^(none|x(Min|Mid|Max)Y(Min|Mid|Max)(\s+meet)?)$/.test(v)) return false;
      } else if (!own && name === "transform") {
        // One translation directly below the root, no composition or scaling.
        if (depth !== 1 || !(SHAPE.test(tag) || tag === "g" || tag === "text")) return false;
        const move = /^translate\(\s*([-\d.]+)(?:(?:\s*,\s*|\s+)([-\d.]+))?\s*\)$/.exec(v);
        if (!move) return false;
        for (const n of move.slice(1)) {
          if (n === undefined) continue;
          if (!NUMBER.test(n) || Math.abs(+n) > 2048) return false;
          numbers++;
          distance += Math.abs(+n);
        }
      } else if (name === "offset" && tag === "stop" && /^\d{1,3}%$/.test(v) && parseInt(v, 10) <= 100) {
        continue;
      } else if (name === "viewBox") {
        const box = v.split(/[\s,]+/);
        if (box.length !== 4 || box.some((x) => !NUMBER.test(x) || Math.abs(+x) > (own ? 10000 : 2048)) || +box[2] < 1 || +box[3] < 1) return false;
      } else if (/^(d|points|x|y|x1|x2|y1|y2|cx|cy|r|rx|ry|width|height|refX|refY|markerWidth|markerHeight|offset)$/.test(name)) {
        if (own && /^(width|height)$/.test(name) && v === "100%") continue;
        const geometry = name === "d" || name === "points";
        const raw = geometry ? v : v.replace(/px$/, "");
        if (!own && geometry && /[^MLHVQCZz\d.,\s-]/.test(raw)) return false;
        if (!own && !geometry && !NUMBER.test(raw)) return false;
        const values = raw.match(own ? /-?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?/gi : /-?(?:\d+\.?\d*|\.\d+)/g) || [];
        for (const n of values) {
          const size = Math.abs(+n);
          if (size > (/^marker/.test(name) ? (own ? 256 : 24) : own ? 10000 : 2048)) return false;
          numbers++;
          distance += size;
        }
      } else if (reference(name, v)) {
        continue;
      } else if (own && /^(stroke-width|font-size)$/.test(name)) {
        if (!richSimpleStyle(name, v) && !/^[1-6](?:pt|ex)$/.test(v)) return false;
      } else if (own && name === "transform") {
        if (!/^(?:translate\([-\d., e+]+\)(?: rotate\([-\d., e+]+\))?|scale\(\.5\))$/.test(v)
            || (v.match(/-?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?/gi) || []).some((n) => Math.abs(+n) > 10000)) return false;
      } else if (own) {
        if (/^marker$|^marker-|clip-path/i.test(name) || !richTheme(v) || /url\s*\(/i.test(v)) return false;
      } else if (!richSimpleStyle(name, v) && !(/^(orient|gradientUnits|markerUnits)$/.test(name) && /^[\w-]+$/.test(v))) return false;
    }
    for (const child of [...el.childNodes]) {
      if (child.nodeType === Node.COMMENT_NODE) child.remove();
      else if (child.nodeType === Node.ELEMENT_NODE) { if (!check(child, depth + 1, inside || definition)) return false; }
      else if (child.nodeType !== Node.TEXT_NODE && child.nodeType !== Node.CDATA_SECTION_NODE) return false;
    }
    costs.set(el, [count - start[0] + 1, numbers - start[1], distance - start[2]]);
    return true;
  }
  if (root.localName !== "svg" || !check(root, 0, false) || (dashed && capped) || refs.length > (own ? 160 : 24)) return false;
  for (const [id, expected] of refs) {
    const target = ids.get(id);
    if (!target || !expected.test(target.localName)) return false;
    if (expected === SHAPE && (target.childElementCount || [...target.attributes].some((a) => /url/i.test(a.value)))) return false;
    const [parts, coords, length] = costs.get(target);
    count += parts;
    numbers += coords;
    distance += length;
  }
  // The sum of absolute coordinates charges all control points, including each referenced copy.
  // This is a conservative work estimate, not an elapsed time bound.
  if (own ? count > 2000 || numbers > 12000 || distance > 8000000 : count > 160 || numbers > 480 || distance > 48000) return false;
  return count * 100 + numbers * 20 + distance;
}

/** SVG as written -> { url, width, height } of a picture made of what was checked, or null. own: it was made by Mermaid here. */
function richPicture(text, own = false) {
  if (text.length > (own ? RICH.drawn : RICH.svg) || /<!DOCTYPE|<!ENTITY|<\?(?!xml\s)|data-gs/i.test(text)) return null;
  // Parsing a style attribute is already something this page's policy speaks up about (WebKit), so it is read under another name.
  let source = text.trim().replace(/(\s)style(\s*=)/g, "$1data-gs$2");
  if (!/^(?:<\?xml[^>]*>\s*)?(?:<!--[\s\S]*?-->\s*)?<svg[^>]*\sxmlns\s*=/.test(source)) source = source.replace("<svg", `<svg xmlns="${SVG_NS}"`);
  const doc = new DOMParser().parseFromString(source, "image/svg+xml"), root = doc.documentElement;
  if (doc.getElementsByTagName("parsererror").length || [...doc.childNodes].some((n) => n.nodeType === Node.PROCESSING_INSTRUCTION_NODE && n.target !== "xml")) return null;
  const cost = richChecked(root, own);
  if (!cost) return null;
  const view = (root.getAttribute("viewBox") || "").trim().split(/[\s,]+/).map(Number), boxed = view.length === 4 && view.every(Number.isFinite) && view[2] > 0 && view[3] > 0;
  const size = (name) => { const v = root.getAttribute(name) || ""; return /^(?:\d+\.?\d*|\.\d+)(?:px)?$/.test(v) ? parseFloat(v) : 0; };
  let width = size("width"), height = size("height");
  if (boxed) {
    if (!width) width = height ? (height * view[2]) / view[3] : view[2];
    if (!height) height = (width * view[3]) / view[2];
  }
  width ||= 300;
  height ||= 150;
  if (!Number.isFinite(width + height) || width * height > (own ? 8000000 : 1500000) || (!own && boxed && (width > view[2] * 8 || height > view[3] * 8))) return null;
  const shrink = Math.min(1, 4000 / width, 4000 / height);
  if (!boxed) root.setAttribute("viewBox", `0 0 ${width} ${height}`);
  width = Math.max(1, Math.round(width * shrink));
  height = Math.max(1, Math.round(height * shrink));
  root.setAttribute("width", width);
  root.setAttribute("height", height);
  if (own) root.removeAttribute("data-gs"); // Mermaid's "max-width" of the page it was drawn on
  const out = new XMLSerializer().serializeToString(root).replace(/(\s)data-gs(\s*=)/g, "$1style$2"); // words that only looked like one, too
  return { cost, url: URL.createObjectURL(new Blob([out], { type: "image/svg+xml" })), width, height };
}

/* ---------- Mermaid ---------- */

// The kinds that are drawn with no HTML inside the picture and whose size the limits above bound.
const MERMAID_KIND = /^(?:flowchart|graph|sequenceDiagram|classDiagram(?:-v2)?|stateDiagram(?:-v2)?|erDiagram|gantt|pie|mindmap|timeline|gitGraph|quadrantChart|xychart(?:-beta)?)(?![\w-])/;

/** Why a diagram is not drawn, or "". Settings written in it (front matter, %%{ }%%, @{ }) and formulas are read by parts of Mermaid that are kept shut.
    Layout may run on this page's thread, where nothing can stop it, so what was seen to hold the screen for many seconds is not sent either:
    a Gantt chart that excludes days (walked one by one), and links drawn longer than two steps (each step multiplies the work). */
function richRefused(code) {
  const lines = code.split(/\r\n?|\n/); // as Mermaid reads it: a lone return ends a line too
  if (code.length > RICH.diagram || lines.length > RICH.lines) return "그림으로 그리기에는 너무 길어 원문을 보여 드려요.";
  const first = lines.map((l) => l.trim()).find((l) => l && !l.startsWith("%%"));
  const said = lines.filter((l) => !/^\s*%%/.test(l)).join("\n");
  // No user CSS, markup, encoded directives, front matter or fan-out syntax.
  if (/^\s*---|%%\s*\{|@|\$\$|[&\\]|<(?!\|--|--|br\s*\/?>)|#\w+;|(?:style|classDef|filter|animat|keyframes|dasharray|pathLength|url\s*\(|click\b|https?:|tickInterval|axisFormat)/im.test(code)
      || lines.some((line) => line.length > 256 || line.trim().split(/\s+/).length > 64)
      || code.trim().split(/\s+/).length > 200 || (code.match(/--|==|~~|\.\.|;|:/g) || []).length > 64
      || /\d{7}/.test(code)) return "지원하지 않는 다이어그램이라 원문을 보여 드려요.";
  const slow = /^gantt/.test(first) ? /excludes|todayMarker(?![ \t]+off[ \t]*(?:;|$))/im.test(said) : /^(?:flowchart|graph)/.test(first) && /-{4}|={4}|~{5}|-\.{3}|\.{3}-/.test(said);
  if (!MERMAID_KIND.test(first || "") || slow) return "지원하지 않는 다이어그램이라 원문을 보여 드려요.";
  return "";
}

// Automatic drawing is deliberately narrower than an explicit request. Avoid
// expensive layouts and unusual syntax on a thread that cannot be preempted.
function richAutoEligible(code) {
  if (richRefused(code) || code.length > 300) return false;
  const lines = code.trim().split(/\r\n?|\n/).filter(l => l.trim() && !/^\s*%%/.test(l));
  if (lines.length < 2 || lines.length > 6 || !/^(?:flowchart|graph)\s+(?:TD|TB|BT|LR|RL)\s*$/.test(lines[0].trim())) return false;
  return lines.slice(1).every(l => /^\s*[\w가-힣]+(?:\[[\w가-힣 .?!-]{1,40}\])?\s*--?>\s*[\w가-힣]+(?:\[[\w가-힣 .?!-]{1,40}\])?\s*$/.test(l));
}

// A redraw shares two automatic starts. One page-wide observer holds at most
// 64 candidates, including independent incremental draws. Detached targets are
// pruned and all observers and listeners stop when the last target is gone.
let richAutoWatch = null, richAutoFallback = 0, richAutoFlush = false;
const richAutoPending = new Map();
function richWatchAuto(budget, el, attempt) {
  // Figures are built detached. Register only after the redraw has actually
  // installed them, so an aborted redraw cannot discard existing observers.
  // The pending queue is page-wide and bounded even across incremental draws.
  if (richAutoPending.size >= 64) richAutoPending.delete(richAutoPending.keys().next().value);
  richAutoPending.set(el, { budget, attempt });
  if (richAutoFlush) return;
  richAutoFlush = true;
  queueMicrotask(() => {
    richAutoFlush = false;
    const pending = [...richAutoPending]; richAutoPending.clear();
    for (const [node, item] of pending) {
      if (node.isConnected && item.budget.autoDiagrams > 0) richObserveAuto(item.budget, node, item.attempt);
    }
  });
}
function richObserveAuto(budget, el, attempt) {
  if (richAutoWatch) {
    for (const node of richAutoWatch.targets.keys()) if (!node.isConnected) richAutoWatch?.remove(node);
  }
  if (typeof IntersectionObserver !== "function") {
    if (richAutoFallback >= 64) return;
    richAutoFallback += 1;
    setTimeout(() => { richAutoFallback -= 1; attempt(); }, 200);
    return;
  }
  if (!richAutoWatch) {
    const targets = new Map();
    const stop = () => {
      for (const state of targets.values()) clearTimeout(state.timer);
      targets.clear(); observer.disconnect(); mutations.disconnect();
      document.removeEventListener("visibilitychange", visible);
      richAutoWatch = null;
    };
    const remove = (node) => {
      const state = targets.get(node);
      if (!state) return;
      clearTimeout(state.timer); targets.delete(node); observer.unobserve(node);
      if (!targets.size) stop();
    };
    const schedule = (node) => {
      const state = targets.get(node);
      if (!state || state.timer || !state.visible || document.hidden) return;
      state.timer = setTimeout(() => {
        state.timer = null;
        if (!node.isConnected || state.budget.autoDiagrams <= 0) return remove(node);
        if (state.visible && !document.hidden && state.attempt()) remove(node);
        if (state.budget.autoDiagrams <= 0) {
          for (const [other, item] of targets) if (item.budget === state.budget) remove(other);
        }
      }, 200);
    };
    const observer = new IntersectionObserver((entries) => {
      for (const item of entries) {
        const state = targets.get(item.target);
        if (state) { state.visible = item.isIntersecting; if (state.visible) schedule(item.target); }
      }
    });
    const mutations = new MutationObserver(() => {
      for (const node of targets.keys()) if (!node.isConnected) remove(node);
    });
    const visible = () => { if (!document.hidden) for (const node of targets.keys()) schedule(node); };
    mutations.observe(document.body, { childList: true, subtree: true });
    document.addEventListener("visibilitychange", visible);
    richAutoWatch = { targets, observer, remove, stop };
  }
  const watch = richAutoWatch;
  if (watch.targets.size >= 64) return;
  watch.targets.set(el, { budget, attempt, visible: false, timer: null });
  watch.observer.observe(el);
}

let richHeld = null, richTurn = Promise.resolve(), richAsked = 0;

function richFrame() {
  if (richHeld) return richHeld;
  const el = h("iframe", { class: "diagram-frame", title: "다이어그램 그리기", tabIndex: -1, "aria-hidden": "true" });
  el.setAttribute("sandbox", "allow-scripts"); // no origin of its own: nothing of this page, its cookie or its storage
  el.src = document.querySelector("script[data-diagram]").dataset.diagram;
  const made = { el };
  made.ready = richAnswer(made, (data) => data.ready, RICH.load);
  document.body.append(el);
  return (richHeld = made);
}
function richDrop(made) {
  made.el.remove();
  if (richHeld === made) richHeld = null;
}
/** The frame's next answer that fits, or a failure after so long. Only what comes from that very frame is heard. */
function richAnswer(made, fits, ms) {
  return new Promise((ok, no) => {
    const done = (then, value) => { clearTimeout(timer); removeEventListener("message", hear); then(value); };
    const hear = (e) => { if (e.source === made.el.contentWindow && e.origin === "null" && e.data && fits(e.data)) done(ok, e.data); };
    const timer = setTimeout(() => done(no, new Error("no answer")), ms);
    addEventListener("message", hear);
  });
}

/** One diagram at a time. Resolves to the picture or null; rejects where the frame did not come, which is worth trying again. */
function richDiagram(source) {
  if (richRefused(source)) return Promise.resolve(null);
  const run = async () => {
    const made = richFrame();
    try { await made.ready; } catch (e) { richDrop(made); throw e; }
    const id = (richAsked += 1), answer = richAnswer(made, (data) => data.id === id, RICH.draw);
    made.el.contentWindow.postMessage({ id, source }, "*"); // "*": a frame without an origin cannot be named
    let data;
    try { data = await answer; } catch { richDrop(made); return null; }
    return typeof data.svg === "string" ? richPicture(data.svg, true) : null;
  };
  const out = richTurn.then(run);
  richTurn = out.catch(() => {});
  return out;
}

/* ---------- a picture in a message ---------- */

const richPictures = new Map(); // route, owner, language, source and occurrence -> requested result
const richAutomatic = new Map();
const richAsWritten = new Set(); // pictures the user asked to see as text

function richKeep(cache, key, entry) {
  cache.set(key, entry);
  if (cache.size <= RICH.kept) return;
  const [old, gone] = cache.entries().next().value;
  if (gone.url) URL.revokeObjectURL(gone.url);
  cache.delete(old);
  richAsWritten.delete(old);
}

function richMake(lang, code, key) {
  if (lang === "svg") {
    let made = null;
    try { made = richPicture(code); } catch { /* as written */ }
    const entry = made ? { state: "done", ...made } : { state: "no", why: "안전하게 그릴 수 없는 SVG라 원문을 보여 드려요." };
    richKeep(richAutomatic, key, entry);
    return entry;
  }
  const why = richRefused(code);
  return why ? { state: "no", why } : { state: "idle" };
}

function richStart(code, key, entry, el, paint) {
  Object.assign(entry, { state: "wait", why: "다이어그램을 그리는 중…", shows: [[el, paint]] });
  richKeep(richPictures, key, entry);
  richSettle(el, paint);
  const finish = (made) => {
    if (made && richPictures.get(key) !== entry) { URL.revokeObjectURL(made.url); made = null; }
    Object.assign(entry, made ? { state: "done", why: "", ...made } : { state: "no", why: "다이어그램을 그리지 못해 원문을 보여 드려요." });
    for (const [node, update] of entry.shows.splice(0)) if (node.isConnected) richSettle(node, update);
  };
  richDiagram(code).then(finish, () => { if (richPictures.get(key) === entry) richPictures.delete(key); finish(null); });
}

/** Changes the height of something in a conversation without moving what is read: at the bottom it stays at the bottom, above it the same words stay. */
function richSettle(el, change) {
  if (!el.isConnected) return change();
  const chosen = getSelection();
  if (!chosen.isCollapsed && chosen.rangeCount && chosen.getRangeAt(0).intersectsNode(el)) { // not from under what is selected
    document.addEventListener("selectionchange", () => richSettle(el, change), { once: true });
    return;
  }
  const sc = el.closest(".scroll");
  if (!sc) return change();
  const pinned = sc.scrollHeight - sc.clientHeight - sc.scrollTop <= BOTTOM_SLOP || (sc._pinned && Math.abs(sc.scrollTop - sc._pinnedTop) <= 1);
  const top = sc.getBoundingClientRect().top, was = el.getBoundingClientRect().bottom;
  change();
  if (pinned) { sc.scrollTop = sc.scrollHeight; sc._pinnedTop = sc.scrollTop; }
  else if (was <= top) sc.scrollTop += el.getBoundingClientRect().bottom - was;
}

/** A block of Mermaid or SVG: the picture, with the text it was made of a press away. null: not one of these, drawn as any code. */
function richFigure(kind, code) {
  const lang = kind.toLowerCase();
  if ((lang !== "mermaid" && lang !== "svg") || !code.trim() || richFigures <= 0) return null;
  richFigures -= 1;
  const base = JSON.stringify([route().key, richOwner, lang, code]);
  const occurrence = richBudget.occurrences.get(base) || 0;
  richBudget.occurrences.set(base, occurrence + 1);
  const key = base + occurrence, text = h("code", {}, code);
  const limit = { state: "no", why: "이 화면에 그림이 많아 원문을 보여 드려요." };
  const automatic = lang === "svg", cache = automatic ? richAutomatic : richPictures;
  const full = automatic && (--richBudget.pictures < 0 || richBudget.pixels <= 0 || richBudget.svgCost <= 0);
  let entry = full ? limit : cache.get(key) || richMake(lang, code, key);
  if (automatic && entry.state === "done") {
    richBudget.pixels -= entry.width * entry.height;
    richBudget.svgCost -= entry.cost;
    if (richBudget.pixels < 0 || richBudget.svgCost < 0) entry = limit;
  }
  const view = h("button", { class: "md-view", type: "button", onclick: () => {
    if (entry.state === "idle") return richStart(code, key, entry, el, paint);
    if (entry.state !== "done") return;
    if (richAsWritten.has(key)) richAsWritten.delete(key);
    else richAsWritten.add(key);
    richSettle(el, paint);
  } });
  const picture = h("div", { class: "md-picture" }), source = h("div", { class: "md-source" }, sideways("md-code", "코드", h("pre", {}, text)));
  const el = h("div", { class: "md-fence md-figure" }, h("div", { class: "md-bar" }, h("span", { class: "md-kind" }, kind), view,
    h("button", { class: "md-copy", type: "button", "aria-label": "코드 복사", onclick: () => copyCode(code, text) })), picture, source);
  const paint = () => {
    const done = entry.state === "done", shown = done && !richAsWritten.has(key);
    if (done && !picture.firstChild) {
      const img = h("img", { src: entry.url, width: entry.width, height: entry.height, alt: lang === "mermaid" ? `Mermaid 다이어그램: ${code.trim().split("\n")[0].slice(0, 40)}` : "메시지에 적힌 SVG 그림" });
      img.addEventListener("error", () => {
        if (!el.isConnected) return;
        entry.state = "no";
        entry.why = "그림을 표시하지 못해 원문을 보여 드려요.";
        richSettle(el, paint);
      }, { once: true });
      img.style.minWidth = `${Math.round(Math.min(entry.width * 0.5, 640))}px`; // shrinks to the width there is, but not until it cannot be read
      const box = sideways("md-image", "그림", img);
      box.style.width = `${entry.width + 16}px`;
      picture.append(box);
    }
    picture.hidden = !shown;
    source.hidden = shown;
    view.hidden = !done && entry.state !== "idle";
    view.setAttribute("aria-label", shown ? "원문 보기" : "그림 보기");
    el.dataset.state = entry.state;
    el.dataset.note = entry.why || ""; // said by the style sheet, so that it is not part of what is selected or copied
  };
  paint();
  // Only small flowcharts are eligible; the frame can share the UI thread.
  if (lang === "mermaid" && entry.state === "idle" && richAutoEligible(code) && richBudget.autoDiagrams > 0) {
    const budget = richBudget;
    richWatchAuto(budget, el, () => {
      if (!el.isConnected || entry.state !== "idle" || budget.autoDiagrams <= 0) return true;
      const existing = richPictures.get(key);
      if (existing) {
        entry = existing;
        if (entry.state === "wait") entry.shows.push([el, paint]);
        else richSettle(el, paint);
        return true;
      }
      const r = el.getBoundingClientRect(), sc = el.closest(".scroll"), clip = sc ? sc.getBoundingClientRect() : { top: 0, bottom: innerHeight, left: 0, right: innerWidth };
      if (document.hidden || !r.width || !r.height || r.bottom <= Math.max(0, clip.top) || r.top >= Math.min(innerHeight, clip.bottom) || r.right <= Math.max(0, clip.left) || r.left >= Math.min(innerWidth, clip.right)) return false;
      budget.autoDiagrams -= 1;
      richStart(code, key, entry, el, paint);
      return true;
    });
  }
  if (entry.state === "wait") {
    entry.shows = entry.shows.filter(([node]) => node.isConnected);
    entry.shows.push([el, paint]);
  }
  return el;
}
