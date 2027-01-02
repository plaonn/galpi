"use strict";
// Screens: #chats (unified workspace: compact My Turn navigation helper + branch tree + collapsed diagnostics), #chat/H-1[/message[/T-1]], #task/T-1,
// #new/H-1 or #new/P-1: a branch below that conversation, or from that project, which is not there before its first words are sent.
// Instead of a message, #chat can name a card in it: D-1 (a decision), C-1 (a question), R-T-1 (a result), P-T-1 (a report consent).
// The last part of #chat is the task one came from, and the way back to it; without it the way back is the conversation above.
// The tasks of a conversation are beside it (#panel) where there is room; where there is not, they drop down (#drop) from #strip: the line on top of it, or in a branch with steps the button in its header.
// Every screen is drawn from the server's answer; drafts and the focus survive the redraw that follows each refresh.
// The text box that has the keyboard is never replaced by such a redraw: the new screen is put around it (putAround).

const EVERY = 10_000, SOON = 3_000; // SOON: while an open conversation waits for an answer
const $ = (id) => document.getElementById(id);
const main = $("main"), dialog = $("dialog");
const phone = matchMedia("(max-width: 760px)"), touch = matchMedia("(pointer: coarse)"), wide = matchMedia("(min-width: 1180px)");
const ENTER_MODE = "enter-send-mode";
let enterMode = "default";
try { enterMode = localStorage.getItem(ENTER_MODE) || "default"; } catch {}
const enterSends = () => enterMode === "send" || (enterMode !== "newline" && !touch.matches);
addEventListener("storage", (e) => { if (e.key === ENTER_MODE || e.key === null) { try { enterMode = localStorage.getItem(ENTER_MODE) || "default"; } catch {} } });
// Adapt only after a focused editor actually loses substantial visible space.
let writingWindowHeight = 0;
function syncWritingSpace() {
  const v = window.visualViewport, active = document.activeElement;
  const writing = active?.matches("textarea, input:not([type=button]):not([type=submit]):not([type=checkbox]):not([type=radio]), [contenteditable=true]");
  if (!writing) writingWindowHeight = 0;
  else writingWindowHeight = Math.max(writingWindowHeight, innerHeight);
  const lost = v ? Math.max(innerHeight - v.height, writingWindowHeight - innerHeight) : 0;
  document.body.classList.toggle("writing-space-small", Boolean(writing && v && v.scale === 1 && v.height < 520 && lost > 150));
}
window.visualViewport?.addEventListener("resize", syncWritingSpace);
addEventListener("resize", syncWritingSpace);
document.addEventListener("focusin", syncWritingSpace);
document.addEventListener("focusout", () => setTimeout(syncWritingSpace, 0));
const drafts = new Map(), opened = new Set(), refusals = new Map(); // refusals: text box -> why what was in it was not taken
const replyingTo = new Map(); // keyed by conversation, independently of any task or question card
const swipeReplies = new WeakMap(); // only live, replyable message bubbles have an action
const talkingOf = new Map(); // conversation -> { id }: the task the next message is said to be about; each choice is its own
// What was sent and has no answer: conversation -> the latest { once, text, raw, about, reply, files, flying }. It is asked about and never sent by itself.
// Only the user sends it again, and the same words go under the same name, so the server keeps them once.
const unsure = new Map();
const overCards = new Map(); // cards the last words ended, that nothing fetched since has taken off the screen -> the request count then
const besides = new Set(); // conversations with nothing going on whose tasks the user opened anyway
let folded = false, dropped = null, picked = null, cameFrom = "#chats"; // dropped: the conversation whose tasks are let down; picked: the message that was tapped, whose actions show
function readPanelFolded() {
  try { return localStorage.getItem("panel") === "folded"; } catch { return folded; }
}
folded = readPanelFolded();
addEventListener("storage", (e) => {
  if (e.storageArea !== localStorage || (e.key !== "panel" && e.key !== null)) return;
  const next = readPanelFolded();
  if (next === folded) return;
  folded = next;
  if (state) draw();
});

/* ---------- desktop left & right sidebar resize ---------- */

const SIDEBAR_LEFT_KEY = "sidebar-left-width", SIDEBAR_RIGHT_KEY = "sidebar-right-width";
const SIDEBAR_LEFT_DEFAULT = 320, SIDEBAR_LEFT_MIN = 240, SIDEBAR_LEFT_MAX = 560;
const SIDEBAR_RIGHT_DEFAULT = 360, SIDEBAR_RIGHT_MIN = 260, SIDEBAR_RIGHT_MAX = 640;
const MAIN_MIN_WIDTH = 380, RESIZE_STEP = 16, RESIZE_STEP_BIG = 48;
const clampNum = (v, lo, hi) => Math.max(lo, Math.min(hi, Math.round(v)));
function readStoredWidth(key, fallback, min, max) {
  try {
    const raw = localStorage.getItem(key);
    if (raw === null || raw === "") return fallback;
    const n = Number(raw);
    return Number.isFinite(n) ? clampNum(n, min, max) : fallback;
  } catch { return fallback; }
}
let savedLeftWidth = readStoredWidth(SIDEBAR_LEFT_KEY, SIDEBAR_LEFT_DEFAULT, SIDEBAR_LEFT_MIN, SIDEBAR_LEFT_MAX);
let savedRightWidth = readStoredWidth(SIDEBAR_RIGHT_KEY, SIDEBAR_RIGHT_DEFAULT, SIDEBAR_RIGHT_MIN, SIDEBAR_RIGHT_MAX);
let resizing = null; // { side, pointerId, startX, startWidth, prevSaved, handle }

function saveStoredWidth(side, px) {
  const key = side === "left" ? SIDEBAR_LEFT_KEY : SIDEBAR_RIGHT_KEY;
  try {
    if (px === null) localStorage.removeItem(key);
    else localStorage.setItem(key, String(Math.round(px)));
  } catch { /* until the page is closed */ }
}

function computeSidebarWidths(activeSide = null, candidate = null) {
  const vw = innerWidth || 1280;
  const beside = !phone.matches && document.body.classList.contains("beside");
  let l = clampNum(activeSide === "left" && candidate !== null ? candidate : savedLeftWidth, SIDEBAR_LEFT_MIN, SIDEBAR_LEFT_MAX);
  let r = clampNum(activeSide === "right" && candidate !== null ? candidate : savedRightWidth, SIDEBAR_RIGHT_MIN, SIDEBAR_RIGHT_MAX);
  if (!beside) {
    const maxLeft = Math.max(SIDEBAR_LEFT_MIN, Math.min(SIDEBAR_LEFT_MAX, vw - MAIN_MIN_WIDTH));
    l = clampNum(l, SIDEBAR_LEFT_MIN, maxLeft);
    return { left: l, right: r, maxLeft, maxRight: SIDEBAR_RIGHT_MAX };
  }
  const budget = Math.max(SIDEBAR_LEFT_MIN + SIDEBAR_RIGHT_MIN, vw - MAIN_MIN_WIDTH);
  if (activeSide === "left") {
    r = clampNum(r, SIDEBAR_RIGHT_MIN, Math.min(SIDEBAR_RIGHT_MAX, budget - SIDEBAR_LEFT_MIN));
    const maxLeft = Math.max(SIDEBAR_LEFT_MIN, Math.min(SIDEBAR_LEFT_MAX, budget - r));
    l = clampNum(l, SIDEBAR_LEFT_MIN, maxLeft);
    const maxRight = Math.max(SIDEBAR_RIGHT_MIN, Math.min(SIDEBAR_RIGHT_MAX, budget - l));
    return { left: l, right: r, maxLeft, maxRight };
  }
  if (activeSide === "right") {
    l = clampNum(l, SIDEBAR_LEFT_MIN, Math.min(SIDEBAR_LEFT_MAX, budget - SIDEBAR_RIGHT_MIN));
    const maxRight = Math.max(SIDEBAR_RIGHT_MIN, Math.min(SIDEBAR_RIGHT_MAX, budget - l));
    r = clampNum(r, SIDEBAR_RIGHT_MIN, maxRight);
    const maxLeft = Math.max(SIDEBAR_LEFT_MIN, Math.min(SIDEBAR_LEFT_MAX, budget - r));
    return { left: l, right: r, maxLeft, maxRight };
  }
  if (l + r > budget) {
    const excessL = l - SIDEBAR_LEFT_MIN, excessR = r - SIDEBAR_RIGHT_MIN, totalExcess = excessL + excessR;
    const allowExcess = Math.max(0, budget - SIDEBAR_LEFT_MIN - SIDEBAR_RIGHT_MIN);
    if (totalExcess > 0) {
      l = SIDEBAR_LEFT_MIN + Math.round(excessL * (allowExcess / totalExcess));
      r = Math.max(SIDEBAR_RIGHT_MIN, budget - l);
    } else {
      l = SIDEBAR_LEFT_MIN;
      r = SIDEBAR_RIGHT_MIN;
    }
  }
  const maxLeft = Math.max(SIDEBAR_LEFT_MIN, Math.min(SIDEBAR_LEFT_MAX, budget - r));
  const maxRight = Math.max(SIDEBAR_RIGHT_MIN, Math.min(SIDEBAR_RIGHT_MAX, budget - l));
  return { left: l, right: r, maxLeft, maxRight };
}

function applySidebarWidths(activeSide = null, candidate = null) {
  const { left, right, maxLeft, maxRight } = computeSidebarWidths(activeSide, candidate);
  document.documentElement.style.setProperty("--sidebar-w", `${left}px`);
  document.documentElement.style.setProperty("--panel-w", `${right}px`);
  const leftEl = $("resize-left"), rightEl = $("resize-right");
  if (leftEl) {
    leftEl.setAttribute("aria-valuemin", String(SIDEBAR_LEFT_MIN));
    leftEl.setAttribute("aria-valuemax", String(maxLeft));
    leftEl.setAttribute("aria-valuenow", String(left));
    leftEl.setAttribute("aria-valuetext", `${left}px`);
  }
  if (rightEl) {
    rightEl.setAttribute("aria-valuemin", String(SIDEBAR_RIGHT_MIN));
    rightEl.setAttribute("aria-valuemax", String(maxRight));
    rightEl.setAttribute("aria-valuenow", String(right));
    rightEl.setAttribute("aria-valuetext", `${right}px`);
  }
  if (typeof menuFor !== "undefined" && menuFor) placeRowMenu();
  return { left, right, maxLeft, maxRight };
}

function finishResize(cancel = false) {
  if (!resizing) return;
  const active = resizing;
  resizing = null;
  document.body.classList.remove("resizing");
  active.handle.classList.remove("is-dragging");
  try { if (active.handle.hasPointerCapture?.(active.pointerId)) active.handle.releasePointerCapture(active.pointerId); } catch { /* already released */ }
  if (cancel) {
    if (active.side === "left") savedLeftWidth = active.prevSaved;
    else savedRightWidth = active.prevSaved;
    applySidebarWidths();
  } else {
    const { left, right } = applySidebarWidths(active.side, active.side === "left" ? savedLeftWidth : savedRightWidth);
    if (active.side === "left") { savedLeftWidth = left; saveStoredWidth("left", left); }
    else { savedRightWidth = right; saveStoredWidth("right", right); }
  }
  pressed = false;
  if (typeof resume === "function") resume();
}

function startResize(side, e) {
  if (phone.matches) return;
  if (e.pointerType === "mouse" && e.button !== 0) return;
  if (side === "right" && (!document.body.classList.contains("beside") || $("panel").hidden)) return;
  e.preventDefault();
  const handle = e.currentTarget;
  const cur = applySidebarWidths();
  const startWidth = side === "left" ? cur.left : cur.right;
  const prevSaved = side === "left" ? savedLeftWidth : savedRightWidth;
  resizing = { side, pointerId: e.pointerId, startX: e.clientX, startWidth, prevSaved, handle };
  document.body.classList.add("resizing");
  handle.classList.add("is-dragging");
  try { handle.setPointerCapture?.(e.pointerId); } catch { /* fallback to window events */ }
}

function moveResize(e) {
  if (!resizing) return;
  if (e.pointerId !== undefined && resizing.pointerId !== undefined && e.pointerId !== resizing.pointerId) return;
  const delta = resizing.side === "left" ? (e.clientX - resizing.startX) : (resizing.startX - e.clientX);
  const applied = applySidebarWidths(resizing.side, resizing.startWidth + delta);
  if (resizing.side === "left") savedLeftWidth = applied.left;
  else savedRightWidth = applied.right;
}

function resetSidebarWidth(side) {
  if (phone.matches) return;
  if (side === "left") { savedLeftWidth = SIDEBAR_LEFT_DEFAULT; saveStoredWidth("left", null); }
  else { savedRightWidth = SIDEBAR_RIGHT_DEFAULT; saveStoredWidth("right", null); }
  applySidebarWidths();
}

function resizeKeydown(side, e) {
  if (phone.matches) return;
  if (side === "right" && (!document.body.classList.contains("beside") || $("panel").hidden)) return;
  const step = e.shiftKey ? RESIZE_STEP_BIG : RESIZE_STEP;
  const cur = applySidebarWidths();
  const currentW = side === "left" ? cur.left : cur.right;
  const minW = side === "left" ? SIDEBAR_LEFT_MIN : SIDEBAR_RIGHT_MIN;
  const maxW = side === "left" ? cur.maxLeft : cur.maxRight;
  let next = null;
  if (e.key === "ArrowLeft") next = side === "left" ? currentW - step : currentW + step;
  else if (e.key === "ArrowRight") next = side === "left" ? currentW + step : currentW - step;
  else if (e.key === "Home") next = minW;
  else if (e.key === "End") next = maxW;
  else if (e.key === "Enter" || e.key === " ") { e.preventDefault(); resetSidebarWidth(side); return; }
  else return;
  e.preventDefault();
  const applied = applySidebarWidths(side, next);
  const committed = side === "left" ? applied.left : applied.right;
  if (side === "left") { savedLeftWidth = committed; saveStoredWidth("left", committed); }
  else { savedRightWidth = committed; saveStoredWidth("right", committed); }
}

function bindResizeHandles() {
  for (const [id, side] of [["resize-left", "left"], ["resize-right", "right"]]) {
    const el = $(id);
    if (!el) continue;
    el.addEventListener("pointerdown", (e) => startResize(side, e));
    el.addEventListener("pointermove", moveResize);
    el.addEventListener("pointerup", () => finishResize(false));
    el.addEventListener("pointercancel", () => finishResize(true));
    el.addEventListener("lostpointercapture", () => finishResize(false));
    el.addEventListener("dblclick", () => resetSidebarWidth(side));
    el.addEventListener("keydown", (e) => resizeKeydown(side, e));
  }
  addEventListener("pointermove", moveResize);
  addEventListener("pointerup", () => finishResize(false));
  addEventListener("pointercancel", () => finishResize(true));
  addEventListener("blur", () => finishResize(false));
  addEventListener("keydown", (e) => {
    if (e.key === "Escape" && resizing) { e.preventDefault(); e.stopPropagation(); finishResize(true); }
  }, true);
  addEventListener("resize", () => { if (phone.matches && resizing) finishResize(false); applySidebarWidths(); });
  addEventListener("storage", (e) => {
    if (e.storageArea !== localStorage) return;
    if (e.key !== SIDEBAR_LEFT_KEY && e.key !== SIDEBAR_RIGHT_KEY && e.key !== null) return;
    savedLeftWidth = readStoredWidth(SIDEBAR_LEFT_KEY, SIDEBAR_LEFT_DEFAULT, SIDEBAR_LEFT_MIN, SIDEBAR_LEFT_MAX);
    savedRightWidth = readStoredWidth(SIDEBAR_RIGHT_KEY, SIDEBAR_RIGHT_DEFAULT, SIDEBAR_RIGHT_MIN, SIDEBAR_RIGHT_MAX);
    applySidebarWidths();
  });
  applySidebarWidths();
}
let tree = { folds: {}, kept: false }; // kept: are the branches put away shown too; tucked: are the hidden assistants unfolded; folds: from before they were kept in FOLDS, until they are moved there
try { tree = { ...tree, ...JSON.parse(sessionStorage.getItem("tree")) }; } catch { /* as at the start */ }
const FOLDS = "branches"; // in this browser: assistant -> branch -> did the user leave it open. Only what the user did with the arrow; the rest is open
let folds = {};
const TURN_FOLD = "my-turn"; // in this browser: did the user collapse the whole "내 차례" helper?
let state = null, shown = null, drawn = "", listed = "", turnListed = "", diagListed = "", turn = 0;
let turnFolded = false; // user-controlled whole-panel collapse (persisted in localStorage, never cleared on 0 items or count changes)
let turnExpanded = false; // whether the open "내 차례" helper is showing all items beyond TURN_TOP
const TURN_TOP = 3;
function readTurnFold() {
  try { turnFolded = localStorage.getItem(TURN_FOLD) === "folded"; } catch { /* until the page is closed */ }
}
function setTurnFolded(value) {
  turnFolded = Boolean(value);
  try { localStorage.setItem(TURN_FOLD, turnFolded ? "folded" : "open"); } catch { /* until the page is closed */ }
}
readTurnFold();
addEventListener("storage", (e) => {
  if (e.storageArea !== localStorage || (e.key !== TURN_FOLD && e.key !== null)) return;
  readTurnFold();
  if (state && shown === route().key) draw(false);
});
let onScreen = null; // the route main was last drawn for; shown is also cleared to have the same one scrolled as if new

/* ---------- the first words of branches that are not there yet ---------- */

const FRESH = "fresh"; // in this browser, for all its tabs: where it starts (H-1 or P-1) -> { text, once: names the draft, so that it makes one branch however often it is sent, at: the conversation it goes below }
let sprouts = {};
const draftKey = (id) => `new/${id}`;
/** Again from the browser, because another tab may have written or sent it. What cannot be read is left out. */
function readFresh() {
  let kept;
  try { kept = JSON.parse(localStorage.getItem(FRESH)) ?? {}; } catch { return; } // no storage: what is in this page goes on
  if (typeof kept !== "object" || Array.isArray(kept)) kept = {};
  for (const id of Object.keys(sprouts)) drafts.delete(draftKey(id));
  sprouts = Object.fromEntries(Object.entries(kept).filter(([id, d]) => /^[HP]-\d+$/.test(id) && typeof d?.text === "string" && d.text.trim() && typeof d.once === "string"));
  for (const [id, d] of Object.entries(sprouts)) drafts.set(draftKey(id), d.text);
}
const newOnce = () => [...crypto.getRandomValues(new Uint8Array(16))].map((b) => b.toString(16).padStart(2, "0")).join("");
/** One draft at a time into what is there now. Without words it is gone, and so is its line in the list. */
function keepFresh(id, text, at) {
  readFresh();
  const had = sprouts[id];
  if (text.trim()) sprouts[id] = { text, once: had?.once || newOnce(), at: at || had?.at };
  else delete sprouts[id];
  if (text) drafts.set(draftKey(id), text); else drafts.delete(draftKey(id));
  try { localStorage.setItem(FRESH, JSON.stringify(sprouts)); } catch { /* until the page is closed */ }
  return Boolean(had) !== Boolean(sprouts[id]);
}
readFresh();
addEventListener("storage", (e) => {
  if (e.storageArea !== localStorage || (e.key !== FRESH && e.key !== null)) return;
  readFresh();
  if (!state || shown !== route().key) return;
  const box = main.querySelector('.composer [data-key^="new/"]');
  if (composingIn(box)) drafts.set(box.dataset.key, box.value); // not under the hands: what is written on here is what stays
  else if (box) { box.value = drafts.get(box.dataset.key) || ""; box.dispatchEvent(new Event("fit")); }
  draw(route().screen === "chats");
});
/** Where a draft starts: { id, at: the conversation above it, project: what it is started from, gone: that is no longer on the list }. */
function origin(id) {
  const project = id.startsWith("P-") ? state.projects.find((p) => p.id === id) : null;
  return { id, project, gone: id.startsWith("P-") && !project, at: chat(project ? project.parent : id.startsWith("P-") ? sprouts[id]?.at : id) };
}
const newName = (o) => o.project?.name || "새 갈래";
const newHash = (id) => `#new/${id}`;
/** The words go on somewhere else, after what is written there already. */
function carry(id, key) {
  const text = drafts.get(draftKey(id)) || "", there = drafts.get(key) || "", both = [there, text].filter((x) => x.trim()).join("\n");
  if (key.startsWith("new/")) keepFresh(key.slice(4), both); else drafts.set(key, both);
  keepFresh(id, "");
}
/** At once, before the server is asked anything: there is nothing to ask. type: also put the keyboard in its box. */
function startNew(id, type = true) {
  saveViewPlace();
  if (dialog.open) dialog.close();
  if (location.hash !== newHash(id)) location.hash = newHash(id);
  current = null;
  draw(true);
  if (type) main.querySelector(".composer textarea")?.focus();
}

/* ---------- the writing box of a branch the user goes into ---------- */

// Only where a key press writes and nothing covers the screen for it: a mouse as the main pointer and no touch screen,
// or, with a touch screen beside it, only when the way in was by keyboard. Never by the width of the window.
const finePointer = matchMedia("(hover: hover) and (pointer: fine)"), anyTouch = matchMedia("(any-pointer: coarse)");
let lastInput = null, entering = null; // entering: { key, until } while the box of the branch gone into is not there yet
const mayType = () => finePointer.matches && lastInput !== "touch" && lastInput !== "pen" && (!anyTouch.matches || lastInput === "keys");
addEventListener("pointerdown", (e) => { lastInput = e.pointerType || "mouse"; entering = null; }, true); // gone on to something else
addEventListener("keydown", (e) => { lastInput = "keys"; entering = null; }, true);
/** The user asked to go into this conversation. A link to one message or card is for reading it. */
function enter(hash) {
  const r = routeOfHash(hash);
  if (r.screen === "chat" && !r.message && r.key !== route().key && mayType()) entering = { key: r.key, until: Date.now() + 10_000 };
}
/** Once, when the conversation is on the screen as the server has it. Nothing already under the hands is taken over. */
function landEntry() {
  if (!entering || route().key !== entering.key) return;
  const box = main.querySelector("form.composer:not([data-early]) textarea:not([disabled])");
  if (!box && Date.now() < entering.until) return;
  const late = Date.now() >= entering.until;
  entering = null;
  if (late || dialog.open || document.querySelector(":popover-open") || mobileListOpen || $("drop") || !getSelection().isCollapsed) return;
  if (!document.activeElement?.matches("input, textarea, select, [contenteditable]")) box.focus({ preventScroll: true });
}

/* ---------- helpers ---------- */

function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else if (key === "class") el.className = value;
    else if (key in el) el[key] = value;
    else el.setAttribute(key, value === true ? "" : value);
  }
  el.append(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false && c !== ""));
  return el;
}

/** A line that branches off, as in git: a new branch from here. */
function sprout() {
  const make = (tag, props) => { const el = document.createElementNS("http://www.w3.org/2000/svg", tag); for (const [k, v] of Object.entries(props)) el.setAttribute(k, v); return el; };
  const svg = make("svg", { viewBox: "0 0 24 24", width: 18, height: 18, fill: "none", stroke: "currentColor", "stroke-width": 2, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" });
  svg.append(make("path", { d: "M6 3v12" }), make("circle", { cx: 18, cy: 6, r: 3 }), make("circle", { cx: 6, cy: 18, r: 3 }), make("path", { d: "M18 9a9 9 0 0 1-9 9" }));
  return svg;
}
/** A plain box for what is put away: a lid wider than the box under it, and its handle. Outlined it is what can be done; filled, what has been. */
function boxIcon(filled = false) {
  const make = (tag, props) => { const el = document.createElementNS("http://www.w3.org/2000/svg", tag); for (const [k, v] of Object.entries(props)) el.setAttribute(k, v); return el; };
  const svg = make("svg", { viewBox: "0 0 16 16", width: 16, height: 16, fill: "none", stroke: "currentColor", "stroke-width": 1.2, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" });
  const solid = filled ? { fill: "currentColor" } : {};
  svg.append(make("rect", { class: "lid", x: 1.5, y: 2.5, width: 13, height: 3.5, rx: 1, ...solid }), make("path", { class: "box", d: filled ? "M3 7.5h10v5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1Z" : "M3 6v6.5a1 1 0 0 0 1 1h8a1 1 0 0 0 1-1V6", ...solid }));
  if (!filled) svg.append(make("path", { class: "handle", d: "M6 8.75h4" }));
  return svg;
}
function listToggleIcon() {
  const make = (tag, props) => { const el = document.createElementNS("http://www.w3.org/2000/svg", tag); for (const [k, v] of Object.entries(props)) el.setAttribute(k, v); return el; };
  const svg = make("svg", { viewBox: "0 0 20 20", width: 20, height: 20, fill: "none", stroke: "currentColor", "stroke-width": 1.8, "stroke-linecap": "round", "aria-hidden": "true" });
  svg.append(make("path", { d: "M3.5 5.5h13" }), make("path", { d: "M3.5 10h13" }), make("path", { d: "M3.5 14.5h13" }));
  return svg;
}
function recordsIcon() {
  const make = (tag, props) => { const el = document.createElementNS("http://www.w3.org/2000/svg", tag); for (const [k, v] of Object.entries(props)) el.setAttribute(k, v); return el; };
  const svg = make("svg", { viewBox: "0 0 20 20", width: 18, height: 18, fill: "none", stroke: "currentColor", "stroke-width": 1.7, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" });
  svg.append(make("path", { d: "M3.5 5.5l1.5 1.5 2.5-2.5" }), make("path", { d: "M10 6h6.5" }),
    make("path", { d: "M3.5 10.5l1.5 1.5 2.5-2.5" }), make("path", { d: "M10 11h6.5" }),
    make("path", { d: "M3.5 15.5l1.5 1.5 2.5-2.5" }), make("path", { d: "M10 16h6.5" }));
  return svg;
}
function settingsIcon() {
  const make = (tag, props) => { const el = document.createElementNS("http://www.w3.org/2000/svg", tag); for (const [k, v] of Object.entries(props)) el.setAttribute(k, v); return el; };
  const svg = make("svg", { viewBox: "0 0 20 20", width: 18, height: 18, fill: "none", stroke: "currentColor", "stroke-width": 1.6, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" });
  svg.append(make("circle", { cx: 10, cy: 10, r: 2.7 }),
    make("path", { d: "M10 2.6v1.8M10 15.6v1.8M4.8 4.8l1.3 1.3M13.9 13.9l1.3 1.3M2.6 10h1.8M15.6 10h1.8M4.8 15.2l1.3-1.3M13.9 6.1l1.3-1.3" }));
  return svg;
}
const sproutButton = (c, css) => h("button", { class: css, type: "button", title: "여기서 새 갈래 시작", "data-sprout": c.id, "aria-label": `‘${nameOf(c)}’ 아래 새 갈래 시작`, onclick: () => startNew(c.id) }, sprout());

let leftAt = 0; // several answers can say at once that the session ended, and asking to leave again cancels the leaving under way
function clearAnswers() {
  cacheGen += 1;
  answers.clear();
  prefetchReset();
}
function toLogin() {
  clearAnswers(); // what was read in that session goes with it
  chatScroll.clear();
  clearNavPlaces();
  if (Date.now() - leftAt > 5000) { leftAt = Date.now(); location.assign("/login"); } // asked again later if it never happened
  return new Promise(() => {});
}
// question -> { tag, text, had }: the last answer to each, in this page's memory only, the one used last at the end. By size and not by number: a long
// conversation is a hundred times a short one. had: what the user had written by then where it would show, see writtenAt.
const answers = new Map(), ROOM = () => (phone.matches ? 4e6 : 16e6); // bytes, at two for a letter
// Keep a bounded recent window for background previews. Never cut a message's text.
// A shortened answer is not a delta/ETag base: only the server's complete answer is.
const WARM_CHARS = 60_000;
function compactWarm(text, data) {
  if (text.length <= WARM_CHARS) return { text, compact: false };
  if (!data.messages.length) return { text: null, compact: false };
  const messages = data.messages;
  let low = 0, high = messages.length;
  while (low < high) {
    const mid = Math.ceil((low + high) / 2);
    if (JSON.stringify({ ...data, messages: messages.slice(-mid) }).length <= WARM_CHARS) low = mid;
    else high = mid - 1;
  }
  if (!low) return { text: null, compact: false }; // no complete recent message fits: leave room for other branches
  return { text: JSON.stringify({ ...data, messages: messages.slice(-low) }), compact: low < messages.length };
}
function keepAnswer(path, answer) {
  // One very long history must not evict every other branch or exceed the budget.
  // It remains available from the server; only this in-memory preview is skipped.
  if (2 * answer.text.length > ROOM()) return;
  answers.delete(path);
  answers.set(path, answer);
  trimAnswers(path);
}
// What the user opened here, the latest last, and the history window asked for last in each conversation. Page memory only.
const visits = new Set(), lastWindow = new Map();
function noteVisit(id) { visits.delete(id); visits.add(id); }
const conversationOf = (path) => /^chats\/(H-\d+)/.exec(path)?.[1];
/** What is given up last: the open conversation, the list, what waits for the user, what was opened here, and only then what was merely warmed. */
function worth(path) {
  if (path === "state") return 3;
  const id = conversationOf(path);
  if (!id) return 1;
  const here = route();
  if (here.screen === "chat" && chatPath(here) === path) return 4;
  const row = state && chat(id);
  if (row && (row.unread || row.turns || row.active)) return 2;
  return visits.has(id) ? 1 : 0;
}
let crowded = 0; // how often a merely warmed answer found no room
function trimAnswers(fresh) {
  let size = 0;
  for (const a of answers.values()) size += 2 * a.text.length;
  if (size <= ROOM()) return;
  const visited = [...visits];
  // Among equals the one used longest ago goes first; among opened ones the one visited longest ago. A warmed one never pushes out another.
  const order = [...answers.keys()].map((path, at) => {
    const rank = worth(path);
    return { path, rank, at: rank === 0 && path === fresh ? -1 : rank === 1 ? visited.indexOf(conversationOf(path)) : at };
  }).sort((a, b) => a.rank - b.rank || a.at - b.at);
  for (const { path, rank } of order) {
    if (size <= ROOM()) break;
    size -= 2 * answers.get(path).text.length;
    answers.delete(path);
    if (rank === 0 && path === fresh) crowded += 1;
  }
}
/** A name as a whole value or key anywhere in an answer. A longer word that merely contains it is no mention. */
function mentions(value, names) {
  if (typeof value === "string") return names.has(value);
  if (!value || typeof value !== "object") return false;
  return Object.entries(value).some(([key, inner]) => names.has(key) || mentions(inner, names));
}
const writes = new Map(); // conversation, or "" for any -> how often the user's writing there began or ended
/** What the user writes in a conversation shows there; from any other screen it may show anywhere. What was only read is no writing. */
function noteWrite(path) {
  if (path.startsWith("seen/")) return;
  const r = route(), to = /^\w+\/(H-\d+)$/.exec(path)?.[1];
  for (const id of new Set([r.screen === "chat" ? r.id : "", to ?? (r.screen === "chat" ? r.id : "")])) writes.set(id, (writes.get(id) ?? 0) + 1);
}
const writtenAt = (id) => `${writes.get("") ?? 0}.${writes.get(id) ?? 0}`;
const chatPath = (r) => `chats/${r.id}${/^\d+$/.test(r.message) ? `?since=${r.message}` : ""}`;
const READ_AT = Symbol("mark"); // on an answer: the version of the records it was read at (X-Mark)
let underway = 0, wroteAt = 0, answeredWrites = 0, fetchSeq = 0, cacheGen = 0; // writes under way, when the last one began, and how many the user's doing has had answered

// A state answer is the only scheduler. Work is serialized, yields to the open
// screen, and never calls seen. An evicted branch is not warmed again until its
// state changes; otherwise a cache smaller than the branch set would churn.
const prefetchSignals = new Map(), prefetchQueue = new Map(), deniedBranches = new Set();
const unsettledBranches = new Set();
let foregroundGrace = 0;
let prefetching = null, prefetchRunning = false, prefetchTimer = null, prefetchDue = 0, prefetchEpoch = 0, prefetchIdentity = "", prefetchIdentityPending = false;
// A branch the server fails on waits longer each time and is left after so many; after as many failures in a row, whichever branches, all of them rest.
const PREFETCH_TRIES = 3, backoff = (n) => Math.min(30_000, 1000 * 2 ** n);
const prefetchFailures = new Map(); // conversation -> { count, until }
let failedInRow = 0, prefetchRest = 0;
function prefetchLater(when) {
  if (prefetchTimer && prefetchDue <= when) return;
  clearTimeout(prefetchTimer);
  prefetchDue = when;
  prefetchTimer = setTimeout(() => { prefetchTimer = null; void prefetchNext(); }, Math.max(0, when - Date.now()));
}
function prefetchReset() {
  prefetchEpoch += 1;
  prefetching?.abort();
  clearTimeout(prefetchTimer);
  prefetchTimer = null;
  prefetchQueue.clear();
  prefetchSignals.clear();
  unsettledBranches.clear();
  prefetchFailures.clear();
  failedInRow = prefetchRest = 0;
  deniedBranches.clear();
  prefetchIdentity = "";
  prefetchIdentityPending = false;
}
function purgeBranch(id) {
  deniedBranches.add(id);
  visits.delete(id);
  lastWindow.delete(id);
  writes.set(id, (writes.get(id) ?? 0) + 1); // in-flight answers from before the refusal cannot restore it
  for (const [path] of answers) if (path === `chats/${id}` || path.startsWith(`chats/${id}?`)) answers.delete(path);
  for (const [path, item] of prefetchQueue) if (item.id === id) prefetchQueue.delete(path);
  if (route().screen === "chat" && route().id === id && (current?.chat?.id === id || earlyData?.id === id)) {
    saveViewPlace();
    current = earlyData = null;
    shown = onScreen = null;
    main.replaceChildren(h("div", { class: "calm" }, h("p", {}, "지금은 이 대화를 확인할 수 없어요."), h("a", { class: "btn", href: "#chats" }, "대화로")));
  }
}
function eligibleBranch(row, snapshot = state) {
  return row && !row.archived && snapshot.assistants.includes(row.who) && !(snapshot.hidden || []).includes(row.who);
}
/** The conversation in front of the user, which the screen reads for itself. One that something covers is warmed like the others. */
function inFront(path) {
  const r = route();
  return r.screen === "chat" && chatPath(r) === path && !isChatMasked();
}
/** Whether an answer was read before the records the list speaks of, or cannot be told apart from one that was. */
function behind(answer, list) {
  const read = answer?.mark, told = list[READ_AT];
  return !read || !told || startOf(read) !== startOf(told) || countOf(read) < countOf(told);
}
function rankPrefetch() {
  const sorted = [...prefetchQueue].sort((a, b) => a[1].priority - b[1].priority);
  prefetchQueue.clear();
  for (const [path, item] of sorted) prefetchQueue.set(path, item);
}
/** Registration or visibility changes can invalidate old authorization. Done as soon as a list says so: the conversation asked beside it may be long in coming. */
function revokeOnChange(next) {
  const identity = JSON.stringify([next.assistants, next.hidden, next.assistant_order?.seen]);
  const changed = Boolean(prefetchIdentity && prefetchIdentity !== identity);
  const owner = current?.chat?.who, id = current?.chat?.id;
  const lost = owner && (!next.assistants.includes(owner) || next.hidden?.includes(owner) || !next.chats.some((c) => c.id === id && c.who === owner));
  if (changed) { clearAnswers(); prefetchIdentityPending = true; }
  if (changed || lost) {
    writtenStop?.abort(); writtenStop = writtenLookup = null;
    for (const a of [...main.querySelectorAll('a[data-written-ref]'), ...dialog.querySelectorAll('a[data-written-ref]')])
      a.replaceWith(document.createTextNode(a.dataset.writtenRef));
  }
  prefetchIdentity = identity;
  return changed;
}
function scheduleBranches(next) {
  revokeOnChange(next);
  const ids = new Set(next.chats.filter((row) => eligibleBranch(row, next)).map((row) => row.id));
  // One the user opened stays readable when it is put away or its assistant is disconnected. It is not warmed, and hiding it or its end drops it.
  const kept = new Set(next.chats.filter((row) => ids.has(row.id) || visits.has(row.id) && !(next.hidden || []).includes(row.who)).map((row) => row.id));
  for (const [path] of answers) {
    const id = conversationOf(path);
    if (id && !kept.has(id)) answers.delete(path);
  }
  for (const id of prefetchSignals.keys()) if (!ids.has(id)) prefetchSignals.delete(id);
  for (const id of unsettledBranches) if (!ids.has(id)) unsettledBranches.delete(id);
  for (const id of prefetchFailures.keys()) if (!ids.has(id)) prefetchFailures.delete(id);
  for (const [path, item] of prefetchQueue) if (!ids.has(item.id)) prefetchQueue.delete(path);
  const rows = next.chats.filter((row) => ids.has(row.id)), here = route();
  rows.sort((a, b) => Number(Boolean(b.unread || b.turns || b.active)) - Number(Boolean(a.unread || a.turns || a.active)));
  for (const row of rows) {
    const signal = JSON.stringify(row);
    // The open conversation is read beside this list, not after it. An older answer does not settle the change: it is read again once left.
    const foreground = here.screen === "chat" && here.id === row.id && inFront(chatPath(here));
    if (foreground) {
      if (behind(answers.get(chatPath(here)), next)) unsettledBranches.add(row.id);
      else unsettledBranches.delete(row.id);
    }
    const previous = prefetchSignals.get(row.id);
    if (previous === signal && (foreground || !unsettledBranches.has(row.id))) continue;
    if (!foreground) unsettledBranches.delete(row.id);
    prefetchSignals.set(row.id, signal);
    deniedBranches.delete(row.id);
    const failure = prefetchFailures.get(row.id);
    if (failure) failure.count = Math.min(failure.count, PREFETCH_TRIES - 1); // something changed: one more try, no sooner than it was due
    // One window of history at most, the last one asked for: the others would each be read again at every change.
    const standard = `chats/${row.id}`, window = lastWindow.get(row.id);
    if (previous !== undefined) {
      for (const [path] of answers) if (path.startsWith(`${standard}?since=`) && path !== window) answers.delete(path);
      for (const [path, item] of prefetchQueue) if (item.id === row.id && path !== standard && path !== window) prefetchQueue.delete(path);
    }
    const paths = [standard, ...(window && answers.has(window) ? [window] : [])];
    const priority = previous !== undefined ? 0 : row.unread || row.turns || row.active ? 1 : visits.has(row.id) ? 2 : 3;
    for (const path of paths) if (!inFront(path)) {
      prefetchQueue.set(path, { id: row.id, signal, priority: Math.min(priority, prefetchQueue.get(path)?.priority ?? priority) });
    }
  }
  rankPrefetch();
  void prefetchNext();
}
async function prefetchNext() {
  if (prefetchRunning) return; // one loop, also while it rests between two reads
  prefetchRunning = true;
  try {
    // Do not gate on navigator.onLine: loopback-only environments (e.g. Linux --network none) report false while HTTP works.
    // Actual reachability is bounded by successful /api/state, visibilityState, Retry-After busyUntil, and immediate stop on fetch/5xx errors.
    while (prefetchQueue.size && state && document.visibilityState === "visible") {
      const at = Date.now(), rest = Math.max(busyUntil, prefetchRest, foregroundGrace); // foreground gets the link first, bounded by the grace
      if (at < rest) return prefetchLater(rest);
      const waits = ([, item]) => prefetchFailures.get(item.id)?.until ?? 0, due = [...prefetchQueue].find((entry) => waits(entry) <= at);
      if (!due) return prefetchLater(Math.min(...[...prefetchQueue].map(waits)));
      const [path, item] = due, { id, signal } = item;
      prefetchQueue.delete(path);
      if (!eligibleBranch(chat(id)) || inFront(path)) continue;
      const epoch = prefetchEpoch, who = chat(id).who, controller = new AbortController();
      controller.path = path;
      prefetching = controller;
      try {
        await api(path, undefined, controller.signal, true);
        prefetchFailures.delete(id);
        failedInRow = 0;
        // Continue the finite queue: a large branch may not fit even though a later one does.
        if (epoch === prefetchEpoch && (!eligibleBranch(chat(id)) || chat(id).who !== who)) {
          const held = answers.get(path), currentOwner = chat(id)?.who;
          if (held && (!eligibleBranch(chat(id)) || JSON.parse(held.text).chat?.who !== currentOwner)) answers.delete(path);
        }
      } catch (err) {
        if (err.status === 404 || err.status === 403) purgeBranch(id);
        if (controller.signal.aborted || err.status === 503) {
          if (epoch === prefetchEpoch && eligibleBranch(chat(id))) prefetchQueue.set(path, item);
        } else if (!err.status && !err.invalid) { // not reached: a later state/online event can retry; no tight loop on an offline server
          prefetchSignals.delete(id);
          return;
        } else if ((err.invalid || err.status >= 500) && epoch === prefetchEpoch) { // this branch waits; the others are still read
          const count = (prefetchFailures.get(id)?.count ?? 0) + 1;
          prefetchFailures.set(id, { count, until: Date.now() + backoff(count - 1) });
          if (count < PREFETCH_TRIES) prefetchQueue.set(path, item);
          failedInRow += 1;
          if (failedInRow >= PREFETCH_TRIES) prefetchRest = Date.now() + backoff(failedInRow - PREFETCH_TRIES);
        }
      } finally {
        prefetching = null;
      }
      if (epoch === prefetchEpoch && prefetchSignals.get(id) !== signal && eligibleBranch(chat(id))) {
        prefetchQueue.set(path, { id, signal: prefetchSignals.get(id), priority: 0 });
        rankPrefetch();
      }
      await new Promise((done) => setTimeout(done, 0));
    }
  } finally {
    prefetchRunning = false;
  }
}
const readsPending = new Map(); // path -> { latest, active }, retained only while reads for that path are in flight
async function api(path, body, signal, background = false) {
  const write = body !== undefined, seq = write ? 0 : ++fetchSeq;
  if (!write && !background && /^chats\/H-\d+\?since=/.test(path)) lastWindow.set(conversationOf(path), path);
  if (!write) {
    const pending = readsPending.get(path) || { latest: 0, active: 0 };
    pending.latest = seq;
    pending.active += 1;
    readsPending.set(path, pending);
  }
  try { return await answerApi(path, body, signal, background, seq); }
  finally {
    if (!write) {
      const pending = readsPending.get(path);
      if (pending && --pending.active === 0) readsPending.delete(path);
    }
  }
}
/** A conversation's answer that can be used. Less than this is neither drawn nor kept. */
const wholeChat = (d) => typeof d?.chat?.id === "string" && Array.isArray(d.messages) && d.messages.every((m) => m?.id !== undefined);
/** The kept answer with a delta on it, or null where the two do not fit: nothing put together in part is used. */
function patched(kept, delta) {
  const { set, remove, messages } = delta ?? {};
  if (!set || typeof set !== "object" || Array.isArray(set) || "messages" in set || !Array.isArray(remove) || remove.includes("messages")
    || !Array.isArray(messages?.order) || !Array.isArray(messages.set)) return null;
  const base = JSON.parse(kept), known = new Map(base.messages.map((m) => [m.id, m]));
  for (const m of messages.set) known.set(m?.id, m);
  if (!messages.order.every((id) => known.has(id))) return null;
  for (const key of remove) delete base[key];
  Object.assign(base, set);
  base.messages = messages.order.map((id) => known.get(id));
  return wholeChat(base) ? base : null;
}
/** full: asked without naming what is kept, after a delta to it could not be used. */
async function answerApi(path, body, signal, background, seq, full = false) {
  const kept = body === undefined && !full ? answers.get(path) : null;
  const had = kept?.compact ? null : kept, write = body !== undefined, gen = cacheGen;
  if (write) { underway += 1; wroteAt = Date.now(); noteWrite(path); }
  const by = /^chats\/(H-\d+)/.exec(path)?.[1], before = by && writtenAt(by);
  let r;
  try {
    r = await fetch(`/api/${path}`, write ? {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal,
    } : { cache: "no-store", signal, headers: { ...(had && { "If-None-Match": had.tag }), ...(path.startsWith("chats/") && { "X-Step-Homes": "1" }), ...(path.startsWith("chats/") && !full && { "X-Chat-Delta": "1" }), ...(background && { "X-Background": "1" }) } }); // Chrome lets a second question for the same address wait for the first answer otherwise
  } finally {
    if (write) { underway -= 1; noteWrite(path); if (!path.startsWith("seen/")) answeredWrites += 1; } // what was read is marked without the user's doing anything
  }
  if (r.status === 401) return toLogin();
  const read = r.headers.get("X-Mark"), marked = (data) => (read ? Object.assign(data, { [READ_AT]: read }) : data);
  const moved = r.headers.get("X-Moved"); // that write was all there was since the version before it
  if (moved) {
    const [before, after] = moved.split(">");
    if (shownAt === before) { shownAt = after; if (latest === before) latest = after; }
  }
  if (r.status === 304 && had) { // nothing but the time has changed
    const prev = answers.get(path);
    const stale = gen !== cacheGen || readsPending.get(path)?.latest !== seq || (prev && prev.seq > seq) || (by && writtenAt(by) !== before);
    if (!stale) { keepAnswer(path, { ...had, had: before, seq: Math.max(had.seq || 0, seq), mark: read || had.mark || "" }); if (by) deniedBranches.delete(by); }
    const same = JSON.parse(had.text), now = r.headers.get("X-Now");
    return marked(now ? { ...same, now } : same);
  }
  let text = await r.text();
  let data = {};
  try { data = JSON.parse(text); } catch { /* no words then */ }
  if (r.ok && !write && path.startsWith("chats/")) {
    const delta = r.headers.get("X-Chat-Delta") === "1", whole = delta ? had && patched(had.text, data) : wholeChat(data) && data;
    if (!whole) {
      const unusable = { path, invalid: true }; // answered, so the server is there: this conversation's trouble alone
      if (delta && !full) { // read whole, once, as the same request: whatever is newer or was cleared meanwhile still wins
        if (background && Date.now() < busyUntil) Object.assign(unusable, { status: 503 });
        else return answerApi(path, body, signal, background, seq, true);
      }
      throw Object.assign(new Error("대화 내용을 확인할 수 없어요."), unusable);
    }
    if (delta) { data = whole; text = JSON.stringify(whole); }
  }
  if (r.ok && body !== undefined && !/^(seen|say)\//.test(path)) wrote += 1;
  // The list panel shows the lists before the new state is here: one the server has just taken to be hidden is not shown in them again.
  const hid = r.ok && body !== undefined && state && /^hide\/(.+)$/.exec(path);
  if (hid) state.hidden = [...state.hidden.filter((n) => n !== decodeURIComponent(hid[1])), ...(body.hidden ? [decodeURIComponent(hid[1])] : [])];
  if (r.status === 503 && !write) busyUntil = Math.max(busyUntil, Date.now() + 1000 * Math.min(60, Number(r.headers.get("Retry-After")) || 5)); // so long the server asks to be left alone
  if (!r.ok) throw Object.assign(new Error(data.message || "저장하지 못했어요. 잠시 뒤 다시 시도해 주세요."), { told: Boolean(data.message), left: data.left, status: r.status, path });
  const tag = body === undefined && r.headers.get("ETag");
  if (tag && gen === cacheGen) {
    const prev = answers.get(path);
    const staleSeq = readsPending.get(path)?.latest !== seq || (prev && prev.seq > seq);
    const staleMark = prev?.mark && read && startOf(prev.mark) === startOf(read) && countOf(read) < countOf(prev.mark);
    const wroteDuring = by && writtenAt(by) !== before;
    if (!staleSeq && !staleMark && !wroteDuring) {
      const preview = background && !visits.has(by) && /^chats\/H-\d+$/.test(path) ? compactWarm(text, data) : { text, compact: false };
      if (preview.text === null) answers.delete(path);
      else keepAnswer(path, { tag, ...preview, had: before, seq, mark: read || "" });
      if (by) deniedBranches.delete(by);
    }
  }
  return marked(data);
}

let toastTimer = null;
function toast(text, more = null) { // more: [label, what to do], a way on from here
  $("toast").replaceChildren(text, ...(more ? [h("button", { type: "button", onclick: () => { $("toast").hidden = true; more[1](); } }, more[0])] : []));
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $("toast").hidden = true; }, more ? 10000 : 5000);
}

addEventListener("pointerdown", (e) => { // a notice with a way on takes room: a touch anywhere else puts it away
  if (!accepting && $("toast").querySelector("button") && !$("toast").contains(e.target)) $("toast").hidden = true;
});

/** One write with its button locked, so a double tap cannot send twice. quick: unlocked when the write is answered, not when the screen is up to date. */
async function send(button, work, after, quick = false) {
  if (button.disabled) return;
  button.disabled = true;
  try {
    const out = await work();
    if (after) after(out);
    if (quick) refresh(); // not forced: it leaves alone what is being pressed or selected by then
    else await refresh(true);
  } catch (err) {
    if (err.stayed) return; // the user thought better of it
    toast(err.told ? err.message : "연결하지 못했어요. 쓴 내용은 그대로 있어요.", err.way);
    if (err.told) refresh(true); // refused: what is on the screen is no longer so
  } finally {
    button.disabled = false;
  }
}

function josa(word, closed, open) {
  const code = word.charCodeAt(word.length - 1) - 0xac00;
  return word + (code >= 0 && code < 11172 && code % 28 > 0 ? closed : open);
}

const clock = (d) => d.toLocaleTimeString("ko-KR", { hour: "numeric", minute: "2-digit" });
function day(d) {
  const start = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const gap = Math.round((start(d) - start(new Date(state.now))) / 86400000);
  return { "-1": "어제", 0: "오늘", 1: "내일" }[gap] || d.toLocaleDateString("ko-KR", { month: "long", day: "numeric" });
}
function moment(iso) { // a point in time, as short as it can be said
  const d = new Date(iso), label = day(d);
  return label === "오늘" ? clock(d) : `${label} ${clock(d)}`;
}
function span(from, to = state.now) {
  const m = Math.max(0, Math.floor((new Date(to) - new Date(from)) / 60000));
  return m < 1 ? "방금" : m < 60 ? `${m}분` : m < 48 * 60 ? `${Math.floor(m / 60)}시간` : `${Math.floor(m / 1440)}일`;
}
const ago = (iso) => (span(iso) === "방금" ? "방금" : `${span(iso)} 전`);

const chat = (id) => state.chats.find((c) => c.id === id);
const chatHash = (id, message, from) => `#chat/${id}${message || from ? `/${message || ""}` : ""}${from ? `/${from}` : ""}`;
const taskHash = (id) => `#task/${id}`;
const button = (label, onclick, kind = "") => h("button", { class: `btn ${kind}`, type: "button", onclick }, label);
const link = (label, href) => h("a", { class: "more", href }, `${label} ›`);
// Saved colour wins; unset colour follows screen theme. Product and order classes identify the assistant.
const looksLabel = () => (state?.look_check === "owner" ? "비서 관리 · 복원 확인 필요 ›" : state?.look_proposals ? `비서 관리 · 제안 ${state.look_proposals} ›` : "비서 관리 ›");
const settingsHasAlert = () => state?.look_check === "owner" || Boolean(state?.look_proposals);
const settingsLabel = () => (state?.look_check === "owner" ? "설정 · 복원 확인 필요" : state?.look_proposals ? `설정 · 제안 ${state.look_proposals}` : "설정");
function syncSettingsButton(el) {
  if (!el) return;
  const label = settingsLabel(), alert = settingsHasAlert();
  el.setAttribute("aria-label", label);
  el.title = label;
  el.dataset.alert = alert ? "true" : "";
  const dot = el.querySelector(".icon-dot");
  if (dot) dot.hidden = !alert;
}
const ownOf = (name) => (state?.looks && Object.hasOwn(state.looks, name) ? state.looks[name] : null);
const brandOf = (name) => (state?.brands && Object.hasOwn(state.brands, name) ? state.brands[name] : null);
const turnOf = (name) => Math.max(0, state?.assistants?.indexOf(name) ?? 0) % 4;
const baseLookOf = (name, plain) => (brandOf(name) ? `brand-${brandOf(name).kind}` : `${plain}-${turnOf(name)}`);
const lookOf = (name, plain) => `${ownOf(name) ? "own " : ""}${baseLookOf(name, plain)}${ownOf(name)?.color ? "" : " look-default"}`;
const defaultLookOf = () => {
  const theme = getComputedStyle(document.documentElement);
  const hue = theme.getPropertyValue("--look-default-hue").trim();
  const fill = theme.getPropertyValue("--surface").trim();
  return { hue, fill, ink: hue };
};
/** Same contrast calculation (including ties-to-even rounding) as looks.py:shades(color), so the editor preview matches what the server saves. */
function shadeOf(color) {
  const rgb = [1, 3, 5].map((i) => parseInt(color.slice(i, i + 2), 16));
  const roundEven = (x) => {
    const floor = Math.floor(x), diff = x - floor;
    return diff > 0.5 ? floor + 1 : diff < 0.5 ? floor : floor % 2 === 0 ? floor : floor + 1;
  };
  const lum = (c) => {
    const [r, g, b] = c.map((v) => (v <= 10 ? v / 3294.6 : ((v / 255 + 0.055) / 1.055) ** 2.4));
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const y = lum(rgb), ink = (y + 0.05) / 0.05 >= 1.05 / (y + 0.05) ? "#000000" : "#ffffff";
  let line = rgb, low = 0, high = 1;
  const towards = y > 0.23 ? 0 : 255;
  for (let i = 0; i < 24; i += 1) {
    const now = lum(line);
    if (now >= 0.15 && now <= 0.23) break;
    const mix = (low + high) / 2;
    line = rgb.map((v) => roundEven(v + (towards - v) * mix));
    if ((lum(line) > 0.23) === (towards === 0)) low = mix;
    else high = mix;
  }
  return { ink, line: "#" + line.map((v) => v.toString(16).padStart(2, "0")).join("") };
}
/** The circle of one the owner set: the picture, or the initial on the colour. A picture that does not come leaves the initial. */
function ownFace(look, initial, css, fallbackRing = null) {
  const el = h("span", { class: `avatar ${css}`, "aria-hidden": "true" }, initial);
  if (look.color) {
    for (const [name, value] of [["--fill", look.color], ["--ink", look.ink], ["--ring", look.line]]) el.style.setProperty(name, value);
    el.classList.add("tinted");
  } else if (fallbackRing) {
    el.style.setProperty("--ring", fallbackRing);
  }
  if (look.picture) {
    el.classList.add("pic");
    el.replaceChildren(h("img", { src: look.picture, alt: "", onerror: () => { el.classList.remove("pic"); el.replaceChildren(initial); } }));
  }
  return el;
}
function faceOf(name, look) {
  const initial = name.slice(0, 1).toUpperCase();
  if (look) return ownFace(look, initial, `own ${baseLookOf(name, "tone")}${look.color ? "" : " look-default"}`, !look.color ? "var(--look-default-hue)" : null);
  return h("span", { class: `avatar ${baseLookOf(name, "tone")} look-default`, "aria-hidden": "true" }, initial);
}
function avatar(name) {
  return faceOf(name, ownOf(name));
}
/** From a task to where it is talked about: the words that asked for it, in the conversation it belongs to. Never a guess. */
const talkHash = (t) => (t.chat ? chatHash(t.chat, t.origin?.chat === t.chat ? t.origin.message : null, t.id) : t.origin ? chatHash(t.origin.chat, t.origin.message, t.id) : null);
const canTalk = (t) => t.state === "open" && state.assistants.includes(t.worker);
function talkLink(t) {
  if (talkHash(t)) return link("대화 보기", talkHash(t));
  return h("p", { class: "talk" }, h("span", {}, "연결된 대화 없음"), canTalk(t) && link("말 걸기", taskHash(t.id)));
}
const by = (name, ...more) => h("p", { class: "by" }, avatar(name), h("span", {}, name), more.map((m) => m && h("span", {}, m)));

function textBox(key, placeholder, rows = 1, to = null) { // to: where the words can still go when the box is gone
  const box = h("textarea", { rows, placeholder, "aria-label": placeholder, "data-key": key, "data-to": to });
  box.value = drafts.get(key) || "";
  const fit = () => {
    const sc = box.closest(".foot") && main.querySelector(".scroll");
    const keepBottom = Boolean(sc?._pinned && Math.abs(sc.scrollTop - sc._pinnedTop) <= 1);
    box.style.height = "auto";
    if (box.scrollHeight) box.style.height = `${Math.min(box.scrollHeight + 2, 200)}px`;
    if (keepBottom) {
      sc.scrollTop = sc.scrollHeight;
      sc._pinnedTop = sc.scrollTop;
    }
  };
  box.addEventListener("input", () => {
    drafts.set(key, box.value);
    fit();
    if (!key.startsWith("new/") || !keepFresh(key.slice(4), box.value, origin(key.slice(4)).at?.id)) return;
    main.querySelector("[data-drop]").hidden = !sprouts[key.slice(4)];
    draw(); // its line in the list comes or goes
  });
  box.addEventListener("fit", fit);
  requestAnimationFrame(fit);
  return box;
}

const sending = new Set(); // keys of the boxes whose words are on their way: a form drawn again meanwhile must not send them twice

/** What was sent leaves the box, and what was written on while it was on its way stays. Not before a syllable begun meanwhile is done. */
function clearSent(key, box, raw) {
  const now = () => main.querySelector(`[data-key="${CSS.escape(key)}"]`) || box; // the one on the screen by now
  const clear = () => {
    // A box that is gone from the page no longer says what is written: another one may have been written in since.
    const at = main.querySelector(`[data-key="${CSS.escape(key)}"]`) || (box?.isConnected ? box : null), had = at ? at.value : drafts.get(key) || "";
    const rest = had.startsWith(raw) ? had.slice(raw.length).trimStart() : had.trim() === raw.trim() ? "" : had;
    if (at && at.value !== rest) at.value = rest;
    if (rest && !key.startsWith("new/")) drafts.set(key, rest); else drafts.delete(key);
    at?.dispatchEvent(new Event("fit"));
  };
  if (composingIn(now())) return calm(now()).then(clear);
  clear();
  return Promise.resolve();
}

/** A text box with its button. `work` gets the text; the draft is dropped only once it was saved. */
function writeForm({ key, placeholder, label, work, rows = 2, cancel, after, css = "reply", to, before, empty, told, quick, pasteFiles, reviewFiles }) { // told: the id of what is said about sending
  const box = textBox(key, placeholder, rows, to);
  if (pasteFiles) box.addEventListener("paste", (e) => pasteImages(e, pasteFiles));
  if (reviewFiles) box.addEventListener("paste", (e) => pasteReviewImages(e, key));
  if (told) box.setAttribute("aria-describedby", told);
  const go = h("button", { class: "btn primary", type: "submit" }, label);
  const form = h("form", { class: css, onsubmit: (e) => {
    e.preventDefault();
    e.currentTarget.write(e.currentTarget);
  } }, before, box, reviewFiles && h("div", { "data-review-tray": "" }, reviewTray(key)), h("div", { class: "buttons" }, reviewFiles && h("button", { type: "button", class: "btn icon attach", "aria-label": "파일 첨부", onclick: () => pickReviewFiles(key) }, "+"), go, cancel));
  // Kept on the form, for a form that stays on the screen takes over what the one drawn after it would do.
  form.write = (at) => {
    const box = at.querySelector("textarea"), go = at.querySelector("[type=submit]"), raw = box.value, text = raw.trim();
    if (!text) { box.focus(); empty?.(); return; }
    if (go.disabled || sending.has(key)) return;
    sending.add(key);
    send(go, () => work(text, raw).catch((err) => { sending.delete(key); if (err.told) refusals.set(key, err.message); throw err; }),
      (out) => { clearSent(key, box, raw).then(() => sending.delete(key)); if (after) after(out); }, quick);
  };
  box.addEventListener("keydown", (e) => { // Enter that only confirms a Korean syllable must not send. WebKit can give it after the syllable is done, with only the code 229 to tell
    if (e.key !== "Enter" || e.shiftKey || e.isComposing || e.keyCode === 229 || !enterSends()) return;
    e.preventDefault();
    form.requestSubmit();
  });
  return form;
}

/* ---------- files that go with what is said ---------- */

const MOST_BYTES = 20 * 1024 * 1024, MOST_FILES = 5; // the server holds to these too
const uploads = new Map(); // conversation -> the files on their way to it, each { file }
const reviewDrafts = new Map(); // form key -> local files, never the ordinary conversation tray
// form key -> the submission that may be asked once more. Kept in this page's memory only: a reload or a copied tab names its own.
const reviewAttempts = new Map();
/** Give up a submission of this page's own. The server keeps a file that was sent after all: only unsent ones can be taken back. */
function dropReviewAttempt(key) {
  const it = reviewAttempts.get(key);
  reviewAttempts.delete(key);
  if (it) api(`review-discard/${it.batch}`, {}).catch(() => {}); // what is left expires by itself
}
function clearReviewDraft(key) {
  for (const item of reviewDrafts.get(key) || []) if (item.url) URL.revokeObjectURL(item.url);
  reviewDrafts.delete(key);
}
function addReviewFiles(key, files) {
  if (sending.has(key)) return toast("보내기를 마친 뒤에 첨부해 주세요.");
  const old = reviewDrafts.get(key) || [];
  if (old.length + files.length > MOST_FILES) return toast(`한 번에 ${MOST_FILES}개까지 첨부할 수 있어요.`);
  const bad = files.find((f) => !f.size || f.size > MOST_BYTES);
  if (bad) return toast(bad.size ? `‘${bad.name}’ 파일은 20MB를 넘어 올릴 수 없어요.` : `‘${bad.name}’ 파일은 비어 있어요.`);
  reviewDrafts.set(key, [...old, ...files.map((file) => ({ file, url: file.type.startsWith("image/") ? URL.createObjectURL(file) : null }))]);
  updateReviewTray(key);
}
function updateReviewTray(key) {
  document.querySelectorAll(`textarea[data-key="${CSS.escape(key)}"]`).forEach((box) => box.form?.querySelector("[data-review-tray]")?.replaceChildren(...[reviewTray(key)].filter(Boolean)));
}
function pickReviewFiles(key) {
  picker?.remove();
  picker = h("input", { type: "file", id: "picker", multiple: true, hidden: true, onchange: (e) => { const files = [...e.target.files]; e.target.remove(); if (opened.has(key)) addReviewFiles(key, files); } });
  document.body.append(picker); picker.click();
}
function pasteReviewImages(e, key) {
  const data = e.clipboardData, box = e.currentTarget;
  if (!data || document.activeElement !== box || box.disabled || box.readOnly) return;
  const items = [...(data.items || [])].filter((item) => item.kind === "file" && item.type.toLowerCase().startsWith("image/"));
  const files = items.length ? items.map((item) => item.getAsFile()).filter(Boolean) : [...(data.files || [])].filter((file) => file.type.toLowerCase().startsWith("image/"));
  const ext = { "image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp" };
  const named = files.map((file, i) => file.name ? file : new File([file], `붙여넣은 이미지 ${i + 1}.${ext[file.type.toLowerCase()] || "bin"}`, { type: file.type, lastModified: file.lastModified }));
  if (files.length) setTimeout(() => { if (box.isConnected && document.activeElement === box && opened.has(key)) addReviewFiles(key, named); }, 0);
}
function reviewTray(key) {
  const items = reviewDrafts.get(key) || [];
  if (!items.length) return null;
  const card = (item) => {
    const file = item.file, remove = h("button", { type: "button", class: "tray-remove", "aria-label": `‘${file.name}’ 빼기`, onclick: () => { if (sending.has(key)) return; if (item.url) URL.revokeObjectURL(item.url); reviewDrafts.set(key, (reviewDrafts.get(key) || []).filter((x) => x !== item)); updateReviewTray(key); } }, "×");
    const meta = h("div", { class: "file-meta" }, h("span", { class: "file-name", title: file.name }, file.name), h("span", { class: "file-sub dim" }, bytes(file.size)));
    return item.url
      ? h("li", { class: "file-card is-image tray-card" }, h("div", { class: "tray-media" }, h("img", { class: "still tray-still", src: item.url, alt: "" }), remove), h("div", { class: "file-foot" }, meta))
      : h("li", { class: "file-card is-file tray-card" }, h("div", { class: "file-row" }, fileIcon(file.name), meta, remove));
  };
  return h("div", { class: "tray" }, h("ul", { "aria-label": "검수에 첨부할 파일" }, items.map(card)), h("p", { class: "dim" }, "보내면 이 작업의 담당 비서가 읽을 수 있어요."));
}
/** A file of a review's submission. It waits apart from the conversation's files until the button's request is saved. */
async function uploadReview(review, file) {
  const headers = { "Content-Type": "application/octet-stream", "X-File-Name": encodeURIComponent(file.name), "X-Review-Draft": encodeURIComponent(JSON.stringify(review)) };
  const r = await fetch("/api/review-upload", { method: "POST", headers, body: file });
  if (r.status === 401) return toLogin();
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(data.message || (r.status === 413 ? "파일이 너무 커서 받지 않았어요." : "올리지 못했어요.")), { told: true, status: r.status });
  if (data.picture) await makeThumbnail(data.slot, file, `/api/review-thumb/${review[4]}/${data.slot}`);
  return data;
}
/** Pressing again is the same submission, under the same name, only while turn, card, words and chosen files are all as they were and the server
 * has not refused it: then what arrived is not uploaded again, and what was saved without an answer is not saved twice. Anything else is a new one. */
async function sendReview(t, action, key, text) {
  const items = reviewDrafts.get(key) || [], card = action === "return" ? t.review_card || "" : "";
  if (!items.length) { // no file: the button asks as it always did
    dropReviewAttempt(key);
    return act(t, action, { text, card });
  }
  let it = reviewAttempts.get(key);
  if (it && !(it.turn === t.turn && it.card === card && it.text === text && it.items.length === items.length && it.items.every((x, i) => x === items[i]))) {
    dropReviewAttempt(key);
    it = null;
  }
  if (!it) reviewAttempts.set(key, it = { batch: newOnce(), turn: t.turn, card, text, items: [...items], staged: [] });
  try {
    for (const [slot, item] of it.items.entries()) {
      if (it.staged[slot] === undefined) it.staged[slot] = (await uploadReview([Number(t.id.slice(2)), t.turn, action, card, it.batch, slot], item.file)).slot;
    }
    it.asked = true; // from here until an answer, whether it was saved is not known
    const out = await api(`review-submit/${t.id}`, { action, turn: t.turn, text, card, batch: it.batch, files: it.staged });
    reviewAttempts.delete(key);
    clearReviewDraft(key);
    return out;
  } catch (err) {
    if (err.status >= 400 && err.status < 500) dropReviewAttempt(key); // refused: nothing of it was saved
    throw err;
  }
}
function reviewCancel(key, cancel) {
  cancel.addEventListener("click", (e) => {
    if (sending.has(key)) { e.stopImmediatePropagation(); toast("보내기를 마친 뒤에 취소해 주세요."); return; }
    dropReviewAttempt(key);
    clearReviewDraft(key);
  }, true);
  return cancel;
}
const bytes = (n) => (n < 1024 ? `${n}B` : n < 1024 * 1024 ? `${Math.round(n / 1024)}KB` : `${(n / 1024 / 1024).toFixed(1)}MB`);
let picker = null; // outside main, so that a redraw while the file chooser is open does not lose what is chosen
/** Use only the files in this paste event; leave the browser's text paste untouched. */
function pasteImages(e, id) {
  const box = e.currentTarget, data = e.clipboardData;
  if (!data || document.activeElement !== box || box.readOnly || box.disabled || route().key !== `chat/${id}` || current?.chat?.id !== id) return;
  const items = [...(data.items || [])].filter((item) => item.kind === "file" && item.type.toLowerCase().startsWith("image/"));
  const files = (items.length ? items.map((item) => item.getAsFile()).filter(Boolean) : [...(data.files || [])].filter((file) => file.type.toLowerCase().startsWith("image/")));
  if (!files.length) return;
  if (sending.has(`say/${id}`)) { toast("보내기를 마친 뒤에 첨부해 주세요."); return; }
  const ext = { "image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp" };
  const named = files.map((file, i) => file.name ? file : new File([file], `붙여넣은 이미지 ${i + 1}.${ext[file.type.toLowerCase()] || "bin"}`, { type: file.type, lastModified: file.lastModified }));
  // Let the native text paste finish before drawing the upload tray.
  setTimeout(() => {
    if (box.isConnected && document.activeElement === box && !box.readOnly && !box.disabled && route().key === `chat/${id}` && current?.chat?.id === id && !sending.has(`say/${id}`)) addFiles(id, named);
  }, 0);
}
function pickFiles(id) {
  picker?.remove();
  picker = h("input", { type: "file", id: "picker", multiple: true, hidden: true, onchange: (e) => { const files = [...e.target.files]; e.target.remove(); addFiles(id, files); } });
  document.body.append(picker);
  picker.click();
}
async function upload(id, file) {
  const r = await fetch(`/api/upload/${id}`, { method: "POST", headers: { "Content-Type": "application/octet-stream", "X-File-Name": encodeURIComponent(file.name) }, body: file });
  if (r.status === 401) return toLogin();
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(data.message || (r.status === 413 ? "파일이 너무 커서 받지 않았어요." : "올리지 못했어요.")), { told: true });
  if (data.picture) await makeThumbnail(data.id, file);
  return data;
}
const THUMB_SIDE = 400, THUMB_BYTES = 64 * 1024; // the server holds to these too
const THUMB_STEPS = [[THUMB_SIDE, 0.7], [THUMB_SIDE, 0.5], [320, 0.5], [240, 0.45], [180, 0.4]];
async function decodeImage(file) {
  if (typeof createImageBitmap === "function") {
    try {
      const bitmap = await createImageBitmap(file);
      return { source: bitmap, width: bitmap.width, height: bitmap.height, close: () => bitmap.close() };
    } catch { /* fall through to Image element */ }
  }
  const url = URL.createObjectURL(file);
  try {
    const img = await new Promise((resolve, reject) => {
      const el = new Image();
      el.onload = () => resolve(el);
      el.onerror = () => reject(new Error("decode failed"));
      el.src = url;
    });
    return { source: img, width: img.naturalWidth, height: img.naturalHeight, close: () => URL.revokeObjectURL(url) };
  } catch (err) {
    URL.revokeObjectURL(url);
    throw err;
  }
}
/** A small picture of what was just uploaded, made here so that the conversation need not fetch the original. Without one there is a fallback card. */
async function makeThumbnail(id, file, url = `/api/thumb/${id}`) {
  let decoded = null;
  try {
    decoded = await decodeImage(file);
    if (!decoded.width || !decoded.height) return false;
    const canvas = h("canvas"), paint = canvas.getContext("2d");
    if (!paint) return false;
    let small = null, lastSide = 0;
    for (const [limit, quality] of THUMB_STEPS) {
      const fit = Math.min(1, limit / Math.max(decoded.width, decoded.height));
      const width = Math.max(1, Math.round(decoded.width * fit)), height = Math.max(1, Math.round(decoded.height * fit));
      if (limit !== lastSide) {
        canvas.width = width;
        canvas.height = height;
        paint.fillStyle = "#fff"; // what was see-through
        paint.fillRect(0, 0, width, height);
        paint.drawImage(decoded.source, 0, 0, width, height);
        lastSide = limit;
      }
      const blob = await new Promise((done) => canvas.toBlob(done, "image/jpeg", quality));
      if (blob && blob.size > 0 && blob.size <= THUMB_BYTES) { small = blob; break; }
    }
    if (!small) return false;
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "image/jpeg" }, body: small });
    if (r.status === 401) { toLogin(); return false; }
    return r.ok;
  } catch {
    return false;
  } finally {
    decoded?.close();
  }
}
/** One after another, each shown as on its way until the screen has it as waiting to be sent. */
async function addFiles(id, files) {
  const staged = current?.chat?.id === id ? current.staged?.length || 0 : 0;
  if (staged + (uploads.get(id)?.length || 0) + files.length > MOST_FILES) return toast(`한 번에 ${MOST_FILES}개까지 첨부할 수 있어요.`);
  const bad = files.find((f) => !f.size || f.size > MOST_BYTES);
  if (bad) return toast(bad.size ? `‘${bad.name}’ 파일은 20MB를 넘어 올릴 수 없어요.` : `‘${bad.name}’ 파일은 비어 있어요.`);
  const mine = files.map((file) => ({ file }));
  uploads.set(id, [...(uploads.get(id) || []), ...mine]);
  draw(true);
  for (const item of mine) {
    try {
      await upload(id, item.file);
    } catch (err) {
      toast(err.told ? `‘${item.file.name}’: ${err.message}` : `‘${item.file.name}’ 파일을 올리지 못했어요. 다시 골라 주세요.`);
    }
    await refresh(true);
    uploads.set(id, uploads.get(id).filter((x) => x !== item));
    draw(true);
  }
}
/** Safe file-type badge and inline SVG glyph: no external assets, and non-still images stay icon cards. */
function fileBadge(name, picture = false) {
  const ext = (String(name || "").match(/\.([A-Za-z0-9]{1,8})$/)?.[1] || "").toLowerCase();
  if (picture || ["png", "jpg", "jpeg", "gif", "webp", "svg", "heic", "avif", "bmp", "ico"].includes(ext)) return { kind: "image", label: (ext || "IMG").toUpperCase() };
  if (ext === "pdf") return { kind: "pdf", label: "PDF" };
  if (["txt", "md", "markdown", "log", "csv", "tsv", "rtf", "doc", "docx"].includes(ext)) return { kind: "doc", label: ext === "markdown" ? "MD" : ext.toUpperCase() };
  if (["json", "py", "js", "ts", "jsx", "tsx", "html", "htm", "css", "xml", "yml", "yaml", "sql", "sh", "toml", "ini", "c", "h", "cpp", "go", "rs", "java"].includes(ext)) return { kind: "code", label: ext.toUpperCase() };
  if (["zip", "tar", "gz", "tgz", "7z", "rar", "bz2", "xz"].includes(ext)) return { kind: "archive", label: ext.toUpperCase() };
  return { kind: "other", label: ext ? ext.slice(0, 4).toUpperCase() : "FILE" };
}
function fileGlyph(kind) {
  const make = (tag, props) => { const el = document.createElementNS("http://www.w3.org/2000/svg", tag); for (const [k, v] of Object.entries(props)) el.setAttribute(k, v); return el; };
  const svg = make("svg", { viewBox: "0 0 24 24", width: 20, height: 20, fill: "none", stroke: "currentColor", "stroke-width": 1.8, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" });
  if (kind === "image") {
    svg.append(make("rect", { x: 3, y: 4, width: 18, height: 16, rx: 2.5 }), make("circle", { cx: 9, cy: 9.5, r: 1.5 }), make("path", { d: "M21 16l-5-5-7 7" }));
  } else if (kind === "code") {
    svg.append(make("path", { d: "M8 8l-4 4 4 4" }), make("path", { d: "M16 8l4 4-4 4" }), make("path", { d: "M13.5 5.5l-3 13" }));
  } else if (kind === "archive") {
    svg.append(make("rect", { x: 3, y: 5, width: 18, height: 14, rx: 2 }), make("path", { d: "M3 9.5h18" }), make("path", { d: "M10 13.5h4" }));
  } else if (kind === "doc" || kind === "pdf") {
    svg.append(make("path", { d: "M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z" }), make("path", { d: "M14 3v5h5" }), make("path", { d: "M8.5 13h7" }), make("path", { d: "M8.5 16.5h5" }));
  } else {
    svg.append(make("path", { d: "M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z" }), make("path", { d: "M14 3v5h5" }));
  }
  return svg;
}
const fileIcon = (name, picture = false) => {
  const { kind, label } = fileBadge(name, picture);
  return h("span", { class: `file-icon kind-${kind}`, "aria-hidden": "true" }, fileGlyph(kind), h("span", { class: "file-ext" }, label));
};
const thumbFallback = () => h("span", { class: "thumb-fallback" }, fileGlyph("image"), h("span", {}, "미리보기"));
/** What waits beside the box to be sent, and who will be able to read it. */
function tray(c, staged, coming) {
  if (!staged.length && !coming.length) return null;
  const stagedItem = (f) => {
    const warn = (f.for !== c.who || f.changed) && h("p", { class: "file-warn warn" }, "담당 비서나 그 연결이 바뀌었어요. 빼고 다시 올려 주세요");
    const dropBtn = h("button", { type: "button", class: "tray-remove", "aria-label": `‘${f.name}’ 빼기`, onclick: (e) => send(e.currentTarget, () => api(`unstage/${f.id}`, {}), () => forget(f.id)) }, "×");
    if (f.picture) {
      const box = f.thumb ? h("span", { class: "still tray-still", "data-thumb": f.id, "data-name": f.name }) : h("span", { class: "still tray-still is-fallback" }, thumbFallback());
      return h("li", { class: `file-card is-image tray-card ${f.thumb ? "" : "is-fallback"}` },
        h("div", { class: "tray-media" }, box, dropBtn),
        h("div", { class: "file-foot" }, h("div", { class: "file-meta" }, h("span", { class: "file-name", title: f.name }, f.name), h("span", { class: "file-sub dim" }, bytes(f.size)))),
        warn);
    }
    const { label } = fileBadge(f.name, false);
    return h("li", { class: "file-card is-file tray-card" },
      h("div", { class: "file-row" }, fileIcon(f.name, false),
        h("div", { class: "file-meta" }, h("span", { class: "file-name", title: f.name }, f.name), h("span", { class: "file-sub dim" }, `${label} · ${bytes(f.size)}`)),
        dropBtn),
      warn);
  };
  return h("div", { class: "tray" }, h("ul", { "aria-label": "보낼 파일" },
    staged.map(stagedItem),
    coming.map((x) => h("li", { class: "file-card is-file tray-card is-coming" },
      h("div", { class: "file-row" }, fileIcon(x.file.name, false),
        h("div", { class: "file-meta" }, h("span", { class: "file-name", title: x.file.name }, x.file.name), h("span", { class: "file-sub dim", role: "status" }, "올리는 중…")))))),
    h("p", { class: "dim" }, `보내면 ${c.who}만 읽을 수 있어요. 함께 보낼 말을 적어 주세요.`));
}
/** A file on a message: a compact thumbnail card when it is a safe still picture, or an icon card with name and size.
 * Only bounded thumbnails load automatically. */
function fileItem(f) {
  if (f.deleted || f.locked) forget(f.id);
  if (f.locked) return h("li", { class: "file-card gone" }, h("span", { class: "warn" }, "서버가 첨부 기록을 확인하지 못해 지금은 열 수 없어요"));
  if (f.deleted) return h("li", { class: "file-card gone" }, h("span", { class: "dim" }, `삭제한 파일 · ${moment(f.deleted)}`),
    f.unfinished && [h("span", { class: "warn" }, "삭제를 다 마치지 못했어요"),
      h("button", { type: "button", class: "link", onclick: (e) => send(e.currentTarget, () => api(`delete/${f.id}`, {}), () => toast("파일을 삭제했어요.")) }, "다시 삭제")]);
  const href = `/files/${f.id}`;
  const again = (f.again || []).filter((n) => !f.suspended?.includes(n));
  const menuBtn = h("button", { type: "button", class: "file-more", "data-file-menu": f.id, "aria-haspopup": "dialog", "aria-label": `‘${f.name}’ 파일 메뉴`, title: "파일 메뉴", onclick: () => fileMenu(f) }, "⋯");
  const warns = [
    again.length > 0 && h("p", { class: "file-warn warn" }, `${again.join(", ")}: 연결이 바뀌어 다시 공유해야 읽어요`),
    f.suspended && h("p", { class: "file-warn warn" }, `${f.suspended.join(", ")}: 공유 보류 중 · 같은 등록이 다시 유효해지면 읽을 수 있어요`),
  ];
  if (f.picture) {
    const thumb = f.thumb ? h("span", { class: "still", "data-thumb": f.id, "data-name": f.name }) : h("span", { class: "still is-fallback" }, thumbFallback());
    return h("li", { class: `file-card is-image ${f.thumb ? "" : "is-fallback"}` },
      h("button", { type: "button", class: "file-thumb", "aria-label": `‘${f.name}’ 크게 보기`, onclick: () => showPicture(f) }, thumb),
      h("div", { class: "file-foot" },
        h("div", { class: "file-meta" }, h("a", { class: "file-name", href, download: f.name, title: f.name }, f.name), h("span", { class: "file-sub dim" }, bytes(f.size))),
        menuBtn),
      warns);
  }
  const { label } = fileBadge(f.name, false);
  return h("li", { class: "file-card is-file" },
    h("div", { class: "file-row" }, fileIcon(f.name, false),
      h("div", { class: "file-meta" }, h("a", { class: "file-name", href, download: f.name, title: f.name }, f.name), h("span", { class: "file-sub dim" }, `${label} · ${bytes(f.size)}`)),
      menuBtn),
    warns);
}
// A picture is fetched once and its bytes stay in this page's memory under a blob: address, so a redraw asks the server nothing. Nothing of it
// goes to the browser's disk, and leaving for the login screen, a reload or a closed tab drops them all.
const smalls = new Map(), larges = new Map(), failedThumbs = new Set(), SMALLS = 100, LARGES = 3; // file -> { url: the address once it is here, coming: for it }
function drop(map, id) {
  const held = map.get(id);
  if (held?.url) {
    if (dialog.querySelector(`img[src="${held.url}"]`)) { dialog.close(); dialog.replaceChildren(); } // not left in a box that is shut
    URL.revokeObjectURL(held.url);
  }
  map.delete(id);
}
function forget(id) { drop(smalls, id); drop(larges, id); failedThumbs.delete(id); }
/** The one held for that file, or a new one on its way. Without it (gone, not allowed, no line) nothing is kept and url stays null. */
function hold(map, most, id, src) {
  let held = map.get(id);
  map.delete(id);
  if (!held) {
    held = { url: null };
    held.coming = fetch(src, { redirect: "manual" }).then(async (r) => {
      if (!r.ok) throw new Error();
      const url = URL.createObjectURL(await r.blob());
      if (map.get(id) === held) held.url = url; else URL.revokeObjectURL(url); // given up meanwhile
      return held.url;
    }).catch(() => { if (map.get(id) === held) map.delete(id); return null; });
  }
  map.set(id, held);
  if (map.size > most) drop(map, map.keys().next().value);
  return held;
}
const drawnAs = (url, alt, onerror = null) => h("img", { src: url, alt, onerror });
function showThumbFallback(at) {
  at.dataset.thumbState = "failed";
  at.classList.add("is-fallback");
  at.closest(".file-card")?.classList.add("is-fallback");
  at.replaceChildren(thumbFallback());
}
function mountThumb(at, id, url, name) {
  at.dataset.thumbState = "loaded";
  at.classList.remove("is-fallback");
  at.replaceChildren(drawnAs(url, name, () => { failedThumbs.add(id); drop(smalls, id); showThumbFallback(at); }));
}
/** A small picture is fetched when the room left for it comes near the screen, not before. */
const near = new IntersectionObserver((seen) => {
  for (const { isIntersecting, target: at } of seen) {
    if (!isIntersecting) continue;
    near.unobserve(at);
    const { id, name } = { id: at.dataset.thumb, name: at.dataset.name };
    hold(smalls, SMALLS, id, `/files/${id}/thumb`).coming.then((url) => {
      if (url) mountThumb(at, id, url, name);
      else { failedThumbs.add(id); showThumbFallback(at); }
    });
  }
}, { rootMargin: "200px" });
/** After the screen is in the page. What the last answer no longer lists left no room, so it is not put back. */
function hangPictures() {
  near.disconnect();
  for (const at of main.querySelectorAll("[data-thumb]")) {
    if (at.dataset.thumbState === "loaded" || at.dataset.thumbState === "failed") continue;
    const id = at.dataset.thumb, url = smalls.get(id)?.url;
    if (url) mountThumb(at, id, url, at.dataset.name);
    else if (failedThumbs.has(id)) showThumbFallback(at);
    else near.observe(at);
  }
}
addEventListener("online", () => { failedThumbs.clear(); });
let menuReturn = null; // file id whose menu trigger should recover focus when fileMenu closes without chaining
function fileMenu(f) {
  const again = (f.again || []).filter((n) => !f.suspended?.includes(n));
  const readersLabel = f.readers.length ? `읽는 비서: ${f.readers.join(", ")}` : "읽는 비서 없음";
  const shareHint = [readersLabel, again.length && `${again.join(", ")} 다시 공유 필요`, f.suspended?.length && `${f.suspended.join(", ")} 보류 중`].filter(Boolean).join(" · ");
  if (dialog.open) dialog.close();
  menuReturn = f.id;
  dialog.className = "file-menu-dialog";
  const items = h("div", { class: "file-menu-items", role: "menu", "aria-labelledby": "dialog-title" },
    f.picture && h("button", { type: "button", role: "menuitem", onclick: () => { menuReturn = null; showPicture(f); } },
      h("b", {}, "크게 보기"), h("small", {}, "원본 그림을 열어요.")),
    h("a", { class: "menu-item", role: "menuitem", href: `/files/${f.id}`, download: f.name, onclick: () => dialog.close() },
      h("b", {}, "내려받기"), h("small", {}, "이 파일을 기기에 저장해요.")),
    h("button", { type: "button", role: "menuitem", class: "readers", onclick: () => { menuReturn = null; shareDialog(f); menuReturn = f.id; } },
      h("b", {}, "읽는 비서"), h("small", {}, shareHint)),
    h("button", { type: "button", role: "menuitem", class: "danger", onclick: () => { menuReturn = null; deleteDialog(f); menuReturn = f.id; } },
      h("b", {}, "삭제"), h("small", {}, "서버에서 원본을 지워요.")));
  const wrap = h("div", { class: "menu file-menu" }, h("h2", { id: "dialog-title" }, f.name), h("p", { class: "dim" }, bytes(f.size)), items, button("닫기", () => dialog.close()));
  wrap.addEventListener("keydown", (e) => {
    if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(e.key)) return;
    const spots = [...wrap.querySelectorAll('[role="menuitem"], .btn')];
    const at = spots.indexOf(document.activeElement);
    if (at < 0 || !spots.length) return;
    e.preventDefault();
    const next = e.key === "Home" ? 0 : e.key === "End" ? spots.length - 1 : (at + (e.key === "ArrowUp" ? -1 : 1) + spots.length) % spots.length;
    spots[next].focus();
  });
  dialog.replaceChildren(wrap);
  dialog.showModal();
}
async function showPicture(f) {
  const href = `/files/${f.id}/preview`;
  if (larges.get(f.id)?.url) { // held since it was last looked at: shown again only if the server still lets this session have it
    const still = await fetch(href, { method: "HEAD", redirect: "manual" }).catch(() => null);
    if (!still?.ok) { forget(f.id); toast("지금은 볼 수 없는 파일이에요."); return refresh(true); }
  }
  const held = hold(larges, LARGES, f.id, href), url = held.url || await held.coming;
  if (!url) { toast("지금은 볼 수 없는 파일이에요."); return refresh(true); }
  if (dialog.open) dialog.close();
  dialog.className = "picture";
  dialog.replaceChildren(h("form", { onsubmit: (e) => e.preventDefault() }, h("h2", { id: "dialog-title" }, f.name), drawnAs(url, f.name),
    h("div", { class: "buttons end" }, h("a", { class: "btn", href: `/files/${f.id}`, download: f.name }, "내려받기"), button("닫기", () => dialog.close(), "primary"))));
  dialog.showModal();
}
addEventListener("pageshow", (e) => { // brought back whole by "back": what was held is not taken for what may be seen now
  if (!e.persisted) return;
  clearAnswers();
  chatScroll.clear();
  syncNavFromHistory();
  for (const id of [...smalls.keys(), ...larges.keys()]) forget(id);
  drawn = "";
  refresh();
});
addEventListener("pagehide", () => {
  saveViewPlace();
});
/** For good, and said so before it is done, with what it does not reach. */
function deleteDialog(f) {
  openDialog("이 파일을 삭제할까요?", "삭제", [h("p", { class: "goal" }, f.name),
    h("p", {}, "서버에서 원본을 지우고, 이 메시지에는 ‘삭제한 파일’ 표시만 남겨요. 되돌릴 수 없어요."),
    h("p", { class: "dim" }, "비서가 이미 읽은 내용, 이미 내려받았거나 브라우저에 남은 사본은 회수할 수 없어요. 전에 만든 암호화 백업에는 남아 있을 수 있어요."),
    h("p", { class: "dim" }, "메시지에 적은 글은 그대로 남아요.")],
    () => api(`delete/${f.id}`, {}).catch((err) => { dialog.close(); throw err; }), // what did not finish is said on the message, not under this
    () => toast("파일을 삭제했어요."), "취소");
}
/** Only the user says who reads a file, one file at a time. */
function shareDialog(f) {
  const names = [...new Set([...state.assistants, ...f.readers])].filter((n) => !f.suspended?.includes(n));
  const revoke = (f.again || []).map((n) => {
    const box = h("input", { type: "checkbox", name: "withdraw", value: n });
    return h("label", {}, box, h("span", {}, `${n}의 모든 등록에서 공유 철회`));
  });
  openDialog("이 파일을 읽을 비서", "저장", [h("p", { class: "goal" }, f.name),
    names.length > 0 && h("fieldset", { class: "field" }, h("legend", {}, "고른 비서만 이름과 내용을 볼 수 있어요"), h("div", { class: "choices" }, names.map((n) =>
      h("label", {}, h("input", { type: "checkbox", name: "reader", value: n, checked: f.readers.includes(n) }), h("span", {}, n))))),
    revoke.length > 0 && h("fieldset", { class: "field" }, h("legend", {}, "지금 읽을 수 없는 등록에 남은 공유"), h("div", { class: "choices" }, revoke)),
    h("p", { class: "dim" }, "이미 읽어 간 내용은 되돌릴 수 없어요.")], async () => {
    const withdrawn = new Set([...dialog.querySelectorAll("input[name=withdraw]:checked")].map((box) => box.value));
    const changed = [...dialog.querySelectorAll("input[name=reader]")].filter((box) => box.checked !== f.readers.includes(box.value));
    if (changed.some((box) => withdrawn.has(box.value))) throw Object.assign(new Error("같은 비서에게 공유와 철회를 함께 선택할 수 없어요."), { told: true });
    for (const who of withdrawn) await api(`share/${f.id}`, { who, on: false });
    for (const box of changed) await api(`share/${f.id}`, { who: box.value, on: box.checked });
  }, () => toast("읽는 비서를 정했어요."));
}

/** Links that each turn into their own text box, one at a time, and stay that way over a refresh. forms: [key, label, options of writeForm] */
function linksOr(...forms) {
  const zone = h("div", { class: "asides" });
  const fill = (focus) => {
    const f = forms.find(([key]) => opened.has(key));
    const close = () => { opened.delete(f[0]); fill(); draw(true); };
    zone.replaceChildren(...(f ? [writeForm({ key: f[0], ...f[2], cancel: button("취소", close), after: (out) => { opened.delete(f[0]); if (f[2].after) f[2].after(out); } })]
      : forms.map(([key, label]) => h("button", { class: "link", type: "button", onclick: () => { opened.add(key); fill(true); } }, label))));
    if (focus) zone.querySelector("textarea").focus();
  };
  fill();
  return zone;
}

/** Buttons that turn into a text box for one of them, and stay that way over a refresh. */
function buttonsOr(key, form, ...buttons) {
  const zone = h("div", {});
  const fill = (focus) => {
    zone.replaceChildren(opened.has(key)
      ? form(button("취소", () => { opened.delete(key); fill(); draw(true); }))
      : h("div", { class: "buttons" }, buttons.map((b) => (b === "open" ? null : b instanceof Function ? b(() => { opened.add(key); fill(true); }) : b))));
    if (focus) zone.querySelector("textarea")?.focus();
  };
  fill();
  return zone;
}

/* ---------- what a task looks like in one line ---------- */

/** The one state a task is in for the user. What the assistant is up to within it (not taken yet, late) is a detail, said in words. */
const PHASE = { input: ["입력 필요", "mine"], review: ["검수 대기", "mine"], late: ["진행 중", "bad"], doing: ["진행 중", "on"], done: ["완료", "ok"], cancelled: ["완료 · 그만둠", ""] };
const needsMe = (t) => t.state === "open" && ((["review", "failed"].includes(t.view) && !t.review_talk) || t.to_decide > 0 || t.to_answer > 0);
/** What waits for the user rests while an assistant owes an answer about it. Only a way to show it: the task stays in its state, which heldAs names. Late work is late first. */
const talks = (t) => t.state === "open" && !needsMe(t) && t.view !== "stalled" && Boolean(t.review_talk || t.talking || t.asked_back);
/** The user is to look at the result, but the card for it ended when they talked on. Nothing can be pressed until there is a new card. */
const cardOver = (t) => t.state === "open" && ["review", "failed"].includes(t.view) && t.review_card === null;
const heldAs = (t) => PHASE[t.review_talk ? "review" : "input"][0];
const phase = (t) => talks(t) ? ["이야기 중", ""] : t.tracking && !needsMe(t) ? ["추적 중", t.view === "stalled" ? "bad" : "on"] : PHASE[t.state !== "open" ? t.view : t.to_decide || t.to_answer ? "input" : ["review", "failed"].includes(t.view) ? "review" : t.view === "stalled" ? "late" : "doing"];
const badge = (t) => h("span", { class: `badge ${phase(t)[1]}` }, phase(t)[0]);
/** An assistant's question whether a result may be told without review waits for the user's button. The task stays in its state. */
const asksMe = (t) => t.state === "open" && Boolean(t.report_consent?.asked);
/** What the user does now, as a verb: for a button that leads there. */
const verb = (t) => (t.to_decide ? "고르기" : t.to_answer ? "답하기" : t.view === "failed" ? "정하기" : "확인하기");
/** The same in one sentence, also when it is nothing. Not for a result: its card and buttons say it, and the sentence would be the same for every one. */
function todo(t) {
  if (t.state !== "open") return "할 일이 없어요. 끝난 작업이에요";
  if (!needsMe(t) && cardOver(t)) return `${t.review_talk.length ? "비서의 답을 기다려요" : "이야기를 이어 가는 중이에요"}. 앞선 ${t.view === "failed" ? "요청" : "검수 요청"}은 답 없이 끝났고 결과는 그대로예요`;
  if (!needsMe(t) && t.talking) return "비서의 답을 기다려요. 지금 골라도 돼요";
  if (asksMe(t)) return "검수 없이 보고해도 되는지 정해 주세요";
  if (!needsMe(t)) return t.view !== "stalled" || t.requester !== "user" || ownWork(t) ? "지금 할 일은 없어요"
    : state.assistants.includes(t.holder) ? "기다려도 되고, 소식을 물어봐도 돼요" : "비서 연결이 끊겼어요. 다른 비서에게 맡길 수 있어요";
  const input = [t.to_decide && `${t.to_decide}개를 고르고`, t.to_answer && `질문 ${t.to_answer}개에 답해`].filter(Boolean);
  if (input.length) return `${input.join(" ").replace(/고르고$/, "골라")} 주세요`;
  return t.view === "failed" ? "비서가 끝내지 못했어요. 어떻게 할지 정해 주세요" : "";
}
/** What is wanted or comes next, in a few words. */
function next(t) {
  if (needsMe(t)) return todo(t) || `${moment(t.result_at)}에 결과를 냈어요`;
  if (t.state !== "open") return `${moment(t.closed_at)}에 ${t.view === "cancelled" ? "그만뒀어요" : "완료했어요"}`;
  if (t.view === "stalled") return `소식이 늦어요 · ${why(t)}`;
  if (talks(t)) return `${heldAs(t)} · ${t.review_talk?.length === 0 && !t.talking && !t.asked_back ? "이야기 중이에요" : "비서의 답을 기다려요"}`;
  return t.view === "sent" ? "비서가 아직 받지 않았어요" : t.next_check ? `${moment(t.next_check)}까지 알려주기로 함` : "비서가 진행하고 있어요";
}

/** What a task is for, where its title is too short to tell: what the assistant put down as finished when it took it, or else what was asked. */
const aim = (t) => { const text = (t.aim || t.goal || "").trim(); return text !== t.title.trim() && text; };
const aimLine = (t) => aim(t) && h("span", { class: "aim" }, h("span", { class: "label" }, t.aim ? "목표" : "맡긴 말"), " ", aim(t));

function why(t) { // why it is stuck, in the user's words
  if (t.stalled === "아직 받지 않음") return `맡긴 지 ${span(t.handed_at)}이 지났는데 아직 받지 않았어요`;
  if (t.stalled === "다음 확인 시각이 지남") return `${moment(t.next_check)}까지 알려준다고 했는데 ${span(t.next_check) === "방금" ? "막" : span(t.next_check)} 지났어요`;
  return "맡은 비서가 연결을 끊었어요. 다른 비서에게 맡겨 주세요";
}
/** What the program put down for a decision that was asked for is said in the user's words. */
const ASKED = "사용자에게 정해 달라고 함: ";
const noted = (text) => (text?.startsWith(ASKED) ? `골라 달라고 했어요: ${text.slice(ASKED.length)}` : text);
function pace(t) {
  const last = t.moved_at ? `마지막 기록 ${ago(t.moved_at)}` : "아직 기록 없음";
  const late = t.postponed > 0 && h("span", { class: "warn" }, `약속 시각을 ${t.postponed}번 미룸`);
  return h("div", { class: "pace" }, h("span", {}, last), t.view === "doing" && t.next_check && h("span", {}, `${moment(t.next_check)}까지 알려주기로 함`), late, (t.asked_back > 0 || t.talking > 0) && h("span", {}, t.asked_back ? "물어본 말에 답을 기다림" : "이야기에 답을 기다림"));
}

/* ---------- actions on tasks ---------- */

const act = (t, action, more = {}) => api(`tasks/${t.id}`, { action, turn: t.turn, ...more });

const WAITS = ["open", "asking"]; // a decision nobody made yet
const asked = (d) => h("div", { class: "resting" }, h("p", {}, "물어본 말에 비서가 답하면 다시 고를 수 있어요."),
  h("button", { class: "link", type: "button", onclick: (e) => send(e.currentTarget, async () => { for (const m of d.asking) await api(`dismiss/${m}`, {}); }) }, "답을 기다리지 않고 고르기"));

/** The user went on talking about the task: its cards rest until the assistant has replied, and can be used all the same. */
const still = (d) => `still/${d.id}/${d.talk?.at(-1)}`;
const talking = (d) => h("div", { class: "resting" }, h("p", {}, "이야기 중 · 비서가 답하면 다시 고를 수 있어요"), h("div", { class: "asides" },
  h("button", { class: "link", type: "button", onclick: () => { opened.add(still(d)); draw(true); jump(d.id); } }, "그래도 지금 고르기"),
  h("button", { class: "link", type: "button", onclick: (e) => send(e.currentTarget, async () => { for (const m of d.talk) await api(`dismiss/${m}`, {}); }, () => toast("답을 기다리지 않기로 했어요.")) }, "답을 기다리지 않기")));
const returnKey = (t) => `return/${t.review_card || t.id}`;
/** The card of a result ended: the result, the task and its holder are as they were. A new card comes from the assistant, or from here. */
const renew = (t) => h("button", { class: "link", type: "button", onclick: (e) => { // it is drawn only after the answer, and at the end of what was said
  let made = false;
  send(e.currentTarget, () => act(t, "review_again"), () => { made = true; toast("새 카드를 만들었어요."); }).then(() => made && jump(`R-${t.id}`));
} }, t.view === "failed" ? "새 카드로 정하기" : "새 카드로 검수하기");
const overBox = (t) => {
  opened.delete(`return/${t.id}`); // the next card starts with its own buttons
  return h("div", { class: "resting" }, h("p", {}, "새 메시지를 보내서 이 요청은 답 없이 끝났어요. 수락하거나 그만둔 것이 아니고, 결과와 작업은 그대로예요."),
  h("p", { class: "dim" }, "아직 필요하면 비서가 새 카드로 다시 물어요."), h("div", { class: "asides" }, renew(t)));
};
const wordLink = (id, message) => h("a", { class: "more", href: chatHash(id, message), onclick: (e) => { if (!e.metaKey && !e.ctrlKey && !e.shiftKey) { e.preventDefault(); leadTo({ chat: id, message }); } } }, "그때 한 말 ›");
/** They may have been said in another conversation than the one the work is in by now. */
const wordsAt = ({ chat: id = current?.chat?.id, message }) => message && id && [" · ", wordLink(id, message)];
/** Why this card is here once more, and the way to the one before it. */
const cameAfter = (x) => x.came_after && h("p", { class: "dim" }, "앞선 요청이 답 없이 끝나서 새로 물었어요", wordsAt(x.came_after));
/** What was asked and never answered: it stays open until a new card is answered or the assistant takes it back. */
const unresolvedLine = (t) => {
  if (t.state !== "open" || !t.unresolved?.length) return false;
  const line = (label, list, note) => list.length > 0 && [h("p", {}, h("span", { class: "label" }, label), " ", list.map((x) => `‘${x.title}’${x.kind === "permission" && x.status !== "denied" ? " (권한)" : ""}`).join(", ")), h("p", { class: "dim" }, note)];
  return h("div", { class: "unresolved" }, line("답을 받지 못한 것", t.unresolved.filter((x) => x.status !== "denied"), "답이나 승인으로 치지 않아요. 비서가 새로 묻거나 거둘 때까지 남아 있어요."),
    line("허용하지 않은 것", t.unresolved.filter((x) => x.status === "denied"), "비서가 실행하지 않았다고 남길 때까지 남아 있어요."));
};
/** What the button of a permission does, as the card says it. Kept apart from what an assistant recommends. */
const EFFECT = { grant: "허용", deny: "허용하지 않음" };
const effectMark = (effect) => effect && h("small", { class: `effect ${effect}` }, EFFECT[effect]);
const NO_EFFECT = "허용 여부 구분 없음";
/** Said after a choice wherever it is about to be made or was just made: what the choice does, for a permission. */
const does = (d, choice) => (d.permission ? ` (${EFFECT[d.effects?.[d.options.indexOf(choice)]] || NO_EFFECT})` : "");
/** Choosing, on what this screen shows. Where unanswered words may be about this decision or another one, the user says which. */
async function decide(d, choice) {
  if (d.unsure && !d.talk) await new Promise((go, stay) => {
    const closed = () => { if (dialog.open) return; dialog.removeEventListener("close", closed); stay({ stayed: true }); };
    openDialog("지금 정할까요?", "이대로 정하기", [h("p", {}, "비서가 아직 답하지 않은 말이 있어요. 이 결정 이야기였다면 답을 기다려 주세요."), h("p", { class: "goal" }, `${d.title}: ${choice}${does(d, choice)}`)], async () => {}, go);
    dialog.addEventListener("close", closed);
  });
  // effect: what this screen showed beside the button, so that a card is not pressed without it
  return api(`decide/${d.id}`, { choice, effect: d.effects?.[d.options.indexOf(choice)], seen: d.upto, despite: [...(d.talk || []), ...(d.unsure || [])] });
}

/** One decision: to be made, resting while the assistant answers what was asked back, or what became of it. */
function decisionBox(d, t = null) { // t: in a conversation, the task it belongs to
  const top = [ofTask(t), h("h3", {}, d.title), prose(d.reason, "dim", "p")], to = `talk/${d.task}`, own = d.choice !== null && !d.options.includes(d.choice);
  const mark = (o) => effectMark(d.effects?.[d.options.indexOf(o)]), unsaid = d.permission && !d.effects && h("p", { class: "dim noeffect" }, `${NO_EFFECT}: 이 카드는 무엇을 골라도 권한 근거가 아니에요.`);
  const list = (names) => [h("ul", { class: "options" }, names.map((o) => h("li", { class: `option ${o === d.choice ? "chosen" : ""}` }, h("span", {}, o), mark(o), o === d.choice && h("small", {}, "✓ 정함")))), unsaid];
  if (d.status === "asking") return h("div", { class: "decide rests" }, top, list(d.options), asked(d));
  if (d.talk && !opened.has(still(d))) return h("div", { class: "decide rests" }, top, list(d.options), talking(d));
  if (d.status === "open") {
    top.push(cameAfter(d));
    if (d.talk || d.talked) top.push(h("p", { class: "dim" }, d.talk ? "아직 답을 기다리는 말이 있어요." : "이 카드 뒤에 대화가 더 있었어요."));
    const choose = (choice) => (e) => send(e.currentTarget, () => decide(d, choice), () => toast(`‘${choice}’${does(d, choice)} 쪽으로 정하고 비서에게 전했어요.`));
    const ask = (label, placeholder, button) => [`ask/${d.id}`, label, { placeholder, label: button, to, work: (text) => api(`ask/${d.id}`, { text }), after: () => toast("물어봤어요. 답이 올 때까지 이 결정은 멈춰 둘게요.") }];
    return h("div", { class: "decide" }, top,
      h("div", { class: "options" }, d.options.map((o) => h("button", { class: `option ${o === d.advice ? "advised" : ""}`, type: "button", onclick: choose(o) },
        h("span", {}, o), mark(o), o === d.advice && h("small", { class: "advice" }, "추천")))),
      unsaid,
      d.permission && h("p", { class: "dim" }, "글로 쓴 말은 결정이 되지 않아요. 비서에게 전해지고, 답을 받은 뒤 버튼으로 정해요."),
      d.permission ? linksOr(ask("직접 쓰기 · 물어보기", "직접 쓰거나 물어볼 말", "보내기"))
        : linksOr([`decide/${d.id}`, "직접 쓰기", { placeholder: "직접 정하기", label: "이렇게 정하기", to, work: (choice) => decide(d, choice), after: () => toast("정하고 비서에게 전했어요.") }],
          ask("고르기 전에 물어보기", "이 결정에 대해 물어볼 말", "물어보기")));
  }
  const over = d.status === "expired", gone = over || d.status === "withdrawn" || d.status === "replaced";
  const line = [h("b", {}, d.title), h("span", {}, d.status === "made" ? `✓ ${d.choice}${d.permission ? ` · ${EFFECT[d.effect] || NO_EFFECT}` : ""}` : d.status === "ended" ? "정하지 않고 끝남" : d.status === "replaced" ? "새 카드로 바뀜" : over ? "답 없이 끝남" : "비서가 거둠")];
  return pastCard(`made/${d.id}`, line, gone ? "gone" : "", ofTask(t), prose(d.reason, "dim", "p"), list([...d.options, own && d.choice].filter(Boolean)),
    d.status === "ended" && h("p", { class: "dim" }, "정하지 않고 끝난 일이에요."),
    over && h("p", { class: "dim" }, "새 메시지를 보내서 답 없이 끝났어요. 고르거나 승인한 것이 아니에요. 아직 필요하면 비서가 새 카드로 다시 물어요."),
    gone && !over && labelled(d.status === "replaced" ? "비서가 새 카드로 바꿨어요: " : "비서가 거뒀어요: ", d.why),
    d.status === "replaced" && h("button", { class: "link", type: "button", onclick: () => jump(d.replaced_by) }, "새 카드로 가기"));
}
/** What was settled takes one line in the conversation, and is whole behind it. */
const pastCard = (key, line, css, ...content) => h("details", { class: `decide made ${css}`, open: opened.has(key), ontoggle: (e) => (e.currentTarget.open ? opened.add(key) : opened.delete(key)) }, h("summary", {}, line), h("div", { class: "whole" }, content));
function jump(id) {
  const card = $(`ask-${id}`);
  card?.scrollIntoView({ block: "center" });
  card?.focus({ preventScroll: true });
}
/** The task a card in a conversation is about. There can be several, so each card says so. */
const ofTask = (t) => t && h("p", { class: "of-task" }, h("button", { class: "link", type: "button", onclick: () => openTask(t.id) }, t.title), talks(t) ? h("span", { class: "badge" }, heldAs(t)) : badge(t)); // a card that rests says so itself

/** All that a task still needs decided, as one set. */
const decisionSet = (decisions) => decisions.length > 0 && h("div", { class: "set" }, decisions.length > 1 && h("p", { class: "label" }, `함께 정할 것 ${decisions.length}`), decisions.map((d) => decisionBox(d)));

/** A question and the place to answer it. Asking back leaves it open. t: in a conversation, the task it is about. */
const questionCard = (q, t, to) => h("div", { class: "decide", id: `ask-${q.id}`, tabIndex: -1 }, t ? ofTask(t) : h("p", { class: "of-task" }, h("span", { class: "label" }, "질문"), h("span", { class: "badge mine" }, "입력 필요")), prose(q.text, "asks", "h3"), cameAfter(q), questionBox(q, to));
/** One the assistant took back, or that ended without an answer: a line, with the question as it was asked and why behind it. */
const goneQuestion = (q, t) => pastCard(`gone/${q.id}`, [h("b", {}, q.about), h("span", {}, q.status === "expired" ? "답 없이 끝남" : "비서가 거둠")], "gone", ofTask(t), prose(q.text),
  q.status === "expired" ? h("p", { class: "dim" }, "새 메시지를 보내서 답 없이 끝났어요. 아직 필요하면 비서가 새 카드로 다시 물어요.") : labelled("비서가 질문을 거뒀어요: ", q.why));
/** A question the user already answered: collapsed to its first line and the chosen answer; no buttons, nothing to answer again. */
const answeredQuestion = (q, t) => {
  const title = String(q.text || "").split("\n").find((l) => l.trim()) || "질문";
  return pastCard(`done/${q.id}`, [h("b", {}, title), h("span", {}, `${q.permission && !q.effect ? `${NO_EFFECT} · ` : ""}${q.answer ? `답: ${q.answer}` : "답함"}`)], "answered", ofTask(t), prose(q.text, "asks"),
    q.answer ? labelled("답: ", q.answer) : h("p", { class: "dim" }, "답한 내용이 기록되지 않았어요."),
    q.permission && !q.effect && h("p", { class: "dim noeffect" }, `${NO_EFFECT}: 이 답은 권한 근거가 아니에요.`));
};
function questionBox(q, to) {
  const key = `answer/${q.id}`, asking = q.asking && h("p", { class: "dim" }, "되물은 말에 답을 기다리고 있어요. 지금 답해도 돼요.");
  const ask = (label, placeholder, button) => linksOr([`ask/${q.id}`, label, { placeholder, label: button, to, work: (text) => api(`ask/${q.id}`, { text }), after: () => toast(
    // outside a conversation a question that was asked back about is not shown until the assistant replies
    location.hash.startsWith("#chat/") ? "물어봤어요. 질문은 그대로 남아 있어요." : "물어봤어요. 질문은 남아 있고, 비서가 답하면 이 화면에 다시 보여요. 그동안은 대화에서 볼 수 있어요.") }]);
  // a permission waits for the reply to what was asked back, as a decision does
  if (q.permission && q.asking) return h("div", { class: "question" }, asked({ asking: q.asked_back }));
  if (q.permission) return h("div", { class: "question" },
    h("div", { class: "options" }, Object.entries(EFFECT).map(([effect, name]) => h("button", { class: "option", type: "button",
      onclick: (e) => send(e.currentTarget, () => api(`answer/${q.id}`, { effect, card: true, seen: q.upto }), () => toast(`‘${name}’으로 답하고 ${q.by}에게 전했어요.`)) }, h("span", {}, name)))),
    q.elsewhere && h("p", { class: "dim elsewhere" }, "이 질문 뒤에 이 작업의 다른 대화에서 비서가 한 말이 있어요", " · ", h("a", { class: "more", href: chatHash(q.elsewhere.chat, q.elsewhere.message) }, "보기 ›")),
    h("p", { class: "dim" }, "글로 쓴 말은 답이 되지 않아요. 비서에게 전해지고, 버튼을 누를 때까지 질문은 남아요."),
    ask("직접 쓰기 · 물어보기", "직접 쓰거나 물어볼 말", "보내기"));
  return h("div", { class: "question" }, asking,
    writeForm({ key, css: "reply inline", rows: 1, placeholder: "이 질문에 답하기", label: "답하기", to, work: (text) => api(`answer/${q.id}`, { text, card: true }), after: () => toast(`${q.by}에게 답했어요.`) }),
    ask("답하기 전에 물어보기", "이 질문에 대해 물어볼 말", "물어보기"));
}

const attestedReport = "비서가 보고한 결과예요. 갈피에서 외부 사실을 확인하거나 사용자가 수락한 기록은 없어요.";
function scopeNote(c) {
  if (c?.v !== 1) return null;
  const outside = c.outside === "awaiting_approval" ? "별도 승인을 기다리는 일은 이번 결과에 포함되지 않아요."
    : c.outside === "excluded" ? "별도 작업은 이번 결과에 포함되지 않아요." : "";
  return [
    c.scope === "external" && h("p", { class: "dim" }, "외부 실행 결과는 비서가 보고한 내용이에요. 갈피에서 확인하지 않았어요."),
    outside && h("p", { class: "dim" }, outside),
    c.findings?.length > 0 && h("div", { class: "check findings" }, h("h3", {}, "조사 결과 (확인한 과거 사실)"),
      h("ul", {}, c.findings.map((x) => h("li", {}, x)))),
    c.pending.length > 0 && h("div", { class: "check" }, h("h3", {}, c.status === "failed" ? "실패 후 남은 일" : "남은 일"),
      h("ul", {}, c.pending.map((x) => h("li", {}, x)))),
    c.follow_turn && link("후속 작업 " + c.follow_up, taskHash(c.follow_up)),
  ];
}

/** A result to look at: only what is wanted of the user. The result, its evidence and what was agreed are never on the closed card, however
    short; they are all behind one line, as written. Where the assistant named nothing to check, one sentence says where to look. */
function resultBody(t, decisions, inChat = false) { // in a conversation the decisions have their own cards
  const failed = t.view === "failed", open = decisions.filter((d) => d.status === "open" && !d.talk).length;
  const line = open ? `먼저 고를 것이 ${open}개 있어요` : decisions.length ? "비서가 답하면 마저 골라 주세요"
    : t.check.length || t.accept_if ? null : failed ? "이유는 자세히 보기에 있어요" : "비서가 확인할 것을 적지 않았어요";
  const facts = t.evidence.map(evidenceItem);
  return [line && h("p", { class: `wanted ${open ? "choose" : ""}` }, line), !inChat && decisionSet(decisions), scopeNote(t.contract),
    t.check.length > 0 && h("div", { class: "check" }, h("h3", {}, "확인할 것"), h("ol", {}, t.check.map((c) => h("li", {}, prose(c, "", "span"))))),
    t.accept_if && h("div", { class: "check" }, h("h3", {}, "수락 기준"), prose(t.accept_if, "", "p")),
    fold(`${inChat ? "in-chat" : "result"}/${t.id}/${t.turn}`, "자세히 보기", h("div", { class: "evidence" }, h("h3", {}, failed ? "이유" : "결과"), prose(t.summary, "said", "p"),
      h("h3", {}, "근거"), facts.length ? h("ul", {}, facts) : h("p", { class: "none" }, "비서가 근거를 남기지 않았어요"),
      t.agreed && [h("h3", {}, "맡을 때 적은 완료 기준"), prose(t.agreed, "said", "p")]))];
}

/** Ending a task ends that task only. What is still on the branch's list is said as recorded: nothing about what comes next is guessed.
    at: the branch as the screen got it. A step that follows this very task ends with it and is not counted. */
function stepsLeft(t, at) {
  const rows = (at?.steps?.steps || []).filter((x) => !["done", "dropped"].includes(x.status)
    && !(x.automatic && x.owned_tasks[0] === t.id) && !(x.derived && x.task === t.id)).sort((a, b) => a.sequence - b.sequence);
  if (!rows.length) return null;
  const state = (x) => (x.awaits ? "내 확인 대기" : x.status === "doing" ? (recordedOnly(x, at.tasks) ? RECORDED : x.begun === false ? "맡음 · 시작 기록 없음" : "진행 중")
    : x.derived !== false && x.task_now?.result === "cancelled" ? closedAs(x.task_now) : STEP[x.status][0]);
  const held = (o) => (o.state !== "open" && o.closed_as ? closedAs(o) : o.state !== "open" || needsMe(o) || talks(o) || ["review", "failed"].includes(o.view) ? phase(o)[0]
    : o.view === "stalled" ? o.stalled : o.view === "sent" ? "아직 받지 않음" : "맡음");
  const item = (x) => {
    const linked = [...new Set([...x.owned_tasks, x.task].filter(Boolean))], others = linked.filter((id) => id !== t.id).map((id) => at.tasks[id]).filter(Boolean);
    return h("li", {}, h("span", { class: "label" }, `${x.sequence}번째 · ${state(x)}`), h("span", {}, x.text),
      x.evidence && h("small", {}, `기록: ${x.evidence}`),
      others.length ? others.map((o) => h("small", {}, link(o.title, taskHash(o.id)), ` · 담당 ${o.worker} · ${held(o)}`))
        : h("small", {}, linked.length ? "연결된 작업은 이 작업이에요" : "연결된 작업 없음"));
  };
  const list = (some) => h("ul", {}, some.map(item));
  return h("section", { class: "steps-left", "aria-label": "이 대화의 남은 걸음" },
    h("p", { class: "steps-left-head" }, `${t.state === "open" ? "끝내는 것은 이 작업뿐이에요" : "끝난 것은 이 작업이에요"}. 이 대화에 남은 걸음 ${rows.length}개`),
    at.purpose?.text && h("p", { class: "dim" }, `지향점: ${at.purpose.text}`),
    list(rows.slice(0, 3)), rows.length > 3 && fold(`steps-left/${t.id}`, `나머지 걸음 ${rows.length - 3}개`, list(rows.slice(3))),
    h("p", { class: "dim" }, "걸음은 진행 기록이에요. 이 작업을 끝내도 다음 작업이나 실행 허가가 생기지 않아요."));
}

function resultActions(t, decisions) {
  if (cardOver(t)) return overBox(t);
  const failed = t.view === "failed", key = returnKey(t);
  return [t.review_pending && h("p", { class: "dim pending-words" }, `이 결과에 대해 남긴 말에 아직 답이 없어요.${failed ? "" : " 수락하려면 한 번 더 확인해요."}`), buttonsOr(key,
    (cancel) => writeForm({ key, placeholder: failed ? "어떻게 다시 할까요?" : "무엇을 고치면 좋을까요?", label: failed ? "다시 맡기기" : "고쳐 달라고 하기", cancel: reviewCancel(key, cancel), reviewFiles: Boolean(t.chat),
      to: `talk/${t.id}`, work: (text) => sendReview(t, "return", key, text), after: () => { opened.delete(key); toast(failed ? "다시 맡겼어요. 비서가 이어서 진행해요." : "고쳐 달라고 했어요. 비서가 이어서 진행해요."); } }),
    !failed && h("button", { class: "btn primary", type: "button", disabled: decisions.length > 0, onclick: (e) => accept(e.currentTarget, t) }, "수락하고 끝내기"),
    (open) => button(failed ? "다시 맡기기" : "고쳐 달라고 하기", open, failed ? "primary" : ""),
    ...(failed ? extras(t).map(([label, , go]) => button(label, go)) : []))];
}

/** What was accepted can still be sent back, whenever: the same task goes on. Not what the user stopped. */
function againBox(t) {
  const key = againKey(t);
  if (!t.again) return null;
  if (!state.assistants.includes(t.worker)) return h("p", { class: "dim" }, "담당 비서의 연결이 끊겨 다시 고쳐 달라고 할 수 없어요.");
  return buttonsOr(key, (cancel) => h("div", {}, writeForm({ key, placeholder: "무엇을 고치면 좋을까요?", label: "고쳐 달라고 하기", cancel: reviewCancel(key, cancel), reviewFiles: Boolean(t.chat), to: `talk/${t.id}`,
    work: (text) => sendReview(t, "reopen", key, text), after: () => { opened.delete(key); toast("고쳐 달라고 했어요. 비서가 이 작업을 이어서 진행해요."); } }),
    h("p", { class: "dim" }, "새로운 일이면 대화에서 따로 맡겨 주세요.")), (open) => button("다시 고쳐 달라고 하기", open));
}
const againKey = (t) => `again/${t.id}/${t.turn}`;

/* Consent to be told of a withdrawn result instead of reviewing it. Only a server that keeps such a consent says report_consent (version 1);
   with one that does not, the screen is as it was. The assistant may ask for it; only the buttons here give it or take it back. */
const SCOPES = { same: ["이 결과 그대로", "아래 결과와 근거를 바꾸지 않고 알려요."], evidence: ["같은 결론에 근거만 더해서", "결과 요약은 그대로이고, 아래 근거를 남긴 채 확인한 근거를 덧붙일 수 있어요."] }; // what can be given here
const GRANTED = { same: SCOPES.same[0], evidence: SCOPES.evidence[0], any: "내용이 달라져도 되는 넓은 범위 (전에 허용한 것)" }; // what can be in force: the last one only to be seen and taken back
const consentResult = (r) => h("div", { class: "evidence" }, h("h3", {}, "결과"), prose(r.summary, "said", "p"), h("h3", {}, "근거"), h("ul", {}, r.evidence.map(evidenceItem)));
function consentBox(t) {
  const c = t.report_consent;
  if (!c || c.v !== 1 || t.state !== "open") return null; // a version this page does not know: nothing to press
  const g = c.granted, offered = (c.scopes || []).filter((s) => Object.hasOwn(SCOPES, s));
  const box = (css, title, ...more) => h("section", { class: `consent ${css}`, id: `ask-P-${t.id}`, tabIndex: -1, "aria-label": `‘${t.title}’ 검수 없이 보고받기 동의` }, h("h3", {}, title), more);
  if (g) return box("given", "검수 없이 보고받기에 동의했어요",
    h("p", {}, `범위: ${GRANTED[g.scope] || "이 화면이 모르는 범위"} · ${moment(g.at)}`),
    h("p", { class: "dim" }, "조건에 맞는 보고가 오면 검수 없이 끝나요. 내가 수락한 것으로 치지 않아요."),
    fold(`consent/${t.id}/${g.id}`, "동의한 결과 보기", consentResult(c.result)),
    h("div", { class: "buttons" }, button("동의 취소", (e) => send(e.currentTarget, () => act(t, "cancel_report", { consent: g.id }), () => toast("동의를 취소했어요.")))));
  if (!offered.length) return null;
  const no = () => button("검수로 받을게요", (e) => send(e.currentTarget, () => act(t, "decline_report", { basis: c.basis, card: c.asked?.card || "" }), () => toast("검수로 받겠다고 알렸어요.")), "small");
  return box("", "검수 없이 보고로 받을 수 있어요",
    c.lapsed && h("p", { class: "warn" }, `전에 한 동의는 풀렸어요. ${c.lapsed.why}`),
    c.asked && h("div", { class: "request" }, h("b", {}, `${josa(t.worker, "이", "가")} 요청했어요`), prose(c.asked.text, "said", "p"), h("p", { class: "dim" }, "요청일 뿐이에요. 아직 동의한 것이 아니에요."), h("div", { class: "buttons" }, no())),
    c.asked_over && h("p", { class: "dim" }, "비서가 보낸 동의 요청은 답 없이 끝났어요. 동의하거나 거절한 것이 아니에요", wordsAt(c.asked_over)),
    h("p", { class: "dim" }, "이 결과에 대한 동의는 여기서 직접 선택해요. 작업 전체의 검수 조건은 따로 바꿀 수 있어요."),
    h("div", { class: "buttons" }, button("검수 없이 받을 범위 고르기", () => consentDialog(t, offered))));
}
/** What is agreed to is what this dialog shows: it sends back the basis and the last words it was drawn from, and the server refuses when either is stale. */
function consentDialog(t, offered) {
  const c = t.report_consent;
  openDialog("검수 없이 보고로 받을까요?", "이 범위로 동의하기", [
    h("p", {}, `‘${t.title}’에서 비서가 검수 요청을 거둔 아래 결과에 대한 동의예요.`),
    consentResult(c.result),
    h("fieldset", { class: "field" }, h("legend", {}, "어디까지 동의할까요?"), h("div", { class: "scopes" }, offered.map((s, i) => // none is picked beforehand, also when there is one
      h("label", {}, h("input", { type: "radio", name: "scope", value: s, required: true, "data-focus": i === 0 }), h("span", {}, h("b", {}, SCOPES[s][0]), h("small", {}, SCOPES[s][1])))))),
    h("ul", { class: "terms" }, [
      "내가 수락한 것으로 치지 않아요. 이 결과에 한 번만 쓰여요.",
      "결과 내용이 달라지거나 비서가 새 결과를 내면 이 동의는 쓸 수 없어요. 작업 전체의 검수 조건은 따로 바꿀 수 있어요.",
      "이 작업에 대해 말하거나, 작업의 대화에서 어느 일인지 표시 없이 말하면 동의가 풀려요. 다른 작업으로 표시한 말은 괜찮아요.",
      "확인하지 못했거나 실패한 결과, 정하거나 답할 것이 남은 작업은 이렇게 끝나지 않아요.",
    ].map((x) => h("li", {}, x))),
  ], () => settle(t, "consent_report", { scope: dialog.querySelector("input[name=scope]:checked").value, basis: c.basis, seen: c.seen, card: c.asked?.card || "" }),
    () => toast("동의했어요. 조건에 맞는 보고는 검수 없이 끝나요."), "동의하지 않기");
}

/** A result in the conversation the task belongs to: to be reviewed there, or what the user said to it. Its text is behind a line, like on every card. */
const VERDICT = { superseded: "다른 작업으로 대체했어요", accepted: "✓ 수락했어요", returned: "고쳐 달라고 했어요", cancelled: "그만두기로 했어요", moved: "다시 맡겼어요", withdrawn: "비서가 검수 요청을 거둠" }; // `expired` beside it: the card ended without an answer, which a page from before reads as withdrawn
function resultCard(r, data) {
  const t = data.tasks[r.task];
  // An ended or withdrawn failed card uses its task page for stopping.
  const toTask = (x) => x.view === "failed" && cardOver(x) && link("작업 화면 열기", taskHash(x.id));
  if (r.live) return h("div", { class: "decide", id: `ask-R-${t.id}`, tabIndex: -1 }, ofTask(t), cameAfter(r), resultBody(t, data.decisions.filter((d) => d.task === t.id && WAITS.includes(d.status)), true),
    t.chat === data.chat.id && stepsLeft(t, data),
    resultActions(t, data.decisions.filter((d) => d.task === t.id && WAITS.includes(d.status))), toTask(t));
  const last = data.results.findLast((x) => x.task === r.task) === r;
  const past = pastCard(`past/${r.task}/${r.turn}${r.expired ? `/${r.after}` : ""}`, [h("b", {}, t.title), h("span", { class: r.verdict === "accepted" && !r.again ? "went-well" : "" }, r.again ? "수락한 뒤 다시 고쳐 달라고 했어요" : r.expired ? "답 없이 끝남" : VERDICT[r.verdict] || (r.failed ? "끝내지 못함" : "끝난 작업이에요"))], r.verdict === "withdrawn" ? "gone" : "",
    ofTask(t), scopeNote(r.contract), r.replacement && link("대체 작업 보기", taskHash(r.replacement)), r.why && (r.expired ? h("p", { class: "dim" }, r.why) : labelled("비서가 검수 요청을 거두고 이어서 진행하기로 했어요: ", r.why)), h("div", { class: "evidence" }, prose(r.summary, "said", "p"), (r.again || r.said) && [h("h3", {}, "고쳐 달라고 한 것"), prose(r.again || r.said, "said", "p")],
      r.check.length > 0 && [h("h3", {}, "확인할 것"), h("ul", {}, r.check.map((c) => h("li", {}, prose(c, "", "span"))))], r.accept_if && [h("h3", {}, "수락 기준"), prose(r.accept_if, "", "p")],
      r.evidence.length > 0 && [h("h3", {}, "근거"), h("ul", {}, r.evidence.map(evidenceItem))]), last && t.chat === data.chat.id && againBox(t));
  if (last && cardOver(t)) return [past, h("div", { class: "decide rests", id: `ask-R-${t.id}`, tabIndex: -1 }, ofTask(t), overBox(t), toTask(t))];
  // Said once, under the task that ended last here: the list itself stays beside the conversation.
  const left = last && t.state !== "open" && own(data).done[0]?.id === t.id && stepsLeft(t, data);
  const consent = consentOn(r, data) && consentBox(t);
  return consent || left ? [past, consent, left].filter(Boolean) : past;
}
/** Is this the card the consent is about: the last result of its task, taken back. */
const consentOn = (r, data) => r.verdict === "withdrawn" && !r.expired && data.tasks[r.task].report_consent?.result?.turn === r.turn && data.results.findLast((x) => x.task === r.task) === r;

const othersFor = (t) => state.assistants.filter((a) => a !== t.holder);
/** What is seldom wanted, or ends or moves the work. It is behind one button, on the task's own page and where it is late. [label, what comes of it, what to do] */
function extras(t) {
  if (ownWork(t)) return t.view === "stalled" ? [] : [["내가 맡긴 작업으로 바꾸기", "끝나기 전에 내가 결과를 확인해요", () => adoptDialog([t], true)]];
  if (t.state !== "open" || t.requester !== "user" || t.view === "review") return [];
  const stop = ["그만두기", "작업을 여기서 끝내요. 되돌릴 수 없어요", () => stopDialog(t)];
  if (t.view === "failed") return [stop];
  const others = othersFor(t);
  return [others.length > 0 && ["다른 비서에게 맡기기", "담당을 바꿔요", () => moveDialog(t, others)], t.view === "stalled" && ["완료로 표시", "이미 끝난 일이면 완료로 옮겨요", () => finishDialog(t)], stop].filter(Boolean);
}
/** The user says what kind of work it is; nothing is guessed. Not of what came out of a watch, and not while a result waits. */
const trackable = (t) => t.state === "open" && typeof t.tracking === "boolean" && t.holder === t.worker;
function track(t, tracking) {
  dialog.close();
  send({}, () => api(`track/${t.id}`, { turn: t.turn, tracking }), () => toast(tracking ? "추적으로 표시했어요. 지켜보기는 그대로 계속돼요." : "일반 작업으로 표시했어요."));
}
const TERM_ORIGIN = {
  user_button: "사용자 직접 설정",
  assistant_interpreted: "비서 해석",
  plan: "맡을 때 설정",
  legacy_snapshot: "이전 버전의 보류",
  default: "일반 작업 기본값",
};
const TERM_LABEL = { no_effect: "검수 조건 변경 없음", hold: "검수 필요", release: "검수 없이 보고", aside: "옆길(별도 언급)" };
const SCOPE_LABEL = { task: "작업 전체 유지", result: "이 결과 한정" };

function highlightSource(src) {
  const full = src.full_text ?? src.quote ?? "";
  const s = src.quote_start, e = src.quote_end;
  const chars = Array.from(full); // Offsets in the server receipt count Unicode code points.
  if (typeof s === "number" && typeof e === "number" && s >= 0 && e > s && e <= chars.length) {
    return [chars.slice(0, s).join(""), h("mark", {}, chars.slice(s, e).join("")), chars.slice(e).join("")];
  }
  return full;
}

function reviewTermsBox(t) {
  const rt = t.review_terms;
  if (!rt) return null;
  const open = t.state === "open" && t.requester === "user";
  const working = open && t.holder === t.worker && !t.tracking;
  const released = rt.state === "released";
  const reported = rt.state === "reported";
  const held = rt.state === "held";
  const history = rt.entries || [];
  const plain = !held && !released && !history.length && !rt.late_lookup;
  const result = rt.scope === "result";
  const undo = released && rt.origin === "assistant_interpreted";
  const label = reported ? "검수 없이 보고 완료" : held ? "검수 필요" : released ? "검수 없이 보고 가능" : rt.late_lookup ? "보고 조건" : "일반 작업";
  const pending = rt.pending_inputs?.length && working;
  const sentence = pending && !held ? "비서가 새 원문을 확인하고 있어요. 지금 하실 일은 없어요." : reported ? rt.reason : held
    ? (result ? "이번 결과는 내가 직접 확인해요." : "이 작업은 다시 열어도 내가 직접 확인해요.")
    : released
      ? (result ? "결론과 근거, 조사 사실이 모두 같은 이번 결과만 바로 보고할 수 있어요." : "같은 작업에서 결과가 바뀌어도 확인을 마치면 바로 보고할 수 있어요.")
      : rt.late_lookup ? "처음에 계약을 정하지 않은 외부 조회는 이 작업의 보고를 허용해야 바로 받을 수 있어요."
        : "확인을 마친 일반 작업은 바로 보고할 수 있어요.";
  const setTerm = (btn, body, msg) => send(btn, () => act(t, "review_term", { seen: rt.seen, basis: rt.basis, ...body }), () => toast(msg));
  const allow = () => button("검수 없이 보고 허용", (e) => setTerm(e.currentTarget, { term: "release", scope: "task" }, "이 작업은 검수 없이 보고할 수 있어요."));
  const lock = () => button(undo ? "되돌리기 (검수 유지)" : "검수 필요로 잠그기", (e) =>
    setTerm(e.currentTarget, { term: "hold", scope: "task", ...(undo ? { reverts: rt.event } : {}) }, "이 작업은 내가 직접 확인해요."));
  const terms = h("section", { class: `review-terms rt-${rt.state}`, "aria-label": `‘${t.title}’ 검수 조건` },
    h("div", { class: "rt-head" },
      h("h3", {}, pending && !held ? "비서 확인 중" : label),
      !plain && h("span", { class: `origin-badge orig-${rt.origin}` }, TERM_ORIGIN[rt.origin] || rt.origin)),
    h("p", { class: "rt-summary" }, sentence),
    rt.source && h("div", { class: "rt-source" },
      h("blockquote", {}, highlightSource(rt.source)),
      rt.source.message && link("근거 원문 보기", chatHash(rt.source.chat, rt.source.message, t.id))),
    working && !t.report_consent?.granted && h("div", { class: "buttons" },
      held || rt.late_lookup ? allow() : lock(), rt.late_lookup && lock()),
    (history.length > 0 || rt.alarm) && fold(`rt-log/${t.id}`, `검수 조건 기록 ${history.length}개`,
      h("p", { class: "dim" }, "서버는 원문과 지시 형식을 확인하며 말뜻은 판정하지 않아요. 자연어 오해 위험이 있으니 비서 해석이 다르면 검수로 되돌리세요."),
      h("p", { class: "dim" }, "검수 조건 해제로 결과별 보고 동의(report consent)나 외부 실행 권한이 생기지는 않아요."),
      h("ul", { class: "rt-list" }, history.map((e) => h("li", {},
        h("b", {}, `${TERM_LABEL[e.term] || e.term} (${SCOPE_LABEL[e.scope] || e.scope})`),
        " · ", h("span", { class: "dim" }, `${TERM_ORIGIN[e.origin] || e.origin} · ${moment(e.at)}`),
        e.aside_action && h("p", {}, e.aside_action),
        e.reason && h("p", {}, e.reason),
        e.alarm && h("p", { class: "warn" }, e.alarm),
        e.expired_by_resume && h("span", { class: "dim" }, " · 재개로 종료"),
        e.lapsed_why && h("p", { class: "dim" }, e.lapsed_why),
        e.source && h("div", { class: "rt-source" }, h("blockquote", {}, highlightSource(e.source)),
          e.source.message && link("원문", chatHash(e.source.chat, e.source.message, t.id))))))));
  const canStand = working && !t.unresolved?.length && !t.to_decide && !t.to_answer;
  const showPlain = plain && working;
  return [
    !plain && !t.report_consent?.granted && terms,
    (showPlain || canStand) && fold(`task-opts/${t.id}`, showPlain && canStand ? "검수 조건 · 지속 역할" : showPlain ? "검수 조건" : "지속 역할",
      h("div", { class: "task-opts" }, showPlain && terms,
        canStand && button("지속 역할로 바꾸기", () => toStandingDialog(t)))),
  ];
}

function toStandingDialog(t) {
  openDialog("지속 역할로 바꿀까요?", "지속 역할로 바꾸기", [
    h("p", {}, `‘${t.title}’ 유한 작업을 완료·수락 없이 닫고, 완료·검수·기한이 없는 별도 지속 역할로 옮겨요.`),
    h("p", { class: "dim" }, "미결 결정·질문·권한이나 열린 하위 작업이 남아 있으면 전환할 수 없어요."),
    h("label", { class: "field" }, h("span", {}, "지속 역할 이름"), h("input", { name: "title", value: t.title, required: true, maxlength: 200 })),
    h("label", { class: "field" }, h("span", {}, "계속 맡을 역할 설명"), h("textarea", { name: "role", rows: 3, required: true }, t.goal)),
  ], () => act(t, "to_standing", {
    title: dialog.querySelector("input[name=title]").value,
    text: dialog.querySelector("textarea[name=role]").value,
  }), () => toast("지속 역할로 바꿨어요."), "그대로 두기");
}

function endStandingDialog(s) {
  openDialog("지속 역할을 끝낼까요?", "지속 역할 끝내기", [
    h("p", {}, `‘${s.title}’ 지속 역할을 종료해요. 완료나 수락으로 기록되지 않아요.`),
    h("label", { class: "field" }, h("span", {}, "종료 이유"), h("input", { name: "reason", placeholder: "예: 더 이상 필요 없음", required: true, maxlength: 500 })),
  ], () => api(`standing/${s.id}`, { reason: dialog.querySelector("input[name=reason]").value }),
    () => toast("지속 역할을 끝냈어요."), "계속 유지");
}

function standingItem(s) {
  return h("li", { class: `standing-item ${s.active ? "" : "ended"}` },
    h("div", { class: "standing-head" },
      h("b", {}, s.title),
      h("span", { class: `origin-badge orig-${s.origin}` }, TERM_ORIGIN[s.origin] || s.origin),
      !s.active && h("span", { class: "badge" }, "종료됨")),
    h("p", { class: "said" }, s.role),
    h("p", { class: "dim" }, `${s.id} · ${s.who} · 완료·검수·기한 없음`,
      s.from_task && [" · ", link(`원래 작업 ${s.from_task}`, taskHash(s.from_task))],
      s.source && [" · ", link("근거 원문 보기", chatHash(s.source.chat, s.source.message))]),
    s.source && h("blockquote", {}, highlightSource(s.source)),
    !s.active && s.end_reason && h("p", { class: "dim" }, `종료 이유: ${s.end_reason}`),
    s.active && h("div", { class: "buttons" }, button("지속 역할 끝내기", () => endStandingDialog(s), "small")));
}

function standingBox(data) {
  const list = data.standing || [];
  if (!list.length) return null;
  const active = list.filter((x) => x.active), ended = list.filter((x) => !x.active);
  const key = `standing/${data.chat.id}`;
  return h("details", { class: "standing-box", id: "standing", open: opened.has(key) || active.length > 0, ontoggle: (e) => (e.currentTarget.open ? opened.add(key) : opened.delete(key)) },
    h("summary", {}, h("b", {}, "지속 역할"), h("span", { class: "dim" }, `유한 작업과 분리 · 완료/검수/기한 없음 · 활성 ${active.length}`)),
    h("div", { class: "standing-list" },
      active.length > 0 && h("ul", {}, active.map(standingItem)),
      ended.length > 0 && fold(`standing-ended/${data.chat.id}`, `종료된 지속 역할 ${ended.length}`, h("ul", {}, ended.map(standingItem)))));
}

function moreButton(t) {
  const items = [shiftable(t) && ["다른 대화로 옮기기", "앞으로의 소식이 보일 대화를 바꿔요", () => shiftDialog(t)],
    trackable(t) && (t.tracking ? ["일반 작업으로 표시", "끝나기 전에 갈래를 보관하면 먼저 물어봐요", () => track(t, false)] : ["추적으로 표시", "변화를 지켜보기만 하는 일이에요. 갈래를 보관할 때 묻지 않고, 지켜보기는 계속돼요", () => track(t, true)]),
    ...extras(t)].filter(Boolean);
  return items.length > 0 && h("button", { class: "btn icon", type: "button", "aria-label": `‘${t.title}’ 작업 더보기`, onclick: () => {
    if (dialog.open) dialog.close();
    dialog.className = "";
    dialog.replaceChildren(h("div", { class: "menu" }, h("h2", { id: "dialog-title" }, t.title), items.map(([label, what, go]) => h("button", { type: "button", onclick: go }, h("b", {}, label), h("small", {}, what))), button("닫기", () => dialog.close())));
    dialog.showModal();
  } }, "⋯");
}

/** Work an assistant gave itself: it would close without the user ever seeing the result. */
const ownWork = (t) => state.own.some((x) => x.id === t.id);

/** The one thing to do about work that is late. */
function stuckActions(t) {
  const gone = !state.assistants.includes(t.holder), others = othersFor(t);
  if (ownWork(t)) return [h("p", { class: "dim" }, `${josa(t.worker, "이", "가")} 스스로 등록한 작업이에요.`), h("div", { class: "buttons" }, button("내가 맡긴 작업으로 바꾸기", () => adoptDialog([t], true)))];
  if (t.requester !== "user") return h("p", { class: "dim" }, `${josa(t.requester, "이", "가")} 맡긴 작업이라 여기서는 볼 수만 있어요.`);
  return gone ? others.length > 0 && button("다른 비서에게 맡기기", () => moveDialog(t, others), "primary")
    : button("소식 묻기", (e) => send(e.currentTarget, () => act(t, "nudge"), () => toast(`${t.holder}에게 소식을 물었어요.`)), "primary");
}

/* ---------- my-turn navigation helper & collapsed diagnostics ---------- */

const card = (kind, ...content) => h("section", { class: `card ${kind}` }, content);

/** One line in secondary lists: what it is and its state, where it is, and what is wanted. */
const line = (who, title, where, end) => [avatar(who), h("span", { class: "row-text" }, h("strong", {}, title), h("small", {}, where)), end];
/** The conversation every branch comes from goes by the name of its assistant. */
const nameOf = (c) => (c?.base ? c.who : c?.title);
const place = (who, id) => {
  const c = chat(id);
  if (!c) return who;
  return `${c.base ? who : `${who} · ${c.title}`}${c.archived ? " (보관됨)" : ""}`;
};
const wanted = (text) => h("span", { class: "badge mine" }, `${text} ›`);

/** Independent real user actions (reply / decision / review / report consent) derived from `state`.
 * Deduplicates ONLY exact duplicates of the same action card; never merges distinct cards, decisions, questions, reviews or responsibilities. */
function myTurnItems(data = state) {
  if (!data) return [];
  const byKey = new Map();
  const put = (item) => {
    const prev = byKey.get(item.key);
    if (prev) {
      prev.dup += 1;
      if (item.at && (!prev.at || item.at < prev.at)) prev.at = item.at;
      return;
    }
    byKey.set(item.key, { ...item, dup: 1 });
  };

  for (const item of data.mine || []) {
    if (item.kind === "question") {
      const q = item.question;
      if (!q) continue;
      const where = item.chat ? place(q.by, item.chat) : q.by;
      const fallbackTitle = String(q.text || "").split("\n").find((l) => l.trim()) || "질문";
      const mainTitle = q.about && item.title && q.about !== item.title ? q.about : (item.title || q.about || fallbackTitle);
      const context = item.title && mainTitle !== item.title ? `${item.title} · ${where}` : where;
      put({
        key: `question:${q.id}`,
        kind: "question",
        permission: Boolean(q.permission),
        who: q.by,
        chat: item.chat || null,
        targetId: q.id,
        href: item.chat ? chatHash(item.chat, q.id) : q.ref?.startsWith("T-") ? taskHash(q.ref) : null,
        title: mainTitle,
        context,
        verb: q.permission ? "권한 답하기" : "답하기",
        at: item.at || q.at || "",
        standalone: !item.chat && !q.ref?.startsWith("T-") ? item : null,
      });
      continue;
    }
    const t = item.task;
    if (!t) continue;
    const where = t.chat ? place(t.worker, t.chat) : t.worker;
    const openDecisions = (item.decisions || []).filter((d) => d.status === "open" && !d.talk);
    for (const d of openDecisions) {
      const mainTitle = d.title || t.title;
      const context = d.title && d.title !== t.title ? `${t.title} · ${where}` : where;
      put({
        key: `decision:${d.id}`,
        kind: "decision",
        permission: Boolean(d.permission),
        who: t.worker,
        chat: t.chat || null,
        targetId: d.id,
        href: t.chat ? chatHash(t.chat, d.id) : taskHash(t.id),
        title: mainTitle,
        context,
        verb: d.permission ? "권한 고르기" : "고르기",
        at: d.at || item.at || "",
      });
    }
    if (item.kind === "result") {
      const failed = t.view === "failed";
      const stateLabel = failed ? "끝내지 못함" : openDecisions.length ? `검수 대기 · 먼저 고를 것 ${openDecisions.length}` : "검수 대기";
      put({
        key: `result:${t.id}`,
        kind: failed ? "failed" : "result",
        permission: false,
        who: t.worker,
        chat: t.chat || null,
        targetId: `R-${t.id}`,
        href: t.chat ? chatHash(t.chat, `R-${t.id}`) : taskHash(t.id),
        title: t.title,
        context: `${stateLabel} · ${where}`,
        verb: failed ? "결과 정하기" : "검수하기",
        at: t.result_at || item.at || t.handed_at || "",
      });
    }
  }

  for (const entry of data.consents || []) {
    const t = entry.task, asked = t?.report_consent?.asked;
    if (!t || !asked) continue;
    const where = t.chat ? place(t.worker, t.chat) : t.worker;
    const cardId = asked.card || `P-${t.id}`;
    put({
      key: `consent:${cardId}`,
      kind: "consent",
      permission: false,
      who: t.worker,
      chat: t.chat || null,
      targetId: `P-${t.id}`,
      href: t.chat && !t.chat_move ? chatHash(t.chat, `P-${t.id}`) : taskHash(t.id),
      title: t.title,
      context: `보고 동의 요청 · ${where}`,
      verb: "동의 정하기",
      at: entry.at || asked.at || "",
    });
  }

  return [...byKey.values()].sort((a, b) => (a.at < b.at ? -1 : a.at > b.at ? 1 : a.key.localeCompare(b.key)));
}

function questionAlone(item) {
  const q = item.question;
  return card("mine", by(q.by, "질문", ago(q.at)), item.title && h("p", { class: "label" }, h("a", { href: taskHash(q.ref) }, item.title)), prose(q.text, "asks", "h2"),
      questionBox(q));
}

function openStandaloneQuestion(item) {
  if (dialog.open) dialog.close();
  dialog.className = "";
  dialog.replaceChildren(h("div", { class: "menu" }, h("h2", { id: "dialog-title", class: "sr-only" }, "질문 답하기"), questionAlone(item), button("닫기", () => dialog.close())));
  dialog.showModal();
}

/** One compact navigation row for a single real user action. Pure navigation only: never auto-answers, accepts, grants or completes. */
function turnRow(item, currentHash, stale = false) {
  const active = Boolean(item.href) && currentHash === item.href;
  const badgeEl = h("span", { class: `badge mine ${item.permission ? "perm" : ""}` }, item.verb);
  const body = [avatar(item.who), h("span", { class: "turn-body" }, h("strong", {}, item.title), h("small", {}, item.context)), badgeEl];
  if (!item.href) {
    return h("li", {}, h("button", { class: "turn-row", type: "button", disabled: stale, "aria-disabled": stale ? "true" : null, "data-turn-key": item.key, onclick: () => !stale && openStandaloneQuestion(item.standalone) }, body));
  }
  return h("li", {}, h("a", {
    class: "turn-row",
    href: item.href,
    "data-turn-key": item.key,
    "data-turn-kind": item.kind,
    "aria-current": active ? "location" : null,
    "aria-disabled": stale ? "true" : null,
    tabindex: stale ? -1 : null,
    onclick: (e) => {
      if (stale) { e.preventDefault(); return; }
      if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      if (item.chat && item.targetId) {
        const cur = route();
        if (cur.screen === "chat" && cur.id === item.chat) {
          e.preventDefault();
          sought = String(item.targetId);
          if (mobileListOpen && phone.matches) setMobileListOpen(false);
          if (state) draw(true);
          if (/^[DCRP]-/.test(String(item.targetId))) jump(item.targetId);
          return;
        }
        sought = String(item.targetId);
      }
    },
  }, body));
}

/** Compact "내 차례" navigation helper.
 * Hidden at 0 items (while remembering the user's collapsed preference); for any >0 items offers an always-available
 * whole-panel collapse/expand header with count, plus a separate 3-vs-all toggle when open with >3 items. */
function turnAssistContent(items, inMain = false) {
  if (!items.length) return [];
  const stale = isListStale();
  const expanded = turnExpanded || items.length <= TURN_TOP;
  const visible = expanded ? items : items.slice(0, TURN_TOP);
  const hiddenCount = items.length - visible.length;
  const panelId = inMain ? "my-turn-panel-main" : "my-turn-panel-side";
  const listId = inMain ? "my-turn-list-main" : "my-turn-list-side";
  const currentHash = location.hash;
  return [
    h("div", { class: "turn-head" },
      h("h2", { class: "turn-heading" },
        h("button", {
          class: "turn-collapse",
          type: "button",
          "data-turn-collapse": "",
          "aria-expanded": String(!turnFolded),
          "aria-controls": panelId,
          onclick: (e) => {
            const box = e.currentTarget.closest(".turn-assist");
            setTurnFolded(!turnFolded);
            if (inMain) draw(true);
            else drawSidebarTurn(myTurnItems(state));
            (box?.isConnected ? box : main).querySelector("[data-turn-collapse]")?.focus({ preventScroll: true });
          },
        },
        h("span", { class: "turn-chevron", "aria-hidden": "true" }, turnFolded ? "▸" : "▾"),
        h("span", { class: "turn-title" }, "내 차례", h("span", { class: "count" }, `${items.length}건`)),
        h("span", { class: "turn-state" }, stale ? "갱신 중" : (turnFolded ? "펼치기" : "접기"))))),
    h("div", { class: `turn-panel ${stale ? "is-stale-actions" : ""}`, id: panelId, hidden: turnFolded, "aria-busy": stale ? "true" : null },
      !turnFolded && [
        h("ul", { class: `turn-list ${turnExpanded ? "expanded" : ""}`, id: listId, role: "list" }, visible.map((item) => turnRow(item, currentHash, stale))),
        items.length > TURN_TOP && h("button", {
          class: "link turn-toggle",
          type: "button",
          "data-turn-toggle": "",
          "aria-expanded": String(turnExpanded),
          "aria-controls": listId,
          onclick: (e) => {
            const box = e.currentTarget.closest(".turn-assist");
            turnExpanded = !turnExpanded;
            if (inMain) draw(true);
            else drawSidebarTurn(myTurnItems(state));
            (box?.isConnected ? box : main).querySelector("[data-turn-toggle]")?.focus({ preventScroll: true });
          },
        }, turnExpanded ? `상위 ${TURN_TOP}건만 보기` : `전체 보기 (+${hiddenCount})`),
      ]),
  ];
}

function lookCheckCard() {
  const stale = isListStale();
  return state.look_check === "owner" && h("section", { class: `card mine look-check ${stale ? "is-stale-actions" : ""}`, "aria-busy": stale ? "true" : null },
    h("h2", {}, "기록을 복원했어요"),
    h("p", {}, "숨길 비서를 확인하기 전에는 비서에게 비서 모양을 보여 주지 않아요."),
    h("div", { class: "buttons end" }, h("button", { class: "btn primary", type: "button", disabled: stale, onclick: () => !stale && lookCheckDialog() }, "숨길 비서 확인하기")));
}

/** A line too, which opens into what can be done about it. Preserves original warning text and diagnostic actions. */
function stuckRow(item) {
  if (item.kind === "steps") return h("a", { class: "row", href: chatHash(item.chat) }, line(item.who, item.title, `${item.delivered ? "두 번 알림" : "알림 미확인"} · 남은 걸음 ${item.steps}개`), h("span", { class: "badge bad" }, "살펴보기"));
  const key = `stuck/${item.kind === "task" ? item.task.id : item.message.id}`, words = item.kind === "words";
  const top = item.kind === "task" ? line(item.task.holder, item.task.title, next(item.task)) : line(item.who, item.message.text, words ? "말만 하고 맡은 기록이 없어요" : `${span(item.message.at)}째 답이 없어요`);
  return h("details", { class: "row stuck", open: opened.has(key), ontoggle: (e) => (e.currentTarget.open ? opened.add(key) : opened.delete(key)) }, h("summary", {}, top, h("span", { class: "badge bad" }, "살펴보기")), stuckCard(item));
}
function stuckCard(item) {
  if (item.kind === "task") {
    const t = item.task;
    return h("div", { class: "whole" }, pace(t), h("div", { class: "buttons" }, stuckActions(t), moreButton(t)), h("div", { class: "talk" }, link("작업 보기", taskHash(t.id)), talkLink(t)));
  }
  const m = item.message, words = item.kind === "words", to = chatHash(item.chat, m.id);
  return h("div", { class: "whole" }, h("blockquote", {}, h("small", {}, words ? item.who : m.asks_about ? "내가 되물은 말" : "나"), m.text),
    item.declared && h("p", { class: "dim" }, "비서는 남은 일이 없다고 했지만, 시각이나 할 일을 말해서 남겨 뒀어요."),
    h("div", { class: "buttons" },
      !item.gone && !m.asks_about && !m.effect && button("작업으로 맡기기", (e) => send(e.currentTarget, () => api(`take/${m.id}`, { naming: 1 }), () => toast("작업으로 맡겼어요. 비서가 받는지 지켜볼게요.")), "primary"),
      button("괜찮아요", (e) => send(e.currentTarget, () => api(`dismiss/${m.id}`, {})))),
    h("a", { class: "more", href: to, onclick: (e) => { if (!e.metaKey && !e.ctrlKey && !e.shiftKey) { e.preventDefault(); leadTo({ chat: item.chat, message: m.id }); } } }, "대화 보기 ›"));
}

const taskRow = (t) => h("a", { class: "row", href: taskHash(t.id) }, line(t.worker, t.title, `${t.worker} · ${next(t)}`, t.state !== "open" && badge(t)));

/** Separate collapsed diagnostics and secondary overview (delays, sentence-based warnings, standing roles, self-registered/other/recent tasks).
 * Never inflates "내 차례" counts or interrupts focus; preserves all original warning text and diagnostic controls. */
function diagData(data = state) {
  if (!data) return null;
  const stalled = [...(data.stalled || []), ...(data.orphans || []).map((o) => ({ kind: "steps", ...o }))], standing = data.standing || [], own = data.own || [], others = data.others || 0, done = data.done || [];
  const unplaced = (data.moving || []).filter((t) => !t.chat);
  const totalSecondary = standing.length + own.length + (others > 0 ? 1 : 0) + done.length + unplaced.length;
  if (!stalled.length && !totalSecondary) return null;
  return { stalled, standing, own, others, done, unplaced, totalSecondary };
}

function diagBody(d) {
  const { stalled, standing, own, others, done, unplaced } = d;
  const stale = isListStale();
  const body = h("div", { class: `diag-body ${stale ? "is-stale-actions" : ""}`, "aria-busy": stale ? "true" : null },
    stalled.length > 0 && h("section", { class: "diag-group g-stuck", "aria-label": "지연 및 진단 경고" },
      h("h3", {}, "지연·진단", h("span", {}, String(stalled.length))),
      stalled.map(stuckRow)),
    unplaced.length > 0 && fold("unplaced-now", `대화 없는 진행 중 작업 ${unplaced.length}`, unplaced.map(taskRow)),
    standing.length > 0 && fold("standing-now", `지속 역할 ${standing.length}개 (유한 작업과 분리 · 완료/검수/기한 없음)`, h("ul", { class: "standing-now" }, standing.map(standingItem))),
    own.length > 0 && h("button", { class: "link more", type: "button", disabled: stale, onclick: () => !stale && adoptDialog(own) }, `비서가 스스로 등록한 작업 ${own.length}개 ›`),
    others > 0 && h("a", { class: "more", href: "/records" }, `비서끼리 하는 작업 ${others}개 ›`),
    done.length > 0 && fold("done", `최근 7일 동안 완료한 작업 ${done.length}`, done.map(taskRow)));
  if (stale) for (const btn of body.querySelectorAll(".whole button")) btn.disabled = true;
  return body;
}

function diagSection(inMain = false) {
  const d = diagData(state);
  if (!d) return null;
  const { stalled, standing, own, others, done } = d;
  const label = stalled.length > 0 ? "지연·진단" : "보조 현황";
  const summaryBits = [
    stalled.length > 0 && `지연·진단 ${stalled.length}건`,
    standing.length > 0 && `지속 역할 ${standing.length}개`,
    own.length > 0 && `비서 등록 작업 ${own.length}개`,
    others > 0 && `비서끼리 작업 ${others}개`,
    done.length > 0 && `최근 완료 ${done.length}개`,
  ].filter(Boolean).join(", ");
  const syncBody = (details, isOpen) => {
    if (isOpen) opened.add("diag");
    else opened.delete("diag");
    const existing = details.querySelector(":scope > .diag-body");
    if (isOpen) {
      if (!existing) details.append(diagBody(diagData(state) || d));
    } else if (existing) {
      existing.remove();
    }
    if (!inMain) diagListed = diagSignature();
  };
  const details = h("details", {
    class: "diag-fold",
    "data-diag": "",
    open: opened.has("diag"),
    ontoggle: (e) => syncBody(e.currentTarget, e.currentTarget.open),
  },
  h("summary", {
    "aria-label": summaryBits || label,
    onclick: (e) => {
      e.preventDefault();
      details.open = !details.open;
      syncBody(details, details.open);
    },
  },
  h("span", { class: "diag-title" }, label),
  stalled.length > 0 && h("span", { class: "badge diag-count" }, String(stalled.length))),
  opened.has("diag") && diagBody(d));
  return details;
}

function homeScreen(items) {
  if (phone.matches) {
    const alert = settingsHasAlert(), label = settingsLabel();
    return [
      h("header", { class: "head home-head" },
        h("h1", { class: "brand-heading" }, h("a", { class: "brand", href: "#chats", "aria-label": "갈피 홈", "aria-current": "page" }, "갈피")),
        h("div", { class: "brand-actions" },
          state.assistants.length > 0 && button("+ 맡기기", () => giveDialog(), "small give-open"),
          h("a", { class: "brand-icon records-open", href: "/records", "aria-label": "작업 보기", title: "작업 보기" }, recordsIcon()),
          h("button", {
            class: "brand-icon settings-open",
            type: "button",
            "aria-haspopup": "dialog",
            "aria-label": label,
            title: label,
            "data-alert": alert ? "true" : "",
            onclick: (e) => settingsDialog(e.currentTarget),
          }, settingsIcon(), h("span", { class: "icon-dot", "aria-hidden": "true", hidden: !alert })))),
      h("div", { class: "scroll" },
        h("div", { class: "home-wrap" },
          isListStale() && h("div", { class: "list-stale", role: "status", "data-stale-list": "true" }, "방금 처리한 내용을 반영하고 있어요."),
          lookCheckCard(),
          !isListStale() && items.length > 0 && h("section", { class: `turn-assist turn-mobile ${turnFolded ? "is-folded" : ""}`, "aria-label": "내 차례" }, turnAssistContent(items, true)),
          h("div", { class: "chats" }, state.chats.length ? chatList() : h("p", { class: "calm" }, NOBODY)),
          diagSection(true))),
    ];
  }
  const restore = lookCheckCard();
  if (restore) return [h("div", { class: "scroll" }, h("div", { class: "page" }, restore))];
  if (!state.assistants.length) return [h("div", { class: "scroll" }, h("p", { class: "calm" }, NOBODY))];
  const stalledCount = (state.stalled || []).length + (state.orphans || []).length;
  const openBranches = state.chats.filter((c) => !c.base && !c.archived).length;
  return [h("div", { class: "scroll" }, h("div", { class: "calm home-empty" },
    h("h1", { class: "home-title" }, "갈피"),
    items.length > 0
      ? h("p", {}, "왼쪽 ", h("strong", {}, `내 차례 ${items.length}건`), "에서 바로 이동하거나 대화를 고르세요.")
      : stalledCount > 0
        ? [h("p", {}, "지금 직접 답하거나 정할 일은 없어요."), h("p", { class: "dim" }, "왼쪽 대화에서 이어 가거나, 아래 ‘지연·진단’을 열어 참고 항목을 확인할 수 있어요.")]
        : h("p", {}, "왼쪽에서 대화를 고르세요."),
    h("p", { class: "home-meta" }, `연결된 비서 ${state.assistants.length}명 · 열린 갈래 ${openBranches}개`)))];
}

function fold(key, title, ...content) {
  return h("details", { class: "fold", open: opened.has(key), ontoggle: (e) => (e.currentTarget.open ? opened.add(key) : opened.delete(key)) }, h("summary", {}, title), content);
}

/* ---------- conversations ---------- */

const talksIn = (c) => state.moving.filter((t) => t.chat === c.id && talks(t)).length;
const mark = (kind, text) => h("span", { class: `badge ${kind}` }, text);
const NONE = { turns: 0, unread: 0, over: 0 };
/** Status icons at the right of the time. under: values of branches folded away below. */
function statusIcon(kind) {
  const make = (tag, props) => { const el = document.createElementNS("http://www.w3.org/2000/svg", tag); for (const [k, v] of Object.entries(props)) el.setAttribute(k, v); return el; };
  const svg = make("svg", { viewBox: "0 0 20 20", width: 16, height: 16, "aria-hidden": "true" });
  if (kind === "person") svg.append(make("circle", { cx: 10, cy: 5, r: 3.5 }), make("path", { d: "M3 18c0-4.5 2.8-7 7-7s7 2.5 7 7z" }));
  else if (kind === "late") svg.append(make("path", { d: "M10 2.5L18.5 17.5H1.5z M10 8v4.5 M10 15v.1" }));
  else if (kind === "talk") svg.append(make("path", { d: "M2.5 3.5h15v10H9l-4.5 4v-4h-2z" }));
  else if (kind === "sending") svg.append(make("circle", { cx: 10, cy: 10, r: 7 }), make("path", { d: "M10 5v5l3 2" }));
  else if (kind === "ack" || kind === "read") svg.append(make("path", { d: kind === "read" ? "M1 10l4 4 7-8 M8 14l3 0 7-8" : "M3 10l4 4 10-9" }));
  else svg.append(make("circle", { cx: 10, cy: 10, r: 7 }), make("path", { d: "M10 6v5 M10 14v.1" }));
  return svg;
}
const deliveryLocal = new Map(); // only this page's sends, the latest of each conversation; no claim is made from network silence
/** What became of one attempt, told by its `once`: one that was overtaken says nothing over the newer one. */
function noteDelivery(id, once, status, more) {
  const at = deliveryLocal.get(id);
  if (!at || at.once === once || status === "sending") deliveryLocal.set(id, { ...(at?.once === once && at), once, status, ...more });
}
function deliveryOf(c) {
  if (!c) return null;
  const local = deliveryLocal.get(c.id), word = c.last_word;
  if (local) {
    const newer = word && word.id > (local.id || local.after || 0);
    // Words that came in meanwhile say nothing of what became of these. Only newer words of the user's own do away with a refused one.
    if (local.status === "sending" || local.status === "unknown" || (local.status === "failed" && !(newer && word.from === "user"))) return local.status;
    if (local.status === "ack" && !newer) return local.id && word?.id === local.id && word.from === "user" && word.assistant_fetched ? "read" : "ack";
  }
  if (!Object.hasOwn(c, "last_word")) return "unknown";
  if (!word || word.from !== "user") return null;
  return word.assistant_fetched === true ? "read" : word.assistant_fetched === false ? "ack" : "unknown";
}
function marks(own, under = NONE, c = null) {
  const said = (name, n, more) => [n && `${name} ${n}`, more && `하위 ${name} ${more}`].filter(Boolean).join(", ");
  const turns = said("내 차례", own.turns, under.turns), unread = own.unread + under.unread;
  const delivery = deliveryOf(c), labels = { sending: "메시지 전송 중", ack: "서버에 저장됨", read: "비서가 메시지를 가져감 (이해 여부는 알 수 없음)", failed: "메시지 전송 실패", unknown: "메시지 전송 또는 읽음 상태 미확인" };
  const unreadLabel = said("새 메시지", own.unread, under.unread) || "새 메시지 0";
  const unresolved = ["sending", "failed"].includes(delivery) || (delivery === "unknown" && deliveryLocal.get(c?.id)?.status === "unknown");
  const showDelivery = delivery && (!unread || unresolved);
  const description = [showDelivery ? labels[delivery] : unreadLabel, showDelivery && unread ? unreadLabel : !showDelivery && delivery ? labels[delivery] : null].filter(Boolean).join(", ");
  return h("span", { class: "marks" },
    h("span", { class: "slot", "data-slot": "mine" }, turns && h("span", { class: "action-mark", role: "img", "aria-label": turns, title: turns }, statusIcon("person"))),
    h("span", { class: "slot", "data-slot": "message" }, showDelivery
      ? h("span", { class: `delivery ${delivery}${unread ? " has-unread" : ""}`, role: "img", "aria-label": description, title: description }, statusIcon(delivery))
      : h("span", { class: `unread-count ${unread ? "has-unread" : ""}`, role: "img", "aria-label": description, title: description }, unread > 9 ? "9+" : String(unread))));
}
/** The walk of a branch as one ring around its node: what remains, what is being done, or nothing left. No list, no ring. */
const WALK = { todo: "걸음 남음", doing: "걸음 진행 중", done: "남은 걸음 없음" };
const ring = (walk) => walk && h("span", { class: "walk-ring", "data-walk": walk, "aria-hidden": "true" });
/** When something was last said or done there. The words go on with the time, in place: see drawTimes. */
const lastAt = (c) => h("time", { class: "when", "data-when": c.id, dateTime: c.moved_at, title: `마지막 활동 ${moment(c.moved_at)}` }, h("span", { class: "sr-only" }, "마지막 활동 "), h("span", {}, ago(c.moved_at)));
/** Only the words that changed, so that time passing draws nothing again and takes no focus, scroll or selection with it. */
function drawTimes() {
  for (const el of document.querySelectorAll("time[data-when]")) {
    const c = chat(el.dataset.when);
    if (!c) continue;
    const text = ago(c.moved_at), title = `마지막 활동 ${moment(c.moved_at)}`;
    if (el.lastChild.textContent !== text) el.lastChild.textContent = text;
    if (el.title !== title) el.title = title;
    if (el.getAttribute("datetime") !== c.moved_at) el.setAttribute("datetime", c.moved_at);
  }
}
/** A small number for what only goes on. It is spelled out for the pointer and for screen readers. */
const num = (kind, n, text, shown = String(n)) => h("span", { class: `num ${kind}`, title: text, role: "img", "aria-label": text }, shown);
const works = (c) => c.active > 0 && !c.turns && !talksIn(c) && `진행 중인 작업 ${c.active}개`;
const below = (c) => state.chats.filter((x) => x.parent === c.id); // in the order chosen under this parent
const draftRow = (o, current, passed) => h("li", { class: `${draftKey(o.id) === current ? "on" : ""} ${passed ? "passed" : ""}` }, h("div", { class: `branch-row draft ${draftKey(o.id) === current ? "here" : ""}` }, h("span", { class: "node", "aria-hidden": "true" }),
  h("a", { class: "chat-row", href: newHash(o.id), "aria-current": draftKey(o.id) === current ? "page" : null }, h("span", { class: "row-body" }, h("span", { class: "row-top" }, h("strong", {}, newName(o))), h("span", { class: "row-sub" }, sprouts[o.id] ? "쓰는 중 · 아직 보내지 않음" : "아직 비어 있음")), marks(NONE))));
const isMap = (x) => x !== null && typeof x === "object" && !Array.isArray(x);
/** Again from the browser, because another tab may have written there. What cannot be read counts as nothing chosen. */
function readFolds() {
  let text;
  try { text = localStorage.getItem(FOLDS); } catch { return; } // no storage: what is in this page goes on
  try { folds = JSON.parse(text); } catch { folds = {}; }
  if (!isMap(folds)) folds = {};
}
const foldOf = (c) => { const own = isMap(folds[c.who]) ? folds[c.who][c.id] : undefined; return typeof own === "boolean" ? own : undefined; };
/** One choice at a time into what is there now, so two tabs do not undo each other. */
function keepFold(c, open) {
  readFolds();
  folds = { ...folds, [c.who]: { ...(isMap(folds[c.who]) ? folds[c.who] : {}), [c.id]: open } };
  try { localStorage.setItem(FOLDS, JSON.stringify(folds)); } catch { /* until the page is closed */ }
}
/** Choices made before they were kept for longer than the tab. A later one stands. */
function moveFolds() {
  const old = isMap(tree.folds) ? Object.entries(tree.folds) : [];
  if (!old.length) return;
  readFolds();
  for (const [id, open] of old) if (chat(id) && typeof open === "boolean" && foldOf(chat(id)) === undefined) keepFold(chat(id), open);
  tree.folds = {};
  try { sessionStorage.setItem("tree", JSON.stringify(tree)); } catch { /* until the page is closed */ }
}
readFolds();
$("chats").addEventListener("scroll", trimHold, { passive: true });
// The browser does not know the tray stuck over the list panel, so what Tab reaches under it is brought up. Only Tab: a new drawing moves nothing.
addEventListener("keyup", (e) => { if (e.key === "Tab" && mobileListOpen && $("chats").contains(document.activeElement)) comeAboveTray(document.activeElement); });
addEventListener("resize", trimHold);
const footWatch = new ResizeObserver(() => document.documentElement.style.setProperty("--foot-tray", `${$("my-turn").offsetHeight + $("diag-slot").offsetHeight}px`));
for (const id of ["my-turn", "diag-slot"]) footWatch.observe($(id));
addEventListener("storage", (e) => {
  if (e.storageArea !== localStorage || (e.key !== FOLDS && e.key !== null)) return;
  readFolds();
  projectionOpen.clear();
  if (state && shown === route().key) draw(route().screen === "chats"); // on the way to another screen, that one draws it
});
function setTree(change) {
  Object.assign(tree, change);
  try { sessionStorage.setItem("tree", JSON.stringify(tree)); } catch { /* until the page is closed */ }
  draw(true);
}
// Temporary expansions belong only to the current folded projection and route.
let projectionRoute = null;
const projectionOpen = new Map();
/** The tree as one drawing of the list reads it, worked out once: asking all conversations again at every row, and again for all below it, takes too long
 * where there are many. A branch put away is shown (inTree) when the user wants to see those too, while it is open, and for as long as one still in use
 * hangs below it. Branches that are only first words so far (drafts) are there as long as they are written, an empty one only while it is on the screen.
 * needed: what a folded one does not fold away. total: all below, folded or not; one put away counts only where those are asked to be seen, those below it count all the same. */
function treeIndex(current) {
  const byId = new Map(state.chats.map((c) => [c.id, c])), kids = new Map(), drafts = new Map(), total = new Map(), shown = new Set(), needed = new Set(), order = [];
  const add = (map, key, value) => (map.get(key) || map.set(key, []).get(key)).push(value);
  for (const c of state.chats) if (byId.has(c.parent)) add(kids, c.parent, c); else order.push(c); // siblings in the order chosen under their parent
  for (const o of [...new Set([...Object.keys(sprouts), ...(current?.startsWith("new/") ? [current.slice(4)] : [])])].map(origin)) if (o.at) add(drafts, o.at.id, o);
  const below = (c) => kids.get(c.id) || [], way = wayTo(current, (id) => byId.get(id));
  for (let i = 0; i < order.length; i++) for (const x of below(order[i])) order.push(x);
  for (let i = order.length - 1; i >= 0; i--) { // the ones below first
    const c = order[i], under = below(c);
    total.set(c.id, under.reduce((n, x) => n + Number(tree.kept || !x.archived) + total.get(x.id), 0));
    if (!c.archived || tree.kept || c.id === current || drafts.has(c.id) || under.some((x) => shown.has(x.id))) shown.add(c.id);
    if (way.has(c.id) || c.turns > 0 || c.unread > 0 || c.pinned || under.some((x) => shown.has(x.id) && needed.has(x.id))) needed.add(c.id);
  }
  return { byId, way, below, inTree: (c) => shown.has(c.id), needed: (c) => needed.has(c.id), total: (c) => total.get(c.id), drafts: (c) => drafts.get(c.id) || [] };
}
function projectedIds(c, ix, expanded, ids = new Set()) {
  for (const child of ix.below(c)) {
    if (ix.inTree(child) && (expanded.has(c.id) || ix.needed(child))) {
      ids.add(child.id);
      projectedIds(child, ix, expanded, ids);
    }
  }
  return ids;
}
function clearProjectionBelow(c, ix, expanded) {
  expanded.delete(c.id);
  for (const child of ix.below(c)) clearProjectionBelow(child, ix, expanded);
}
/** Lucide's pin. */
function pinMark() {
  const make = (tag, props) => { const el = document.createElementNS("http://www.w3.org/2000/svg", tag); for (const [k, v] of Object.entries(props)) el.setAttribute(k, v); return el; };
  const svg = make("svg", { viewBox: "0 0 24 24", width: 16, height: 16, fill: "none", stroke: "currentColor", "stroke-width": 2, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" });
  svg.append(make("path", { d: "M12 17v5" }), make("path", { d: "M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z" }));
  return h("span", { class: "pin-mark", "aria-hidden": "true" }, svg);
}
/** ⋯ drawn, so its middle does not depend on a font. */
function moreIcon() {
  const make = (tag, props) => { const el = document.createElementNS("http://www.w3.org/2000/svg", tag); for (const [k, v] of Object.entries(props)) el.setAttribute(k, v); return el; };
  const svg = make("svg", { viewBox: "0 0 16 16", width: 16, height: 16, fill: "currentColor", "aria-hidden": "true" });
  svg.append(...[2.5, 8, 13.5].map((cx) => make("circle", { cx, cy: 8, r: 1.4 })));
  return svg;
}
/** What a folded branch does not show: [the counts for its places on the right, the number of branches for under its node]. */
function inside(kids, ix, shown) {
  const all = [], sum = (get) => all.reduce((n, x) => n + get(x), 0), add = (x) => { if (!shown.has(x.id)) all.push(x); ix.below(x).filter(ix.inTree).forEach(add); };
  kids.forEach(add);
  const turns = sum((x) => x.turns), unread = sum((x) => x.unread), over = sum(talksIn), active = sum((x) => x.active);
  return [{ turns, unread, over },
    all.length > 0 && num("kids", all.length, `접힌 하위 갈래 ${all.length}개${active ? `, 진행 중인 작업 ${active}개` : ""}`)];
}
/** The branches from the first one down to the one on the screen. */
function wayTo(id, get = chat) {
  const way = new Set(id?.startsWith("new/") ? [id] : []);
  for (let c = id?.startsWith("new/") ? origin(id.slice(4)).at : get(id); c && !way.has(c.id); c = get(c.parent)) way.add(c.id);
  return way;
}
/** A node on the line of the one above. Folded, it still shows the way to the open one and nothing else: going somewhere never undoes what the user folded.
 * The first one is the assistant itself: its face is the node, and it leads to the conversation every branch comes from. */
function branchRow(c, current, ix, depth = 0, passed = false, projection = null) {
  const way = ix.way, kids = ix.below(c).filter(ix.inTree), storedOpen = foldOf(c) ?? true, name = nameOf(c), here = state.assistants.includes(c.who);
  const open = projection ? projection.expanded.has(c.id) : storedOpen;
  const boundary = !projection && !open;
  const expanded = projection?.expanded || (boundary ? (projectionOpen.get(c.id) || new Set()) : null);
  if (boundary) projectionOpen.set(c.id, expanded);
  const visible = projection?.visible || (boundary ? projectedIds(c, ix, expanded) : null);
  const shown = (visible ? kids.filter((x) => visible.has(x.id)) : kids).map((x) => ({ x }));
  const begun = ix.drafts(c).filter((x) => !visible || way.has(draftKey(x.id)));
  const all = [...shown, ...begun.map((x) => ({ x }))], next = all.findIndex(({ x }) => way.has(x.at ? draftKey(x.id) : x.id));
  const some = visible && shown.some(({ x }) => !way.has(x.id));
  const [hidden] = projection ? [NONE] : inside(open ? [] : kids, ix, visible || new Set());
  const total = ix.total(c);
  const count = total > 0 && num("kids", total, `하위 갈래 ${total}개`, total > 99 ? "99+" : String(total));
  const walk = c.walk && WALK[c.walk];
  const arrow = kids.length > 0 && h("button", { class: `arrow ${c.base ? "root-fold" : ""} ${open ? "open" : ""}`, title: walk || null, type: "button", "data-fold": c.id, "aria-expanded": String(open), "aria-label": `‘${name}’의 하위 갈래${!open && some ? ", 확인할 갈래와 Pin만 보임" : !open && shown.length ? ", 지금 보는 갈래만 보임" : ""}`,
    onclick: (e) => { const box = e.currentTarget.closest(".chats"); if (projection) { if (open) clearProjectionBelow(c, ix, expanded); else expanded.add(c.id); } else { for (const id of projectionOpen.keys()) { for (let node = ix.byId.get(id); node; node = ix.byId.get(node.parent)) if (node.id === c.id) { projectionOpen.delete(id); break; } } keepFold(c, !open); } draw(true); (box.isConnected ? box : main).querySelector(`[data-fold="${c.id}"]`)?.focus({ preventScroll: true }); } }, c.base ? [avatar(c.who), !open && h("span", { class: "root-fold-indicator", "aria-hidden": "true" }, "›")] : ring(c.walk));
  const talking = talksIn(c), [hiddenTalk, work] = [hidden.over, !c.walk && !c.turns && !talking && c.active];
  const pinnable = !c.base && (!c.archived || c.pinned);
  const title = c.provisional ? `임시 제목: ${name}` : name, hint = c.provisional && h("span", { class: "sr-only" }, " (임시 제목)");
  const text = h("span", { class: "row-body" }, h("span", { class: "row-top" }, c.base ? h("h2", {}, h("strong", { title }, name), h("span", { class: "sr-only" }, " 대화"))
    : [h("strong", { class: c.provisional ? "provisional" : null, title }, name), hint]),
    h("span", { class: "row-sub" }, pinnable ? h("span", { class: "since" }, h("span", { class: "pin-slot", "aria-hidden": "true" }), lastAt(c)) : lastAt(c), c.base && !here && h("small", {}, "연결 끊김"), c.archived && h("span", { class: "away-mark", title: "보관한 갈래" }, boxIcon(true), "보관됨"),
      !c.turns && talking > 0 && num("talk", talking, `이야기 중 ${talking}`, `이야기 ${talking}`),
      !c.turns && !talking && !hidden.turns && !hidden.unread && hiddenTalk > 0 && num("talk", hiddenTalk, `하위 이야기 중 ${hiddenTalk}`, `이야기 +${hiddenTalk}`),
      work > 0 && num("work", work, `진행 중인 작업 ${work}개`, `진행 ${work}`),
      walk && h("span", { class: "sr-only" }, ` ${walk}`)));
  const places = marks({ turns: c.turns, unread: c.unread }, hidden, c);
  return h("li", { class: `${way.has(c.id) ? "on" : ""} ${passed ? "passed" : ""}` }, h("div", { class: `branch-row ${c.base ? "root" : ""} ${c.base && !here ? "gone" : ""} ${c.archived ? "kept" : ""} ${all.length ? "over" : ""} ${next >= 0 ? "way" : ""} ${c.id === current ? "here" : ""}` },
    pinnable && pinButton(c),
    arrow || h("span", { class: "node", "aria-hidden": "true", title: walk || null }, c.base ? avatar(c.who) : ring(c.walk)),
    h("a", { class: "chat-row", href: chatHash(c.id), "aria-current": c.id === current ? "page" : null }, text, places),
    count,
    c.base && h("span", { class: "acts" }, here && h("button", { class: "sprout stays", type: "button", "aria-haspopup": "dialog", "aria-label": `‘${name}’ 아래 새 갈래 시작`, onclick: () => projectsDialog(c.who) }, sprout()),
      h("button", { class: "who-more", type: "button", title: "더보기", "data-more": c.id, "aria-haspopup": "dialog", "aria-label": `${c.who} 더보기`, onclick: () => whoMenu(c.who) }, moreIcon())),
    !c.base && rowActs(c, name)),
  all.length > 0 && h("ul", { class: `branches ${depth > 11 ? "deepest" : depth > 3 ? "deep" : ""}`, role: "list" }, all.map(({ x }, i) => (x.at ? draftRow(x, current, i < next) : branchRow(x, current, ix, depth + 1, i < next, visible ? { expanded, visible } : null)))));
}

function pinButton(c) {
  return h("button", { class: `pin-button ${c.pinned ? "pinned" : ""}`, type: "button", "data-pin": c.id,
    "aria-label": `‘${nameOf(c)}’ ${c.pinned ? "Pin 해제" : "Pin 하기"}`, "aria-pressed": String(Boolean(c.pinned)),
    onclick: (e) => togglePin(e.currentTarget, c) }, pinMark());
}

// CSS :hover can remain stuck after a tap. Track the actual mouse instead, and let a
// finger use the same menu position without activating the mouse-only shortcuts.
(() => {
  let over = null, pending = null, suppress = null;
  const setOver = (row) => {
    if (over === row) return;
    over?.classList.remove("mouse-over");
    over = row;
    over?.classList.add("mouse-over");
  };
  document.addEventListener("pointerover", (e) => {
    if (e.pointerType !== "mouse") return;
    document.body.classList.remove("touch-input");
    setOver(e.target instanceof Element ? e.target.closest(".branch-row") : null);
  }, true);
  document.addEventListener("pointermove", (e) => {
    if (e.pointerType === "mouse") {
      document.body.classList.remove("touch-input");
      setOver(e.target instanceof Element ? e.target.closest(".branch-row") : null);
    } else if (pending && e.pointerId === pending.id && Math.hypot(e.clientX - pending.x, e.clientY - pending.y) > 8) pending = null;
  }, true);
  document.addEventListener("pointerout", (e) => {
    if (e.pointerType === "mouse" && over && !(e.relatedTarget instanceof Node && over.contains(e.relatedTarget))) setOver(null);
  }, true);
  document.addEventListener("pointerdown", (e) => {
    suppress = null;
    if (e.pointerType !== "touch") return;
    document.body.classList.add("touch-input");
    setOver(null);
    if (!e.isPrimary) { pending = null; return; }
    pending = null; // a new primary touch also clears a detached previous target
    if (!getSelection().isCollapsed) return;
    const target = e.target instanceof Element ? e.target : null;
    const row = target?.closest(".branch-row:not(.root)");
    const more = row?.querySelector(":scope > .row-acts > .row-more");
    if (!more || !target.closest(".chat-row, .row-acts > button")) return;
    const b = more.getBoundingClientRect();
    const onMore = e.clientX >= b.left && e.clientX <= b.right && e.clientY >= b.top && e.clientY <= b.bottom;
    const shortcut = target.closest(".row-acts > button:not(.row-more)");
    // A hidden menu may not have been the hit-test target when the first touch began.
    if ((onMore && !target.closest(".row-more")) || shortcut) pending = { id: e.pointerId, x: e.clientX, y: e.clientY, row, action: onMore ? more : row.querySelector(":scope > .chat-row") };
  }, true);
  document.addEventListener("pointercancel", (e) => { if (e.pointerType === "touch") pending = null; }, true);
  document.addEventListener("pointerup", (e) => {
    if (e.pointerType !== "touch") return;
    if (!pending || pending.id !== e.pointerId) return;
    const p = pending; pending = null;
    if (!p.row.isConnected || !p.action?.isConnected || !getSelection().isCollapsed || Math.hypot(e.clientX - p.x, e.clientY - p.y) > 8) return;
    suppress = { row: p.row, action: p.action, until: Date.now() + 500 };
  }, true);
  document.addEventListener("click", (e) => {
    if (e.detail && suppress && Date.now() < suppress.until && suppress.row.contains(e.target)) {
      const p = suppress; suppress = null;
      e.preventDefault(); e.stopImmediatePropagation();
      // The original click must finish before opening a popover; otherwise its
      // own light-dismiss processing immediately closes the newly opened menu.
      setTimeout(() => { if (p.row.isConnected && p.action.isConnected) p.action.click(); }, 0);
    }
  }, true);
  addEventListener("blur", () => { pending = null; setOver(null); });
})();
function togglePin(trigger, c) {
  send(trigger, () => api(`pin/${c.id}`, { pinned: !c.pinned }), () => toast(c.pinned ? "Pin을 해제했어요." : "Pin했어요."));
}

/** At the right edge of a row, over what is there: under a mouse or the keyboard a new branch, putting away and the menu; for a finger the menu alone. */
function rowActs(c, name) {
  const acts = [movable(c) && sproutButton(c, "sprout"),
    !c.archived && h("button", { class: "put", type: "button", title: "보관", "data-put": c.id, "aria-label": `‘${name}’ 보관`, onclick: (e) => putAway(e.currentTarget, c) }, boxIcon()),
    (!c.archived || c.points?.now || c.pinned) && h("button", { class: "row-more", type: "button", title: "더보기", "data-more": c.id, "aria-haspopup": "menu", "aria-expanded": String(menuFor === c.id), "aria-label": `‘${name}’ 더보기`,
      onpointerdown: () => { pressedOpen = menuFor; }, onclick: (e) => toggleRowMenu(e.currentTarget, c.id) }, moreIcon())].filter(Boolean);
  return acts.length > 0 && h("span", { class: "row-acts" }, acts);
}

/* ---------- the menu of a row ---------- */

// One for all rows and outside of them: drawing the list again does not take it away, and no scrolling box cuts it off.
const rowPop = h("div", { class: "row-menu", popover: "auto", role: "menu" });
document.body.append(rowPop);
let menuFor = null, pressedOpen = null, menuHas = ""; // the branch it is for; the one it was for when the pointer went down, before that closed it
const menuTrigger = () => menuFor && inList("more", menuFor);
/** [what to call it, what it does]. What only looks stays for one that was put away. */
function rowItems(c) {
  const now = c.points?.now;
  return [movable(c) && ["새 갈래 시작하기", () => startNew(c.id)],
    !c.archived && ["보관하기", (trigger) => putAway(trigger, c)],
    (!c.archived || c.pinned) && [c.pinned ? "Pin 해제" : "Pin 하기", (trigger) => togglePin(trigger, c)],
    now && chat(now.chat) && ["현재 연결점 보기", () => leadTo(now), place(chat(now.chat).who, now.chat)]].filter(Boolean);
}
const itemsKey = (c) => JSON.stringify(rowItems(c).map(([label, , where]) => [label, where]));
function toggleRowMenu(trigger, id) {
  const again = menuFor === id || pressedOpen === id;
  pressedOpen = null;
  if (again) return shutRowMenu(true);
  const c = chat(id);
  if (!rowItems(c).length) return;
  shutRowMenu();
  menuFor = id;
  menuHas = itemsKey(c);
  rowPop.setAttribute("aria-label", `‘${nameOf(c)}’ 갈래 메뉴`);
  rowPop.replaceChildren(...rowItems(c).map(([label, go, where]) => h("button", { type: "button", role: "menuitem", tabIndex: -1, title: where, onclick: () => {
    const from = menuTrigger() || trigger;
    shutRowMenu(true); // the keys are back on the row before what was chosen takes them on
    go(from);
  } }, label)));
  trigger.focus({ preventScroll: true }); // not every browser does that on a click
  rowPop.showPopover();
  trigger.setAttribute("aria-expanded", "true");
  placeRowMenu();
  rowPop.querySelector("button").focus({ preventScroll: true });
}
function shutRowMenu(back = false) {
  if (!menuFor) return;
  const trigger = menuTrigger();
  menuFor = null;
  if (rowPop.matches(":popover-open")) rowPop.hidePopover();
  trigger?.setAttribute("aria-expanded", "false");
  if (back) trigger?.focus({ preventScroll: true });
}
/** Under its button and ending where that ends; above where there is no room below. A button scrolled out of its list takes the menu with it. */
function placeRowMenu() {
  const trigger = menuTrigger();
  if (!trigger) return shutRowMenu();
  const at = trigger.getBoundingClientRect(), box = trigger.closest("#chats, .scroll")?.getBoundingClientRect();
  if (box && (at.bottom <= box.top || at.top >= box.bottom)) return shutRowMenu();
  const { offsetWidth: wideness, offsetHeight: high } = rowPop;
  rowPop.style.left = `${Math.max(8, Math.min(at.right - wideness, innerWidth - wideness - 8))}px`;
  rowPop.style.top = `${Math.max(8, at.bottom + high + 8 <= innerHeight ? at.bottom + 2 : at.top - high - 2)}px`;
}
/** After the list was drawn: still on its row, or gone when that row or what it offered is. */
function keepRowMenu() {
  if (!menuFor) return;
  const c = chat(menuFor), within = rowPop.contains(document.activeElement);
  if (!c || !menuTrigger()?.checkVisibility() || itemsKey(c) !== menuHas) return shutRowMenu(within);
  menuTrigger().setAttribute("aria-expanded", "true");
  placeRowMenu();
}
rowPop.addEventListener("toggle", () => { if (!rowPop.matches(":popover-open")) shutRowMenu(); }); // dismissed by a press outside
rowPop.addEventListener("keydown", (e) => {
  const all = [...rowPop.querySelectorAll("button")], at = all.indexOf(document.activeElement);
  const to = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: all.length - 1 }[e.key];
  if (to !== undefined) { e.preventDefault(); all[(to + all.length) % all.length].focus(); }
  else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); shutRowMenu(true); }
  else if (e.key === "Tab") shutRowMenu(true); // and on from the button, as the key goes
});
addEventListener("scroll", () => menuFor && placeRowMenu(), true);
addEventListener("resize", () => menuFor && placeRowMenu());
addEventListener("hashchange", () => shutRowMenu());

/* ---------- putting a branch away from the list, and taking that back ---------- */

const TAKE_BACK = 7000, AGAIN = 5000; // how long it can be taken back at once, and again after the pointer or the focus has left the notice
const byKeys = () => Boolean(document.activeElement?.matches(":focus-visible"));
const inList = (name, id) => (phone.matches ? (mobileListOpen ? $("sidebar") : main) : $("chats")).querySelector(`[data-${name}="${CSS.escape(id)}"]`);
/** A selector for the same control in a list after it is drawn again, or on return to it. */
function spotSelector(el) {
  if (!el || el === document.body) return null;
  const { fold, put, more, sprout: from, turnKey } = el.dataset, href = el.getAttribute("href");
  if (fold) return `[data-fold="${CSS.escape(fold)}"]`;
  if (put) return `[data-put="${CSS.escape(put)}"]`;
  if (more) return `[data-more="${CSS.escape(more)}"]`;
  if (from) return `[data-sprout="${CSS.escape(from)}"]`;
  if (turnKey) return `[data-turn-key="${CSS.escape(turnKey)}"]`;
  if (el.matches("[data-turn-collapse]")) return "[data-turn-collapse]";
  if (el.matches("[data-turn-toggle]")) return "[data-turn-toggle]";
  if (el.matches(".diag-fold > summary")) return ".diag-fold > summary";
  if (href) return `[href="${CSS.escape(href)}"]`;
  if (el.matches(".keep input")) return ".keep input";
  if (el.matches(".list-toggle")) return ".list-toggle";
  if (el.matches("[data-tucked]")) return "[data-tucked]";
  return null;
}
/** The title of a fold in a conversation, found again after it was drawn anew: by its card or message, and its place in that. */
function foldTitle(el) {
  const at = el?.matches(".scroll summary") && el.closest("[id], [data-message]");
  if (!at || at === main) return null;
  const owner = at.id ? `#${CSS.escape(at.id)}` : `[data-message="${CSS.escape(at.dataset.message)}"]`, nth = [...at.querySelectorAll("summary")].indexOf(el);
  return () => main.querySelector(owner)?.querySelectorAll("summary")[nth];
}
/** After the list was drawn again: the same thing on the same branch. */
function sameIn(box, el) {
  const what = spotSelector(el);
  return what && box.querySelector(what);
}
const rowOf = (id) => (phone.matches ? main : $("chats")).querySelector(`.chat-row[href="${CSS.escape(chatHash(id))}"]`);
let away = [], putAt = 0; // away: the notices on the screen, the newest last; putAt: when a row last went from under the pointer

/** done, or what the user has to be told first, as it is now. */
async function tryAway(c, sure = {}) {
  try {
    return { done: await api(`chats/${c.id}`, { archived: true, ...sure }) };
  } catch (err) {
    if (!err.left) throw err;
    const [now, data] = await Promise.all([api("state"), api(`chats/${c.id}`)]);
    return { left: err.left, data, chats: now.chats };
  }
}
/** The server looks at what is there now, not at what this page last saw. What still goes on and what waits for an answer is said first. */
function putAway(button, c) {
  if (Date.now() - putAt < 500) return; // the next row has just moved under a second tap
  const keys = byKeys(), first = button.dataset.more ? ["more", "put"] : ["put", "more"]; // the menu button, when it was chosen there
  const back = () => keys && dialog.addEventListener("close", () => (inList(first[0], c.id)?.checkVisibility() ? inList(first[0], c.id) : inList(first[1], c.id))?.focus(), { once: true });
  return send(button, () => tryAway(c), (out) => {
    if (out.done) return wentAway(c, out.done, keys);
    archiveDialog(c, out);
    back();
  });
}
/** The small numbers of the row in words. */
function going(c) {
  const kids = below(c).filter((x) => !x.archived).length, text = [works(c), kids > 0 && `바로 아래 갈래 ${kids}개`].filter(Boolean).join(" · ");
  return text && h("p", { class: "dim" }, text);
}
/** The messages above that a branch hangs on: [what to call it, where]. The second only while it is somewhere else than where it first started. */
const leads = (c) => [["처음 갈라진 말 보기", c.points?.first], ["현재 연결점 보기", c.points?.now]].filter(([, at]) => at && chat(at.chat));
const leadButtons = (c) => leads(c).map(([label, at]) => h("button", { class: "lead", type: "button", onclick: () => leadTo(at) }, h("b", {}, label), h("small", {}, place(chat(at.chat).who, at.chat))));
/** Only looks: what was put away stays away. Also from the very conversation it is in, which is then on the screen already. */
function leadTo({ chat: id, message }) {
  const to = chatHash(id, message);
  dialog.close();
  sought = String(message);
  if (location.hash === to) refresh(true);
  else location.hash = to;
}
function canOrder(c) {
  const parent = chat(c.parent);
  return movable(c) && parent && state.sibling_order?.[parent.id] && (state.sibling_order[parent.id].manual || below(parent).filter((x) => !x.archived).length > 1);
}
function orderButtons(c) {
  if (!canOrder(c)) return null;
  const parent = chat(c.parent), { seen, manual } = state.sibling_order[parent.id];
  const siblings = below(parent).filter((x) => !x.archived), at = siblings.findIndex((x) => x.id === c.id);
  const choice = (action, label, disabled) => h("button", { class: "btn", type: "button", disabled,
    onclick: async (e) => {
      await send(e.currentTarget, () => api(`order/${c.id}`, { parent: parent.id, seen, action }).catch((err) => {
        if (err.told) dialog.close();
        throw err;
      }), (out) => {
        dialog.close();
        toast(out.changed ? (action === "reset" ? "같은 단계의 갈래를 생성순으로 되돌렸어요." : "갈래 순서를 바꿨어요.") : (action === "reset" ? "이미 생성순이에요." : "이미 그 자리에 있어요."));
      });
      if (!dialog.open) main.querySelector('.head button[aria-label="갈래 메뉴"]')?.focus();
    } }, label);
  return h("fieldset", { class: "field" }, h("legend", {}, "같은 단계의 갈래 순서"),
    h("div", { class: "buttons" }, choice("up", "위로", at <= 0), choice("down", "아래로", at < 0 || at === siblings.length - 1),
      choice("top", "맨 위로", at <= 0), choice("reset", "생성순으로 초기화", !manual)));
}
/** Over a conversation that was put away, which can only be looked at. */
function awayMenu(c) {
  dialog.className = "";
  dialog.replaceChildren(h("div", { class: "menu" }, h("h2", { id: "dialog-title" }, c.title), going(c), current?.chat?.id === c.id && current.purpose && purposeButton(c), leadButtons(c), button("닫기", () => dialog.close())));
  dialog.showModal();
}
/** It is away. Whoever was in it goes to the nearest one above still in use, and comes back if it is taken back from there. */
function wentAway(c, out, keys = false, words = 0) { // words: how many without an answer went with it
  putAt = Date.now();
  if (out.changed === false) return toast("이미 보관한 갈래예요.");
  const from = location.hash;
  let to = null;
  if (chat(c.id)) chat(c.id).archived = true; // until the next answer of the server says so
  if (route().screen === "chat" && route().id === c.id) {
    let up = chat(c.parent);
    while (up.archived) up = chat(up.parent);
    location.hash = to = chatHash(up.id);
  }
  const item = { id: c.id }, stay = () => clearTimeout(item.timer), leave = (ms) => { stay(); item.timer = setTimeout(() => dropAway(item), ms); };
  const undo = h("button", { type: "button", "aria-label": `‘${c.title}’ 보관 실행 취소`, onclick: (e) => {
    const typed = byKeys();
    putAt = 0; // meant, whatever is tapped next
    stay();
    send(e.currentTarget, () => api(`chats/${c.id}`, { archived: false, put_away: out.put_away }).catch((err) => { if (err.told) dropAway(item); throw err; }), (back) => {
      dropAway(item);
      if (back.changed === false) toast("이미 다시 열려 있어요.");
      if (to && location.hash === to) location.hash = from;
    }).then(() => { if (away.includes(item)) leave(TAKE_BACK); else { const row = rowOf(c.id); row?.scrollIntoView({ block: "nearest" }); if (typed) row?.focus({ preventScroll: true }); } });
  } }, "실행 취소");
  item.el = h("div", { class: "went", onpointerenter: (e) => e.pointerType === "mouse" && stay(), onpointerleave: (e) => e.pointerType === "mouse" && !undo.disabled && !item.el.contains(document.activeElement) && leave(AGAIN),
    onfocusin: stay, onfocusout: () => !undo.disabled && leave(AGAIN), onkeydown: (e) => { if (e.key === "Escape") { dropAway(item); (rowOf(c.parent) || $("give-open") || $("chats").querySelector("a, button"))?.focus(); } } },
  h("span", { class: "name" }, `‘${c.title}’`), h("span", {}, "보관됨 ·"), undo,
  (out.below > 0 || words > 0 || out.tracking > 0) && h("small", {}, [out.tracking > 0 && "추적은 계속돼요", out.below > 0 && "하위 갈래가 열려 있어 목록에 남아요", words > 0 && "비서가 답하면 다시 열려요"].filter(Boolean).join(" · ")));
  away.filter((x) => x.id === c.id).forEach(dropAway);
  away.push(item);
  $("away").append(item.el);
  leave(TAKE_BACK);
  if (keys) undo.focus();
}
function dropAway(item) {
  clearTimeout(item.timer);
  away = away.filter((x) => x !== item);
  item.el.remove();
}

const NOBODY = "아직 연결된 비서가 없어요. 비서를 연결하면 여기서 대화하고 일을 맡길 수 있어요.";

function chatList(current) {
  const names = state.assistant_order?.names || [...new Set([...state.assistants, ...state.chats.map((c) => c.who)])], past = state.chats.filter((c) => c.archived), ix = treeIndex(current), hidden = past.filter((c) => !ix.inTree(c)).reduce((n, c) => n + c.turns, 0);
  const away = new Set(state.hidden), seen = names.filter((n) => !away.has(n)), tucked = names.filter((n) => away.has(n));
  const who = (name) => {
    const root = state.chats.find((c) => c.who === name && c.base), here = state.assistants.includes(name);
    const section = root && h("section", { class: `who ${lookOf(name, "hue")}`, "aria-label": name },
    h("ul", { class: "branches", role: "list" }, branchRow(root, current, ix)),
    name === seen[0] && here && state.chats.every((c) => c.base) && h("p", { class: "hint" }, "이야기가 길어지는 주제는 갈래로 따로 이어 가세요."));
    if (section && ownOf(name)?.color) section.style.setProperty("--hue", ownOf(name).line); // the lines of its tree
    return section;
  };
  return [past.length > 0 && h("label", { class: "keep" }, h("span", {}, `보관한 갈래도 보기 (${past.length})`), hidden > 0 && h("span", { class: "badge mine" }, `내 차례 ${hidden}`), // above the list, so what it brings in comes below it
    h("input", { type: "checkbox", role: "switch", checked: tree.kept, onchange: (e) => { const box = e.currentTarget.closest(".chats"); setTree({ kept: e.currentTarget.checked }); (box.isConnected ? box : main).querySelector(".keep input")?.focus({ preventScroll: true }); } })),
  ...seen.map(who), tucked.length > 0 && hiddenGroup(tucked, current, who)];
}

/** The assistants the user hid, below the others and folded. What they need stays said on the line that opens them, and
 * going to one of their conversations shows that one assistant without undoing the fold or the hiding. */
function hiddenGroup(names, current, who) {
  const open = Boolean(tree.tucked), theirs = state.chats.filter((c) => names.includes(c.who)), sum = (all, get) => all.reduce((n, c) => n + get(c), 0);
  const turns = sum(theirs, (c) => c.turns), unread = sum(theirs.filter((c) => !c.archived), (c) => c.unread), over = sum(theirs, talksIn);
  const here = current?.startsWith("new/") ? origin(current.slice(4)).at?.who : chat(current)?.who;
  return h("div", { class: "tucked" }, h("button", { class: "tucked-head", type: "button", "data-tucked": "", "aria-expanded": String(open),
    onclick: (e) => { const box = e.currentTarget.closest(".chats"); setTree({ tucked: !open }); (box.isConnected ? box : main).querySelector("[data-tucked]")?.focus({ preventScroll: true }); } },
  h("span", { class: "tucked-name" }, `숨긴 비서 (${names.length})`),
  !turns && over > 0 && num("talk", over, `이야기 중 ${over}`, `이야기 ${over}`),
  marks({ turns, unread })),
  (open ? names : names.filter((n) => n === here)).map(who));
}

let whoReturn = null, succeedToken = 0;
/** Where the assistant is listed, and nothing else about it. Only the user can change that, and only here. */
function whoMenu(name) {
  const hidden = state.hidden.includes(name), movable = state.succession_counts?.[name] || 0;
  if (dialog.open) dialog.close();
  succeedToken += 1;
  const token = succeedToken;
  whoReturn = name;
  dialog.className = "";
  dialog.replaceChildren(h("div", { class: "menu" }, h("h2", { id: "dialog-title" }, name),
    h("button", { type: "button", onclick: (e) => send(e.currentTarget, () => api(`hide/${encodeURIComponent(name)}`, { hidden: !hidden }), () => dialog.close()) },
      h("b", {}, hidden ? "다시 보이기" : "숨기기"),
      h("small", {}, hidden ? "원래 자리로 되돌려요." : "목록 아래 ‘숨긴 비서’에 접어 둬요. 연결, 작업, 알림은 그대로이고, 직접 되돌릴 때까지 숨겨져요.")),
    movable > 0 && h("button", { type: "button", "data-succeed": name, onclick: (e) => openSuccession(e.currentTarget, name, token) },
      h("b", {}, "다른 비서에게 일 넘기기"),
      h("small", {}, `열린 작업·메모·추적 요청 ${movable}건을 확인하고 다른 비서에게 승계해요.`)),
    button("닫기", () => dialog.close())));
  dialog.showModal();
}

async function openSuccession(trigger, name, token) {
  if (trigger?.disabled) return;
  if (trigger) trigger.disabled = true;
  try {
    const preview = await api(`succession/${encodeURIComponent(name)}`);
    if (token !== succeedToken || !dialog.open) return;
    if (!preview.counts?.total) {
      toast("옮길 열린 작업, 메모, 추적 요청이 없어요.");
      dialog.close();
      refresh(true);
      return;
    }
    renderSuccession(preview);
  } catch (err) {
    if (token === succeedToken && dialog.open) toast(err.told ? err.message : "목록을 불러오지 못했어요. 잠시 뒤 다시 시도해 주세요.");
  } finally {
    if (trigger) trigger.disabled = false;
  }
}

function renderSuccession(preview, preferredTarget = "", refusal = "") {
  const { retired, connected, candidates, basis, tasks, memos, watches, still_run_by_retired: running, counts } = preview;
  const onceByTarget = new Map();
  const listGroup = (label, items, textOf) => items.length > 0 && h("div", { class: "succeed-group" },
    h("h3", {}, `${label} (${items.length}건)`),
    h("ul", {}, items.map((x) => h("li", {}, textOf(x)))));
  const summaryPair = h("p", { class: "succeed-pair" });
  const updatePair = (to) => {
    summaryPair.replaceChildren(
      h("span", {}, "넘기는 비서 "), h("b", {}, retired),
      h("span", { "aria-hidden": "true" }, " → "),
      h("span", {}, "받는 비서 "), h("b", {}, to || "없음"),
    );
  };
  const initialTarget = candidates.includes(preferredTarget) ? preferredTarget : (candidates[0] || "");
  updatePair(initialTarget);
  const notice = h("p", { class: "succeed-error", role: "alert", tabIndex: -1, hidden: !refusal }, refusal);
  const showRefusal = (message) => {
    notice.textContent = message;
    notice.hidden = false;
    notice.scrollTop = 0;
    notice.focus({ preventScroll: true });
    notice.scrollIntoView({ block: "nearest" });
  };

  const body = [
    h("h2", { id: "dialog-title" }, `${retired}의 일 넘기기`),
    notice,
    connected
      ? h("p", { class: "succeed-warn" }, `아직 연결된 비서예요. ${retired}의 연결이 끊어지지는 않으며, 지금 옮긴 뒤에도 새 대화나 작업을 계속 맡길 수 있어요.`)
      : h("p", { class: "dim" }, `${retired}은(는) 지금 연결이 끊긴 비서예요.`),
    h("p", { class: "dim" }, "대화 자체와 비서 연결은 그대로 남아요. 넘겨받은 비서가 옛 대화 원문을 새로 볼 수 있게 되지는 않아요."),
    summaryPair,
    candidates.length > 0
      ? (() => {
        const fs = choices("받는 비서", candidates, initialTarget);
        fs.addEventListener("change", () => { notice.hidden = true; updatePair(chosen()); });
        return fs;
      })()
      : h("p", { class: "succeed-warn" }, "넘겨받을 수 있는 등록된 비서가 없어요. 먼저 다른 비서를 연결해 주세요."),
    h("div", { class: "succeed-list" },
      h("p", { class: "succeed-counts" }, `옮길 항목 총 ${counts.total}건 · 열린 작업 ${counts.tasks} · 메모 ${counts.memos} · 추적 요청 ${counts.watches}`),
      listGroup("열린 작업", tasks, (t) => `${t.id} · ${t.title} (차례 ${t.turn})` +
        (t.requester_only ? ` · 검수만 넘겨요. 담당은 ${t.worker} 그대로예요.` : "")),
      listGroup("메모", memos, (m) => `${m.id} · ${m.title}`),
      listGroup("추적 요청", watches, (w) => `${w.id} · ${w.title}${w.needs_review ? " · 종료 보고 검수 필요" : ""}`)),
    running.length > 0 && h("div", { class: "succeed-stay" },
      h("h3", {}, `옮겨지지 않는 항목 · 지금 돌리는 추적 (${running.length}건)`),
      h("p", { class: "dim" }, `${retired}이(가) 직접 돌리는 추적은 자동으로 옮겨지지 않아요.`),
      h("ul", {}, running.map((w) => h("li", {}, `${w.id} · ${w.title}`)))),
  ];

  succeedToken += 1;
  const token = succeedToken;
  whoReturn = retired;
  dialog.className = "succeed-dialog";
  if (candidates.length === 0) {
    dialog.replaceChildren(h("div", { class: "menu" }, ...body, button("닫기", () => dialog.close())));
  } else {
    const go = h("button", { class: "btn primary", type: "submit" }, "확인하고 넘기기");
    dialog.replaceChildren(h("form", {
      onsubmit: async (e) => {
        e.preventDefault();
        const successor = chosen();
        if (!onceByTarget.has(successor)) onceByTarget.set(successor, newOnce());
        const once = onceByTarget.get(successor);
        if (go.disabled) return;
        go.disabled = true;
        try {
          const out = await api("succession", { retired, successor, basis, once });
          if (token === succeedToken && dialog.open) dialog.close();
          toast(`${retired}의 항목 ${out.moved.length}건을 ${successor}에게 넘겼어요.`);
          await refresh(true);
        } catch (err) {
          const message = err.told ? err.message : "연결하지 못했어요. 잠시 뒤 다시 시도해 주세요.";
          if (token !== succeedToken || !dialog.open) return;
          showRefusal(message);
          if (err.told) {
            refresh(true);
            try {
              const fresh = await api(`succession/${encodeURIComponent(retired)}`);
              if (token !== succeedToken || !dialog.open) return;
              if (!fresh.counts?.total) { dialog.close(); toast(message); }
              else if (fresh.basis !== basis || !fresh.candidates.includes(successor)) renderSuccession(fresh, chosen(), message);
            } catch { /* keep the refusal visible even if the preview cannot reload */ }
          }
        } finally {
          go.disabled = false;
        }
      },
    }, ...body, h("div", { class: "buttons end" }, button("취소", () => dialog.close()), go)));
  }
  if (!dialog.open) dialog.showModal();
  if (refusal) showRefusal(refusal);
  else (dialog.querySelector("input[name=who]:checked") || dialog.querySelector("button"))?.focus({ preventScroll: true });
}

const fresh = (c) => c?.unread > 0 && h("span", { class: "unread", "aria-label": `읽지 않은 메시지 ${c.unread}개` }, String(c.unread));
/** A task under the words that asked for it: beside this conversation if it belongs here, or in the one it belongs to. */
function taskLine(t, here, label, ...more) {
  const away = t.chat && t.chat !== here;
  if (t.chat === here) return h("button", { class: `fate ${phase(t)[1]}`, type: "button", onclick: () => openTask(t.id) }, h("b", {}, label), more);
  return h("a", { class: `fate ${phase(t)[1]}`, href: away ? chatHash(t.chat) : taskHash(t.id) }, h("b", {}, label), more, away && fresh(chat(t.chat)), away && h("span", { "aria-hidden": "true" }, "›"));
}

/** Right under the last thing said while a result waits: what was said is no review, so here is the button for it. Whatever was said, it is the same. */
function reviewLine(m, data) {
  const live = data.results.filter((r) => r.live && r.after < m.id && (!m.task || m.task === r.task)), t = live.length === 1 && data.tasks[live[0].task];
  const over = data.results.filter((r) => r.expired && r.ended_by === m.id && cardOver(data.tasks[r.task]) && data.results.findLast((x) => x.task === r.task) === r).map((r) => data.tasks[r.task]);
  if (over.length) return over.map((t) => h("div", { class: "fate review" }, h("span", { class: "name" }, `${t.view === "failed" ? "요청" : "검수 요청"}이 답 없이 끝났어요 · ‘${t.title}’`), h("div", { class: "asides" }, renew(t))));
  if (!live.length) return null;
  if (!t) return h("a", { class: "fate mine", href: "#chats" }, h("b", {}, `검수할 결과 ${live.length}개`), h("span", {}, "보기 ›"));
  const failed = t.view === "failed", first = data.decisions.find((d) => d.task === t.id && WAITS.includes(d.status)), link = (label, onclick) => h("button", { class: "link", type: "button", onclick }, label);
  return h("div", { class: `fate ${cardOver(t) ? "" : "mine"} review` }, h("span", { class: "name" }, `‘${t.title}’ ${cardOver(t) ? "이야기 중이에요" : `아직 ${failed ? "안 정했어요" : "검수 전이에요"}`}`), h("div", { class: "asides" },
    !failed && (first ? link("먼저 고를 것 보기", () => jump(first.id)) : link("수락하고 끝내기", (e) => accept(e.currentTarget, t))), link(failed ? "다시 맡기기" : "고쳐 달라고 하기", () => sendBack(t, m.text))));
}
/** The box for what to change, with the words just said already in it. Nothing is sent before the user says so there. */
function sendBack(t, text) {
  const key = returnKey(t), had = drafts.get(key) || "";
  if (!had.includes(text)) drafts.set(key, had ? `${had}\n${text}` : text);
  opened.add(key);
  draw(true);
  jump(`R-${t.id}`);
  $(`ask-R-${t.id}`)?.querySelector("textarea")?.focus({ preventScroll: true });
}

const SETTLED = { declared: "비서가 남은 일이 없다고 했어요", tracked: "비서가 맡은 일에 연결했어요", done: "비서가 끝난 일로 정리했어요", not_a_promise: "비서가 약속이 아니라고 정리했어요" };
/** A warning that is gone, and who said why. The user can have it back. */
function settledLine(m) {
  const { how, by, at, reason, ref } = m.settled, key = `settled/${m.id}`;
  const proof = !ref ? null : ref.startsWith("T-") ? link(`근거: 작업 ${ref}`, taskHash(ref)) : ref.startsWith("W-") ? h("span", {}, `근거: 추적 ${ref}`) : ref.startsWith("H-") ? h("span", {}, "근거: 이 갈래를 보관함") : link(m.settled.result_chat ? "근거: 하위 갈래의 결과" : "근거: 그 뒤에 한 말", chatHash(m.settled.result_chat || route().id, ref));
  return h("details", { class: "fate settled", open: opened.has(key), ontoggle: (e) => (e.currentTarget.open ? opened.add(key) : opened.delete(key)) }, h("summary", {}, `맡은 기록 없음 · ${SETTLED[how]}`),
    h("div", {}, reason && h("p", {}, reason), proof, h("p", { class: "dim" }, `${by} · ${moment(at)}`),
      h("button", { class: "link", type: "button", onclick: (e) => send(e.currentTarget, () => api(`flag/${m.id}`, {}), () => toast("‘지연·진단’에 다시 표시했어요.")) }, "아직 할 일이에요 (다시 표시)")));
}
/** What became of a request, right under the words that made it. */
function fate(m, tasks, isLast, here, shownResult) {
  if (m.from !== "user") {
    const extra = [
      m.findings?.length > 0 && h("p", { class: "fate" }, `조사 결과 ${m.findings.length}건 분리 기록됨 · `, m.task && link("내용 보기", taskHash(m.task))),
    ].filter(Boolean);
    if (m.attested) return [h("p", { class: "fate" }, attestedReport, " ", link("근거 보기", taskHash(m.task))), ...extra];
    if (m.settled) return [settledLine(m), ...extra];
    if (m.legacy_warning) return [h("details", { class: "fate settled" }, h("summary", {}, "이전 표시 · 출처 미확인"), h("p", {}, "이전 표시의 명시적 책임 기록을 확인할 수 없어요. 실제로 남은 일이면 다시 표시할 수 있어요."), h("button", { class: "link", type: "button", onclick: (e) => send(e.currentTarget, () => api(`flag/${m.id}`, {}), () => toast("‘지연·진단’에 다시 표시했어요.")) }, "아직 할 일이에요 (다시 표시)")), ...extra];
    if (!m.loose) return extra.length ? extra : null;
    return [h("div", { class: "fate bad" }, h("span", {}, "맡은 기록 없음"), h("button", { class: "link", type: "button", onclick: (e) => send(e.currentTarget, () => api(`take/${m.id}`, { naming: 1 })) }, "작업으로 맡기기")), ...extra];
  }
  const t = m.task && m.how === "taken" && tasks[m.task];
  if (t) {
    if (!isLast || (t.chat === here && (needsMe(t) || talks(t) || (t.state !== "open" && shownResult(t.id))))) return null; // its card says it
    const said = { doing: t.next_check && `${moment(t.next_check)}까지`, stalled: "소식이 늦어요", sent: "비서가 받기 전" }[t.view];
    const title = (t.chat !== here && nameOf(chat(t.chat))) || t.title;
    return taskLine(t, here, phase(t)[0], said && h("span", {}, said), title !== m.text && h("span", { class: "name" }, title));
  }
  return m.waiting && m.late ? h("p", { class: "fate bad" }, `${span(m.at)}째 답이 없어요${m.read ? " · 읽음" : ""}`) : null;
}
/** What needs nobody's attention stands beside the time. */
const heard = (m) => m.from === "user" && (m.waiting ? !m.late && h("span", { title: m.read ? "비서가 이 메시지를 가져갔어요. 답은 아직이에요." : null }, m.read ? "읽음" : "아직 안 읽음") : m.how === "noted" && h("span", {}, m.asks_about ? "답을 기다리지 않기로 함" : "확인함"));

/** What the assistant put down as asked for with these words. */
function notedTasks(m, tasks, here) {
  const made = m.noted.map((id) => tasks[id]);
  if (!made.length) return null;
  const line = (t) => taskLine(t, here, phase(t)[0], h("span", { class: "name" }, (t.chat !== here && nameOf(chat(t.chat))) || t.title));
  const news = made.reduce((n, t) => n + (t.chat !== here && chat(t.chat)?.unread || 0), 0);
  return made.length === 1 ? line(made[0]) : h("div", { class: "noted" }, fold(`noted/${m.id}`, `이 말로 등록한 작업 ${made.length}개${news ? ` · 새 메시지 ${news}` : ""}`, made.map(line)));
}

/** A task was moved: from the conversation it left the way leads to the one it belongs to, and from there back to the words that asked for it. */
function shiftedLine(m, t, here, target) {
  const v = m.task_moved, left = v.from === here, first = t?.origin && t.origin.chat !== here ? t.origin : null, at = left ? v.to : v.from;
  const [to, href] = left ? (v.here ? [v.to, chatHash(v.to, v.message)] : t?.chat && t.chat !== here ? [t.chat, chatHash(t.chat)] : []) : first ? [first.chat, chatHash(first.chat, first.message)] : [at, chatHash(at, v.message)];
  return h("li", { class: `moved ${v.here ? "" : "off"} ${String(m.id) === target ? "target" : ""}`, "data-message": m.id }, h(href ? "a" : "p", href ? { href } : {}, h("span", { "aria-hidden": "true" }, "✓"), h("span", { class: "name" }, m.text),
    !v.here && h("span", {}, "· 지금은 다른 곳에 있어요"), href && h("span", {}, left ? `· ‘${nameOf(chat(to))}’ 보기 ›` : first ? "· 처음 맡긴 말 ›" : "· 옮기기 전 대화 ›")), h("time", {}, clock(new Date(m.at))));
}
/** Where a branch began that started from no message: its first words, which are only in it, and the way there. */
function beganLine(m, target) {
  const c = chat(m.began.chat), { here, text } = m.began, placeholder = c?.provisional && nameOf(c) === "새 갈래";
  const named = c && !placeholder && nameOf(c).trim() !== text.trim();
  return h("li", { class: `moved began ${here ? "" : "off"} ${String(m.id) === target ? "target" : ""}`, "data-message": m.id },
    h(c ? "a" : "p", c ? { href: chatHash(c.id), "aria-label": `${placeholder ? "새 갈래" : `새 갈래 ‘${nameOf(c)}’`} 열기. 첫 메시지: ${text}` } : {},
      h("span", { class: "row-top" }, sprout(), h("span", {}, "새 갈래"), named && h("b", { class: "name" }, nameOf(c)), !here ? h("span", {}, "· 지금은 다른 곳에 있어요 ›") : c?.archived ? h("span", {}, "· 보관됨 ›") : c && (fresh(c) || h("span", {}, "· 열기 ›"))),
      h("span", { class: "first" }, text)), h("time", {}, clock(new Date(m.at))));
}
/** Where a branch was moved to: said by the program, and leads there. Once it is elsewhere, it says so and leads there all the same. */
function movedLine(m, target) {
  const c = chat(m.moved?.chat), { here, undone } = m.moved || {};
  return h("li", { class: `moved ${here ? "" : "off"} ${String(m.id) === target ? "target" : ""}`, "data-message": m.id },
    h(c ? "a" : "p", c ? { href: chatHash(c.id) } : {}, h("span", { "aria-hidden": "true" }, "⑂"), h("span", { class: "name" }, m.text), c && here && !m.text.includes(`‘${c.title}’`) && h("span", { class: "name" }, `지금 이름은 ‘${c.title}’`),
      m.moved && !here ? h("span", {}, undone ? "· 되돌렸어요" : "· 지금은 다른 곳에 있어요") : c && (fresh(c) || h("span", {}, "· 열기 ›"))), h("time", {}, clock(new Date(m.at))));
}
/** The branches that start here. One that a task line above already leads to is not said twice. */
function branches(m, tasks, here) {
  const led = [...m.noted, m.from === "user" && m.how === "taken" && m.task].map((id) => id && tasks[id]?.chat);
  return m.threads.map(chat).filter((c) => c && !led.includes(c.id)).map((c) => h("a", { class: `branch ${c.archived ? "off" : ""}`, href: chatHash(c.id) },
    h("span", { "aria-hidden": "true" }, "⑂"), h("b", {}, c.title), c.archived ? h("span", {}, "· 보관됨") : fresh(c) || h("span", {}, "· 갈래 열기 ›"))).concat(m.left.map(chat).filter(Boolean).map((c) => h("a", { class: "branch off", href: chatHash(c.id) }, h("span", { "aria-hidden": "true" }, "⑂"), h("b", {}, c.title), h("span", {}, "· 다른 곳으로 옮긴 갈래 ›"))));
}

/* ---------- the words of a message, drawn as the Markdown they are written in ---------- */

// Only drawing: what is kept, sent, searched and quoted is the text as it was written. An image at an address stays a link.
// rich.js handles local formulas and SVG and requests the local Mermaid frame on a button press.
// What is not one of the forms below, or is an address not to be trusted, stays on the screen exactly as it was written.
const DEEP = 8, COLUMNS = 40, OPEN = 32; // nested lists or quotes, columns, and open emphasis: more than this is plain text
const MARKED = /[*_`\[|#$]|\\[>(]|~~~|https?:\/\/|^ {0,3}>|^[ \t]*(?:-|\d{1,3}[.)])[ \t]/im;
const sources = new WeakMap(); // bubble -> its message as it was written, where that differs from what is seen

// Only a confirmed conversation supplies a scope. Never use a cached preview or a
// task belonging to another assistant to infer access. W records are not in this view.
let writtenRefs = new Map(), writtenWanted = null, writtenLookup = null, writtenStop = null;
function indexWrittenRefs(data) {
  const refs = new Map(), owner = data?.chat?.who;
  const here = state?.chats?.find((c) => c.id === data?.chat?.id);
  if (!owner || here?.who !== owner || !state.assistants?.includes(owner) || state.hidden?.includes(owner)) return refs;
  for (const c of state.chats) {
    if (c.who === owner && /^H-[1-9]\d*$/.test(c.id) && typeof c.title === "string" && c.title)
      refs.set(c.id, { title: c.title, href: chatHash(c.id) });
  }
  for (const [id, t] of Object.entries(data.tasks || {})) {
    if (t.id === id && t.worker === owner && /^T-[1-9]\d*$/.test(id) && typeof t.title === "string" && t.title)
      refs.set(id, { title: t.title, href: taskHash(id) });
  }
  if (writtenLookup?.data === data)
    for (const [id, value] of writtenLookup.refs) refs.set(id, value);
  return refs;
}

// One bounded request for the confirmed view. Anything that cannot be established stays raw.
function requestWrittenRefs(data, wanted, refreshLookup = false) {
  if (!wanted || !wanted.size || wanted.size > 32 || (!refreshLookup && writtenLookup?.data === data)) return;
  const ids = [...wanted], key = route().key, owner = data.chat.who, gen = cacheGen, at = turn;
  const previous = writtenLookup;
  const retained = previous && previous.key === key && previous.owner === owner && previous.gen === gen ? previous.refs : new Map();
  const lookup = writtenLookup = { data, turn: at, key, owner, gen, ids, refs: retained };
  writtenStop?.abort();
  const stop = writtenStop = new AbortController();
  const valid = () => writtenLookup === lookup && current === data && turn === at && cacheGen === gen && route().key === key
    && state?.chats?.some((c) => c.id === data.chat.id && c.who === owner) && state.assistants.includes(owner) && !state.hidden?.includes(owner);
  fetch(`/api/refs/${data.chat.id}?ids=${encodeURIComponent(ids.join(","))}`, { cache: "no-store", signal: stop.signal })
    .then((r) => r.ok ? r.json() : null).then((answer) => {
      if (!valid() || !Array.isArray(answer?.refs)) return;
      const asked = new Set(ids), refs = new Map();
      for (const row of answer.refs) {
        if (!asked.has(row?.id) || typeof row.title !== "string" || !row.title) continue;
        const href = row.id.startsWith("T-") ? taskHash(row.id) : `/${row.id}`;
        if (safeLink(href)) refs.set(row.id, { title: row.title, href });
      }
      const changed = JSON.stringify([...lookup.refs]) !== JSON.stringify([...refs]);
      lookup.refs = refs;
      if (changed) draw();
    }).catch(() => {});
}

/** Where a link may lead: a page of 갈피 itself, or plain http(s) without a name, a password or hidden characters in it. Otherwise null. */
function safeLink(raw) {
  const own = /^(?:#(?:now|chats|task\/T-\d+|chat\/H-\d+(?:\/(?:\d+|[DCRP]-(?:T-)?\d+)?(?:\/T-\d+)?)?)|\/records(?:#[a-z]+)?|\/[TMWC]-\d+)$/;
  if (own.test(raw)) return { href: raw };
  if (!/^https?:\/\/[^/]/i.test(raw) || /[\s\\\p{Cc}\p{Cf}\p{Zl}\p{Zp}]|%(?:[01][0-9a-f]|7f)/iu.test(raw)) return null;
  let url;
  try { url = new URL(raw); } catch { return null; }
  if (!["http:", "https:"].includes(url.protocol) || !url.hostname || url.username || url.password) return null;
  const path = raw.slice(raw.indexOf("/", raw.indexOf("//") + 2)).replace(/^\/#/, "#");
  return url.origin === location.origin && own.test(path) ? { href: path } : { href: url.href, host: url.host };
}
const linkTo = (to, kids) => h("a", to.host ? { href: to.href, title: to.href, target: "_blank", rel: "noopener noreferrer" } : { href: to.href }, kids);

const BARE = /https?:\/\/[^\s<>"'`\\|\u0080-\uffff]+/iy;
const LINKED = /(!?)\[((?:[^\[\]\\]|\\.|\[[^\[\]]{0,200}\]){0,500})\]\([ \t]{0,9}(<[^<>\n]{1,2000}>|(?:[^\s()<>]|\([^\s()<>]{0,500}\)){1,2000})(?:[ \t]{1,9}"([^"\n]{0,300})")?[ \t]{0,9}\)/y;
const REFERENCE_LINK = /!?\[[^\[\]\n]{0,500}\]\[[^\[\]\n]{0,500}\]/y;
const INTERNAL_REF = /#([HTW]-[1-9]\d*)(?![\p{L}\p{N}_-])/uy;
const LETTER = /[\p{L}\p{N}_]/u;
/** May this run open or close emphasis? Stricter than Markdown where words written without it have such marks (3*4, a_b, *.py), looser where Korean follows at once (**말**은). */
const opens = (c, n, before, after) => after && !/\s/.test(after) && !(c === "*" && n === 1 ? /[.,/;:)!?]/ : /[/,;:)!?]/).test(after)
  && !(c === "*" && n > 1 ? /[A-Za-z0-9]/ : LETTER).test(before);
const closes = (c, n, before, after) => before && !/\s/.test(before) && !(c === "_" ? LETTER : n === 1 ? /[A-Za-z0-9]/ : /[]/).test(after);

/** The marks within one paragraph -> strings and elements. Every character is looked at a bounded number of times, whatever is written. */
function inline(text, linked = false, literalRefs = false) {
  // Structured quotes propagate literalRefs, including nested headings, lists and tables.
  // Unparsed quoted paragraphs (including lazy continuation) and indented code stay literal too.
  const literalParagraph = /(?:^|\n)[ \t]*>/.test(text) || /(?:^|\n)(?: {4}|\t)/.test(text);
  const out = [], stack = [], ticks = new Map();
  const otherUrls = new Map();
  for (const m of text.matchAll(/(?:\bwww\.|:\/\/)[^\s<>"'`]+/g))
    otherUrls.set(m.index, m.index + m[0].length);
  const quotes = new Map(), ends = { '"': '"', "'": "'", '“': '”', '‘': '’', '「': '」', '『': '』' };
  let quote = null;
  for (let p = 0; p < text.length; p += 1) {
    const ch = text[p];
    if (quote && ch === quote.end && text[p - 1] !== "\\" && !(ch === "'" && LETTER.test(text[p + 1] || ""))) {
      quotes.set(quote.at, p + 1); quote = null;
    } else if (!quote && ends[ch] && text[p - 1] !== "\\" && !(ch === "'" && LETTER.test(text[p - 1] || ""))) quote = { at: p, end: ends[ch] };
  }
  for (const m of text.matchAll(/`+/g)) { if (!ticks.has(m[0].length)) ticks.set(m[0].length, []); ticks.get(m[0].length).push(m.index); }
  for (const list of ticks.values()) list.reverse(); // the next one is at the end
  const put = (x) => { if (typeof x === "string" && typeof out.at(-1) === "string" && stack.at(-1)?.at !== out.length - 1) out[out.length - 1] += x; else out.push(x); };
  let i = 0, plain = 0, quotedUntil = 0, protectedUntil = 0;
  const flush = () => { if (i > plain) put(text.slice(plain, i)); };
  const skip = (to) => { i = plain = to; };
  while (i < text.length) {
    const c = text[i];
    if (quotes.has(i)) quotedUntil = quotes.get(i);
    if (otherUrls.has(i)) protectedUntil = Math.max(protectedUntil, otherUrls.get(i));
    if (c === "$" || (c === "\\" && text[i + 1] === "(")) {
      const { tex, to } = richTexAt(text, i), drawn = tex !== undefined && richMath(tex, false);
      if (drawn) { flush(); put(drawn); skip(to); } else i = to; // not drawn: as it was written, all of it
      continue;
    }
    if (c === "\\" && /[*_`\[\]#|>]/.test(text[i + 1] || " ")) { flush(); put(text[i + 1]); skip(i + 2); continue; }
    if (c === "`") {
      let n = 1;
      while (text[i + n] === "`") n += 1;
      const list = ticks.get(n);
      while (list?.length && list.at(-1) <= i) list.pop();
      if (!list?.length) { i += n; continue; }
      const end = list.at(-1), code = text.slice(i + n, end);
      flush();
      put(h("code", {}, /^ .*[^ ].* $/s.test(code) ? code.slice(1, -1) : code));
      skip(end + n);
      continue;
    }
    if (!linked && (c === "[" || (c === "!" && text[i + 1] === "["))) {
      LINKED.lastIndex = i;
      const m = LINKED.exec(text), to = m && safeLink(m[3].replace(/^<(.*)>$/, "$1"));
      if (to && (m[2].trim() || m[1])) {
        const label = m[2], elsewhere = to.host && /^\s*(?:https?:|www\.|[\w-]+(?:\.[\w-]+)+(?:[/:?#]|\s*$))/i.test(label) && !label.toLowerCase().includes(to.host.toLowerCase());
        flush();
        if (m[1]) put("[그림] ");
        put(linkTo(to, label.trim() ? inline(label, true) : to.href));
        if (elsewhere) put(h("span", { class: "md-host" }, ` (${to.host})`)); // the words are an address, but another one
        skip(i + m[0].length);
        continue;
      }
      if (m) { i += m[0].length; continue; } // as it was written, all of it
      REFERENCE_LINK.lastIndex = i;
      const reference = REFERENCE_LINK.exec(text);
      if (reference) protectedUntil = Math.max(protectedUntil, i + reference[0].length);
    }
    if (!linked && (c === "h" || c === "H") && !/[A-Za-z0-9]/.test(text[i - 1] || "")) {
      BARE.lastIndex = i;
      const m = BARE.exec(text);
      if (m) {
        let end = m[0].length, over = m[0].split(")").length - m[0].split("(").length;
        const cut = LETTER.test(text[i + end] || "") && /[/=_-]/.test(m[0][end - 1]); // does "/한글" belong to it or not? Rather no link than a wrong one
        while (end && (/[.,;:!?*_~\]]/.test(m[0][end - 1]) || (m[0][end - 1] === ")" && over > 0))) { if (m[0][end - 1] === ")") over -= 1; end -= 1; }
        const to = !cut && end < 2000 && safeLink(m[0].slice(0, end));
        if (to) { flush(); put(linkTo(to, m[0].slice(0, end))); skip(i + end); } else i += m[0].length;
        continue;
      }
    }
    if (!linked && !literalRefs && !literalParagraph && i >= quotedUntil && i >= protectedUntil && c === "#" && !/[\p{L}\p{N}_/#-]/u.test(text[i - 1] || "")) {
      INTERNAL_REF.lastIndex = i;
      const m = INTERNAL_REF.exec(text);
      const ref = m && writtenRefs.get(m[1]);
      if (ref) { flush(); put(h("a", { href: ref.href, "data-written-ref": m[0] }, ref.title)); skip(i + m[0].length); continue; }
      if (m && writtenWanted && /^[TW]-[1-9]\d{0,11}$/.test(m[1]) && writtenWanted.size <= 32) writtenWanted.add(m[1]);
    }
    if (c === "*" || c === "_") {
      let n = 1;
      while (text[i + n] === c) n += 1;
      const before = text[i - 1] || "", after = text[i + n] || "";
      flush();
      skip(i + n);
      if (n > 3) { put(c.repeat(n)); continue; }
      while (n > 0) {
        const fits = (o) => o.c === c && o.n <= n && closes(c, o.n, before, after);
        let k = stack.findLastIndex((o) => fits(o) && o.n === n);
        if (k < 0) k = stack.findLastIndex(fits);
        if (k < 0) break;
        const { at, n: size } = stack[k];
        stack.length = k;
        const kids = out.splice(at).slice(1);
        if (c === "_" && size === 2 && kids.length === 1 && /^\w+$/.test(kids[0])) put(`__${kids[0]}__`); // __init__ is a name
        else put(h(size === 2 ? "strong" : "em", {}, kids));
        n -= size;
      }
      for (const size of n === 3 ? [2, 1] : n ? [n] : []) {
        if (!opens(c, n, before, after)) { put(c.repeat(size)); continue; }
        if (stack.length === OPEN) stack.shift();
        out.push(c.repeat(size));
        stack.push({ c, n: size, at: out.length - 1 });
      }
      continue;
    }
    i += 1;
  }
  flush();
  return out;
}
/** Emphasis does not reach over an empty line; the empty lines themselves stay. */
const words = (text, literalRefs = false) => text.split(/(\n[ \t\r]*\n\s*)/).flatMap((part, i) => (i % 2 ? [part] : inline(part, false, literalRefs)));

const FENCE = /^ {0,3}(`{3,}|~{3,})([^`]*)$/, HEADING = /^ {0,3}(#{1,6})[ \t]+(\S.*)$/, QUOTE = /^ {0,3}>[ \t]?/;
const ITEM = /^( {0,3})([-*]|\d{1,3}[.)])([ \t]+)(\S.*)$/, DATE = /^\d{1,2}\.(?:\s|$)/; // "12. 24. 출시" is a day, not the twelfth of a list
const item = (line) => { const m = ITEM.exec(line); return m && !(m[2].length > 1 && DATE.test(m[4])) && !/^([-*])(?:[ \t]*\1)+[ \t]*$/.test(m[2] + m[4]) ? m : null; };
/** "제목 ##" -> "제목" */
function untailed(title) {
  const t = title.trimEnd();
  let end = t.length;
  while (end && t[end - 1] === "#") end -= 1;
  return end < t.length && end && /\s/.test(t[end - 1]) ? t.slice(0, end).trimEnd() : t;
}
const indent = (line) => /^ */.exec(line)[0].length;
/** Moved to the left by so many columns, and otherwise as it was written. A tab takes four. */
function cut(line, columns) {
  let at = 0, i = 0;
  for (; at < columns && (line[i] === " " || line[i] === "\t"); i += 1) at += line[i] === "\t" ? 4 : 1;
  return " ".repeat(Math.max(0, at - columns)) + line.slice(i);
}
/** The cells of a row; "\|" is within one. */
const cells = (line) => line.trim().replace(/^\|/, "").replace(/(^|[^\\])\|$/, "$1").split("|")
  .reduce((all, x) => { if (all.at(-1)?.endsWith("\\")) all.push(`${all.pop()}|${x}`); else all.push(x); return all; }, []).map((x) => x.trim());
const rule = (line) => { if (!line || !/^[\s|:-]+$/.test(line) || !line.includes("|") || !line.includes("-")) return null; const c = cells(line); return c.every((x) => /^:?-+:?$/.test(x)) ? c : null; };
/** What may be wider than the screen moves sideways by itself, by finger, wheel and keyboard. */
const sideways = (css, label, kids) => h("div", { class: `md-wide ${css}`, tabIndex: 0, role: "group", "aria-label": label }, kids);

// A bounded local lexer. It creates text nodes only and leaves unknown languages plain.
function codeColour(kind, code, target) {
  const lang = kind.toLowerCase().split(/\s/)[0];
  const words = {
    javascript: "const let var function return if else for while class new async await throw try catch import export from true false null undefined",
    python: "def class return if elif else for while in is not and or import from as try except finally raise with async await True False None pass lambda yield",
    json: "true false null", bash: "if then else fi for do done in function local export return",
  };
  const aliases = { js: "javascript", jsx: "javascript", ts: "javascript", typescript: "javascript", py: "python", sh: "bash", shell: "bash" };
  const name = Object.hasOwn(aliases, lang) ? aliases[lang] : lang;
  const keywords = Object.hasOwn(words, name) ? words[name] : null;
  if (!keywords || code.length > 20000) return;
  const set = new Set(keywords.split(" "));
  const tokens = /(?:\/\/[^\n]*|#[^\n]*|\/\*[\s\S]*?\*\/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|\b\d+(?:\.\d+)?\b|\b[A-Za-z_$][\w$]*\b)/g;
  let at = 0, match;
  target.textContent = "";
  while ((match = tokens.exec(code))) {
    const value = match[0];
    target.append(document.createTextNode(code.slice(at, match.index)));
    const type = /^(?:\/\/|\/\*|#)/.test(value) ? "comment" : /^["'`]/.test(value) ? "string" : /^\d/.test(value) ? "number" : set.has(value) ? "keyword" : "";
    target.append(type ? h("span", { class: `code-${type}` }, value) : document.createTextNode(value));
    at = tokens.lastIndex;
  }
  target.append(document.createTextNode(code.slice(at)));
}

/** A block of code under a line of its own with what language it is and a button. The button has no text in the page, so what is selected, copied or looked for is only what was written. */
function fenced(kind, code) {
  const text = h("code", {}, code);
  codeColour(kind, code, text);
  return h("div", { class: "md-fence" }, h("div", { class: "md-bar" }, h("span", { class: "md-kind" }, kind), code && h("button", { class: "md-copy", type: "button", "aria-label": "코드 복사", onclick: () => copyCode(code, text) })),
    sideways("md-code", "코드", h("pre", {}, text)));
}
/** Where the browser does not let it be copied, it is selected, to be copied by hand. */
async function copyCode(code, el) {
  try {
    await navigator.clipboard.writeText(code);
    toast("코드를 복사했어요.");
  } catch {
    if (el.isConnected) getSelection().selectAllChildren(el);
    toast(el.isConnected ? "복사하지 못했어요. 선택해 둔 코드를 직접 복사해 주세요." : "복사하지 못했어요. 다시 눌러 주세요.");
  }
}

function table(lines, i, sides, literalRefs) {
  const side = sides.map((x) => (/^:.*:$/.test(x) ? "middle" : x.endsWith(":") ? "right" : null)), all = [cells(lines[i])], rows = [];
  let to = i + 2;
  for (; to < lines.length && lines[to].includes("|") && lines[to].trim(); to += 1) all.push(cells(lines[to]));
  const most = Math.max(...all.map((x) => x.length)), row = (line, tag) => h("tr", { class: line.length < most && "short" }, line.map((x, n) => h(tag, { class: `${side[n] || ""} ${x.length > 16 ? "long" : ""}`.trim() || null, scope: tag === "th" && "col" }, inline(x, false, literalRefs))));
  rows.push(...all.slice(1).map((x) => row(x, "td")));
  return [sideways("md-table", "표", h("table", {}, h("thead", {}, row(all[0], "th")), rows.length > 0 && h("tbody", {}, rows))), to];
}

function list(lines, i, depth, literalRefs) {
  const first = item(lines[i]), base = first[1].length, numbered = first[2].length > 1, rows = [];
  let loose = false;
  while (i < lines.length) {
    const m = item(lines[i]);
    if (!m || (m[2].length > 1) !== numbered || m[1].length > base + 1) break;
    const inner = [];
    let to = i + 1, fence = FENCE.exec(m[4])?.[1], own = fence ? lines[i].length - m[4].length : 0; // fence: what is in a block of code keeps its tabs and spaces
    for (; to < lines.length; to += 1) {
      if (!lines[to].trim()) { inner.push(fence ? cut(lines[to], own) : ""); continue; }
      const l = lines[to].replace(/^[ \t]+/, (x) => x.replaceAll("\t", "    ")), deep = indent(l);
      if (deep < base + 2) break;
      own ||= deep; // what is below it is moved to the left as far as its first line
      const here = l.slice(Math.min(own, deep)), mark = FENCE.exec(here)?.[1];
      inner.push(fence ? cut(lines[to], Math.min(own, deep)) : here);
      if (!fence) fence = mark;
      else if (here.trim() === mark && mark[0] === fence[0] && mark.length >= fence.length) fence = null;
    }
    let gap = 0;
    while (inner.length && !inner.at(-1)) { inner.pop(); gap += 1; }
    rows.push(h("li", {}, h("span", { class: "md-mark", "aria-hidden": !numbered && "true" }, `${numbered ? m[2] : "•"} `), blocks([m[4], ...inner], depth + 1, literalRefs).nodes));
    const next = to < lines.length && item(lines[to]);
    if (!next || (next[2].length > 1) !== numbered) { i = to - gap; break; }
    loose ||= gap > 0;
    i = to;
  }
  return [h(numbered ? "ol" : "ul", { class: `md-list ${loose ? "loose" : ""}`, role: "list" }, rows), i];
}

/** Consecutive quote lines, including a lazy paragraph continuation. Code and
    other block forms do not absorb an unmarked line. Nesting shares DEEP. */
function quote(lines, i, depth) {
  const inner = [];
  let fence = null, lazy = false;
  for (; i < lines.length; i += 1) {
    const line = lines[i], mark = QUOTE.exec(line);
    if (!mark && (!lazy || !line.trim() || FENCE.test(line) || HEADING.test(line) || item(line)
        || /^ {0,3}(?:[-*_][ \t]*){3,}$/.test(line) || /^ {0,3}\$\$/.test(line)
        || (line.includes("|") && rule(lines[i + 1])))) break;
    const text = mark ? line.slice(mark[0].length) : line;
    inner.push(text);
    let leaf = text, level = 0, prefix;
    while (level < DEEP && (prefix = QUOTE.exec(leaf))) { leaf = leaf.slice(prefix[0].length); level += 1; }
    if (fence && level < fence.level) fence = null; // a nested quoted fence ended with its container
    const code = FENCE.exec(leaf)?.[1];
    if (fence) {
      if (level === fence.level && code && leaf.trim() === code && code[0] === fence.mark[0] && code.length >= fence.mark.length) fence = null;
      lazy = false;
    } else if (code) { fence = { mark: code, level }; lazy = false; }
    else lazy = Boolean(leaf.trim()) && !QUOTE.test(leaf) && !HEADING.test(leaf) && !item(leaf)
      && !/^ {0,3}\$\$/.test(leaf) && !/^ {0,3}(?:[-*_][ \t]*){3,}$/.test(leaf);
  }
  return [h("blockquote", { class: "md-quote" }, blocks(inner, depth + 1, true).nodes), i];
}

/** Lines -> what to draw, and whether there is more in it than running words. */
function blocks(lines, depth = 0, literalRefs = false) {
  const nodes = [];
  let text = [], some = false;
  const flush = (last) => {
    const whole = last && !some; // running words only: as they were written, to the last empty line
    let from = 0, to = text.length;
    if (!whole) { while (from < to && !text[from].trim()) from += 1; while (from < to && !text[to - 1].trim()) to -= 1; }
    const said = from < to && words(text.slice(from, to).join("\n"), literalRefs);
    if (said) nodes.push(whole || (depth && !nodes.length) ? said : h("div", { class: "md-text" }, said)); // the first words of a list item stay on the line of its mark
    text = [];
  };
  const add = (node) => { flush(false); some = true; nodes.push(node); };
  for (let i = 0; i < lines.length;) {
    const line = lines[i];
    let m;
    if ((m = FENCE.exec(line))) {
      const pad = indent(line), end = new RegExp(`^ {0,3}${m[1][0]}{${m[1].length},}\\s*$`), code = [];
      for (i += 1; i < lines.length && !end.test(lines[i]); i += 1) code.push(lines[i].slice(Math.min(pad, indent(lines[i]))));
      const closed = i < lines.length, kind = m[2].trim(), text = code.join("\n");
      i += 1;
      add((closed && richFigure(kind, text)) || fenced(kind, text));
    } else if (depth < DEEP && QUOTE.test(line)) {
      const [node, to] = quote(lines, i, depth);
      add(node);
      i = to;
    } else if ((m = richMathBlock(lines, i))) {
      add(m[0]);
      i = m[1];
    } else if ((m = HEADING.exec(line))) {
      const size = m[1].length; // the name of the conversation is the first heading of the page
      add(h(`h${Math.min(size + 1, 6)}`, { class: `md-head size-${Math.min(size, 3)}` }, inline(untailed(m[2]), false, literalRefs)));
      i += 1;
    } else if (line.includes("|") && (m = rule(lines[i + 1])) && m.length <= COLUMNS && m.length === cells(line).length) {
      const [node, to] = table(lines, i, m, literalRefs);
      add(node);
      i = to;
    } else if (depth < DEEP && item(line)) {
      const [node, to] = list(lines, i, depth, literalRefs);
      add(node);
      i = to;
    } else {
      text.push(line);
      i += 1;
    }
  }
  flush(true);
  return { nodes: nodes.flat(), some };
}

/** An element that holds the words, drawn; where there is nothing to draw, or drawing fails, as they are. blocky: the element when there is more in it than running words. */
function written(text, css, tag, blocky, props = {}, owner) {
  if (MARKED.test(text)) try {
    richMessage(owner);
    const { nodes, some } = blocks(text.split(/\r?\n/)), el = h(some ? blocky : tag, { class: `${css} ${some ? "md" : ""}`, ...props }, nodes);
    if (el.textContent !== text) sources.set(el, text);
    return el;
  } catch { /* whatever happens, the words are there */ }
  return h(tag, { class: css, ...props }, text);
}
const bubble = (text, onclick, owner) => written(text, "bubble", "div", "div", { onclick: (e) => e.target.closest("a, button") || onclick(e) }, owner);
/** The body of a card the user answers, drawn like a message. Titles, options, buttons and what the program says about the card stay as they are. */
const prose = (text, css = "", tag = "div") => written(text, `prose ${css}`.trim(), tag, "div");
/** The same after a few words of the program, on their line while it is only running words. */
const labelled = (label, text) => h("div", { class: "led" }, label, prose(text));
/** A piece of evidence. One that is nothing but an address leads there, where that address can be trusted. */
function evidenceItem(text) {
  const to = /^https?:\/\/\S+$/.test(text) && safeLink(text);
  return h("li", {}, to ? linkTo(to, text) : prose(text, "", "span"));
}
/** Who copies a whole message gets it as it was written, marks and all; who copies a part gets what is seen. */
document.addEventListener("copy", (e) => {
  const chosen = getSelection(), tight = (x) => x.replace(/\s+/g, "");
  if (!chosen.rangeCount || chosen.isCollapsed || e.target.closest?.("textarea, input")) return;
  const range = chosen.getRangeAt(0);
  const node = range.commonAncestorContainer, ref = (node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement)?.closest?.("a[data-written-ref]");
  if (ref && String(chosen) === ref.textContent) { e.clipboardData.setData("text/plain", ref.dataset.writtenRef); e.preventDefault(); return; }
  if (range.startContainer === range.endContainer && range.startContainer.matches?.("pre code")) return; // chosen by copyCode: the code and not its marks
  const over = [...main.querySelectorAll(".bubble, .prose"), ...dialog.querySelectorAll(".prose")].filter((b) => range.intersectsNode(b));
  if (over.length !== 1 || !sources.has(over[0]) || tight(String(chosen)) !== tight(over[0].innerText)) return;
  e.clipboardData.setData("text/plain", sources.get(over[0]));
  e.preventDefault();
});
// WebKit does not focus inline scroll containers automatically. Measure after
// layout, so short formulas do not add a tab stop apiece.
const inlineMath = ".tex:not(.display)";
const mathWatch = new ResizeObserver((entries) => {
  const widths = entries.map(({ target }) => target.scrollWidth > target.clientWidth);
  entries.forEach(({ target }, i) => {
    if (widths[i]) target.tabIndex = 0;
    else target.removeAttribute("tabindex");
  });
});

/** The wide tables, the code, its buttons and the links in what is drawn by name, to put back how far they were moved and where the keyboard was when the
 * screen is drawn again. A message goes by its number, the body of a card by its words. */
function wides() {
  const seen = new Map();
  return [...main.querySelectorAll(".message .bubble, .prose")].flatMap((b) => {
    const name = b.classList.contains("bubble") ? b.parentElement.dataset.message : b.textContent, n = seen.get(name) || 0;
    seen.set(name, n + 1);
    const controls = [...b.querySelectorAll(".md-wide, .md-copy, .md-view, a")].map((el, i) => [JSON.stringify([name, n, i]), el]);
    const formulas = [...b.querySelectorAll(inlineMath)].map((el, i) => [JSON.stringify([name, n, "tex", i]), el]);
    return controls.concat(formulas);
  });
}

function selectReply(id, m) {
  if (m) replyingTo.set(id, { ...m }); // each choice is its own, also of the same words
  else replyingTo.delete(id);
  draw(true);
  main.querySelector(".composer textarea")?.focus();
}
const excerpt = (m) => (m.from === "user" ? "나" : m.from) + " · " + Array.from(m.text).slice(0, 100).join("");
function replyLink(here, m, compact = false) {
  return h("a", { href: chatHash(here, m.id), class: compact ? "link short-ref" : "quote", "aria-label": "답장 원문 보기 · " + excerpt(m),
    onclick: (e) => { if (!e.metaKey && !e.ctrlKey && !e.shiftKey) { e.preventDefault(); leadTo({ chat: here, message: m.id }); } } },
    compact ? "↩ 원문" : "↩ " + excerpt(m));
}

// Spend the shared screen budget before cards and panel copies. Keep the timeline,
// unread boundary and task context in their original forward pass.
function messageBodies(data) {
  const bodies = new Map();
  const cards = new Set([...data.questions, ...(data.withdrawn_questions ?? []), ...(data.completed_questions ?? [])].map((q) => q.id));
  for (let i = data.messages.length - 1; i >= 0; --i) {
    const m = data.messages[i];
    if (m.from === "system" || (m.from !== "user" && m.contact && cards.has(m.contact))) continue;
    const pick = (e) => { // a tap shows what can be done with these words, another one hides it again
      if (String(getSelection())) return;
      const li = e.currentTarget.parentElement, on = picked !== m.id;
      for (const x of main.querySelectorAll(".picked")) x.classList.remove("picked");
      li.classList.toggle("picked", on);
      picked = on ? m.id : null;
      if (on) li.querySelector(".meta").scrollIntoView({ block: "nearest" });
    };
    bodies.set(m, bubble(m.text, pick, m.id));
  }
  return bodies;
}

function bubbles(data, target, bodies) {
  const items = [], { messages, tasks } = data, here = data.chat.id, open = !data.chat.archived && state.assistants.includes(data.chat.who);
  const answeredBy = new Map((data.completed_questions ?? []).map((q) => [q.id, q])); // one pass, not a search per message
  const first = messages[0]?.id ?? Infinity, whole = messages.length < 300; // an old decision among messages not shown is left out, unless it still waits
  const cards = (list) => (list.length ? [h("li", { class: `asked ${list.some((d) => d.permission) ? "permission-card" : ""}` }, h("div", { class: "set" }, list.filter((d) => WAITS.includes(d.status)).length > 1 && h("p", { class: "label" }, "함께 정할 것"),
    list.map((d) => h("div", { id: `ask-${d.id}`, tabIndex: -1 }, decisionBox(d, tasks[d.task])))))] : []);
  const results = (list) => list.map((r) => h("li", { class: `asked ${consentOn(r, data) ? "permission-card" : ""}` }, resultCard(r, data)));
  const after = (from, upto) => [...cards(data.decisions.filter((d) => d.after >= from && d.after < upto)), ...results(data.results.filter((r) => r.after >= from && r.after < upto))];
  const many = data.own.length > 1; // where there is only one task, what is said about it needs no name
  const early = data.questions.filter((q) => !messages.some((m) => m.contact === q.id && m.from !== "user")); // asked before the first message shown
  const spoken = messages.findLast((m) => m.from === "user" && !m.auto && !m.contact && !m.asks_about && m.how !== "taken"); // the last of the user's own words
  let last = null, line = false, subject = null; // subject: the task the words above are plainly about
  const shownResult = (id) => data.results.some((r) => r.task === id), end = messages.findLast((m) => m.from !== "system" && !m.threads.length && !data.questions.some((q) => q.id === m.contact))?.id;
  items.push(...cards(data.decisions.filter((d) => d.after < first && (whole || WAITS.includes(d.status)))), ...results(data.results.filter((r) => r.after < first && (whole || r.live || consentOn(r, data)))));
  items.push(...early.map((q) => h("li", { class: `asked ${q.permission ? "permission-card" : ""}` }, questionCard(q, tasks[q.ref], `say/${here}`))));
  for (const [i, m] of messages.entries()) {
    const label = day(new Date(m.at));
    if (label !== last) items.push(h("li", { class: "day" }, label));
    last = label;
    if (m.from === "system") {
      items.push(m.began ? beganLine(m, target) : m.task_moved ? shiftedLine(m, tasks[m.task], here, target) : movedLine(m, target), ...after(m.id, messages[i + 1]?.id ?? Infinity));
      continue;
    }
    if (!line && m.from !== "user" && m.id > data.read0) { line = true; items.push(h("li", { class: "new-line" }, "새 메시지")); }
    const mine = m.from === "user", twin = messages.findLast((x) => x.task === m.task && x.how === "taken" && x.from === "user");
    const plain = mine && m.how !== "taken" && !m.asks_about, question = !mine && m.contact && data.questions.find((q) => q.id === m.contact);
    const under = m.task || m.said_under; // said_under: a loose answer to words the user put on that task. It names it here and nowhere else.
    const named = under && m.how !== "taken" && under !== subject && (many || !data.own.includes(under)) && tasks[under];
    const became = fate(m, tasks, twin === m, here, shownResult), beside = after(m.id, messages[i + 1]?.id ?? Infinity);
    const carded = [...data.decisions, ...data.results].findLast((x) => x.after >= m.id && x.after < (messages[i + 1]?.id ?? Infinity));
    subject = carded ? carded.task : m.how === "taken" && !became ? null : m.task || subject;
    const back = m.asks_about && (data.decisions.find((d) => d.id === m.asks_about)?.title || "질문");
    const attachments = m.files && h("ul", { class: "files", "aria-label": "첨부" }, m.files.map(fileItem));
    if (question) {
      items.push(h("li", { class: `asked ${question.permission ? "permission-card" : ""} ${String(m.id) === target ? "target" : ""}`, "data-message": m.id }, questionCard(question, tasks[m.task], `say/${here}`), attachments, h("div", { class: "meta" }, h("time", {}, clock(new Date(m.at))))), ...beside);
      continue;
    }
    const gone = !mine && m.contact && data.withdrawn_questions?.find((q) => q.id === m.contact);
    if (gone) {
      items.push(h("li", { class: `asked ${gone.permission ? "permission-card" : ""} ${String(m.id) === target ? "target" : ""}`, "data-message": m.id }, goneQuestion(gone, tasks[m.task]), attachments, h("div", { class: "meta" }, h("time", {}, clock(new Date(m.at)))), branches(m, tasks, here)), ...beside);
      continue;
    }
    const answered = !mine && m.contact && answeredBy.get(m.contact);
    if (answered) {
      items.push(h("li", { class: `asked ${answered.permission ? "permission-card" : ""} ${String(m.id) === target ? "target" : ""}`, "data-message": m.id },
        m.previews?.map((p) => replyLink(here, p)), answeredQuestion(answered, tasks[m.task]), attachments,
        h("div", { class: "meta" }, h("time", {}, clock(new Date(m.at)))), branches(m, tasks, here)), ...beside);
      continue;
    }
    const adjacent = !mine && m.previews?.length === 1 && m.previews[0].id === messages[i - 1]?.id;
    const body = bodies.get(m);
    if (open && !m.auto && (mine || m.from === data.chat.who)) swipeReplies.set(body, () => selectReply(here, m));
    items.push(h("li", { class: `message ${mine ? "from-me" : "theirs"} ${String(m.id) === target ? "target" : ""} ${picked === m.id ? "picked" : ""}`, "data-message": m.id },
      h("span", { class: "sr-only" }, mine ? "나" : m.from), !adjacent && m.previews?.map((p) => replyLink(here, p)), back && h("p", { class: "about" }, `‘${back}’에 대해 물어봄`), !back && named && h("p", { class: "about" }, h("button", { class: "link quiet", type: "button", onclick: () => (named.chat === here ? openTask(named.id) : location.assign(taskHash(named.id))) }, `‘${named.title}’ 작업`)), body,
      attachments,
      !mine && data.ended_questions.includes(m.contact) && h("p", { class: "fate" }, "끝난 일의 질문이라 답하지 않아도 돼요"),
      h("div", { class: "meta" }, h("time", {}, clock(new Date(m.at))), heard(m),
        adjacent && replyLink(here, m.previews[0], true),
        open && !m.auto && (mine || m.from === data.chat.who) && h("button", { class: "link act", type: "button", "aria-label": "답장 · " + excerpt(m), onclick: () => selectReply(here, m) }, "답장"),
        open && h("button", { class: `link act ${m.id === end ? "stays" : ""}`, type: "button", onclick: () => branchDialog(data.chat.who, m) }, "갈래로 이어가기"),
        plain && !m.contact && h("button", { class: "link act", type: "button", onclick: (e) => send(e.currentTarget, () => api(`take/${m.id}`, { naming: 1 }), () => toast("작업으로 맡겼어요.")) }, "작업으로 맡기기")),
      became, m === spoken && reviewLine(m, data), notedTasks(m, tasks, here), branches(m, tasks, here)), ...beside);
  }
  return h("ol", { class: "messages" }, items);
}

function listToggleButton() {
  return h("button", {
    class: "list-toggle",
    type: "button",
    "aria-label": "대화 목록",
    title: "대화 목록",
    "aria-controls": "sidebar",
    "aria-expanded": String(mobileListOpen),
    onclick: () => setMobileListOpen(!mobileListOpen),
  }, listToggleIcon());
}
function head(title, sub, back, face, ...tools) {
  return h("header", { class: "head" }, h("a", { class: "back", href: back, "aria-label": "뒤로" }, "‹"), face, h("div", { class: "head-text" }, h("h1", {}, title), sub), tools);
}
function branchHead(title, top, sub, back, face, ...tools) {
  return h("header", { class: "head" }, listToggleButton(), face, h("div", { class: "head-text" }, top, h("h1", {}, title), sub), tools);
}
/** Existing assistant avatar linked to that assistant's root conversation. */
function rootAvatarLink(who, currentId = null) {
  const root = state?.chats?.find((x) => x.who === who && x.base);
  if (!root) return avatar(who);
  const here = root.id === currentId;
  return h("a", {
    class: "head-root-link",
    href: chatHash(root.id),
    title: here ? `${who} 기본 대화` : `${who} 기본 대화로 이동`,
    "aria-label": here ? `${who} 기본 대화 (현재 대화)` : `${who} 기본 대화로 이동`,
    "aria-current": here ? "page" : null,
  }, avatar(who));
}
/** Original fork point when a branch has been moved away from its original parent. */
function movedOriginOf(c, data = null) {
  const pt = c?.points?.first || (data?.first ? { chat: data.first.chat, message: data.first.id } : null);
  if (!pt || !pt.chat || pt.chat === c.parent) return null;
  const orig = chat(pt.chat);
  return orig ? { ...pt, orig } : null;
}
/** Small lineage row above the branch title: current parent breadcrumb + distinct original origin badge if moved. */
function headTop(above, origin = null, readonly = false) {
  const originEl = origin && (() => {
    const label = `원래 출발: ${nameOf(origin.orig)}${origin.orig.archived ? " (보관됨)" : ""}`;
    if (readonly) return h("span", { class: "origin-link", title: label }, label);
    return h("a", {
      class: "origin-link",
      href: chatHash(origin.chat, origin.message),
      title: `${nameOf(origin.orig)} 대화의 처음 갈라진 말로 이동`,
      "aria-label": `${label} — 처음 갈라진 말로 이동`,
      onclick: (e) => { if (!e.metaKey && !e.ctrlKey && !e.shiftKey) sought = String(origin.message); },
    }, label);
  })();
  const path = pathTo(above);
  return (path || originEl) && h("div", { class: "head-top" }, path, originEl);
}

/** Questions that belong to no task beside this conversation. */
const loose = (data) => data.questions.filter((q) => !q.asking && !(data.own.includes(q.ref) && data.tasks[q.ref].state === "open"));
/** The tasks that belong to this conversation: what needs the user first, then what is stuck, what is talked over, and the rest. */
function own(data) {
  const all = data.own.map((id) => data.tasks[id]), rank = (t) => (needsMe(t) ? 0 : t.view === "stalled" ? 1 : talks(t) ? 2 : 3);
  return { busy: all.filter((t) => t.state === "open").sort((a, b) => rank(a) - rank(b)), done: all.filter((t) => t.state !== "open").sort((a, b) => (a.closed_at < b.closed_at ? 1 : -1)) };
}
const count = (data) => own(data).busy.filter(needsMe).length + loose(data).length;

/** Beside the conversation: what state it is in and what is wanted. Everything else about it is on its own page. */
function taskItem(t, data) {
  const key = `own/${t.id}`, sure = canTalk(t) && !data.chat.archived, last = noted(t.last_note);
  return h("details", { class: `task ${needsMe(t) ? "mine" : t.view === "stalled" ? "bad" : ""}`, id: `own-${t.id}`, open: opened.has(key), ontoggle: (e) => (e.currentTarget.open ? opened.add(key) : opened.delete(key)) },
    h("summary", {}, h("span", { class: "row-top" }, h("strong", {}, t.title), badge(t)), aimLine(t), h("span", { class: "dim" }, next(t))),
    h("div", { class: "inside" }, !needsMe(t) && ["doing", "stalled"].includes(t.view) && t.next_action && h("p", { class: "aim" }, h("span", { class: "label" }, "하는 중"), " ", t.next_action), unresolvedLine(t), !needsMe(t) && t.state === "open" && [h("p", {}, todo(t)), last && h("p", { class: "dim last" }, `마지막 소식: ${last}`)],
      h("div", { class: "buttons" }, needsMe(t) ? button(verb(t), () => toCard(t, data), "primary small") : t.view === "stalled" && stuckActions(t),
        sure && button("이 작업에 대해 말하기", () => { talkingOf.set(data.chat.id, { id: t.id }); dropped = null; draw(true); main.querySelector(".composer textarea")?.focus(); }, "small")),
      link("작업 보기", taskHash(t.id))));
}
function toCard(t, data) {
  const id = data.decisions.find((d) => d.task === t.id && d.status === "open" && !d.talk)?.id || data.questions.find((q) => q.ref === t.id && !q.asking)?.id || `R-${t.id}`;
  shut();
  jump(id);
}
const panelBody = (data, closer, readonly = false) => [h("div", { class: "panel-head" }, h("div", {},
  h("h2", {}, walks(data) ? "걸음" : `이 대화의 작업 ${own(data).busy.length}`),
  h("p", { class: "dim steps-count" }, walks(data) ? stepCounts(data) : "끝날 때까지 여기서 지켜봐요")), closer), walks(data) ? walkRoad(data, readonly) : taskList(data, readonly)];
const loadingPanelBody = (c, closer) => [h("div", { class: "panel-head" }, h("div", {},
  h("h2", {}, !c.base && c.steps ? "걸음" : "이 대화의 작업"),
  h("p", { class: "dim steps-count" }, "불러오는 중…")), closer), h("div", { class: "tasks" }, h("p", { class: "dim" }, "불러오는 중…"))];
/** Read-only task card for cached preview: identical outer geometry, no stale action buttons or links. */
function earlyTaskItem(t, data) { return unverified(taskItem(t, data)); }
/** What the branch is after, kept below the steps however far they are scrolled. */
const purposeFoot = (data, readonly = false) => {
  if (!walks(data)) return null;
  if (data.purpose?.text) return h("p", { class: "walk-purpose", title: data.purpose.text }, goalIcon(), h("span", { class: "walk-purpose-text", tabIndex: 0 }, h("span", { class: "label" }, "지향점"), " ", data.purpose.text));
  // Unwritten: a plain button that opens the same purposeDialog, never a purpose written for the user.
  if (readonly || data.chat.archived || current?.chat?.id !== data.chat.id) return null;
  return h("button", { class: "walk-purpose-empty", type: "button", onclick: () => purposeDialog(data.chat) }, goalIcon(), h("span", { class: "walk-purpose-text" }, h("span", { class: "label" }, PURPOSE), " 미작성 ", h("span", { class: "walk-purpose-action" }, "· 적기")));
};
function taskList(data, readonly = false) {
  const { busy, done } = own(data), left = loose(data);
  const questionList = left.length > 0 && h("div", { class: "loose" }, h("b", {}, `답할 질문 ${left.length}`), left.map((q) => h("button", { class: `link ${q.permission ? "permission-card" : ""}`, type: "button", onclick: () => { shut(); jump(q.id); } }, q.text)));
  const questions = readonly && questionList ? unverified(questionList) : questionList;
  if (walks(data)) return h("div", { class: "tasks by-step", "data-chat": data.chat.id, "data-now": nowSteps(data).join(" "), tabIndex: 0 }, questions, !wide.matches && h("p", { class: "steps-count" }, stepCounts(data)), stepList(data, readonly));
  if (readonly) {
    return h("div", { class: "tasks" },
      questions,
      busy.map((t) => earlyTaskItem(t, data)), !busy.length && h("p", { class: "dim" }, "진행 중인 작업이 없어요."),
      done.length > 0 && (busy.length || left.length ? unverified(fold(`own-done/${data.chat.id}`, `완료한 작업 ${done.length}`, done.map((t) => taskItem(t, data)))) : done.map((t) => earlyTaskItem(t, data))));
  }
  const past = done.map((t) => taskItem(t, data));
  return h("div", { class: "tasks" }, questions,
    busy.map((t) => taskItem(t, data)), !busy.length && h("p", { class: "dim" }, "진행 중인 작업이 없어요."),
    done.length > 0 && (busy.length || left.length ? fold(`own-done/${data.chat.id}`, `완료한 작업 ${done.length}`, past) : past));
}
/** A list of steps is brought to what is being done when it is first shown and when that becomes something else. Otherwise it stays where the user reads. */
function placeSteps(list, was) {
  if (!list?.classList.contains("by-step")) return;
  const now = list.dataset.now.split(" ").filter(Boolean);
  if (was && was.chat === list.dataset.chat && (!now.length || now.some((id) => was.now.includes(id)))) return void (list.scrollTop = was.top);
  const row = now.length && list.querySelector(`[data-step="${now[0]}"]`);
  if (row) list.scrollTop += row.getBoundingClientRect().top - list.getBoundingClientRect().top - row.offsetHeight; // the one before it shows too
}
const placeOf = (list) => list?.classList.contains("by-step") ? { chat: list.dataset.chat, now: list.dataset.now.split(" "), top: list.scrollTop } : null;
function keepPlace(box, fill) { // the list does not jump when it is drawn again
  const list = box.querySelector(".tasks"), at = list?.scrollTop || 0, was = placeOf(list);
  const spots = () => [...box.querySelectorAll(".tasks, a, button, summary")], on = spots().indexOf(document.activeElement);
  fill();
  const next = box.querySelector(".tasks");
  if (next) next.scrollTop = at;
  placeSteps(next, was);
  if (on >= 0) spots()[on]?.focus({ preventScroll: true });
}
/** The line on top of a conversation and, right below it, what it opens. Beside a mouse with room it opens the side instead, and says so.
 * A branch with steps has no line: its header opens them. */
function strip(data) {
  const { busy, done } = own(data), n = busy.length + loose(data).length, mine = count(data), over = busy.filter(talks).length, down = dropped === data.chat.id, walk = walks(data);
  if (panelShown(data) || (walk ? !down : !(n + done.length))) return null;
  return h("div", { id: "under" },
    !walk && h("button", { class: `strip ${mine ? "mine" : busy.length ? "" : "still"}`, type: "button", id: "strip", "aria-expanded": String(down), "aria-controls": wide.matches ? "panel" : down ? "drop" : null, onclick: () => ($("drop") ? shut() : openPanel()) },
      h("b", {}, busy.length ? `작업 ${busy.length}` : mine ? "답할 질문" : `완료한 작업 ${done.length}`), mine > 0 && h("span", { class: "badge mine" }, `내 차례 ${mine}`), !mine && over > 0 && h("span", { class: "badge" }, `이야기 중 ${over}`),
      h("span", { class: "open-it" }, wide.matches ? "옆에 펼치기" : down ? "접기" : "펼치기")),
    down && [h("section", { id: "drop", class: walk && "walk", "aria-label": walk ? "걸음과 작업" : "이 대화의 작업" }, walk ? walkRoad(data) : taskList(data)), h("div", { class: "veil", onclick: () => shut() })]);
}
const drawing = (tag, attrs) => { const el = document.createElementNS("http://www.w3.org/2000/svg", tag); for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v); return el; };
/** A pair of shoe prints going down the list: the narrow heel above, the wider forefoot below, one a little ahead of the other. */
function footIcon(width = 20) {
  const svg = drawing("svg", { viewBox: "0 0 18 25", width, height: width * 25 / 18, fill: "currentColor", class: "foot-mark", "aria-hidden": "true" });
  for (const at of ["rotate(7 4 8)", "translate(18 9) scale(-1 1) rotate(7 4 8)"]) {
    const shoe = drawing("g", { transform: at, class: "shoe" }); // a sole: a short heel cut flat, a long forefoot rounded at the toe
    shoe.append(drawing("path", { d: "M1.7 4.3V2.4C1.7-.5 6.3-.5 6.3 2.4V4.3Z" }), drawing("path", { d: "M1.8 5.5H6.2C7.3 7.2 7.9 8.8 7.7 10.8C7.4 13.8 6 15.6 4.1 15.6C2 15.6.6 13.4.4 10.6C.3 8.6.8 6.9 1.8 5.5Z" }));
    svg.append(shoe);
  }
  return svg;
}
function goalIcon() {
  const svg = drawing("svg", { viewBox: "0 0 18 18", width: 18, height: 18, fill: "none", stroke: "currentColor", "stroke-width": 1.6, class: "walk-goal", "aria-hidden": "true" });
  svg.append(drawing("circle", { cx: 9, cy: 9, r: 7.6 }), drawing("circle", { cx: 9, cy: 9, r: 4 }), drawing("circle", { cx: 9, cy: 9, r: 1.3, fill: "currentColor" }));
  return svg;
}
const sway = (y) => 6 * Math.sin(y * 2 * Math.PI / 150); // how far the road is off the middle of its lane, y from the top of the list
const roads = new Map(); // each road that was made -> what watches it, the frame it waits for, where its marks are
function dropRoads() { // those that left the screen are watched no longer and are not drawn any more
  for (const [road, it] of roads) if (!road.isConnected) {
    it.watch.disconnect();
    cancelAnimationFrame(it.frame);
    roads.delete(road);
  }
}
/** Once a frame, however often the list moves. moved: the marks are no longer where they were measured. */
function paintSoon(road, moved) {
  const it = roads.get(road);
  if (!it) return;
  it.spots = moved ? null : it.spots;
  it.frame ||= requestAnimationFrame(() => {
    it.frame = 0;
    if (road.isConnected) paintRoad(road, it);
  });
}
/** Where the marks are, from the top of the list: read when something changed its size, not as it scrolls. */
function measureRoad(road, steps) {
  const left = road.getBoundingClientRect().left, top = steps.getBoundingClientRect().top;
  const marks = [...steps.querySelectorAll(":scope > li > details > summary > .walk-mark, :scope > li > .early-step-row > .walk-mark")];
  const spots = marks.map((mark) => {
    const r = mark.getBoundingClientRect(), icon = mark.firstElementChild;
    return { icon, y: r.top + r.height / 2 - top, gap: icon.getBoundingClientRect().height / 2 + 2, x: r.left + r.width / 2 - left, past: Boolean(mark.closest("li.way-past")) };
  });
  for (const s of spots) s.icon.style.transform = `translateX(${sway(s.y).toFixed(1)}px)`;
  return spots;
}
/** The one road down the lane of the marks: through each of them, dashed as far as it has been walked, on to the goal below. Only what is in view is made. */
function paintRoad(road, it) {
  const line = road.querySelector(".road-line"), list = road.querySelector(".by-step"), steps = list?.querySelector(".progress-steps");
  const base = road.getBoundingClientRect();
  if (!base.height) return;
  const spots = steps ? (it.spots ||= measureRoad(road, steps)) : [];
  if (!spots.length) return line.replaceChildren();
  const top = steps.getBoundingClientRect().top - base.top, view = list.getBoundingClientRect(), goal = road.querySelector(".walk-goal")?.getBoundingClientRect();
  // From here y is from the top of the list; `top` puts it on the road.
  const x = (y) => (spots[0].x + sway(y)).toFixed(1), low = view.bottom - base.top - top;
  const from = Math.max(spots[0].y, view.top - base.top - top), to = goal ? low : Math.min(spots.at(-1).y, low), split = spots.find((s) => !s.past)?.y ?? Infinity;
  let i = 0;
  for (let end = spots.length; i < end;) { // the first mark that reaches into the view
    const mid = (i + end) >> 1;
    if (spots[mid].y + spots[mid].gap < from) i = mid + 1;
    else end = mid;
  }
  const d = { past: "", next: "" };
  let pen = null;
  for (let y = from; y <= to; y = y < to ? Math.min(y + 3, to) : to + 1) {
    while (i < spots.length && spots[i].y + spots[i].gap < y) i += 1;
    if (i < spots.length && y > spots[i].y - spots[i].gap) { pen = null; continue; } // the mark itself stands there
    const way = y < split ? "past" : "next";
    d[way] += `${pen === way ? "L" : "M"}${x(y)} ${(y + top).toFixed(1)}`;
    pen = way;
  }
  if (goal) { // from where the list is cut off, through the clear strip under it
    const gx = (goal.left + goal.width / 2 - base.left).toFixed(1), gy = goal.top - base.top - 1, start = to + top + 1, mid = ((start + gy) / 2).toFixed(1);
    d[split === Infinity ? "past" : "next"] += `M${x(to)} ${start.toFixed(1)}C${x(to)} ${mid} ${gx} ${mid} ${gx} ${gy.toFixed(1)}`;
  }
  line.replaceChildren(...Object.entries(d).filter(([, path]) => path).map(([way, path]) => drawing("path", { class: `road-${way}`, d: path })));
}
/** The list of steps with what the branch is after below it, and the road that leads there, in the colour of the assistant. */
function walkRoad(data, readonly = false) {
  const who = data.chat.who, own = ownOf(who), brand = brandOf(who), list = taskList(data, readonly);
  const road = h("div", { class: `walk-road ${!own && brand ? `brand-${brand.kind}` : `hue-${turnOf(who)}`}` }, list, purposeFoot(data, readonly), drawing("svg", { class: "road-line", "aria-hidden": "true" }));
  if (own?.line) road.style.setProperty("--hue", own.line);
  const watch = new ResizeObserver(() => paintSoon(road, true)); // also when it first comes on the screen
  roads.set(road, { watch, frame: 0, spots: null });
  watch.observe(road);
  const steps = list.querySelector(".progress-steps");
  if (steps) watch.observe(steps);
  road.addEventListener("toggle", () => paintSoon(road, true), true); // one step opened as another shut moves marks and keeps the height
  list.addEventListener("scroll", () => paintSoon(road, false), { passive: true });
  return road;
}
/** In the header of a branch with steps: how many of them are done, and the way into them. */
function walkButton(data, early = false) {
  const s = data.steps, mine = count(data), open = panelShown(data) || (!early && dropped === data.chat.id), said = `${s.counts.done}/${s.steps.length}`;
  return h("button", { class: "btn walk-btn", type: "button", id: "strip", disabled: early && !wide.matches, "aria-expanded": String(open), "aria-controls": panelShown(data) ? "panel" : open ? "drop" : null,
    "aria-label": `걸음 완료 ${said}${mine ? `, 내 차례 ${mine}` : ""}`, title: "걸음",
    onclick: () => (early ? (wide.matches && setFolded(panelShown(data))) : panelShown(data) ? setFolded(true) : $("drop") ? shut() : openPanel()) },
    footIcon(15), h("b", {}, said), mine > 0 && h("span", { class: "badge mine" }, mine));
}
/** Folds it up where it is. Nothing else is drawn again, so the conversation and the keyboard stay where they were. */
function shut() {
  dropped = null;
  if (!$("drop")) return;
  $("drop").remove();
  dropRoads();
  main.querySelector(".veil").remove();
  $("strip").setAttribute("aria-expanded", "false");
  $("strip").removeAttribute("aria-controls");
  const says = $("strip").querySelector(".open-it");
  if (says) says.textContent = "펼치기";
}
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && $("drop") && !dialog.open && !e.isComposing) { shut(); $("strip").focus(); } });
main.addEventListener("focusin", (e) => { if ($("drop") && !e.target.closest("#under, #strip")) shut(); }); // the keyboard went on to what is behind it
/** Beside the conversation only where there is room and something goes on, so that talking has the screen to itself. */
/** A branch with steps: its header says how far they are and opens them, in place of the line on top and the box of steps. */
const walks = (data) => !data.chat.base && Boolean(data.steps);
/** Something goes on there, so it stands open beside the conversation until the user folds it. */
const busyBeside = (data) => own(data).busy.length + loose(data).length > 0 || walks(data);
const panelShown = (data) => wide.matches && (busyBeside(data) ? !folded : besides.has(data.chat.id));
const panelShownMeta = (c) => wide.matches && Boolean(c) && (c.active > 0 || c.turns > 0 || (!c.base && Boolean(c.steps)) ? !folded : besides.has(c.id));
function setFolded(value) {
  const data = current?.chat ? current : earlyData?.data;
  if (data && !busyBeside(data)) {
    value ? besides.delete(data.chat.id) : besides.add(data.chat.id);
    return draw(true);
  }
  folded = value;
  try { localStorage.setItem("panel", value ? "folded" : "open"); } catch { /* until the page is opened again */ }
  draw(true);
}
function openPanel() {
  if (wide.matches) return setFolded(false);
  $("strip")?.focus({ preventScroll: true }); // first: a phone leaves it in the text box, and that would fold the list up again
  const at = main.querySelector(".scroll").scrollTop;
  dropped = current.chat.id;
  draw(true);
  main.querySelector(".scroll").scrollTop = at; // the conversation behind it does not move
}
function openTask(id) {
  if (current.tasks[id].chat !== current.chat.id) return location.assign(taskHash(id)); // it belongs elsewhere by now
  opened.add(`own/${id}`);
  if (current.tasks[id].state !== "open") opened.add(`own-done/${current.chat.id}`);
  for (const x of current.steps?.steps || []) if (x.owned_tasks?.includes(id)) opened.add(`step/${x.step}`);
  if (wide.matches) { panelShown(current) ? draw(true) : setFolded(false); } else openPanel();
  $(`own-${id}`)?.scrollIntoView({ block: "nearest" });
  if (dropped) $(`own-${id}`)?.querySelector("summary").focus({ preventScroll: true });
}
dialog.addEventListener("close", () => {
  if (dialog.open) return; // another dialog reopened synchronously before this queued close event fired
  dialog.className = "";
  succeedToken += 1;
  const back = menuReturn;
  menuReturn = null;
  if (back) main.querySelector(`[data-file-menu="${CSS.escape(back)}"]`)?.focus({ preventScroll: true });
  const backWho = whoReturn;
  whoReturn = null;
  if (backWho) {
    const root = state?.chats?.find((c) => c.who === backWho && c.base);
    const el = root && inList("more", root.id);
    if (el?.checkVisibility()) el.focus({ preventScroll: true });
  }
  const backSettings = settingsReturn;
  settingsReturn = null;
  if (backSettings) {
    const el = backSettings.isConnected ? backSettings : (phone.matches ? main.querySelector(".settings-open") : $("settings-open"));
    if (el?.checkVisibility()) el.focus({ preventScroll: true });
  }
});
dialog.addEventListener("click", (e) => {
  if (e.target.closest('a[href^="#"]')) dialog.close(); // a link to another screen is not followed behind the dialog
  else if (e.target === dialog && dialog.classList.contains("file-menu-dialog")) dialog.close();
});

/** Where nothing was said yet, the three words the rest is made of. */
const intro = (who) => [h("p", {}, `${who}에게 편하게 말을 걸어 보세요.`), h("ul", { class: "intro" }, [["●", "여기", "비서 이름을 누르면 언제든 돌아오는 곳"], ["⑂", "갈래", "한 주제를 따로 이어 가는 대화"], ["✓", "작업", "맡기면 끝날 때까지 지켜보는 일"]].map(([mark, name, what]) =>
  h("li", {}, h("span", { "aria-hidden": "true" }, mark), h("b", {}, name), h("span", {}, what))))];

/** From below the base conversation down to the one above; the avatar beside it is the way to the base one. Nothing where that is all there is. */
function pathTo(above) {
  const path = [];
  for (let x = above; x && !x.base; x = chat(x.parent)) path.unshift(x);
  return path.length > 0 && h("p", { class: "path", "aria-label": "현재 갈래 위치" }, path.map((x, i) => [i > 0 && h("span", { "aria-hidden": "true" }, "›"), h("a", { class: "up", href: chatHash(x.id), "aria-label": `${nameOf(x)}로 돌아가기` }, nameOf(x), x.archived && " (보관됨)")]), h("span", { class: "of" }, "의 갈래"));
}
/** A branch before its first words. Nobody but this browser knows of it: leaving it empty leaves nothing behind. */
function newScreen({ id }) {
  const o = origin(id), key = draftKey(id), above = o.at, there = o.project?.open[0];
  if (!above) return [head("새 갈래", null, "#chats", null), h("div", { class: "scroll" }, h("div", { class: "calm" }, h("p", {}, "시작할 대화를 찾지 못했어요."), h("a", { class: "btn", href: "#chats" }, "대화 목록으로")))];
  const root = state.chats.find((c) => c.who === above.who && c.base), wrong = !state.assistants.includes(above.who) || (o.project && above.who !== o.project.who);
  const work = async (text) => {
    try {
      const out = await api("chats", { naming: 1, who: above.who, text, once: sprouts[id]?.once, [o.project ? "project" : "parent"]: id });
      await calm(main.querySelector(`[data-key="${CSS.escape(key)}"]`)); // the screen is about to change for the new branch
      const now = drafts.get(key) || "";
      if (now.trim() !== text) drafts.set(`say/${out.id}`, now.trimStart().startsWith(text) ? now.trimStart().slice(text.length).trimStart() : now); // written on while it was on its way
      return out;
    } catch (err) {
      if (err.left?.chat) { // these words are not in it: they stay here, for a branch of their own
        if (sprouts[id]) sprouts[id].once = newOnce();
        try { localStorage.setItem(FRESH, JSON.stringify(sprouts)); } catch { /* until the page is closed */ }
        err.way = ["열린 갈래 보기", () => { enter(chatHash(err.left.chat)); location.hash = chatHash(err.left.chat); }];
      }
      throw err;
    }
  };
  const go = (to, label, target) => h("p", { class: "foot-note" }, h("span", {}, label), button(drafts.get(key)?.trim() ? `쓰던 글을 가지고 ${to}` : to, target, "small"));
  const foot = there ? go("열기", "이 프로젝트의 갈래가 이미 열려 있어요.", () => { carry(id, `say/${there}`); enter(chatHash(there)); replaceRoute(chatHash(there)); })
    : o.gone ? go("보통 갈래로 시작", "목록에서 뺀 프로젝트예요.", () => { carry(id, draftKey(above.id)); replaceRoute(newHash(above.id)); })
      : wrong ? h("p", { class: "foot-note" }, "여기서는 시작할 수 없어요.")
        : above.archived ? go(`${root.who} 바로 아래에서 시작`, "보관한 대화예요.", () => { carry(id, draftKey(root.id)); replaceRoute(newHash(root.id)); })
          : h("footer", { class: "foot" }, writeForm({ key, css: "composer", rows: 1, placeholder: `${above.who}에게 첫 메시지`, label: "보내기", work, after: (out) => {
            keepFresh(id, "");
            if (route().key === draftKey(id)) replaceRoute(chatHash(out.id)); else toast("새 갈래를 만들었어요.", ["열기", () => { enter(chatHash(out.id)); navigateTo(chatHash(out.id), { origin: "new" }); }]);
          } }));
  return [branchHead(newName(o), headTop(above), null, cameFrom, rootAvatarLink(above.who)),
    h("div", { class: "scroll" }, h("div", { class: "calm" }, h("p", {}, "이 주제만 이어 가는 새 갈래예요."), h("p", { class: "dim" }, `첫 메시지를 보내면 만들어져요.${o.project ? "" : " 이름은 이야기에 맞게 붙어요."} 비워 두고 나가면 아무것도 남지 않아요.`), o.project?.guide && h("p", { class: "dim" }, `등록한 프로젝트 지침을 ${above.who}에게 함께 전해요.`),
      h("div", { "data-drop": true, hidden: !sprouts[id] }, button("쓰던 글 지우기", () => { const { text } = sprouts[id]; keepFresh(id, ""); draw(true); toast("쓰던 글을 지웠어요.", ["되돌리기", () => { keepFresh(id, text, above.id); draw(true); }]); }, "small")),
      o.project && pastOf(o.project))), foot];
}

/** The words a branch first started from, said elsewhere: who said them, how they begin, and the way there. small: there is more to read below it. */
function startCard(c, word, small) {
  const from = chat(word.chat), now = c.parent !== word.chat && chat(c.parent), text = word.text.length > 300 ? `${word.text.slice(0, 300)}…` : word.text;
  return h("a", { class: `start ${small ? "small" : ""}`, href: chatHash(word.chat, word.id), onclick: (e) => { if (!e.metaKey && !e.ctrlKey && !e.shiftKey) sought = String(word.id); } }, // as from the menu: the message is then where the keys are
    h("small", {}, `처음 갈라진 말 · ${from?.base ? "기본 대화에서 " : from ? `‘${nameOf(from)}’에서 ` : ""}${word.from === "user" ? "나" : word.from} · 원문 보기 ›`), h("span", {}, text),
    now && h("small", { class: "now" }, `지금은 ‘${nameOf(now)}’ 아래에 있어요`));
}
/* Ordinary words in this conversation end the shown unanswered cards without a choice or approval. The composer names them explicitly and allows keeping them.
   Never the card of a result: no words end that one.
   A task- or question-directed reply still names only its own cards. Answering a card uses its own endpoint, not this composer.
   The server ends only cards named here, and only those still waiting; older clients and newly arrived cards keep their existing protections. */
const keptCards = new Set(), firstShown = new Map(); // cards the user keeps; card -> when this page first showed it
const FRESH_CARD = 1500; // ms: one that came up under the hands is not what the words are about
let settling; // draws once more when such a card is no longer new: what the box says ends is just what is sent
function noteCards(data) {
  const id = data.chat.id, known = firstShown.has(id);
  for (const c of data.cards || []) if (!firstShown.has(c.id)) firstShown.set(c.id, known ? Date.now() : 0);
  firstShown.set(id, 0);
}
function aimedCards(data, about, selected) {
  const cards = (data.cards || []).filter((c) => c.kind !== "review");
  if (about) return cards.filter((c) => c.task === about.id);
  if (selected?.contact) return cards.filter((c) => c.id === selected.contact);
  if (selected?.task) return cards.filter((c) => c.task === selected.task);
  return cards;
}
const CARD_KIND = { decision: "선택", question: "질문", consent: "보고 동의 요청" };
function endsTag(aimed, data = current) {
  if (!aimed.length) return null;
  const going = aimed.filter((c) => !keptCards.has(c.id)), kept = !going.length, told = kept ? aimed : going; // one that was kept before does not end with the others
  const first = `‘${told[0].title}’ ${CARD_KIND[told[0].kind]}`, what = told.length > 1 ? `${first} 외 ${told.length - 1}개` : first;
  return h("div", { class: `tag ends ${kept ? "kept" : ""}`, role: "status" }, h("span", { id: "ends" }, kept ? `보내도 ${josa(what, "은", "는")} 그대로 기다려요` : `보내면 ${josa(what, "은", "는")} 답 없이 끝나요`),
    h("button", { class: "link", type: "button", onmousedown: (e) => e.preventDefault(), onclick: (e) => { // pressed while writing, the box keeps the keyboard
      const here = document.activeElement === e.currentTarget;
      for (const c of told) kept ? keptCards.delete(c.id) : keptCards.add(c.id);
      draw(true);
      if (here) main.querySelector(".tag.ends button")?.focus({ preventScroll: true });
    } }, kept ? "끝내기" : "그대로 두기"));
}
/** Work of this conversation that ended and has no card here saying how, so that what was stopped is still found where it was.
    Folded, and no part of any count. The reason is shown only as the record has it. */
function endedRecord(data) {
  const first = data.messages[0]?.id ?? Infinity, whole = data.messages.length < 300; // the result cards that are drawn, as in bubbles
  const last = (t) => data.results.findLast((x) => x.task === t.id);
  const told = (t) => { // `again`: accepted and then opened anew, so that card does not say how it ended afterwards
    const r = last(t);
    return r && !r.again && ["accepted", "cancelled", "superseded"].includes(r.verdict) && (r.after >= first || whole);
  };
  const ended = own(data).done.filter((t) => !told(t));
  if (!ended.length) return null;
  // Replacing a task and turning it into a standing role close it the same way, and neither is stopping it.
  const how = (t) => (t.standing_id ? "지속 역할로 전환" : last(t)?.verdict === "superseded" ? "다른 작업으로 대체" : t.view === "cancelled" ? "그만둠" : "완료");
  const stopped = ended.filter((t) => how(t) === "그만둠").length;
  return h("div", { class: "ended-record" }, fold(`ended/${data.chat.id}`, `끝난 작업 기록 ${ended.length}개${stopped ? ` · 그만둔 작업 ${stopped}개` : ""}`,
    h("ul", {}, ended.map((t) => {
      const why = how(t) === "그만둠" && t.past?.find((e) => e.action === "끝냄" && e.outcome === "cancelled")?.text;
      return h("li", {}, link(t.title, taskHash(t.id)),
        h("small", {}, `${how(t)} · ${moment(t.closed_at)}`),
        why && h("small", {}, `끝낸 까닭: ${why}`));
    }))));
}

function chatScreen(data, route, bodies) {
  const c = data.chat, here = state.assistants.includes(c.who), key = `say/${c.id}`, about = data.tasks[talkingOf.get(c.id)?.id];
  const s = data.start, above = c.parent && chat(c.parent), origin = s ? chatHash(s.chat, s.id) : above && chatHash(above.id);
  const selected = replyingTo.get(c.id), staged = data.staged || [], coming = uploads.get(c.id) || [];
  noteCards(data);
  const age = (x) => Date.now() - firstShown.get(x.id), all = aimedCards(data, about, selected), aimed = all.filter((x) => age(x) >= FRESH_CARD), young = all.filter((x) => !aimed.includes(x));
  clearTimeout(settling);
  if (young.length) settling = setTimeout(() => { if (onScreen !== route.key) return; drawn = ""; if (pressed) later = true; else draw(); }, Math.max(...young.map((x) => FRESH_CARD - age(x))) + 20);
  const say = async (text, raw) => { // what goes along is what this screen shows waiting
    if (uploads.get(c.id)?.length) throw Object.assign(new Error("파일을 다 올린 뒤에 보내 주세요."), { told: true });
    const before = unsure.get(c.id), again = before?.text === text; // other words, another name
    const it = { once: again ? before.once : newOnce(), text, raw, about: talkingOf.get(c.id), reply: selected, files: staged.map((f) => f.id), flying: true, after: chat(c.id)?.last_word?.id || 0 };
    noteDelivery(c.id, it.once, "sending", { after: it.after }); syncSidebarChats(c.id);
    unsure.set(c.id, it);
    try {
      const out = await api(`say/${c.id}`, { naming: 1, text, task: about?.id, reply_to: selected?.id, files: staged.length ? it.files : undefined,
        cards: aimed.filter((x) => !keptCards.has(x.id)).map((x) => x.id), once: it.once }, AbortSignal.timeout?.(SAY_WAIT));
      noteDelivery(c.id, it.once, "ack", { id: out.message?.id });
      return { out, it };
    } catch (err) {
      it.flying = false;
      noteDelivery(c.id, it.once, err.told && err.status === 409 && !again ? "failed" : "unknown"); syncSidebarChats(seatNow()); // the user may have gone elsewhere meanwhile
      if (!err.told) refresh(); // which asks about it, if the server can be reached
      else if (!again) before ? unsure.set(c.id, before) : unsure.delete(c.id); // refused at once, so nothing of it was saved; what went before is still not known
      throw err;
    }
  };
  const foot = !here ? h("p", { class: "foot-note" }, "연결이 끊긴 비서예요. 지난 대화만 볼 수 있어요.")
    : c.archived ? h("p", { class: "foot-note" }, "보관한 갈래예요.", button("다시 열기", (e) => send(e.currentTarget, () => api(`chats/${c.id}`, { archived: false })), "small"))
      : h("footer", { class: "foot" }, about && h("p", { class: "tag" }, h("span", {}, `‘${about.title}’ 작업에 대해`), h("button", { type: "button", "aria-label": "작업 표시 빼기", onclick: () => { talkingOf.delete(c.id); draw(true); } }, "×")),
        selected && h("div", { class: "tag replying", role: "status" }, replyLink(c.id, selected),
          h("button", { type: "button", "aria-label": "답장 취소", onclick: () => selectReply(c.id, null) }, "×")),
        endsTag(aimed), tray(c, staged, coming),
        writeForm({ key, css: "composer", rows: 1, placeholder: `${c.who}에게 메시지`, label: "보내기", work: say, told: aimed.length ? "ends" : null, quick: true, pasteFiles: c.id, after: ({ out, it }) => saved(c.id, out, it, true),
          before: h("button", { type: "button", class: "btn icon attach", "aria-label": "파일 첨부", title: `파일 첨부 (하나에 20MB, ${MOST_FILES}개까지)`, onclick: () => pickFiles(c.id) }, "+"),
          empty: staged.length ? () => toast("파일과 함께 보낼 말을 적어 주세요.") : undefined }));
  const top = above ? headTop(above, movedOriginOf(c, data), false) : null;
  const sub = [!above && h("p", {}, "언제든 돌아오는 곳"), data.purpose?.text && h("p", { class: "purpose", title: data.purpose.text }, h("span", { class: "sr-only" }, "지향점: "), data.purpose.text)];
  const from = route.from, none = !data.messages.length && !data.decisions.length && !data.results.length, first = data.first || s, word = first && first.from !== "system" && first, // the words it first started from, wherever it is by now. What the program says about a branch is nobody's
    { busy } = own(data), unused = none && !busy.length && !c.base && !c.archived;
  return [branchHead(nameOf(c), top, sub, from ? taskHash(from) : cameFrom, rootAvatarLink(c.who, c.id), walks(data) && walkButton(data), here && !c.archived && sproutButton(c, "btn icon"), !c.base && (!c.archived || leads(c).length > 0 || data.purpose) && h("button", { class: "btn icon", type: "button", "aria-label": "갈래 메뉴", "aria-haspopup": "dialog", onclick: () => (c.archived ? awayMenu(c) : branchMenu(c)) }, "⋯")),
    from && h("a", { class: "return", href: taskHash(from) }, `‹ ${data.tasks[from]?.title || "작업으로 돌아가기"}`),
    strip(data),
    standingBox(data),
    h("div", { class: "scroll" },
      word?.ancestors?.length > 0 && h("div", { class: "ancestry" }, fold(`ancestors/${c.id}`, "앞선 답장 보기",
        [...word.ancestors].reverse().map((p) => replyLink(p.chat, p)))), // above the origin: the earlier words come first, oldest to newest
      word && startCard(c, word, !none),
      !none && bubbles(data, route.message, bodies), endedRecord(data), none && h("div", { class: "calm" }, c.base ? intro(c.who) : h("p", {}, "이 주제만 이어 가는 곳이에요. 편하게 이어서 말해 보세요."),
        unused && above && button("원래 대화에서 계속", (e) => send(e.currentTarget, () => api(`chats/${c.id}`, { archived: true }), () => { location.hash = origin; toast("빈 갈래는 보관했어요."); })))), foot];
}

/* ---------- what becomes of what was sent ---------- */

const SAY_WAIT = 30_000; // so long for an answer to words, then it counts as not come

/** It is saved. What it went with is used up, unless something else was chosen meanwhile, and the conversation on the screen shows it at once.
 * out.message is how the server shows it; a server from before sends none. direct: this is the answer to the sending itself. */
function saved(id, out, it, direct) {
  if (unsure.get(id)?.once === it.once) unsure.delete(id);
  if (out.message?.id) noteDelivery(id, it.once, "ack", { id: out.message.id });
  const m = out.message, ended = out.ended || [];
  if (talkingOf.get(id) === it.about && (!m || m.task === it.about?.id)) talkingOf.delete(id);
  if (replyingTo.get(id) === it.reply && (!m || m.reply_to?.[0] === it.reply?.id)) replyingTo.delete(id);
  if (ended.length) wrote += 1; // the lists as they were fetched still show those cards as waiting
  for (const card of ended) overCards.set(card, turn);
  const data = current?.chat?.id === id ? current : null;
  if (data) {
    const gone = new Set(m ? (m.files || []).map((f) => f.id) : it.files);
    if (data.staged) {
      data.staged = data.staged.filter((f) => !gone.has(f.id));
      if (!data.staged.length) delete data.staged;
    }
    const more = (data.cards || []).filter((x) => ended.includes(x.id) && x.task).map((x) => x.task);
    if (more.length) data.talked = [...(data.talked || []), ...more];
    data.cards = (data.cards || []).filter((x) => !ended.includes(x.id));
    if (m && !data.messages.some((x) => x.id === m.id)) {
      const after = data.messages.findIndex((x) => x.id > m.id);
      data.messages.splice(after < 0 ? data.messages.length : after, 0, m);
    }
  }
  if (route().key !== `chat/${id}`) return; // another screen is left as it is
  if (direct) { // to the end of what was said, as after any sending
    chatScroll.set(id, { kind: "bottom" });
    pinBottomFor = id;
    shown = null;
    if (data && m) {
      const top = Math.max(data.chat.read || 0, data.messages.findLast((x) => x.from !== "user")?.id ?? 0);
      firstRead.set(id, top);
      data.read0 = top;
    } else firstRead.delete(id);
  }
  drawn = ""; // what was chosen for the next words is not part of what the server says, so that alone would not draw it again
  if (data && m) draw(direct);
}

let looking = false;
/** Asks what became of what got no answer. Not there, not yet there, or a server from before: it all stays as it is. */
async function lookUp() {
  if (looking) return;
  looking = true;
  try {
    for (const [id, it] of [...unsure]) {
      if (it.flying) continue;
      let out;
      try { out = await api(`sent/${it.once}`); } catch { continue; }
      if (unsure.get(id) !== it) continue; // being sent again by now: that one tells
      await clearSent(`say/${id}`, null, it.raw);
      if (unsure.get(id) !== it) continue;
      if (unsent.some((x) => x.text === it.text)) keepUnsent(unsent.filter((x) => x.text !== it.text)); // its box was gone before this was known
      saved(id, out, it, false);
      toast("보낸 말이 저장된 것을 확인했어요.");
      refresh();
    }
  } finally {
    looking = false;
  }
}

/** A card that ended cannot be pressed while the screen still shows it as waiting. */
function stillCards() {
  for (const id of overCards.keys()) {
    const card = $(`ask-${/^[RP]-/.test(id) ? `R-T-${id.slice(2).split(".")[0]}` : id}`);
    if (card && !(composingIn(composing?.box) && card.contains(composing.box))) card.inert = true;
  }
}

/* ---------- the steps of a branch: the assistant writes them, the user reads ---------- */

const STEP = { todo: ["예정", ""], doing: ["진행 중", "on"], done: ["완료", "ok"], dropped: ["포기", ""], stopped: ["끝내지 못함", "bad"] };
const RECORDED = "진행 중으로 기록됨 · 연결된 작업은 끝남";
/** The assistant's own record of doing, once every task on the step has ended: told as that record and not as work going on. The record stays. */
function recordedOnly(x, tasks) {
  const on = [...(x.owned_tasks || []), x.task].filter(Boolean);
  return x.status === "doing" && on.length > 0 && on.every((id) => { const now = id === x.task ? x.task_now : tasks[id]; return now && now.state !== "open"; });
}
const closedAs = (now) => ({ replaced: "다른 작업으로 대체", standing: "지속 역할로 전환" }[now.closed_as] || "그만둠");
/** A step on a task says what that task is now, in more words than its badge: not taken yet, late, or closed without getting done. */
function stepState(x, t, tasks) {
  if (recordedOnly(x, tasks)) return [RECORDED, ""];
  const now = x.task_now;
  const automatic = x.automatic && tasks[x.owned_tasks[0]];
  if (automatic?.closed_as) return [closedAs(automatic), ""];
  if (!now || x.derived === false) return STEP[x.status];
  if (now.state !== "open") return now.result === "cancelled" ? [closedAs(now), ""] : now.result === "not_completed" ? STEP.stopped : STEP.done;
  if (!t) return x.awaits ? ["확인 대기", "mine"] : STEP[x.status];
  if (needsMe(t) || talks(t)) return phase(t);
  if (t.view === "stalled") return [t.stalled, "bad"];
  if (t.view === "sent") return ["아직 받지 않음", ""];
  if (now.role === "reviewer" && t.view === "doing") return ["확인 대기", ""];
  return phase(t);
}
/** One line until it is picked; then what it says in full and the tasks on it. */
function stepItem(x, data, rank, lead, together, readonly = false) {
  if (readonly) return unverified(stepItem(x, data, rank, lead, together));
  const [word, kind] = stepState(x, data.tasks[x.task], data.tasks), there = x.task_chat && chat(x.task_chat), key = `step/${x.step}`;
  const tasks = [...(x.owned_tasks || [])].sort((a, b) => rank.get(a) - rank.get(b));
  // Shut, the line still says what of its tasks should not wait to be found: the user's turn, else late, else talked over.
  const held = tasks.map((id) => data.tasks[id]), late = held.find((t) => t.view === "stalled"), talked = held.find(talks);
  const also = kind !== "mine" && held.some(needsMe) ? ["내 차례", "mine"] : late ? [late.stalled, "bad"] : talked ? phase(talked) : null;
  // The shut line gives its width to the title: the state is in the colour and shape of the mark, and in words for the tooltip and a screen reader.
  const states = [word, also && also[0] !== word && also[0]].filter(Boolean), tip = `${states.join(", ")} · ${x.text}`;
  // One small sign on the footprint for what asks for attention, in the same order as above: the user's turn, else late, else talked over.
  const act = kind === "mine" ? ["mine", word] : also?.[1] === "mine" ? ["mine", also[0]] : late ? ["late", late.stalled]
    : data.tasks[x.task]?.view === "stalled" && kind === "bad" ? ["late", word] : [word, also?.[0]].includes("이야기 중") ? ["talk", "이야기 중"] : null;
  const foot = together ? h("i", { class: "walk-dot" }) : footIcon();
  const line = [
    h("span", { class: "walk-no" }, lead && x.sequence),
    h("span", { class: "walk-mark" }, act // the wrapper goes where the road takes the footprint, and the sign with it
      ? h("span", { class: "walk-at" }, foot, h("span", { class: "walk-act", "data-act": act[0], title: act[1], "aria-hidden": "true" }, statusIcon(act[0] === "mine" ? "person" : act[0])))
      : foot),
    h("span", { class: "step-text" }, x.text),
    h("span", { class: "sr-only step-state" }, `상태: ${states.join(", ")}`),
  ];
  const recorded = recordedOnly(x, data.tasks);
  const cls = `way-${recorded ? "next" : x.status === "doing" ? "now" : x.status === "done" || x.status === "dropped" ? "past" : "next"} ${together ? "together" : "alone"} ${also?.[1] === "mine" || also?.[1] === "bad" ? also[1] : kind}${lead ? " group-start" : ""}`;
  return h("li", { value: x.sequence, "data-step": x.step, "data-status": recorded ? "recorded" : x.status, class: cls },
    h("details", { open: opened.has(key), ontoggle: (e) => (e.currentTarget.open ? opened.add(key) : opened.delete(key)) },
      h("summary", { title: tip }, line),
      h("div", { class: "walk-more" },
        h("p", { class: "step-full" }, x.text),
        x.evidence && h("p", { class: "dim" }, x.evidence),
        x.task && h("p", { class: "dim" }, link(`참조 ‘${x.task_now.title}’`, taskHash(x.task)), there && ` 지금은 ‘${nameOf(there)}’ 대화의 작업이에요`),
        tasks.map((id) => taskItem(data.tasks[id], data)))));
}
/** What is being done; with nothing being done, what comes next. */
function nowSteps(data) {
  const all = data.steps.steps, doing = all.filter((x) => x.status === "doing" && !recordedOnly(x, data.tasks));
  if (doing.length) return doing.sort((a, b) => a.sequence - b.sequence).map((x) => x.step);
  const left = all.filter((x) => x.status === "todo" || x.status === "stopped"), next = Math.min(...left.map((x) => x.sequence));
  return left.filter((x) => x.sequence === next).map((x) => x.step);
}
function stepCounts(data) {
  const s = data.steps, { doing, remaining, done, dropped: left, awaits_user: awaits = 0 } = s.counts,
    ended = s.steps.filter((x) => recordedOnly(x, data.tasks)).length,
    talked = s.steps.filter((x) => x.awaits && talks(data.tasks[x.automatic ? x.owned_tasks[0] : x.task])).length;
  return [doing > ended && `진행 중 ${doing - ended}`, ended > 0 && `진행 중 기록 · 작업 끝남 ${ended}`, awaits > talked && `내 확인 대기 ${awaits - talked}`, talked > 0 && `이야기 중 ${talked}`, remaining > awaits && `남음 ${remaining - awaits}`, s.state === "none" && "남은 걸음 없음", done > 0 && `완료 ${done}`, left > 0 && `포기 ${left}`].filter(Boolean).join(" · ");
}
function stepList(data, readonly = false) {
  const s = data.steps, { busy, done } = own(data), rank = new Map([...busy, ...done].map((t, i) => [t.id, i]));
  // Keep the path chronological within a parallel group, without changing stored order.
  const order = { done: 0, doing: 1, todo: 2, stopped: 3, dropped: 4 };
  const rows = [...s.steps].sort((a, b) => a.sequence - b.sequence || (order[a.status] ?? 5) - (order[b.status] ?? 5));
  const size = (n) => rows.filter((x) => x.sequence === n).length, placed = new Set(rows.flatMap((x) => x.owned_tasks || []));
  const out = (list) => list.filter((t) => !placed.has(t.id)), rest = out(busy), past = out(done);
  return [rows.length > 0 && h("ol", { class: "progress-steps", "aria-label": "걸음 목록" }, rows.map((x, i) => stepItem(x, data, rank, rows[i - 1]?.sequence !== x.sequence, size(x.sequence) > 1, readonly))),
    rest.length + past.length > 0 && h("div", { class: "off-steps" }, h("b", {}, "걸음 밖 작업"),
      rest.map((t) => (readonly ? earlyTaskItem(t, data) : taskItem(t, data))),
      past.length > 0 && (readonly ? unverified(fold(`own-done/${data.chat.id}`, `완료한 작업 ${past.length}`, past.map((t) => taskItem(t, data)))) : fold(`own-done/${data.chat.id}`, `완료한 작업 ${past.length}`, past.map((t) => taskItem(t, data))))),
    s.removed.length > 0 && (readonly ? unverified(fold(`steps-removed/${data.chat.id}`, `뺀 걸음 ${s.removed.length}`, h("ul", {}, s.removed.map((r) => h("li", {}, h("span", { class: "step-text" }, r.text), h("p", { class: "dim" }, `뺀 까닭: ${r.reason}`)))))) : fold(`steps-removed/${data.chat.id}`, `뺀 걸음 ${s.removed.length}`, h("ul", {}, s.removed.map((r) => h("li", {}, h("span", { class: "step-text" }, r.text), h("p", { class: "dim" }, `뺀 까닭: ${r.reason}`))))))];
}

/* ---------- one task ---------- */

const MOVE = { "업무 범위": "맡은 범위를 기록했어요", "요청": "맡겼어요", "맡음": "맡았어요", "기록": "기록을 남겼어요", "다시 맡김": "다시 맡겼어요", "결정": "정했어요", "승계": "이어받았어요", "사용자에게 질문": "질문했어요", "사용자에게 알림": "알렸어요", "사용자의 답": "답했어요", "내 일로 바꿈": "내가 맡긴 작업으로 바꿨어요", "추적으로 표시": "추적으로 표시했어요", "일반 작업으로 표시": "일반 작업으로 표시했어요", "다시 엶": "수락한 뒤 다시 고쳐 달라고 했어요", "대화 옮김": "다른 대화로 옮겼어요", "거둠": "검수 요청을 거두고 이어서 하기로 했어요", "보고 예정": "끝나면 보고로 알리겠다고 했어요", "읽기 전용 보고 예정": "끝나면 보고로 알리겠다고 했어요", "보고 허용": "검수 없이 보고로 받기로 했어요", "보고 동의": "검수 없이 보고받기에 동의했어요", "보고 동의 취소": "검수 없이 받기 동의를 취소했어요", "보고 동의 요청": "검수 없이 보고해도 되는지 물었어요", "검수 다시 요청": "새 카드로 검수를 다시 요청했어요", "검수 조건": "검수 조건을 기록했어요", "지속 역할 전환": "지속 역할로 바꿨어요" };
const END = { completed: "결과를 냈어요", not_completed: "끝내지 못했다고 했어요", accepted: "수락했어요", returned: "고쳐 달라고 했어요", cancelled: "그만두기로 했어요" };

/** The page of a task: its state and what is wanted, then what the assistant is up to, then the steps so far. Talk is in the conversation. */
function taskScreen(t) {
  const end = t.history.findLast((e) => e.action === "끝냄");
  const open = t.decisions.filter((d) => WAITS.includes(d.status)), made = t.decisions.filter((d) => !WAITS.includes(d.status)), key = `talk/${t.id}`;
  const questions = state.mine.filter((x) => x.kind === "question" && x.question.ref === t.id), held = ["review", "failed"].includes(t.view), late = t.view === "stalled", own = ownWork(t);
  const top = [
    todo(t) && h("p", { class: `todo ${needsMe(t) || asksMe(t) ? "mine" : ""}` }, (needsMe(t) || asksMe(t)) && h("b", {}, "내가 할 일"), h("span", {}, todo(t))),
    aim(t) && h("p", { class: "aim whole" }, [...aimLine(t).childNodes]),
    held && card(cardOver(t) ? "rests" : "mine", resultBody(t, open), stepsLeft(t, t.branch), resultActions(t, open)),
    !held && open.length > 0 && decisionSet(open),
    unresolvedLine(t),
    questions.map((x) => questionCard(x.question, null, x.chat && `say/${x.chat}`)),
    t.state === "open" && !held && h("section", { class: `card ${late ? "stuck" : ""}` }, h("h3", {}, `${josa(t.worker, "이", "가")} 하고 있는 일`), late && h("p", { class: "why" }, next(t)),
      (t.next_action || t.view === "sent") && h("p", { class: "said" }, t.view === "sent" ? "아직 받지 않았어요" : t.next_action), pace(t), late && h("div", { class: "buttons" }, stuckActions(t)),
      own && !late && h("p", { class: "dim" }, `${josa(t.worker, "이", "가")} 스스로 등록한 작업이라, 끝나도 내 확인을 거치지 않아요.`)),
    t.replacements?.length > 0 && button("다른 작업으로 대체하기", () => {
      const list = t.replacements;
      openDialog("어느 작업으로 대체할까요?", "선택한 작업으로 대체", [
        h("p", {}, "이 결과를 수락하지 않고 검수를 끝내요. 선택한 작업의 담당과 차례는 그대로예요. 되돌릴 수 없어요."),
        choices("이어 갈 작업", list.map((x) => x.id + " · " + x.title))],
      () => {
        const target = list.find((x) => x.id + " · " + x.title === chosen());
        return api(`supersede/${t.id}`, { turn: t.turn, to: target.id, target_turn: target.turn });
      }, () => toast("선택한 작업으로 대체했어요."), "그대로 두기");
    }),
    reviewTermsBox(t),
    consentBox(t),
    t.state !== "open" && card("", h("h3", {}, t.standing_id ? `지속 역할로 전환됨 (${t.standing_id})` : t.view === "cancelled" ? "그만둠" : "결과"), prose(t.summary, "said", "p"),
      t.view === "cancelled" && end?.summary && h("p", { class: "dim" }, `끝낸 까닭: ${end.summary}`),
      scopeNote(end?.contract || t.contract),
      t.result === "completed" && t.requester === "user" && !end?.contract?.attestation && h("p", { class: "dim" }, "비서가 확인하고 보고한 결과예요. 내가 수락한 것은 아니에요."),
      end?.contract?.attestation && h("div", { class: "evidence" }, h("p", { class: "dim" }, attestedReport),
        h("h3", {}, "근거"), h("ul", {}, end.evidence.map(evidenceItem))), againBox(t)),
    t.state !== "open" && stepsLeft(t, t.branch),
  ];
  const rows = [...t.history].reverse().map((e) => {
    const again = e.action === "다시 맡김" && e.actor === "user" && e.from === e.to;
    const text = e.action === "검수 다시 요청" && e.actor === "user" ? "새 카드로 다시 검수하기로 했어요" : e.action === "승계" && e.actor === "user" ? `${e.from}의 ${e.requester_only ? "검수만" : "일을"} ${e.to}에게 넘겼어요` : e.action === "응답 만료" ? `${e.request === "consent" ? "보고 동의 요청이" : "검수 요청이"} 답 없이 끝났어요` : e.action === "다시 엶" && e.actor !== "user" ? "사용자가 한 말에 따라 이어서 고치기로 했어요" : e.declined ? "검수로 받겠다고 했어요" : e.replacement ? "다른 작업으로 대체했어요" : e.reported ? "보고를 받은 뒤 다시 고쳐 달라고 했어요" : e.report_message ? "검수 없이 보고하고 끝냈어요" : e.action === "끝냄" ? END[e.outcome] : again ? "소식을 물었어요" : e.text?.startsWith(ASKED) ? "골라 달라고 했어요" : e.action === "사용자의 답" && e.actor !== "user" ? (e.corrects ? "전한 내 답을 고쳤어요" : "내 답을 전했어요") : MOVE[e.action] || e.action, who = ["내 일로 바꿈", "응답 만료"].includes(e.action) ? "" : e.actor === "user" ? "내가" : e.actor === "system" ? "자동으로" : josa(e.actor, "이", "가");
    const said = e.action === "검수 다시 요청" && e.actor === "user" ? "" : e.action === "보고 동의" ? GRANTED[e.scope] : e.action === "대화 옮김" ? `${nameOf(chat(e.from)) || e.from} → ${nameOf(chat(e.to)) || e.to}` : again || (e.action === "끝냄" && e.outcome === "accepted") ? "" : e.text?.startsWith(ASKED) ? e.text.slice(ASKED.length) : e.text || e.reason || (e.action === "요청" ? "" : e.summary) || "";
    const more = [e.check && `확인할 것: ${e.check.join(" / ")}`, e.accept_if && `수락 기준: ${e.accept_if}`, e.evidence?.length > 0 && `근거: ${e.evidence.join(", ")}`].filter(Boolean).map((x) => h("p", { class: "dim" }, x));
    const long = e.contract || said.length > 90 || said.includes("\n") || more.length > 0;
    return h("li", {}, h("time", {}, moment(e.at)), h("div", {}, who && (ownOf(e.actor) || brandOf(e.actor)) && avatar(e.actor), h("b", {}, `${who} ${text}`.trim()), e.next_check && h("span", { class: "dim" }, ` · ${moment(e.next_check)}까지`),
      (e.replacement || e.replaces) && link(e.replacement ? "대체 작업 보기" : "이전 작업 보기", taskHash(e.replacement || e.replaces)),
      long ? fold(`step/${t.id}/${e.at}/${e.action}`, "내용 보기", scopeNote(e.contract), said && h("p", {}, said), more) : said && h("p", {}, said)));
  });
  const steps = (list) => h("ol", { class: "history" }, list), some = rows.length > 7 ? 5 : rows.length;
  const top0 = t.chat ? null : t.origin?.message; // the words the link at the top already leads to
  const words = (m) => m.id !== top0 && (t.chat !== m.chat || m.id !== t.origin?.message) && link("원래 대화", chatHash(m.chat, m.id, t.id));
  return [head(t.title, h("p", {}, badge(t), avatar(t.worker), h("span", {}, t.worker), talkHash(t) ? link("대화 보기", talkHash(t)) : h("span", {}, "· 연결된 대화 없음")), "#chats", null, moreButton(t)),
    h("div", { class: "scroll" }, h("div", { class: "page" }, h("div", { class: "group" }, top),
      made.length > 0 && h("section", {}, h("h3", {}, "정한 것"), h("dl", {}, made.map((d) => [h("dt", {}, d.title), h("dd", {}, { made: d.choice, ended: "정하지 않고 끝남", withdrawn: `비서가 거둠 · ${d.why}`, replaced: `새 결정으로 바뀜 · ${d.why}` }[d.status])]))),
      h("section", {}, h("h3", {}, "지나온 단계"), steps(rows.slice(0, some)), rows.length > some && fold(`history/${t.id}`, `이전 단계 ${rows.length - some}개`, steps(rows.slice(some)))),
      fold(`asked/${t.id}`, t.requester === "user" && !t.adopted && !t.registered_by ? "처음 맡긴 말" : "맡긴 내용", h("div", { class: "group" },
        t.above[0] && h("p", { class: "dim" }, "상위 작업: ", h("a", { class: "up", href: taskHash(t.above[0].id) }, t.above[0].title)),
        t.registered_by && [h("p", { class: "dim" }, `${josa(t.registered_by, "이", "가")} 이 말을 보고 등록했어요`), t.asked.map((m) => h("div", {}, h("blockquote", {}, m.text), words(m))), h("p", { class: "dim" }, "비서가 정리한 내용")],
        h("p", { class: "goal" }, t.goal), t.aim.length > 200 && [h("p", { class: "dim" }, "목표 전체"), h("p", { class: "goal" }, t.aim)], !t.registered_by && t.asked[0] && words(t.asked[0]))),
      // it is not shown here which cards wait in the conversation these words will open, and so they end none
      !t.chat && canTalk(t) && h("section", {}, h("h3", {}, "이 작업에 대해 말하기"),
        writeForm({ key, placeholder: `${t.worker}에게 이 작업에 대해 말하기`, label: "보내기", to: `talk/${t.id}`, work: (text) => api(`talk/${t.id}`, { naming: 1, text, cards: [] }), after: (out) => { location.hash = chatHash(out.chat, null, t.id); } }))))];
}

/* ---------- dialogs ---------- */

function openDialog(title, label, fields, work, after, stay = "", other = null) { // stay: what the safer way out is called, when that is the one to suggest; other: [label, what it does], a third way, and then that is
  const go = h("button", { class: `btn ${stay || other ? "" : "primary"}`, type: "submit" }, label);
  if (dialog.open) dialog.close();
  dialog.className = "";
  dialog.replaceChildren(h("form", { onsubmit: (e) => {
    e.preventDefault();
    send(go, work, (out) => { dialog.close(); if (after) after(out); });
  } }, h("h2", { id: "dialog-title" }, title), fields, h("div", { class: "buttons end" }, button(stay || "취소", () => dialog.close(), stay ? "primary" : ""), other && button(other[0], () => { dialog.close(); other[1](); }, "primary"), go)));
  dialog.showModal();
  dialog.querySelector("[data-focus]")?.focus();
}
const field = (label, control) => h("label", { class: "field" }, h("span", {}, label), control);
const choices = (label, names, first) => h("fieldset", { class: "field" }, h("legend", {}, label), h("div", { class: "choices" }, names.map((n) =>
  h("label", {}, h("input", { type: "radio", name: "who", value: n, required: true, checked: n === first }), h("span", {}, n)))));
const chosen = () => dialog.querySelector("input[name=who]:checked").value;

/** The text box of a dialog. What was written outlives closing it, each under its own key, until just that was sent. */
const underWay = new Set(); // keys being sent: a dialog closed and opened again meanwhile must not send the same twice
function draftBox(key, props) {
  const box = h("textarea", { required: true, "data-focus": true, ...props, oninput: () => drafts.set(key, box.value) });
  box.value = drafts.get(key) || "";
  return box;
}
async function sendDraft(key, text, work) {
  if (underWay.has(key)) throw Object.assign(new Error("앞서 보낸 것을 아직 보내고 있어요. 잠시만 기다려 주세요."), { told: true });
  underWay.add(key);
  try {
    const out = await work(text);
    if (drafts.get(key) === text) drafts.delete(key);
    return out;
  } finally {
    underWay.delete(key);
  }
}

/* ---------- how each assistant looks ---------- */

const SIDE = 96, HUES = [["파랑", "#1f6fd6"], ["초록", "#1b7f4b"], ["주황", "#c4633f"], ["보라", "#7c4dbd"], ["분홍", "#c0396b"], ["청록", "#0f7c8c"], ["갈색", "#8a5a2b"], ["회색", "#6b6b66"]];
const told = (message) => Object.assign(new Error(message), { told: true });
/** The middle square of the chosen file, drawn anew at the one size the server takes. Only the pixels go on: no name, place or camera. */
async function redrawn(file) {
  if (!["image/png", "image/jpeg"].includes(file.type)) throw told("PNG나 JPEG 그림만 쓸 수 있어요.");
  if (file.size > 10 * 1024 * 1024) throw told("10MB보다 작은 그림을 골라 주세요.");
  const bitmap = await createImageBitmap(file, { imageOrientation: "from-image" }).catch(() => { throw told("그림을 읽지 못했어요. 다른 파일을 골라 주세요."); });
  const canvas = h("canvas", { width: SIDE, height: SIDE }), pen = canvas.getContext("2d"), side = Math.min(bitmap.width, bitmap.height);
  pen.imageSmoothingQuality = "high";
  pen.drawImage(bitmap, (bitmap.width - side) / 2, (bitmap.height - side) / 2, side, side, 0, 0, SIDE, SIDE);
  bitmap.close();
  return canvas;
}

/** What an assistant proposed: each one as it looks now and as it would look. Only the button here applies it, all at once. */
function proposalView(proposal) {
  const face = (who, look) => faceOf(who, look);
  const act = (label, what, done, kind = "") => h("button", { class: `btn ${kind}`, type: "button", onclick: (e) => send(e.currentTarget,
    () => api(`${what}/${proposal.proposal}`, {}).catch((err) => { if (err.told) looksDialog(); throw err; }), // refused: show what is there now
    () => { dialog.close(); toast(done); }) }, label);
  return h("section", { class: "proposal", "data-proposal": String(proposal.proposal) }, h("h3", {}, `${proposal.by}의 제안`),
    proposal.reason && h("p", {}, proposal.reason),
    h("ul", {}, proposal.changes.map((c) => h("li", {}, face(c.who, c.before), h("span", { "aria-hidden": "true" }, "→"), face(c.who, c.after),
      h("span", {}, h("b", {}, c.who), h("small", { class: "dim" }, c.what.join(" · ")))))),
    !proposal.ready && h("p", { class: "warn" }, "제안한 뒤에 바뀐 것이 있어 적용할 수 없어요. 버리고 비서에게 다시 제안해 달라고 해 주세요."),
    h("div", { class: "buttons end" }, act("버리기", "dismiss_looks", "제안을 버렸어요."),
      proposal.ready && act(`${proposal.changes.length}명 모양 적용`, "apply_looks", "제안한 모양을 적용했어요.", "primary")));
}

/** After records were put back the list of the hidden is that of the backup. Nothing is chosen ahead: the owner says it for each one anew,
 * and until then no assistant is told how any of them looks. */
async function lookCheckDialog(why = "") { // why: what was refused just now, said inside the dialog, where it is not covered
  let asked;
  try { asked = await api("look_check"); } catch (err) { toast(err.told ? err.message : "연결하지 못했어요."); return; }
  if (asked.held !== "owner") { toast("지금은 확인할 복원이 없어요."); refresh(true); return; }
  const one = (a, i) => h("fieldset", { class: "field", "data-who": a.who }, h("legend", {}, a.who),
    h("small", { class: "dim" }, `복원된 기록: ${a.hidden ? "숨김" : "보임"}${a.connected ? "" : " · 지금 연결 없음"}`),
    h("div", { class: "choices" }, [["show", "보이기"], ["hide", "숨기기"]].map(([value, label]) =>
      h("label", {}, h("input", { type: "radio", name: `see-${i}`, value, required: true }), h("span", {}, label)))));
  const said = () => Object.fromEntries(asked.assistants.map((a, i) => [a.who, dialog.querySelector(`input[name=see-${i}]:checked`).value === "hide"]));
  openDialog("복원 뒤 숨길 비서 확인", "이대로 확인", [
    why && h("p", { class: "warn", role: "alert" }, why),
    h("p", {}, "기록을 복원해서 숨긴 비서 목록이 백업 때로 돌아갔을 수 있어요. 확인하기 전에는 어떤 비서에게도 비서 모양을 보여 주지 않아요."),
    h("p", { class: "dim" }, "숨긴 비서의 모양은 다른 비서에게 보이지 않고, 대화 목록에서도 접혀요. 복원 전에 낸 모양 제안은 모두 닫혀요."),
    asked.awaiting_confirm && h("p", { class: "warn" }, "운영의 복원 확인이 아직 남았어요. 여기서 고른 것은 저장되고, 그 확인까지 끝나야 비서에게 보여요."),
    asked.assistants.length ? asked.assistants.map(one) : h("p", { class: "calm" }, NOBODY),
  ], () => api("look_check", { basis: asked.basis, hidden: said() }).catch((err) => { if (err.told) lookCheckDialog(err.message); throw err; }), // refused: ask about what is there now
  () => toast("숨길 비서를 확인했어요."));
}

let settingsReturn = null;
function settingsDialog(trigger = null) {
  settingsReturn = trigger || (phone.matches ? main.querySelector(".settings-open") : $("settings-open"));
  if (dialog.open) dialog.close();
  dialog.className = "settings-dialog";
  dialog.replaceChildren(h("div", { class: "menu" },
    h("h2", { id: "dialog-title" }, "설정"),
    h("button", { class: "looks-open", type: "button", "aria-haspopup": "dialog", onclick: () => looksDialog() },
      h("b", {}, looksLabel()), h("small", {}, "비서 순서, 숨기기, 그림·테마색과 모양 제안을 관리해요.")),
    h("label", { class: "field" }, h("span", {}, "Enter 키"),
      h("select", { "aria-label": "Enter 키", value: enterMode, onchange: (e) => {
        enterMode = e.currentTarget.value;
        try { localStorage.setItem(ENTER_MODE, enterMode); } catch {}
      } }, h("option", { value: "default", selected: enterMode === "default" }, "기존 기본 동작"),
      h("option", { value: "send", selected: enterMode === "send" }, "Enter로 보내기"),
      h("option", { value: "newline", selected: enterMode === "newline" }, "Enter로 줄 바꾸기"))),
    h("button", { class: "version-open", type: "button", "aria-haspopup": "dialog", onclick: () => versionDialog() },
      h("b", {}, "실행 버전 ›"), h("small", {}, "현재 실행 빌드, 배포 이력과 시각별 버전 조회를 확인해요.")),
    button("닫기", () => dialog.close())));
  dialog.showModal();
}

async function looksDialog() {
  let rows, proposals, current;
  try { [{ looks: rows, proposals }, current] = await Promise.all([api("looks"), api("state")]); } catch (err) { toast(err.told ? err.message : "연결하지 못했어요."); return; }
  const byName = new Map(rows.map((row) => [row.who, row]));
  const names = [...current.assistant_order.names, ...rows.map((r) => r.who).filter((n) => !current.assistant_order.names.includes(n))];
  rows = names.map((who) => byName.get(who) || { who, registration: null, look: null, old: false, managementOnly: true, connected: current.assistants.includes(who) });
  if (dialog.open) dialog.close();
  dialog.className = "";
  const change = async (e, row, action) => {
    e.currentTarget.disabled = true;
    try {
      await api(`manage_assistant/${encodeURIComponent(row.who)}`, { seen: current.assistant_order.seen, action });
      await refresh(true); await looksDialog();
      const controls = [...dialog.querySelectorAll("[data-manage-who]")].filter((b) => b.dataset.manageWho === row.who && !b.disabled);
      (controls.find((b) => b.dataset.action === (action === "hide" ? "show" : action === "show" ? "hide" : action)) || controls[0])?.focus();
    }
    catch (err) { toast(err.told ? err.message : "연결하지 못했어요."); await refresh(true); await looksDialog(); }
  };
  const line = (row, i) => h("div", { class: "assistant-manage" }, h(row.managementOnly ? "div" : "button", row.managementOnly ? { class: "assistant-identity", "data-who": row.who } : { class: "looked", type: "button", "data-who": row.who, onclick: () => lookDialog(row) },
    faceOf(row.who, row.look),
    h("span", {}, h("b", {}, row.who), h("small", {}, row.managementOnly ? (row.connected ? "모양 정보를 다시 확인해 주세요" : "연결 끊김 · 대화 기록이 있어요") : row.dual ? "토큰과 OAuth가 모두 유효해 기본 모양이에요" : !row.registration ? "연결 끊김 · 저장해 둔 모양이 있어요" : row.look ? "직접 정한 모양" : row.old ? "새로 등록돼 기본 모양이에요" : "기본 모양"), !row.managementOnly && h("span", { class: "assistant-edit" }, "그림·색 설정 ›"))),
    h("div", { class: "assistant-controls" }, ...[[current.hidden.includes(row.who) ? "다시 보이기" : "숨기기", current.hidden.includes(row.who) ? "show" : "hide"], ["위로", "up"], ["아래로", "down"]].map(([label, action]) => h("button", { type: "button", "data-manage-who": row.who, "data-action": action, "aria-label": `${row.who} ${label}`, disabled: !current.assistant_order.names.includes(row.who) || (action === "up" && i === 0) || (action === "down" && i === current.assistant_order.names.length - 1), onclick: (e) => change(e, row, action) }, label))));
  const asked = Boolean(proposals?.length); // then nothing that cannot be taken back is under the key that happens to be pressed
  dialog.replaceChildren(h("div", { class: "menu" }, h("h2", { id: "dialog-title", tabindex: asked && "-1", autofocus: asked }, "비서 관리"),
    h("p", { class: "dim" }, rows.length ? "여기서 정한 그림과 색은 이 화면에 쓰이고, 연결된 비서들도 읽을 수 있어요. 숨긴 비서의 모양은 비서에게 보이지 않아요." : NOBODY),
    state.look_check === "owner" && h("p", { class: "warn" }, "기록을 복원한 뒤 숨길 비서를 확인하기 전이라, 지금은 비서에게 모양을 보여 주지 않아요."),
    state.look_check === "owner" && button("숨길 비서 확인하기", () => lookCheckDialog(), "primary"),
    state.look_check === "confirm" && h("p", { class: "warn" }, "운영의 복원 확인이 끝나기 전이라, 지금은 비서에게 모양을 보여 주지 않아요."),
    (proposals || []).map(proposalView), rows.map(line), button("닫기", () => dialog.close())));
  dialog.showModal();
}

function lookDialog(row) {
  const initial = row.who.slice(0, 1).toUpperCase(), had = row.look, fallback = defaultLookOf(row.who);
  let color = had?.color || "", chosen, picks = 0, reading = null; // chosen: a canvas, or null to take the picture away, or undefined to leave it
  const preview = h("canvas", { class: "look-preview", width: SIDE, height: SIDE, role: "img", "aria-label": `${row.who} 미리 보기` });
  const previewStem = h("span", { class: "look-stem", "aria-hidden": "true" });
  const previewColor = h("span", { class: "look-color-value" });
  const wrong = h("p", { class: "warn", role: "alert" });
  const saved = had?.picture ? h("img", { onload: () => paint() }) : null;
  if (saved) saved.src = had.picture;
  const paint = () => {
    const pen = preview.getContext("2d"), image = chosen === undefined ? (saved?.complete && saved.naturalWidth ? saved : null) : chosen;
    const shaded = color ? (color === had?.color && had?.ink && had?.line ? { ink: had.ink, line: had.line } : shadeOf(color)) : null;
    const line = shaded ? shaded.line : fallback.hue;
    preview.style.borderColor = line;
    preview.style.borderWidth = "4px";
    previewStem.style.backgroundColor = line;
    previewColor.textContent = color ? `줄기 색 ${line.toUpperCase()}` : `기본 · 줄기 색 ${line.toUpperCase()}`;
    pen.fillStyle = image ? "#fff" : (color || fallback.fill);
    pen.fillRect(0, 0, SIDE, SIDE);
    if (image) pen.drawImage(image, 0, 0, SIDE, SIDE);
    else {
      pen.fillStyle = shaded ? shaded.ink : fallback.ink;
      pen.font = "700 48px system-ui, sans-serif";
      pen.textAlign = "center";
      pen.textBaseline = "middle";
      pen.fillText(initial, SIDE / 2, SIDE / 2 + 3);
    }
  };
  const read = async (pick) => {
    try {
      const canvas = await redrawn(file.files[0]);
      if (pick === picks) chosen = canvas;
    } catch (err) {
      if (pick === picks) { wrong.textContent = err.message; file.value = ""; }
    }
    paint();
  };
  const file = h("input", { class: "look-file", type: "file", accept: "image/png,image/jpeg", onchange: () => {
    wrong.textContent = "";
    if (file.files[0]) reading = read(++picks);
  } });
  const customId = "look-custom-color";
  const selectCustom = () => {
    color = own.value = custom.value;
    own.checked = true;
    paint();
  };
  const openPicker = () => {
    if (typeof custom.showPicker === "function") {
      try { custom.showPicker(); return; } catch { /* fall back to native click below */ }
    }
    custom.click();
  };
  const custom = h("input", {
    id: customId, type: "color", value: color || fallback.hue, "aria-label": "직접 고른 색",
    onclick: selectCustom, oninput: selectCustom, onchange: selectCustom,
    onkeydown: (e) => {
      if (e.key !== "Enter") return;
      e.preventDefault();
      selectCustom();
      openPicker();
    },
  });
  const swatch = (label, value, checked, sample = value) => {
    const input = h("input", { type: "radio", name: "color", value, checked, onchange: () => { color = input.value; paint(); } });
    const swatchSample = h("span", { class: "swatchSample" });
    if (sample) swatchSample.style.setProperty("--fill", sample);
    return [h("label", { class: "swatch" }, input, swatchSample, h("span", {}, label)), input, swatchSample];
  };
  const preset = HUES.some(([, value]) => value === color);
  const own = h("input", {
    type: "radio", name: "color", value: custom.value, checked: Boolean(color) && !preset, "aria-label": "직접",
    onchange: () => { color = own.value; paint(); },
    onkeydown: (e) => {
      if (e.key !== " " || !own.checked) return;
      e.preventDefault();
      selectCustom();
      openPicker();
    },
  });
  const customSwatch = h("span", { class: "swatch custom-swatch" }, own, custom, h("label", { class: "custom-label", for: customId }, "직접"));
  const [defaultLabel] = swatch("기본 (테마)", "", !color, fallback.hue);
  defaultLabel.classList.add("theme-swatch");
  const defaultNote = "‘기본’은 화면 테마를 따라 밝고 어두운 무채색으로 표시돼요. 직접 고른 색의 아바타와 갈래 줄기는 대비에 맞춰 자동 조정돼요.";
  const drop = button("그림 빼기", () => { picks += 1; chosen = null; file.value = ""; wrong.textContent = ""; paint(); });
  const reset = (had || row.old) && button("기본 모양으로 되돌리기", (e) => send(e.currentTarget, () => api("looks", { who: row.who, reset: true }),
    () => { dialog.close(); toast(`${row.who}의 모양을 기본으로 되돌렸어요.`); }), "reset");
  if (!row.registration) {
    const reason = row.dual ? "토큰과 OAuth가 모두 유효해요. 한 가지 등록만 유효할 때 모양을 정할 수 있어요." : "지금 연결돼 있지 않아요.";
    if (!row.old) return openDialog(row.who, "닫기", [h("p", {}, reason)], async () => {});
    openDialog(row.who, "저장한 모양 지우기", [h("p", {}, reason + " 저장해 둔 그림과 색은 어디에도 쓰이지 않아요. 지우면 되돌릴 수 없어요.")],
      () => api("looks", { who: row.who, reset: true }), () => toast("저장한 모양을 지웠어요."));
    return;
  }
  openDialog(`${row.who}의 모양`, "저장", [
    row.old && h("p", { class: "dim" }, "이전 등록에서 정한 모양은 쓰지 않아요. 저장하면 새 모양으로 바뀌어요."),
    h("div", { class: "look-row" }, preview, h("div", { class: "look-stem-preview" }, h("span", { class: "dim" }, "갈래 줄기 미리 보기"), previewStem, previewColor), had?.picture && drop),
    field("그림 (PNG·JPEG, 가운데를 정사각형으로 잘라요)", file),
    h("fieldset", { class: "field" }, h("legend", {}, "테마색"),
      h("div", { class: "swatches" }, defaultLabel, HUES.map(([label, value]) => swatch(label, value, value === color)[0]), customSwatch),
      h("p", { class: "dim" }, defaultNote)),
    wrong, reset,
  ], async () => {
    await reading; // saved while the picture was still being read: it goes along
    const body = { who: row.who, registration: row.registration, color: color || null };
    if (chosen !== undefined) body.picture = chosen && chosen.toDataURL("image/png").split(",")[1];
    wrong.textContent = "";
    return api("looks", body).catch((err) => { wrong.textContent = err.told ? err.message : "연결하지 못했어요."; throw err; });
  }, () => toast(`${row.who}의 모양을 저장했어요.`));
  paint();
}

const VER_CHANNEL = { personal: "개인 빌드", public: "공개 OCI", mixed: "개인 빌드 · 공개 OCI" };
const stampKst = (ts) => (ts?.kst ? ts.kst.replace("T", " ").replace("+09:00", " KST") : "-");
const stampUtc = (ts) => (ts?.utc ? ts.utc.replace("T", " ").replace("Z", " UTC") : "-");
const stampBoth = (ts) => (ts ? h("span", { class: "ver-ts" }, h("span", {}, stampKst(ts)), h("small", { class: "dim" }, `(${stampUtc(ts)})`)) : "-");
const formatPrs = (prs) => (prs?.length ? prs.map((n) => `#${n}`).join(", ") : "없음");

function versionSummaryRows(item) {
  const rows = [];
  const push = (label, value) => rows.push(h("dt", {}, label), h("dd", {}, value));
  if (item.personal) {
    push("커밋", h("span", { class: "ver-sha" }, h("code", {}, item.personal.short_sha), " ", h("code", { class: "ver-full" }, item.personal.full_sha)));
    push("포함 PR", formatPrs(item.personal.included_prs));
    if (item.personal.previous_sha) push("이전 커밋", h("span", { class: "ver-sha" }, h("code", {}, item.personal.previous_short_sha), " ", h("code", { class: "ver-full" }, item.personal.previous_sha)));
  }
  if (item.oci) {
    push("공개 OCI 버전", item.oci.version || "미지정");
    if (item.oci.revision) push("OCI 리비전", h("span", { class: "ver-sha" }, h("code", {}, item.oci.revision_short), " ", h("code", { class: "ver-full" }, item.oci.revision)));
    if (item.oci.digest) push("OCI 다이제스트", h("code", { class: "ver-full" }, item.oci.digest));
    if (item.oci.created_at) push("OCI 생성", stampBoth(item.oci.created_at));
  } else {
    push("공개 OCI", h("span", { class: "dim" }, "선언된 공개 OCI 릴리즈 없음"));
  }
  if (item.deployed?.started_at) push("배포 시작", stampBoth(item.deployed.started_at));
  if (item.deployed?.outcome === "starting") {
    push("배포 상태", h("span", { class: "dim" }, "시작 중 · 완료 시각 미확정"));
  } else if (item.deployed?.outcome === "failed") {
    push("배포 상태", "실패");
    if (item.deployed.ended_at) push("실패 종료", stampBoth(item.deployed.ended_at));
  } else if (item.deployed?.succeeded_at) {
    push("배포 완료", stampBoth(item.deployed.succeeded_at));
  }
  if (item.rollback?.is_rollback) {
    const bits = [item.rollback.from_build_id && `${item.rollback.from_build_id}에서 복구`, item.rollback.to_build_id && `대상 ${item.rollback.to_build_id}`, item.rollback.reason_code].filter(Boolean);
    push("롤백", bits.join(" · ") || "롤백 배포");
  }
  return rows;
}

function versionEntryNode(entry, currentBuildId, currentActive = true) {
  const isFailed = entry.deployed?.outcome === "failed";
  const timeLine = entry.interval?.active_from
    ? h("p", { class: "dim" }, "운영: ", stampBoth(entry.interval.active_from), " ~ ", entry.interval.active_until ? stampBoth(entry.interval.active_until) : "현재까지")
    : h("p", { class: "dim" }, "시도: ", stampBoth(entry.deployed?.started_at), " ~ ", entry.deployed?.ended_at ? stampBoth(entry.deployed.ended_at) : "종료 시각 미기록");
  return h("li", { class: "ver-entry" },
    h("div", { class: "ver-head" },
      h("code", { class: "ver-build" }, entry.build_id),
      currentActive && entry.build_id === currentBuildId && entry.interval?.is_latest_active && h("span", { class: "badge ok" }, "현재"),
      entry.rollback?.is_rollback && h("span", { class: "badge mine" }, "롤백"),
      isFailed && h("span", { class: "badge bad" }, "실패")),
    h("p", { class: "dim" }, [entry.personal && `${entry.personal.short_sha} · PR ${formatPrs(entry.personal.included_prs)}`, entry.oci?.version && `OCI ${entry.oci.version}`].filter(Boolean).join(" · ")),
    timeLine);
}

async function versionDialog() {
  let info, history;
  try { [info, history] = await Promise.all([api("version"), api("version/history")]); } catch (err) { toast(err.told ? err.message : "버전 정보를 불러오지 못했어요."); return; }
  if (dialog.open) dialog.close();
  dialog.className = "version";
  const currentCard = (() => {
    if (info.status === "ok") {
      const rows = versionSummaryRows(info);
      rows.push(h("dt", {}, "프로세스 시작"), h("dd", {}, stampBoth(info.process_started_at)));
      return h("section", { class: "ver-card", "aria-label": "현재 실행 스냅샷" },
        h("div", { class: "ver-head" },
          h("code", { class: "ver-build" }, info.build_id),
          h("span", { class: "badge on" }, VER_CHANNEL[info.channel] || info.channel),
          info.deployed?.outcome === "starting" && h("span", { class: "badge mine" }, "배포 확인 중"),
          info.deployed?.outcome === "failed" && h("span", { class: "badge bad" }, "배포 실패"),
          info.rollback?.is_rollback && h("span", { class: "badge mine" }, "롤백 배포")),
        h("dl", { class: "ver-dl" }, rows));
    }
    const msg = info.status === "invalid"
      ? h("p", { class: "warn" }, `선언된 버전 메타데이터를 확인할 수 없어요. (${info.reason})`)
      : h("p", { class: "ver-note" }, "선언된 실행 버전 정보가 없는 실행이에요. git이나 main을 추정하지 않고 알 수 없음으로 표시해요.");
    return h("section", { class: "ver-card", "aria-label": "현재 실행 스냅샷" },
      msg, h("dl", { class: "ver-dl" }, h("dt", {}, "프로세스 시작"), h("dd", {}, stampBoth(info.process_started_at))));
  })();

  const matchCard = (s, label) => h("div", { class: "ver-match" },
    label && h("p", { class: "dim" }, label),
    h("div", { class: "ver-head" },
      h("code", { class: "ver-build" }, s.build_id),
      s.rollback?.is_rollback && h("span", { class: "badge mine" }, "롤백")),
    h("p", { class: "dim" }, [s.personal && `${s.personal.short_sha} · PR ${formatPrs(s.personal.included_prs)}`, s.oci?.version && `OCI ${s.oci.version}`].filter(Boolean).join(" · ")),
    s.interval?.active_from && h("p", { class: "dim" }, "운영 구간: ", stampBoth(s.interval.active_from), " ~ ", s.interval.active_until ? stampBoth(s.interval.active_until) : "현재까지"));

  const lookupInput = h("input", { type: "text", name: "at", class: "ver-at", placeholder: "2026-12-26 20:05:12 또는 ISO-8601", "aria-label": "조회할 시각" });
  const lookupOut = h("div", { class: "ver-lookup-out", role: "status", "aria-live": "polite" });
  const lookupBtn = h("button", { class: "btn", type: "submit" }, "찾기");
  const lookupForm = h("form", { class: "ver-lookup", onsubmit: async (e) => {
    e.preventDefault();
    if (lookupBtn.disabled) return;
    const raw = lookupInput.value.trim();
    if (!raw) { lookupOut.replaceChildren(h("p", { class: "warn" }, "조회할 시각을 입력해 주세요.")); return; }
    lookupBtn.disabled = true;
    try {
      const res = await api(`version/history?at=${encodeURIComponent(raw)}`);
      const l = res.lookup;
      const parts = [h("p", { class: "dim" }, "조회 시각: ", stampBoth(l.queried_at))];
      if (l.match_status === "verified_active" && l.snapshot) {
        if (l.current_mismatch) parts.push(h("p", { class: "warn" }, "현재 실행 중인 버전과 다른 시점의 배포예요."));
        parts.push(matchCard(l.snapshot, "확인된 당시 운영 버전"));
      } else if (l.match_status === "transition_uncertain") {
        parts.push(h("p", { class: "warn" }, "이 시각은 배포 전환(롤아웃 또는 실패 시도) 구간이라 실행 버전을 단정할 수 없어요."));
        if (l.prior_active_snapshot) parts.push(matchCard(l.prior_active_snapshot, "전환 직전 운영 버전 (단정 불가)"));
        if (l.overlapping_rollouts?.length) {
          parts.push(h("ul", { class: "ver-list" }, l.overlapping_rollouts.map((r) => h("li", { class: "ver-entry" },
            h("div", { class: "ver-head" },
              h("code", { class: "ver-build" }, r.build_id),
              h("span", { class: r.deployed?.outcome === "failed" ? "badge bad" : "badge mine" }, r.deployed?.outcome === "failed" ? "실패 시도" : "전환 진행")),
            h("p", { class: "dim" }, "구간: ", stampBoth(r.deployed?.started_at), " ~ ", r.transition_end_unknown ? "종료 시각 미기록" : stampBoth(r.deployed?.ended_at || r.deployed?.succeeded_at))))));
        }
      } else if (l.match_status === "history_gap") {
        parts.push(h("p", { class: "warn" }, "현재 실행 중인 버전이 배포 이력에 기록되지 않은 공백 구간이라 당시 버전을 단정할 수 없어요."));
        if (l.prior_active_snapshot) parts.push(matchCard(l.prior_active_snapshot, "공백 이전 마지막 기록"));
      } else if (l.match_status === "before_history") {
        parts.push(h("p", { class: "dim" }, "이 시각 이전의 배포 기록이 없어요."));
      } else {
        parts.push(h("p", { class: "dim" }, "배포 이력이 없거나 읽을 수 없어 당시 버전을 복원할 수 없어요."));
      }
      lookupOut.replaceChildren(...parts);
    } catch (err) {
      lookupOut.replaceChildren(h("p", { class: "warn" }, err.told ? err.message : "시각 조회에 실패했어요."));
    } finally {
      lookupBtn.disabled = false;
    }
  } },
    h("label", { class: "field" }, h("span", {}, "사건·메시지 시각으로 당시 버전 찾기"),
      h("div", { class: "ver-lookup-row" }, lookupInput, lookupBtn)),
    lookupOut);

  const historySummary = history.status === "ok" ? `배포 이력 ${history.count}건` : history.status === "invalid" ? "배포 이력 (확인 불가)" : "배포 이력 (없음)";
  const historyList = h("ol", { class: "ver-list" });
  const moreWrap = h("div", { class: "ver-more" });
  let nextOffset = history.next_offset;
  const currentActive = info.deployed?.outcome !== "starting" && info.deployed?.outcome !== "failed";
  const renderMore = () => {
    moreWrap.replaceChildren();
    if (nextOffset === null || nextOffset === undefined) return;
    const moreBtn = h("button", { class: "btn small", type: "button", onclick: async () => {
      if (moreBtn.disabled) return;
      moreBtn.disabled = true;
      try {
        const page = await api(`version/history?limit=${history.limit}&offset=${nextOffset}`);
        for (const entry of page.entries) historyList.append(versionEntryNode(entry, info.build_id, currentActive));
        nextOffset = page.next_offset;
        renderMore();
      } catch (err) {
        toast(err.told ? err.message : "이전 이력을 불러오지 못했어요.");
        moreBtn.disabled = false;
      }
    } }, "이전 이력 더 보기");
    moreWrap.append(moreBtn);
  };
  let historyBody;
  if (history.status === "ok" && history.entries.length) {
    for (const entry of history.entries) historyList.append(versionEntryNode(entry, info.build_id, currentActive));
    renderMore();
    historyBody = h("div", { class: "ver-history-body" }, historyList, moreWrap);
  } else {
    historyBody = h("p", { class: "dim" }, history.status === "invalid"
      ? `배포 이력 형식을 확인할 수 없어요. (${history.reason})`
      : "외부에서 제공된 배포 이력이 없어요. 과거 배포를 임의로 만들지 않아요.");
  }

  dialog.replaceChildren(h("div", { class: "menu ver-dialog" },
    h("h2", { id: "dialog-title" }, "실행 버전"),
    h("p", { class: "dim" }, "로그인한 나에게만 보이는 읽기 전용 실행 정보예요."),
    currentCard,
    lookupForm,
    h("details", { class: "fold ver-history" }, h("summary", {}, historySummary), historyBody),
    h("div", { class: "buttons end" }, button("닫기", () => dialog.close()))));
  dialog.showModal();
}

function giveDialog() {
  const text = draftBox("give", { rows: 4, placeholder: "예: 다음 주 발표 자료 초안을 만들어 줘" });
  openDialog("맡기기", "맡기기", [choices("누구에게 맡길까요?", state.assistants, state.assistants.length === 1 ? state.assistants[0] : null), field("무엇을 맡길까요?", text)],
    () => sendDraft("give", text.value, (words) => api("give", { who: chosen(), text: words })), (out) => { location.hash = chatHash(out.chat); });
}
function moveDialog(t, others) {
  openDialog("다른 비서에게 맡기기", "맡기기", [h("p", {}, `‘${t.title}’의 목적, 기록, 결정이 넘어가요. ${t.goes_along ? "이 갈래에는 이 작업 이야기만 있어서 대화도 함께 넘어가요." : "지금까지 나눈 대화는 넘어가지 않고 여기 남아요."}`), choices("누구에게 맡길까요?", others, others.length === 1 ? others[0] : null)],
    () => { const to = chosen(); return settle(t, "move", { to }).then(() => to); }, (to) => toast(`${to}에게 맡겼어요.`));
}
/** What was refused is no longer so: the dialog goes, and the screen shows what happened meanwhile. */
const settle = (t, action, more) => act(t, action, more).catch((err) => { if (err.told) dialog.close(); throw err; });
const NEVER = () => h("p", { class: "wanted choose" }, "되돌릴 수 없어요.");
let accepting = false;
/** At once, since it can be sent back later. The next result may move under the finger, so a second tap right after is not taken for it. */
async function accept(button, t) {
  if (accepting) return;
  accepting = true;
  const seen = [...(t.review_talk || []), ...(t.review_pending || [])], card = t.review_card || ""; // what this screen showed, and no more
  const work = () => act(t, "accept", { despite: seen, card }), done = () => toast("수락했어요. 작업이 완료됐어요.", ["고칠 것이 있어요", () => fixAccepted(t)]);
  if (t.review_pending) openDialog("아직 답이 없는 말이 있어요", "그래도 수락하기", h("p", {}, `‘${t.title}’ 결과에 대해 남긴 말에 비서가 아직 답하지 않았어요. 수락하면 이 작업은 끝나요.`), work, done, "돌아가기");
  else await send(button, work, done);
  setTimeout(() => { accepting = false; }, 600);
}
function fixAccepted(t) {
  const key = againKey(t), find = () => main.querySelector(`[data-key="${CSS.escape(key)}"]`);
  opened.add(key);
  if (route().key === taskHash(t.id).slice(1)) draw(true);
  else location.hash = taskHash(t.id);
  let left = 40;
  const wait = setInterval(() => { if (find() || !--left) { clearInterval(wait); find()?.focus(); } }, 50);
}
function finishDialog(t) {
  openDialog("완료로 표시할까요?", "완료로 표시", [h("p", {}, `비서가 끝냈다고 알리지 않은 ‘${t.title}’ 작업을 완료로 옮겨요. 기록은 남고, 나중에 다시 고쳐 달라고 할 수 있어요.`)], () => settle(t, "finish"), () => toast("완료로 표시했어요."), "그대로 두기");
}
function stopDialog(t) {
  openDialog("작업을 그만둘까요?", "그만두기", [h("p", {}, `‘${t.title}’ 작업을 여기서 끝내요. ${t.holder === "user" ? "" : "비서에게도 그만해도 된다고 알려요. "}지금까지의 기록은 남아요.`), NEVER()], () => settle(t, "stop"), () => toast("작업을 그만뒀어요. 기록은 남아 있어요."), "그대로 두기");
}
/** The user takes over what assistants put down for themselves. The turns are those on the screen, so a changed one is left alone. */
function adoptDialog(tasks, chosenAlready = false) {
  const boxes = tasks.map((t) => h("input", { type: "checkbox", value: t.id, checked: chosenAlready }));
  const all = h("input", { type: "checkbox", onchange: () => boxes.forEach((b) => { b.checked = all.checked; }) });
  openDialog("내가 맡긴 작업으로 바꾸기", "바꾸기", [
    h("p", {}, "바꾸면 결과를 내가 확인하고 수락해야 끝나요. 기록, 담당, 확인 시각은 그대로예요."),
    h("div", { class: "picks" }, tasks.length > 1 && h("label", { class: "pick all" }, all, h("span", {}, "모두 고르기")),
      tasks.map((t, i) => h("label", { class: "pick" }, boxes[i], h("span", {}, h("b", {}, t.title), h("small", {}, `${t.worker}${t.next_check ? ` · ${moment(t.next_check)} 확인` : ""}`)))))],
  () => {
    const picked = tasks.filter((t, i) => boxes[i].checked).map((t) => ({ id: t.id, turn: t.turn }));
    if (!picked.length) throw Object.assign(new Error("바꿀 일을 골라 주세요."), { told: true });
    return api("adopt", { tasks: picked });
  }, (out) => toast(out.left.length ? `${out.adopted.length}개를 바꿨어요. ${out.left.length}개는 그 사이 바뀌어 그대로 뒀어요.` : `${out.adopted.length}개를 내가 맡긴 작업으로 바꿨어요.`));
}
/** The user makes a branch from a message, which stays where it is; nothing has to be said yet. */
function branchDialog(who, m) {
  const title = h("input", { maxLength: 60, placeholder: "비우면 자동으로 붙어요", "data-focus": true });
  return openDialog("갈래로 이어가기", "갈래 만들기", [h("blockquote", { class: "from" }, m.text), h("p", { class: "dim" }, "이 말부터 따로 이어 가는 대화예요. 원래 대화는 그대로 있고 언제든 돌아갈 수 있어요."), field("이름", title)],
    () => api("chats", { naming: 1, who, message: m.id, title: title.value }), (out) => { enter(chatHash(out.id)); location.hash = chatHash(out.id); });
}
function branchMenu(c) {
  const title = h("input", { required: true, maxLength: 60, value: c.title });
  openDialog("갈래", "이름 바꾸기", [field("이름", title), h("p", { class: "dim" }, "직접 정한 이름은 비서가 바꾸지 못해요."), purposeButton(c), leadButtons(c), guideButton(c), orderButtons(c), button("이 갈래 보관하기", (e) => { const b = e.currentTarget; if (b.disabled) return; dialog.close(); putAway(b, c); }),
    movable(c) && button("다른 대화 아래로 옮기기", () => graftDialog(c)), movable(c) && c.back && button("옮기기 전 자리로 되돌리기", () => { dialog.close(); moveBack(c.id, c.move); }), movesFold(c, current?.chat?.id === c.id && current.moves)],
    () => api(`chats/${c.id}`, { title: title.value }));
}
/* The purpose of a branch: one line on what it is for, to be read and nothing else. It comes only with the conversation itself, never with the lists. */
const purposeDrafts = new Map(); // chat -> what was typed and not saved, with the version and words it was typed over
const PURPOSE = "지향점";
/** Only from the conversation on the screen: what was not received is never written over. */
function purposeButton(c) {
  if (current?.chat?.id !== c.id) return null;
  const now = current.purpose;
  return h("button", { class: "purpose-lead", type: "button", onclick: () => purposeDialog(c) }, h("b", {}, c.archived ? PURPOSE : `${PURPOSE} (선택)`),
    h("small", {}, now?.text || (now?.past.length ? "지금은 비어 있어요. 지난 것을 볼 수 있어요." : "이 갈래가 무엇을 향하는지 한 줄로 적어 둘 수 있어요.")));
}
function purposeDialog(c) {
  if (current?.chat?.id !== c.id) return;
  const none = { text: "", seen: 0, past: [] }, had = current.purpose || none, draft = purposeDrafts.get(c.id);
  let over = had; // the one a save replaces: a later one is shown before it can be replaced
  const tag = (who) => (who === "user" ? "내가" : josa(who, "이", "가"));
  const source = (one) => one.source && h("button", { class: "link", type: "button", onclick: () => leadTo(one.source) }, "근거 말 보기 ›");
  const notice = h("p", { class: "purpose-changed", role: "alert", hidden: true });
  const tell = (now) => {
    over = now;
    notice.textContent = now.text ? `그 사이 ${tag(now.by)} 바꿨어요: “${now.text}” 다시 저장하면 쓴 글로 바꿔요.` : "그 사이 지워졌어요. 다시 저장하면 쓴 글로 적어요.";
    notice.hidden = false;
    if (by) by.hidden = now.seen !== had.seen; // who wrote the one shown before says nothing of the newer one
  };
  const by = had.text && h("div", { class: "purpose-by" }, h("p", { class: "dim" }, `${tag(had.by)} 적었어요 · ${moment(had.at)}`), source(had));
  const past = had.past.length > 0 && fold(`purpose-past/${c.id}`, `지난 ${PURPOSE} ${had.past.length}${had.more ? "개 이상" : ""}`, h("ul", { class: "purpose-past" },
    had.past.map((one) => h("li", {}, h("small", {}, `${one.by === "user" ? "나" : one.by} · ${moment(one.at)}`), h("p", { class: one.text ? "" : "dim" }, one.text || "지웠어요"), source(one)))),
    had.more && h("p", { class: "dim" }, "더 오래된 것은 여기에 보이지 않아요."));
  if (c.archived) { // what was put away is only looked at
    dialog.className = "";
    dialog.replaceChildren(h("div", { class: "menu" }, h("h2", { id: "dialog-title" }, PURPOSE), h("p", { class: "purpose-text" }, had.text || "비어 있어요."), by, past, button("닫기", () => dialog.close())));
    if (!dialog.open) dialog.showModal();
    return;
  }
  const box = h("textarea", { rows: 3, maxLength: 200, "data-focus": true, "aria-describedby": "purpose-note", placeholder: "예: 봄까지 베란다에서 먹을 채소 키우기",
    oninput: () => (box.value === over.text ? purposeDrafts.delete(c.id) : purposeDrafts.set(c.id, { text: box.value, over })) });
  box.value = draft ? draft.text : had.text;
  if (draft && draft.over.seen !== had.seen) tell(had);
  openDialog(`${PURPOSE} (선택)`, "저장", [field(PURPOSE, box), notice, h("p", { class: "dim", id: "purpose-note" }, "갈래를 열면 이름 아래에 보여요. 참고하는 글일 뿐, 맡긴 일이나 허락, 완료 기준이 되지 않아요. 비우고 저장하면 지워져요."), by, past], async () => {
    const text = box.value.split(/\s+/).filter(Boolean).join(" ");
    if (text !== over.text) { // only a change is sent, with the version it was written over
      try {
        await api(`purpose/${c.id}`, { text, seen: over.seen });
      } catch (err) {
        if (err.told) {
          const now = (await api(`chats/${c.id}`)).purpose || none;
          if (now.seen !== over.seen) {
            tell(now);
            purposeDrafts.set(c.id, { text: box.value, over });
          }
        }
        throw err;
      }
    }
    purposeDrafts.delete(c.id);
  });
}
/** Which guide goes along with this conversation by now, and the way to it. */
function guideButton(c) {
  const p = state.projects.find((x) => x.id === chat(c.id)?.guided);
  return p && h("button", { class: "lead", type: "button", onclick: () => projectDialog(p.who, p, true) }, h("b", {}, "프로젝트 지침 보기"), h("small", {}, `‘${p.name}’의 지침이 이 갈래에 함께 적용돼요.`));
}
const movable = (c) => !c.base && !c.archived && state.assistants.includes(c.who);
/** What was started from a project and put away since: to look at. It stays put away. */
const pastOf = (p) => p.past.length > 0 && fold(`past-of/${p.id}`, `지난 갈래 ${p.past.length}`, p.past.map(chat).filter(Boolean).map((c) => h("a", { class: "more", href: chatHash(c.id), onclick: () => dialog.close() }, `${c.title} · ${day(new Date(c.moved_at))} (보관됨) ›`)));
const GUIDE = "프로젝트 지침";
/** Names the user keeps to start from. Each leads to its branch that is in use, or to an empty one. */
function projectsDialog(who) {
  const own = state.projects.filter((p) => p.who === who);
  dialog.className = "";
  dialog.replaceChildren(h("div", { class: "menu" }, h("h2", { id: "dialog-title" }, `${who}의 프로젝트`),
    h("p", { class: "dim" }, "새 대화를 시작하거나 프로젝트를 선택하세요."),
    button("새 갈래 시작하기", () => startNew(state.chats.find((c) => c.who === who && c.base).id)),
    own.map((p) => h("div", { class: "project" }, h("button", { type: "button", onclick: () => (p.open.length ? (dialog.close(), enter(chatHash(p.open[0])), location.hash = chatHash(p.open[0])) : startNew(p.id)) }, h("b", {}, p.name),
      h("small", {}, p.open.length ? "열린 갈래로 가기" : sprouts[p.id] ? "쓰던 글 이어 쓰기" : "빈 갈래로 시작", p.guide && " · 지침 있음")),
    h("button", { type: "button", class: "edit", "aria-label": `‘${p.name}’ 프로젝트 고치기`, onclick: () => projectDialog(who, p) }, "고치기"), pastOf(p))),
    button("+ 프로젝트 등록", () => projectDialog(who)), button("닫기", () => dialog.close())));
  if (!dialog.open) dialog.showModal();
}
/** The name, and what its assistant should keep in mind, if anything. Branches that were started from it keep their own name; the guide goes for them as it is now. */
function projectDialog(who, p = null, stays = false) { // stays: it was opened from a conversation, and leads back there
  const name = h("input", { required: true, maxLength: 60, value: p?.name || "", placeholder: "예: 이사 준비", "data-focus": true });
  const guide = h("textarea", { rows: 5, maxLength: 1000, value: p?.guide || "", placeholder: "예: 이사 날짜는 3월 14일. 비용은 표로 정리해 줘.", "aria-describedby": "guide-note" });
  const changed = () => guide.value.trim() !== (p?.guide || "");
  const back = () => refresh(true).then(() => { if (!dialog.open && !stays) projectsDialog(who); });
  openDialog(p ? "프로젝트 고치기" : "프로젝트 등록", p ? "저장" : "등록", [field("이름", name),
    h("p", { class: "dim" }, p ? "이미 시작한 갈래의 이름은 그대로예요." : `이름만 있으면 돼요. 목록에서 골라 첫 메시지를 보내면 ${who} 바로 아래에 갈래가 생겨요.`),
    field(`${GUIDE} (선택)`, guide), h("p", { class: "dim", id: "guide-note" }, `이 프로젝트에서 시작한 갈래와 지금 그 아래에 있는 갈래에서 ${who}에게 함께 전해요. 고치거나 지우면 다음에 읽을 때부터 반영되고, 대화에는 보이지 않아요.`),
    p && button("목록에서 빼기", (e) => send(e.currentTarget, () => api(`projects/${p.id}`, { gone: true }), () => { dialog.close(); toast(`‘${p.name}’ 프로젝트를 목록에서 뺐어요. 갈래는 그대로 있어요.`, ["되돌리기", () => send({}, () => api(`projects/${p.id}`, { gone: false }), () => toast("프로젝트를 다시 넣었어요."))]); }))],
  () => api(p ? `projects/${p.id}` : "projects", { who, name: name.value, ...(changed() && { guide: guide.value, ...(p && { guide_was: p.guide }) }) }), back);
}
/** The open conversations of an assistant to pick one from, as they stand in the list. at: where it is now; skip: a branch that is left out with all below it. */
function places(who, at, label, skip = null) {
  const root = state.chats.find((x) => x.who === who && x.base), rows = [];
  const walk = (x, depth, path) => {
    if (x.id === skip) return;
    if (!x.archived) rows.push({ x, depth, path });
    below(x).forEach((y) => walk(y, depth + !x.archived, x.base ? path : [...path, x.title]));
  };
  walk(root, 0, []);
  const lines = rows.map(({ x, depth, path }) => h("label", { class: `pick in-${Math.min(depth, 6)}` }, h("input", { type: "radio", name: "to", value: x.id, required: true, disabled: x.id === at }),
    h("span", {}, h("b", {}, nameOf(x)), x.id === at ? h("small", {}, "지금 있는 자리") : path.length > 0 && h("small", {}, path.join(" › ")))));
  const none = h("p", { class: "dim", hidden: true }, "그런 이름의 대화가 없어요.");
  const find = h("input", { placeholder: "이름으로 찾기", "aria-label": "옮길 곳을 이름으로 찾기", oninput: () => {
    const word = find.value.trim().toLowerCase();
    rows.forEach(({ x }, i) => { lines[i].hidden = !nameOf(x).toLowerCase().includes(word) && !lines[i].querySelector("input").checked; });
    none.hidden = lines.some((l) => !l.hidden);
  } });
  const some = rows.some(({ x }) => x.id !== at);
  return { some, list: some ? [rows.length > 8 && find, h("div", { class: "picks tree", role: "radiogroup", "aria-label": label }, lines, none)] : h("p", {}, "옮길 수 있는 다른 대화가 아직 없어요."),
    picked: () => dialog.querySelector("input[name=to]:checked").value };
}
/** The user picks the conversation a branch goes under. Never itself, what is below it, what is put away or another assistant's. */
function graftDialog(c) {
  const inside = (id) => below({ id }).reduce((n, x) => n + !x.archived + inside(x.id), 0), n = inside(c.id), up = chat(c.parent), to = places(c.who, up.id, "어느 대화 아래로 옮길까요?", c.id);
  openDialog(`‘${c.title}’ 옮기기`, "여기로 옮기기", [
    h("p", { class: "dim" }, `고른 대화에 옮겼다는 표시가 남고, 이 갈래는 그 표시에 붙어요. 대화와 작업${n ? `, 하위 갈래 ${n}개` : ""}는 그대로 함께 가요. 처음 갈라진 말도 계속 볼 수 있어요.`), to.list],
  () => api(`move/${c.id}`, { to: to.picked(), from: up.id, seen: c.move }),
  (out) => (out.changed ? toast(`‘${nameOf(chat(out.parent))}’ 아래로 옮겼어요.`, ["되돌리기", () => moveBack(c.id, out.move)]) : toast("이미 그 자리에 있어요.")));
  if (!to.some) dialog.querySelector("[type=submit]").hidden = true;
}
/** The user picks the conversation a task belongs to from now on. */
const shiftable = (t) => t.state === "open" && t.chat && t.holder === t.worker && state.assistants.includes(t.worker) && state.chats.some((c) => c.who === t.worker && c.id !== t.chat && !c.archived);
function shiftDialog(t) {
  const to = places(t.worker, t.chat, "어느 대화로 옮길까요?"), put = (body) => api(`place/${t.id}`, body);
  openDialog(`‘${t.title}’ 작업 옮기기`, "여기로 옮기기", [
    h("p", { class: "dim" }, "앞으로의 소식과 질문, 결정, 결과가 고른 대화에 보여요. 지금까지 나눈 말과 지난 결정, 결과는 원래 대화에 그대로 있고, 두 대화에 옮겼다는 표시가 남아요."), to.list],
  () => put({ to: to.picked(), from: t.chat, turn: t.turn, seen: t.chat_move }),
  (out) => (out.changed ? toast(`작업을 ‘${nameOf(chat(out.chat))}’ 대화로 옮겼어요.`, ["되돌리기", () => send({}, () => put({ to: t.chat, from: out.chat, turn: out.turn, seen: out.chat_move }), () => toast("작업을 원래 대화로 되돌렸어요."))]) : toast("이미 그 대화에 있어요.")));
}
/** Only the move that was seen: one made since, here or elsewhere, stays. */
async function moveBack(id, seen) {
  await send({}, () => api(`unmove/${id}`, { seen }), (out) => toast(`‘${nameOf(chat(out.parent))}’ 아래로 되돌렸어요.`));
}
/** Every place a branch was in, the newest first. */
const movesFold = (c, moves) => moves?.length > 0 && h("details", { class: "fold" }, h("summary", {}, `옮긴 기록 ${moves.length}`), h("ul", { class: "moves" }, [...moves].reverse().map((m) =>
  h("li", {}, h("time", {}, moment(m.at)), h("span", {}, `${nameOf(chat(m.from))} → ${nameOf(chat(m.to))}${m.by ? " · 비서가 옮김" : ""}${m.back ? " (되돌림)" : m.undone ? " (되돌린 이동)" : ""}`)))));
/** Putting a branch away stops nothing and answers nothing, so what still goes on in it or below it, or waits for an answer, is said first. */
function archiveDialog(c, { left, data, chats }) {
  const open = (id) => chats.filter((x) => x.parent === id).flatMap((x) => (x.archived ? open(x.id) : [x]));
  const busy = own(data).busy.filter((t) => !t.quiet), below = open(c.id), questions = data.questions.filter((q) => !busy.some((t) => t.id === q.ref)), going = busy.length + questions.length > 0, warn = going || below.length > 0, ids = left.words || [], words = data.messages.filter((m) => ids.includes(m.id));
  openDialog(ids.length ? "아직 답을 기다리는 말이 있어요" : warn ? "아직 움직이는 것이 있어요" : "이 갈래를 보관할까요?", ids.length ? "그대로 보관" : warn ? "그래도 보관" : "보관", [
    ids.length > 0 && h("div", { class: "warning" }, h("b", {}, `비서가 답하지 않은 말 ${ids.length}`), h("ul", {}, words.slice(-3).map((m) => h("li", {}, h("span", { class: "said" }, m.text))))),
    busy.length > 0 && h("div", { class: "warning" }, h("b", {}, `끝나지 않은 작업 ${busy.length}`), h("ul", {}, busy.map((t) => h("li", {}, h("span", {}, t.title), badge(t))))),
    questions.length > 0 && h("div", { class: "warning" }, h("b", {}, `답하지 않은 질문 ${questions.length}`), h("ul", {}, questions.map((q) => h("li", {}, h("span", {}, q.about))))),
    below.length > 0 && h("div", { class: "warning" }, h("b", {}, `열려 있는 하위 갈래 ${below.length}`), h("ul", {}, below.map((x) => h("li", {}, x.title)))),
    ids.length > 0 && h("p", { class: "dim" }, "그대로 보관해도 이 말은 답을 기다리는 채로 남아요. 비서가 답하거나 물어보면 이 갈래가 다시 열려요."),
    (warn || !ids.length) && h("p", { class: "dim" }, ids.length ? (going ? "작업은 멈추지 않고, 작업과 질문은 ‘내 차례’에 계속 보여요." : "하위 갈래는 그 자리에 그대로 있어요.") : warn ? "그래도 보관하면 작업은 멈추지 않고, 작업과 질문은 ‘내 차례’에 계속 보여요. 하위 갈래도 그 자리에 그대로 있어요." : "진행 중인 작업이나 하위 갈래가 없어요. 언제든 다시 열 수 있어요.")],
  () => tryAway(c, { anyway: going, ...(ids.length ? { unanswered: ids, seen: left.upto } : {}) }).catch((err) => { if (err.told) dialog.close(); throw err; }), // answered meanwhile: to be read first
  (out) => (out.done ? wentAway(c, out.done, byKeys(), ids.length) : archiveDialog(c, out)), warn && !ids.length ? "그대로 두기" : "", ids.length ? ["대화 보기", () => { location.hash = chatHash(c.id, ids[0]); }] : null);
}

/* ---------- words that were written but not sent ---------- */

const UNSENT = "unsent";
let unsent = [];
try { unsent = JSON.parse(sessionStorage.getItem(UNSENT)) || []; } catch { /* nothing kept */ }
function keepUnsent(items) {
  unsent = items;
  try { sessionStorage.setItem(UNSENT, JSON.stringify(items)); } catch { /* still on the screen */ }
}
/** What was in a text box that is no longer there, because the thing it was about moved on meanwhile. Nothing is sent unless the user says so. */
function unsentBox() {
  const drop = (item) => { keepUnsent(unsent.filter((x) => x !== item)); draw(true); };
  return unsent.length > 0 && h("div", { class: "unsent" }, unsent.map((item) => h("section", {}, h("b", {}, "보내지 않은 글"), h("p", { class: "dim" }, item.why), h("p", { class: "words" }, item.text),
    h("div", { class: "buttons" }, button("복사", (e) => navigator.clipboard.writeText(item.text).then(() => toast("복사했어요."), () => toast("복사하지 못했어요. 글을 길게 눌러 복사해 주세요.")), "small"),
      item.to && button("대화에 메시지로 보내기", (e) => send(e.currentTarget, () => api(item.to, { text: item.text, cards: [] }), () => { keepUnsent(unsent.filter((x) => x !== item)); toast("대화에 메시지로 보냈어요."); }), "small"),
      button("지우기", () => drop(item), "small")))));
}

/* ---------- drawing ---------- */

function routeOfHash(hash) {
  const [screen, id, message, from] = (hash || "").slice(1).split("/");
  if (screen === "new" && /^[HP]-\d+$/.test(id)) return { screen, id, key: draftKey(id) };
  return ["chat", "task"].includes(screen) && id ? { screen, id, message, from: /^T-\d+$/.test(from) ? from : null, key: `${screen}/${id}` } : { screen: "chats", key: "chats" };
}
function route() {
  return routeOfHash(location.hash);
}

/* ---------- navigation history & per-entry scroll state ---------- */

const NAV_VERSION = 1;
const NAV_TAB_KEY = "galpi:nav:tab";
const NAV_PLACES_KEY = "galpi:nav:places";
const NAV_MAX_PLACES = 64;

const navTabId = (() => {
  try {
    let id = sessionStorage.getItem(NAV_TAB_KEY);
    if (!id) {
      id = newOnce().slice(0, 16);
      sessionStorage.setItem(NAV_TAB_KEY, id);
    }
    return id;
  } catch {
    return newOnce().slice(0, 16);
  }
})();

const entryPlaces = new Map();
function readNavPlaces() {
  try {
    const raw = JSON.parse(sessionStorage.getItem(NAV_PLACES_KEY) || "null");
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) return;
    entryPlaces.clear();
    for (const [k, v] of Object.entries(raw)) {
      if (v && typeof v === "object") entryPlaces.set(k, v);
    }
  } catch { /* sessionStorage unavailable */ }
}
function writeNavPlaces() {
  while (entryPlaces.size > NAV_MAX_PLACES) entryPlaces.delete(entryPlaces.keys().next().value);
  try {
    sessionStorage.setItem(NAV_PLACES_KEY, JSON.stringify(Object.fromEntries(entryPlaces)));
  } catch { /* sessionStorage unavailable */ }
}
function saveNavPlace(entryId, snapshot) {
  if (!entryId || !snapshot) return;
  entryPlaces.delete(entryId);
  entryPlaces.set(entryId, snapshot);
  writeNavPlaces();
}
function clearNavPlaces() {
  entryPlaces.clear();
  try { sessionStorage.removeItem(NAV_PLACES_KEY); } catch { /* ignore */ }
}
readNavPlaces();

const routeType = (r = route()) => (r.screen === "chats" ? "list" : r.screen);
const isOwnNavState = (s) => Boolean(s && typeof s === "object" && s.galpiNav === NAV_VERSION && s.tabId === navTabId && typeof s.entryId === "string" && typeof s.seq === "number");
let navCurrent = null, navSeqCounter = 0, navMode = "initial", navRestoredEntryId = null;
let pendingNavOrigin = null, lastHandledHash = "", lastHandledEntryId = null;

function newEntryId(seq) {
  return `${navTabId}:${seq}:${newOnce().slice(0, 8)}`;
}
function makeNavState({ seq, entryId, r = route(), hash = location.hash, origin = "direct", parentSeq = null, canPopBack = false }) {
  return {
    galpiNav: NAV_VERSION,
    tabId: navTabId,
    seq,
    entryId,
    routeKey: r.key,
    hash: hash || "",
    type: routeType(r),
    origin,
    parentSeq,
    canPopBack: Boolean(canPopBack),
  };
}
function hydrateNavEntry(entry) {
  if (!entry) return;
  const snap = entryPlaces.get(entry.entryId);
  if (!snap || snap.routeKey !== entry.routeKey) return;
  if (entry.routeKey === "chats") {
    if (typeof snap.listScrollTop === "number") listScroll.set("chats", snap.listScrollTop);
    if (typeof snap.listFocus === "string") listFocus.set("chats", snap.listFocus);
    if (typeof snap.turnExpanded === "boolean") turnExpanded = snap.turnExpanded;
    if (typeof snap.diagOpen === "boolean") {
      if (snap.diagOpen) opened.add("diag"); else opened.delete("diag");
    }
  } else if (entry.routeKey.startsWith("chat/") && snap.chatPlace) {
    chatScroll.set(entry.routeKey.slice(5), snap.chatPlace);
  }
}
function initNav() {
  const r = route();
  const existing = history.state;
  if (isOwnNavState(existing) && existing.routeKey === r.key) {
    navCurrent = existing;
    navSeqCounter = Math.max(navSeqCounter, existing.seq);
    navMode = "reload";
    hydrateNavEntry(navCurrent);
  } else {
    navSeqCounter = 0;
    navCurrent = makeNavState({ seq: 0, entryId: newEntryId(0), r, hash: location.hash, origin: "direct", parentSeq: null, canPopBack: false });
    navMode = "initial";
    try { history.replaceState(navCurrent, "", location.href); } catch { /* ignore */ }
  }
  lastHandledHash = location.hash;
  lastHandledEntryId = navCurrent.entryId;
}
function syncNavFromHistory() {
  const r = route();
  const st = history.state;
  if (isOwnNavState(st) && st.routeKey === r.key) {
    navCurrent = st;
    navSeqCounter = Math.max(navSeqCounter, st.seq);
    navMode = "pop";
    navRestoredEntryId = null;
    hydrateNavEntry(navCurrent);
  } else {
    navSeqCounter += 1;
    navCurrent = makeNavState({ seq: navSeqCounter, entryId: newEntryId(navSeqCounter), r, hash: location.hash, origin: "direct", parentSeq: null, canPopBack: false });
    navMode = "initial";
    try { history.replaceState(navCurrent, "", location.href); } catch { /* ignore */ }
  }
  lastHandledHash = location.hash;
  lastHandledEntryId = navCurrent.entryId;
}
function isSameDestination(targetHash) {
  const curHash = location.hash || "";
  const nextHash = targetHash || "";
  if (curHash === nextHash) return true;
  if (routeOfHash(curHash).screen === "chats" && routeOfHash(nextHash).screen === "chats") return true;
  return false;
}
function navigateTo(hash, opts = {}) {
  const target = hash || "#chats";
  if (isSameDestination(target)) {
    const r = routeOfHash(target);
    if (r.message) { sought = r.message; if (state) draw(true); }
    else if (opts.refresh) refresh(true);
    return false;
  }
  pendingNavOrigin = opts.origin || (navCurrent ? navCurrent.type : "in-app");
  location.hash = target;
  return true;
}
function replaceRoute(hash, opts = {}) {
  const target = hash || "#chats";
  const r = routeOfHash(target);
  const prev = navCurrent;
  const seq = prev ? prev.seq : 0;
  const next = makeNavState({
    seq,
    entryId: newEntryId(seq),
    r,
    hash: target,
    origin: opts.origin || prev?.origin || "direct",
    parentSeq: prev ? prev.parentSeq : null,
    canPopBack: Boolean(prev?.canPopBack),
  });
  try { history.replaceState(next, "", target); } catch { location.replace(target); return; }
  navCurrent = next;
  navMode = "replace";
  navRestoredEntryId = null;
  lastHandledHash = location.hash;
  lastHandledEntryId = next.entryId;
  applyRouteChange(prev?.hash || "");
}
function goBack(fallbackHash = "#chats") {
  if (navCurrent?.canPopBack && history.length > 1) {
    history.back();
    return true;
  }
  navigateTo(fallbackHash, { origin: navCurrent ? navCurrent.type : "direct" });
  return false;
}
window.galpiNav = Object.freeze({
  route,
  current: () => (navCurrent ? { ...navCurrent } : null),
  canPopBack: () => Boolean(navCurrent?.canPopBack),
  navigate: (hash, opts) => navigateTo(hash, opts),
  replace: (hash, opts) => replaceRoute(hash, opts),
  goBack: (fallback = "#chats") => goBack(fallback),
  goHome: (opts) => navigateTo("#chats", { origin: opts?.origin || "home" }),
});

let current = null; // the answer of the server the screen shows
const firstRead = new Map(); // chat -> what had been read when it was opened, so the "new" line stays put
const listScroll = new Map(), listFocus = new Map(); // in-memory scroll and focused control for #chats
const chatScroll = new Map(); // in-memory chat scroll anchor: chatId -> { kind: "bottom" | "top" | "message" | "scroll", id?, offset?, top? }
const BOTTOM_SLOP = 4; // subpixel tolerance only; scrolled up even slightly is not bottom-pinned
let earlyData = null; // { key, id, data, restoredTop, savedPlace, beside } while .scroll.early is mounted
let pinBottomFor = null; // chatId that must pin to bottom after a direct send
let chatScrollWatch = null;
const isList = (r) => r.screen === "chats";
const hasDetail = (r) => (r.screen === "chat" && current?.chat?.id === r.id) || (r.screen === "task" && current?.id === r.id);

function stopChatScrollWatch() {
  chatScrollWatch?.disconnect();
  chatScrollWatch = null;
}

/** Keeps an explicit bottom-pin stuck to the bottom across non-user height changes (composer growth / viewport shrink) without overriding user upward scroll. */
function syncPinnedBottom(sc) {
  if (!sc || !sc._pinned) return;
  const maxScroll = Math.max(0, sc.scrollHeight - sc.clientHeight);
  if (maxScroll - sc.scrollTop <= BOTTOM_SLOP) {
    sc._pinnedTop = sc.scrollTop;
    return;
  }
  if (Math.abs(sc.scrollTop - sc._pinnedTop) <= 1) {
    sc.scrollTop = sc.scrollHeight;
    sc._pinnedTop = sc.scrollTop;
  } else {
    sc._pinned = false;
  }
}

function watchChatScroll(sc, pinned) {
  stopChatScrollWatch();
  if (!sc) return;
  sc._pinned = Boolean(pinned);
  sc._pinnedTop = sc.scrollTop;
  if (!sc._pinBound) {
    sc._pinBound = true;
    sc.addEventListener("scroll", () => {
      const maxScroll = Math.max(0, sc.scrollHeight - sc.clientHeight);
      if (maxScroll - sc.scrollTop <= BOTTOM_SLOP) {
        sc._pinned = true;
        sc._pinnedTop = sc.scrollTop;
      } else if (sc._pinned && Math.abs(sc.scrollTop - sc._pinnedTop) > 1) {
        sc._pinned = false;
      }
    }, { passive: true });
    // Opening or closing a fold changes what is below without a scroll: whether this is still the bottom is looked at again.
    sc.addEventListener("toggle", () => {
      sc._pinned = sc.scrollHeight - sc.clientHeight - sc.scrollTop <= BOTTOM_SLOP;
      sc._pinnedTop = sc.scrollTop;
    }, true);
  }
  chatScrollWatch = new ResizeObserver(() => syncPinnedBottom(sc));
  chatScrollWatch.observe(sc);
}

function fitBoxes(root = main) {
  for (const box of root.querySelectorAll("textarea[data-key]")) box.dispatchEvent(new Event("fit"));
}

/** Reuses the existing .scroll container across an early -> live chat transition so in-flight scrolls and DOM handles stay attached. */
function keepScroll(scroll, parts) {
  const at = parts.findIndex((p) => p?.classList?.contains("scroll"));
  if (at < 0 || scroll.parentElement !== main) return false;
  const next = parts[at];
  scroll._pinned = false;
  while (scroll.previousSibling) scroll.previousSibling.remove();
  while (scroll.nextSibling) scroll.nextSibling.remove();
  scroll.before(...parts.slice(0, at));
  scroll.after(...parts.slice(at + 1));
  dress(scroll, next);
  scroll.replaceChildren(...next.childNodes);
  return true;
}

/** Captures the scroll position of a conversation: bottom-pinned only when stuck to the last item, else message ID + viewport-relative offset. */
function captureChatPlace(box) {
  if (!box) return null;
  const maxScroll = Math.max(0, box.scrollHeight - box.clientHeight);
  if (maxScroll - box.scrollTop <= BOTTOM_SLOP) return { kind: "bottom" };
  if (box._pinned && Math.abs(box.scrollTop - box._pinnedTop) <= 1) return { kind: "bottom" };
  if (box.scrollTop <= 1) return { kind: "top" };
  const boxRect = box.getBoundingClientRect();
  for (const el of box.querySelectorAll("[data-message], [data-early]")) {
    const r = el.getBoundingClientRect();
    if (r.bottom > boxRect.top + 1) {
      const id = el.dataset.message || el.dataset.early;
      return { kind: "message", id: String(id), offset: r.top - boxRect.top };
    }
  }
  return { kind: "scroll", top: box.scrollTop };
}

/** Restores a captured conversation scroll anchor relative to the scroll viewport. */
function restoreChatPlace(box, place) {
  if (!box || !place) return false;
  if (place.kind === "bottom") { box.scrollTop = box.scrollHeight; return true; }
  if (place.kind === "top") { box.scrollTop = 0; return true; }
  if (place.kind === "message") {
    let el = box.querySelector(`[data-message="${CSS.escape(place.id)}"], [data-early="${CSS.escape(place.id)}"]`);
    if (!el && /^\d+$/.test(place.id)) {
      const want = Number(place.id);
      const nodes = [...box.querySelectorAll("[data-message], [data-early]")];
      el = nodes.find((n) => Number(n.dataset.message || n.dataset.early) >= want) || nodes[0] || null;
      if (el) {
        const boxRect = box.getBoundingClientRect(), elRect = el.getBoundingClientRect();
        box.scrollTop += (elRect.top - boxRect.top);
        return true;
      }
      box.scrollTop = 0;
      return true;
    }
    if (el) {
      const boxRect = box.getBoundingClientRect(), elRect = el.getBoundingClientRect();
      box.scrollTop += (elRect.top - boxRect.top) - place.offset;
      return true;
    }
    return false;
  }
  if (place.kind === "scroll") { box.scrollTop = place.top; return true; }
  return false;
}

function saveViewPlace() {
  for (const box of main.querySelectorAll("textarea[data-key]")) {
    const k = box.dataset.key;
    if (!k) continue;
    if (k.startsWith("new/")) {
      if (state && box.value !== (drafts.get(k) || "")) keepFresh(k.slice(4), box.value, origin(k.slice(4)).at?.id);
    } else if (box.value !== (drafts.get(k) || "")) {
      if (box.value) drafts.set(k, box.value);
      else drafts.delete(k);
    }
  }
  const entryId = navCurrent?.entryId;
  if (onScreen === "chats") {
    const sc = main.querySelector(".scroll");
    if (sc) listScroll.set(onScreen, sc.scrollTop);
    const active = main.contains(document.activeElement) ? document.activeElement : null;
    const sel = spotSelector(active);
    if (sel) listFocus.set(onScreen, sel);
    else listFocus.delete(onScreen);
    if (entryId && navCurrent.routeKey === "chats") {
      saveNavPlace(entryId, {
        routeKey: "chats",
        listScrollTop: sc ? sc.scrollTop : (listScroll.get("chats") ?? 0),
        listFocus: sel || null,
        turnExpanded,
        diagOpen: opened.has("diag"),
      });
    }
    return;
  }
  if (onScreen?.startsWith("chat/")) {
    const id = onScreen.slice(5), sc = main.querySelector(".scroll");
    if (sc && !sc.classList.contains("early") && current?.chat?.id === id) {
      const place = captureChatPlace(sc);
      chatScroll.set(id, place);
      if (entryId && navCurrent.routeKey === onScreen) saveNavPlace(entryId, { routeKey: onScreen, chatPlace: place });
    }
    return;
  }
  if (earlyData && earlyShown({ key: earlyData.key })) {
    const sc = main.querySelector(".scroll.early");
    if (sc) {
      const moved = Math.abs(sc.scrollTop - earlyData.restoredTop) > 2;
      const place = moved ? captureChatPlace(sc) : earlyData.savedPlace;
      chatScroll.set(earlyData.id, place);
      if (entryId && navCurrent.routeKey === earlyData.key) saveNavPlace(entryId, { routeKey: earlyData.key, chatPlace: place });
    }
  }
}
function loadingScreen(r) {
  const back = r.screen === "chat" ? (r.from ? taskHash(r.from) : cameFrom) : "#chats";
  const left = r.screen === "task" ? h("a", { class: "back", href: back, "aria-label": "뒤로" }, "‹") : listToggleButton();
  return [h("header", { class: "head" }, left, h("div", { class: "head-text" }, h("p", { class: "dim" }, "불러오는 중…"))),
    h("div", { class: "scroll" }, h("div", { class: "calm", role: "status", "aria-live": "polite" }, h("p", {}, "불러오는 중…")))];
}

/** What this page read of the conversation before, unless the user has written there since: then it would seem that those words were lost. */
function remembered(r) {
  if (r.screen !== "chat" || !state || !chat(r.id) || deniedBranches.has(r.id)) return null;
  const kept = answers.get(chatPath(r));
  if (!kept || kept.had !== writtenAt(r.id)) return null;
  const data = JSON.parse(kept.text);
  const row = chat(r.id);
  // A branch can be reassigned. Never put its previous owner's cached view under the new identity.
  if (data.chat?.id !== r.id || data.chat.who !== row.who || !Array.isArray(data.messages)) return null;
  // A cached card may name someone the current list deliberately conceals. Wait for the server
  // instead of exposing that old card; the whole answer is checked, including nested references.
  if (state.hidden?.length && mentions(data, new Set(state.hidden))) return null;
  return data;
}

function earlyStrip(data) {
  const { busy, done } = own(data), n = busy.length + loose(data).length, mine = count(data), over = busy.filter(talks).length, walk = walks(data);
  if (panelShown(data) || walk || !(n + done.length)) return null;
  return h("div", { id: "under" },
    h("button", { class: `strip ${mine ? "mine" : busy.length ? "" : "still"}`, type: "button", id: "strip", disabled: !wide.matches, "aria-expanded": "false", "aria-controls": wide.matches ? "panel" : null,
      onclick: () => wide.matches && setFolded(false) },
      h("b", {}, busy.length ? `작업 ${busy.length}` : mine ? "답할 질문" : `완료한 작업 ${done.length}`), mine > 0 && h("span", { class: "badge mine" }, `내 차례 ${mine}`), !mine && over > 0 && h("span", { class: "badge" }, `이야기 중 ${over}`),
      h("span", { class: "open-it" }, wide.matches ? "옆에 펼치기" : "펼치기")));
}

function earlyStandingBox(data) {
  const box = standingBox(data);
  return box && unverified(box);
}

function earlyComposerForm(c, key) {
  const box = textBox(key, `${c.who}에게 메시지`, 1);
  box.addEventListener("paste", (e) => pasteImages(e, c.id));
  const attach = h("button", { type: "button", class: "btn icon attach", disabled: true, "aria-label": "파일 첨부", title: `파일 첨부 (하나에 20MB, ${MOST_FILES}개까지)` }, "+");
  const go = h("button", { class: "btn primary", type: "submit", disabled: true }, "보내기");
  const form = h("form", { class: "composer", "data-early": "1", onsubmit: (e) => {
    e.preventDefault();
    e.currentTarget.write(e.currentTarget);
  } }, attach, box, h("div", { class: "buttons" }, go));
  form.write = () => {};
  box.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.shiftKey || e.isComposing || e.keyCode === 229 || !enterSends()) return;
    e.preventDefault();
    if (!form.dataset.early) form.requestSubmit();
  });
  return form;
}

/** Clone the very same rendering, without its event listeners or authority to act. The cached
 * markup never starts a file fetch; the server must confirm access before a thumbnail is loaded. */
function unverified(node) {
  const copy = node.cloneNode(true);
  if (copy.matches("a")) { copy.removeAttribute("href"); copy.removeAttribute("download"); copy.tabIndex = -1; copy.setAttribute("aria-disabled", "true"); }
  for (const el of copy.querySelectorAll("[data-message]")) el.dataset.early = el.dataset.message;
  for (const a of copy.querySelectorAll("a")) { a.removeAttribute("href"); a.removeAttribute("download"); a.tabIndex = -1; a.setAttribute("aria-disabled", "true"); }
  for (const el of copy.querySelectorAll("button, input, textarea, select")) el.disabled = true;
  for (const el of copy.querySelectorAll("summary")) el.tabIndex = -1;
  for (const el of copy.querySelectorAll("[data-thumb]")) el.removeAttribute("data-thumb");
  // A permission or file may have been revoked while offline. Preserve its
  // geometry but disclose neither its stale contents nor an actionable control.
  for (const el of copy.querySelectorAll(".permission-card, .file-card")) {
    el.style.visibility = "hidden";
    el.setAttribute("aria-hidden", "true");
  }
  copy.addEventListener("click", (e) => { e.preventDefault(); e.stopPropagation(); }, true);
  copy.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); e.stopPropagation(); } }, true);
  return copy;
}
/** Same message rendering as chatScreen while the server confirms current state. */
function earlyScreen(r, data, bodies) {
  const c = chat(r.id), here = state.assistants.includes(c.who), key = `say/${c.id}`, above = c.parent && chat(c.parent);
  const about = data.tasks?.[talkingOf.get(c.id)?.id], selected = replyingTo.get(c.id);
  const s = data.start, first = data.first || s, word = first && first.from !== "system" && first;
  // A shortened window cannot locate where unread messages actually began.
  const previewRead = answers.get(chatPath(r))?.compact ? Infinity : readTo(c.id, data.chat.read);
  const items = unverified(bubbles({ ...data, read0: previewRead }, r.message, bodies));
  const none = !data.messages.length && !data.decisions.length && !data.results.length;
  const startStub = word && unverified(startCard(c, word, !none));
  const knownCards = firstShown.has(c.id), aimed = aimedCards(data, about, selected).filter((x) =>
    (!knownCards || firstShown.has(x.id)) && Date.now() - (firstShown.get(x.id) || 0) >= FRESH_CARD);
  const tag = endsTag(aimed, data), stagedTray = tray(c, data.staged || [], uploads.get(c.id) || []);
  const safeTag = tag && unverified(tag);
  if (safeTag && aimed.some((x) => x.kind === "consent" || data.decisions.some((d) => d.id === x.id && d.permission) || data.questions.some((q) => q.id === x.id && q.permission))) {
    safeTag.style.visibility = "hidden";
    safeTag.setAttribute("aria-hidden", "true");
  }
  const top = above ? headTop(above, movedOriginOf(c, data), true) : null;
  const sub = [!above && h("p", {}, "언제든 돌아오는 곳"), data.purpose?.text && h("p", { class: "purpose", title: data.purpose.text }, h("span", { class: "sr-only" }, "지향점: "), data.purpose.text)];
  const foot = !here ? h("p", { class: "foot-note" }, "연결이 끊긴 비서예요. 지난 대화만 볼 수 있어요.")
    : c.archived ? h("p", { class: "foot-note" }, "보관한 갈래예요.", h("button", { class: "btn small", type: "button", disabled: true }, "다시 열기"))
      : h("footer", { class: "foot" },
        about && h("p", { class: "tag" }, h("span", {}, `‘${about.title}’ 작업에 대해`), h("button", { type: "button", disabled: true, "aria-label": "작업 표시 빼기" }, "×")),
        selected && h("div", { class: "tag replying", role: "status" }, h("span", { class: "quote" }, "↩ " + excerpt(selected)), h("button", { type: "button", disabled: true, "aria-label": "답장 취소" }, "×")),
        safeTag, stagedTray && unverified(stagedTray),
        earlyComposerForm(c, key));
  return [
    branchHead(nameOf(c), top, sub, r.from ? taskHash(r.from) : cameFrom, rootAvatarLink(c.who, c.id),
      walks(data) && walkButton(data, true),
      here && !c.archived && h("button", { class: "btn icon", type: "button", disabled: true, "aria-label": `‘${nameOf(c)}’ 아래 새 갈래 시작` }, sprout()),
      !c.base && (!c.archived || leads(c).length > 0 || data.purpose) && h("button", { class: "btn icon", type: "button", disabled: true, "aria-label": "갈래 메뉴" }, "⋯")),
    r.from && h("a", { class: "return", href: taskHash(r.from) }, `‹ ${data.tasks?.[r.from]?.title || "작업으로 돌아가기"}`),
    earlyStrip(data),
    earlyStandingBox(data),
    h("div", { class: "scroll early", "data-early-of": r.key },
      h("div", { class: "early-status-wrap" }, h("span", { class: "early-status", role: "status" }, answers.get(chatPath(r))?.compact ? "최근 대화 일부예요. 전체 내용을 확인하고 있어요." : "전에 본 내용이에요. 지금 상태를 확인하고 있어요.")),
      word?.ancestors?.length > 0 && unverified(h("div", { class: "ancestry" }, fold(`ancestors/${c.id}`, "앞선 답장 보기",
        [...word.ancestors].reverse().map((p) => replyLink(p.chat, p))))),
      startStub,
      !none ? items : unverified(h("div", { class: "calm" }, c.base ? intro(c.who) : h("p", {}, "이 주제만 이어 가는 곳이에요. 편하게 이어서 말해 보세요."),
        !own(data).busy.length && !c.base && !c.archived && above && button("원래 대화에서 계속", () => {}, "small")))),
    foot,
  ];
}
const earlyShown = (r) => main.querySelector(".scroll.early")?.dataset.earlyOf === r.key;

function syncEarlyPanel(r) {
  if (!earlyData || earlyData.key !== r.key) return;
  const data = earlyData.data, beside = panelShown(data), sc = main.querySelector(".scroll.early");
  const moved = sc && Math.abs(sc.scrollTop - earlyData.restoredTop) > 2;
  const place = moved ? captureChatPlace(sc) : earlyData.savedPlace;
  const wasBeside = document.body.classList.contains("beside");
  document.body.classList.toggle("beside", beside);
  $("panel").hidden = !beside;
  applySidebarWidths();
  if (beside) {
    if (!wasBeside || !$("panel-body").childElementCount) {
      keepPlace($("panel-body"), () => $("panel-body").replaceChildren(...panelBody(data, button("접기", () => setFolded(true), "small"), true)));
    }
  } else {
    $("panel-body").replaceChildren();
  }
  if (walks(data)) {
    const btn = $("strip");
    if (btn) {
      btn.disabled = !wide.matches;
      btn.setAttribute("aria-expanded", String(beside));
      if (beside) btn.setAttribute("aria-controls", "panel"); else btn.removeAttribute("aria-controls");
    }
  } else {
    const oldUnder = $("under"), nextUnder = earlyStrip(data);
    if (oldUnder && nextUnder) oldUnder.replaceWith(nextUnder);
    else if (oldUnder && !nextUnder) oldUnder.remove();
    else if (!oldUnder && nextUnder && sc) sc.before(nextUnder);
  }
  if (sc && (wasBeside !== beside || earlyData.wide !== wide.matches)) {
    fitBoxes(main);
    restoreChatPlace(sc, place);
    watchChatScroll(sc, place?.kind === "bottom");
    earlyData.restoredTop = sc.scrollTop;
    earlyData.savedPlace = place;
    earlyData.wide = wide.matches;
  }
}

let sought = null; // the message a menu leads to, until it is on the screen
let wrote = 0, known = 0; // what the user changed here, and how much of it was done before the state in the page was asked for
let seenEpoch = 0; // increments on route/visibility/mask transitions so stale fetches never advance /api/seen
const bumpSeenEpoch = () => { seenEpoch += 1; };
let drawnChatId = null, drawnTop = 0; // live chat & highest non-user message ID actually committed to #main DOM (never .scroll.early)
const sentSeen = new Map(); // chatId -> highest upto already dispatched via /api/seen
const readAck = new Map(); // chatId -> highest upto the server has acknowledged to this page; never goes back
/** Where the "new" line belongs. A kept answer may be older than what has been read since; this only draws, and marks nothing. */
const readTo = (id, read = 0) => Math.max(read, readAck.get(id) ?? 0, sentSeen.get(id) ?? 0);
let mobileListOpen = false, mobileListOpenedTop = 0; // presentation-only mobile list overlay (<=760px); never a route or history entry
let panelClosedAt = 0, panelCloseTimer = null; // guards #main against accidental click-through after double-tapping panel close
const PANEL_CLOSE_SHIELD_MS = 350;
const isListStale = () => known !== wrote;
let isChatMasked = () => phone.matches && mobileListOpen; // narrow hook wired to mobile list overlay

function syncMobileListButtons() {
  for (const btn of document.querySelectorAll(".list-toggle")) btn.setAttribute("aria-expanded", String(mobileListOpen));
}

function setMobileListOpen(open, opts = {}) {
  const next = Boolean(open) && phone.matches && route().screen !== "chats";
  if (next === mobileListOpen) return;
  const side = $("sidebar");
  if (!next && side) {
    if (Math.abs(side.scrollTop - mobileListOpenedTop) > 1) listScroll.set("chats", side.scrollTop);
    const active = side.contains(document.activeElement) ? document.activeElement : null;
    const sel = spotSelector(active);
    if (sel) listFocus.set("chats", sel);
  }
  mobileListOpen = next;
  bumpSeenEpoch();
  document.body.classList.toggle("mobile-list-open", mobileListOpen);
  if (side) {
    if (mobileListOpen) side.setAttribute("aria-modal", "true");
    else side.removeAttribute("aria-modal");
  }
  if (!mobileListOpen && phone.matches && !opts.skipShield) {
    panelClosedAt = Date.now();
    document.body.classList.add("mobile-list-closing");
    clearTimeout(panelCloseTimer);
    panelCloseTimer = setTimeout(() => document.body.classList.remove("mobile-list-closing"), PANEL_CLOSE_SHIELD_MS);
  } else if (mobileListOpen) {
    clearTimeout(panelCloseTimer);
    document.body.classList.remove("mobile-list-closing");
  }
  syncMobileListButtons();
  if (state) drawSidebar();
  if (mobileListOpen && side) {
    const saved = listScroll.get("chats");
    if (typeof saved === "number") side.scrollTop = saved;
    mobileListOpenedTop = side.scrollTop;
    if (!opts.skipFocus) {
      const sel = listFocus.get("chats");
      ((sel && side.querySelector(sel)) || side.querySelector(".mobile-list-close"))?.focus({ preventScroll: true });
    }
  } else if (!mobileListOpen) {
    const r = route();
    if (r.screen === "chat" && prefetching?.path === chatPath(r)) prefetching.abort();
    if (!opts.skipFocus) main.querySelector(".head .list-toggle")?.focus({ preventScroll: true });
    if (!opts.skipSeen) {
      const curTop = current?.chat?.id === r.id ? (current.messages?.findLast((m) => m.from !== "user")?.id ?? 0) : 0;
      if (state && r.screen === "chat" && (later || (curTop > drawnTop && hasDetail(r)))) draw(true);
      else if (noteSeen() && state) drawSidebar();
    }
  }
}

// A touch belongs to either a reply bubble or the conversation drawer, never both: leftward on a
// replyable bubble answers it, rightward anywhere in the conversation opens the drawer.
// Scoped touch-action: pan-y pinch-zoom preserves native vertical scrolling and pinch;
// pointer capture engages only after horizontal axis lock, with rAF transforms,
// velocity/distance thresholds, resisted bubble motion, and interruptible settle.
let syncActiveSwipe = () => {};
(() => {
  let gesture = null, suppressClickUntil = 0, drawerSettle = null, bubbleSettle = null;
  const activePointers = new Set();
  const side = $("sidebar"), edge = 24, lock = 8, replyAt = 56, replyMaxExtra = 40;
  const replyFlickMin = 28, replyFlickV = 0.28, drawerFlickMin = 45, drawerFlickV = 0.28;
  const holdFor = 500; // a finger resting this long is a long press (menu, selection), not the start of a swipe
  const blocked = "a,button,input,textarea,select,summary,[contenteditable],[role=button],.md-wide,.files";
  const reducedMotion = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
  const drawerWidth = () => innerWidth || 390;
  const drawerAt = () => Math.min(80, Math.round(drawerWidth() * 0.25));
  const zoomed = () => (window.visualViewport?.scale || 1) > 1.01; // zoomed in, a sideways drag is for looking around
  window.visualViewport?.addEventListener("resize", () => document.body.classList.toggle("zoomed", zoomed()));
  const needsDrawer = (g) => g.kind === "open" || g.kind === "close"; // "pending": no direction yet
  const editing = (t) => Boolean(document.activeElement?.matches("textarea, input, [contenteditable]") && document.activeElement.contains(t));

  function horizontalContent(el, stop) {
    for (let p = el; p && p !== stop; p = p.parentElement) {
      const x = getComputedStyle(p).overflowX;
      if ((x === "auto" || x === "scroll") && p.scrollWidth > p.clientWidth + 1) return true;
    }
    return false;
  }

  function currentTranslateX(el) {
    const t = getComputedStyle(el).transform;
    if (!t || t === "none") return 0;
    const m = t.match(/matrix\(([^)]+)\)/);
    if (m) return Number(m[1].split(",")[4]) || 0;
    const m3 = t.match(/matrix3d\(([^)]+)\)/);
    if (m3) return Number(m3[1].split(",")[12]) || 0;
    return 0;
  }

  function cleanBubble(b) {
    if (!b) return;
    b.style.transform = "";
    b.classList.remove("swipe-reply", "swipe-ready", "swipe-settling");
  }

  function abortBubbleSettle() {
    if (!bubbleSettle) return;
    const s = bubbleSettle;
    bubbleSettle = null;
    clearTimeout(s.timer);
    if (s.bubble) {
      s.bubble.removeEventListener("transitionend", s.onEnd);
      cleanBubble(s.bubble);
    }
  }

  function abortDrawerSettle() {
    if (!drawerSettle) return null;
    const s = drawerSettle;
    drawerSettle = null;
    clearTimeout(s.timer);
    side.removeEventListener("transitionend", s.onEnd);
    const tx = Math.max(-drawerWidth(), Math.min(0, currentTranslateX(side)));
    side.classList.remove("swipe-settling");
    return tx;
  }

  function liveBubble(g) {
    if (!g) return null;
    if (g.bubble?.isConnected) return g.bubble;
    if (!g.msgId) return null;
    const next = main.querySelector(`.message[data-message="${CSS.escape(g.msgId)}"] > .bubble`);
    if (next) g.bubble = next;
    return next;
  }

  function releaseCapture(g) {
    if (!g?.captured) return;
    g.captured = false;
    try {
      if (g.captureEl?.hasPointerCapture?.(g.id)) g.captureEl.releasePointerCapture(g.id);
    } catch {}
  }

  function clean(g) {
    if (!g) return;
    if (g.rafId) { cancelAnimationFrame(g.rafId); g.rafId = 0; }
    releaseCapture(g);
    if (g.kind === "reply") {
      cleanBubble(g.bubble);
      const live = liveBubble(g);
      if (live && live !== g.bubble) cleanBubble(live);
    } else if (needsDrawer(g)) {
      side.classList.remove("swipe-settling");
      side.style.transform = "";
      document.body.classList.remove("mobile-list-preview", "mobile-list-dragging");
    }
  }

  function cancel() {
    if (gesture) clean(gesture);
    gesture = null;
  }

  function pushSample(g, x, t) {
    g.samples.push({ x, t });
    const cutoff = t - 100;
    while (g.samples.length > 2 && g.samples[0].t < cutoff) g.samples.shift();
  }

  function velocity(g, now) {
    if (g.samples.length < 2) return 0;
    const last = g.samples[g.samples.length - 1];
    if (now - last.t > 120) return 0;
    const first = g.samples[0];
    const dt = last.t - first.t;
    if (dt < 4) return 0;
    return (last.x - first.x) / dt;
  }

  function applyVisual(g) {
    if (!g || !g.locked) return;
    if (g.kind === "reply") {
      const b = liveBubble(g);
      if (!b || !swipeReplies.has(b)) { cancel(); return; }
      const abs = Math.abs(g.effDx);
      const dist = abs <= replyAt
        ? g.effDx
        : Math.sign(g.effDx) * (replyAt + ((abs - replyAt) * replyMaxExtra) / (abs - replyAt + replyMaxExtra));
      b.classList.add("swipe-reply");
      b.classList.toggle("swipe-ready", abs >= replyAt);
      b.style.transform = `translate3d(${dist.toFixed(1)}px, 0, 0)`;
    } else if (needsDrawer(g)) {
      const w = drawerWidth();
      g.pos = Math.max(-w, Math.min(0, g.baseTx + g.dx));
      side.style.transform = `translate3d(${g.pos.toFixed(1)}px, 0, 0)`;
    }
  }

  function scheduleVisual(g) {
    if (g.rafId) return;
    g.rafId = requestAnimationFrame(() => {
      g.rafId = 0;
      if (gesture === g) applyVisual(g);
    });
  }

  function settleBubble(g, b) {
    abortBubbleSettle();
    if (!b?.isConnected || reducedMotion()) { cleanBubble(b); return; }
    b.classList.add("swipe-settling");
    void b.offsetWidth;
    b.style.transform = "translate3d(0px, 0, 0)";
    const finish = () => {
      if (bubbleSettle?.bubble !== b) return;
      abortBubbleSettle();
    };
    const onEnd = (ev) => { if (ev.propertyName === "transform") finish(); };
    b.addEventListener("transitionend", onEnd);
    const timer = setTimeout(finish, 220);
    bubbleSettle = { bubble: b, msgId: g.msgId, onEnd, timer };
  }

  function settleDrawer(g, targetOpen) {
    abortDrawerSettle();
    const w = drawerWidth();
    const targetTx = targetOpen ? 0 : -w;
    if (targetOpen && !mobileListOpen) setMobileListOpen(true, { skipFocus: true });
    document.body.classList.remove("mobile-list-dragging");
    const finish = () => {
      if (!drawerSettle) return;
      const s = drawerSettle;
      drawerSettle = null;
      clearTimeout(s.timer);
      side.removeEventListener("transitionend", s.onEnd);
      if (!targetOpen && mobileListOpen && route().key === g.route && phone.matches) setMobileListOpen(false, { skipShield: true });
      side.classList.remove("swipe-settling");
      side.style.transform = "";
      document.body.classList.remove("mobile-list-preview", "mobile-list-dragging");
    };
    if (reducedMotion() || Math.abs(g.pos - targetTx) < 1) {
      drawerSettle = { onEnd: () => {}, timer: 0 };
      finish();
      return;
    }
    side.classList.add("swipe-settling");
    void side.offsetWidth;
    side.style.transform = `translate3d(${targetTx}px, 0, 0)`;
    const onEnd = (ev) => { if (ev.target === side && ev.propertyName === "transform") finish(); };
    side.addEventListener("transitionend", onEnd);
    const timer = setTimeout(finish, 240);
    drawerSettle = { onEnd, timer, targetOpen, route: g.route };
  }

  syncActiveSwipe = () => {
    if (bubbleSettle && !bubbleSettle.bubble?.isConnected) abortBubbleSettle();
    const g = gesture;
    if (!g) return;
    if ((needsDrawer(g) && !phone.matches) || route().key !== g.route || dialog.open) { cancel(); return; }
    if (g.kind === "reply") {
      const prev = g.bubble;
      const live = liveBubble(g);
      if (!live || !swipeReplies.has(live)) { cancel(); return; }
      if (prev && prev !== live && prev.isConnected) cleanBubble(prev);
      if (g.locked) applyVisual(g);
    }
  };

  document.addEventListener("pointerdown", (e) => {
    if (e.pointerType !== "touch") return;
    activePointers.add(e.pointerId);
    suppressClickUntil = 0; // a new touch is a new action, not the previous gesture's click
    if (activePointers.size > 1 || gesture) { cancel(); return; }
    if (!["chat", "new"].includes(route().screen) || dialog.open || !getSelection().isCollapsed) return;
    const target = e.target instanceof Element ? e.target : e.target?.parentElement;
    if (!target || e.clientX < edge || e.clientX > drawerWidth() - edge) return;

    // If the drawer is mid-settle, let the user grab and reverse it from its actual current position.
    if (phone.matches && drawerSettle && (side.contains(target) || main.contains(target))) {
      const tx = abortDrawerSettle();
      if (tx !== null) {
        if (!mobileListOpen) document.body.classList.add("mobile-list-preview");
        side.style.transform = `translate3d(${tx.toFixed(1)}px, 0, 0)`;
        const now = e.timeStamp || performance.now();
        gesture = {
          id: e.pointerId, route: route().key, x: e.clientX, y: e.clientY,
          dx: 0, effDx: 0, baseTx: tx, pos: tx,
          kind: tx > -drawerWidth() / 2 ? "close" : "open",
          caught: true, bubble: null, msgId: null, captureEl: side,
          captured: false, locked: false, rafId: 0, samples: [{ x: e.clientX, t: now }],
        };
        return;
      }
    }

    const inSide = phone.matches && mobileListOpen && side.contains(target);
    let bubble = null, canOpen = false;
    if (inSide) {
      // The row link is the body of the close gesture; all other controls keep their own press.
      const interactive = target.closest(blocked);
      if ((interactive && !interactive.matches("a.chat-row")) || horizontalContent(target, side)) return;
    } else {
      // What scrolls sideways itself, and the text being typed, keep the drag in both directions.
      if (mobileListOpen || !main.contains(target) || editing(target) || horizontalContent(target, main)) return;
      canOpen = phone.matches && !zoomed();
      const under = target.closest(".message > .bubble");
      if (under && swipeReplies.has(under) && !target.closest(blocked)) bubble = under;
      if (!bubble && !canOpen) return;
    }

    if (bubble) abortBubbleSettle();
    const msgId = bubble?.closest("li.message[data-message]")?.dataset.message || null;
    const now = e.timeStamp || performance.now();
    gesture = {
      id: e.pointerId, route: route().key, x: e.clientX, y: e.clientY, at: now,
      dx: 0, effDx: 0, baseTx: 0, pos: 0,
      kind: inSide ? "close" : "pending", caught: false, bubble, canOpen, msgId,
      captureEl: inSide ? side : main, captured: false, locked: false,
      rafId: 0, samples: [{ x: e.clientX, t: now }],
    };
  }, { passive: true });

  document.addEventListener("pointermove", (e) => {
    if (e.pointerType !== "touch") return;
    const g = gesture;
    if (!g || e.pointerId !== g.id) return;
    if ((needsDrawer(g) && !phone.matches) || route().key !== g.route || dialog.open || activePointers.size > 1 || !getSelection().isCollapsed) { cancel(); return; }
    const dx = e.clientX - g.x, dy = e.clientY - g.y;
    const now = e.timeStamp || performance.now();
    pushSample(g, e.clientX, now);
    if (!g.locked) {
      if (Math.max(Math.abs(dx), Math.abs(dy)) < lock) return;
      if (Math.abs(dy) >= Math.abs(dx)) { cancel(); return; }
      if (!g.caught) {
        // The first direction decides what this touch is, and turning back later does not change it.
        if (now - g.at > holdFor) { cancel(); return; }
        if (g.kind === "close") {
          if (dx > 0) { cancel(); return; }
        } else if (dx < 0 && swipeReplies.has(liveBubble(g))) {
          g.kind = "reply";
        } else if (dx > 0 && g.canOpen && phone.matches && !mobileListOpen) {
          g.kind = "open";
          g.baseTx = g.pos = -drawerWidth();
        } else { cancel(); return; }
      }
      g.locked = true;
      try { g.captureEl?.setPointerCapture?.(e.pointerId); g.captured = true; } catch {}
      if (g.kind === "open" && !mobileListOpen) document.body.classList.add("mobile-list-preview");
      if (g.kind !== "reply") document.body.classList.add("mobile-list-dragging");
    }
    g.dx = dx;
    // The dead zone is taken off on whichever side the finger is now. A reply only ever follows leftward.
    const eff = Math.sign(dx) * Math.max(0, Math.abs(dx) - lock);
    g.effDx = g.kind === "reply" ? Math.min(0, eff) : eff;
    scheduleVisual(g);
  }, { passive: true });
  // A long press that brought up a menu is not a swipe that has yet to begin.
  document.addEventListener("contextmenu", () => { if (gesture && !gesture.locked && !gesture.caught) cancel(); }, true);

  // touch-action keeps the page from moving sideways, but a quick swipe can still become a fling that
  // swallows the next tap (seen on Linux Chromium). Holding the touch once the axis is locked stops that;
  // vertical scrolls and pinches never lock, so they stay native.
  const holdTouch = (e) => { if (gesture?.locked && e.cancelable) e.preventDefault(); };
  document.addEventListener("touchmove", holdTouch, { passive: false });
  // A redraw mid-swipe can remove the node under the finger. Its touch events still go to that node but no
  // longer reach document, so listen there as well.
  document.addEventListener("touchstart", (e) => e.target.addEventListener("touchmove", holdTouch, { passive: false }), { passive: true });

  function finishPointer(e, canceled) {
    if (e.pointerType !== "touch") return;
    activePointers.delete(e.pointerId);
    const g = gesture;
    if (!g || e.pointerId !== g.id) return;
    gesture = null;
    if (g.rafId) { cancelAnimationFrame(g.rafId); g.rafId = 0; }
    releaseCapture(g);
    if (canceled || (needsDrawer(g) && !phone.matches) || route().key !== g.route || dialog.open || !g.locked) {
      if (g.kind === "reply") clean(g);
      else if (g.locked || g.caught) settleDrawer(g, mobileListOpen);
      else clean(g);
      return;
    }
    applyVisual(g);
    suppressClickUntil = Date.now() + 500;
    const now = e.timeStamp || performance.now();
    const vx = velocity(g, now);

    if (g.kind === "reply") {
      const abs = Math.abs(g.effDx);
      const sameDir = vx === 0 || Math.sign(vx) === Math.sign(g.effDx);
      const commit = abs >= replyAt || (abs >= replyFlickMin && Math.abs(vx) >= replyFlickV && sameDir);
      const b = liveBubble(g);
      const action = commit && b ? swipeReplies.get(b) : null;
      settleBubble(g, b);
      if (action && b?.isConnected) action();
    } else {
      const w = drawerWidth(), threshold = drawerAt();
      let targetOpen;
      if (vx >= drawerFlickV && g.dx >= drawerFlickMin) targetOpen = true;
      else if (vx <= -drawerFlickV && g.dx <= -drawerFlickMin) targetOpen = false;
      else if (g.caught) targetOpen = Math.abs(g.dx) >= threshold ? g.dx > 0 : g.pos >= -w / 2;
      else targetOpen = g.kind === "open" ? g.pos >= -w + threshold : g.pos > -threshold;
      settleDrawer(g, targetOpen);
    }
  }

  document.addEventListener("pointerup", (e) => finishPointer(e, false), { passive: true });
  document.addEventListener("pointercancel", (e) => finishPointer(e, true), { passive: true });
  for (const host of [main, side]) {
    host?.addEventListener("lostpointercapture", (e) => {
      if (e.target === host && gesture && gesture.captured && gesture.id === e.pointerId) finishPointer(e, true);
    });
  }
  window.addEventListener("blur", () => { activePointers.clear(); cancel(); });
  document.addEventListener("click", (e) => {
    if (Date.now() < suppressClickUntil && e.detail !== 0) { e.preventDefault(); e.stopImmediatePropagation(); suppressClickUntil = 0; }
  }, true);
})();

function clearDrawnChat() {
  drawnChatId = null;
  drawnTop = 0;
}

/** True only when chat `id` is live-rendered in #main DOM, unmasked, and the page is visible. */
function isChatVisiblyActive(id) {
  if (!id || document.visibilityState !== "visible") return false;
  if (isChatMasked()) return false;
  const r = route();
  if (r.screen !== "chat" || r.id !== id) return false;
  if (shown !== r.key || onScreen !== r.key || earlyShown(r)) return false;
  if (current?.chat?.id !== id || drawnChatId !== id) return false;
  return true;
}

/** Single read-receipt entrypoint: sends /api/seen only up to the message ID actually drawn in #main DOM, once per upto. */
function noteSeen(expectedEpoch = seenEpoch) {
  if (expectedEpoch !== seenEpoch) return false;
  const id = current?.chat?.id;
  if (!id || !isChatVisiblyActive(id)) return false;
  const currentTop = current.messages?.findLast((m) => m.from !== "user")?.id ?? 0;
  const upto = Math.min(drawnTop, currentTop);
  const already = Math.max(current.chat.read ?? 0, sentSeen.get(id) ?? 0);
  if (upto <= already) return false;
  sentSeen.set(id, upto);
  current.chat.read = upto;
  const row = chat(id);
  if (row) row.unread = 0;
  api(`seen/${id}`, { upto }).then(() => readAck.set(id, Math.max(readAck.get(id) ?? 0, upto)), () => {
    if (sentSeen.get(id) === upto) sentSeen.delete(id);
  });
  return true;
}

/** The row marked as open in the list. */
const seatNow = () => { const r = route(); return r.screen === "new" ? r.key : r.id; };
function syncSidebarChats(seat) {
  if (!state) return;
  const side = JSON.stringify([state.assistants, state.assistant_order, state.hidden, state.brands, state.looks, state.look_proposals, state.look_check, state.projects, state.sibling_order, Object.keys(sprouts), state.chats.map(({ moved_at, last, cache_revision, ...c }) => ({ ...c, over: talksIn(c) })), seat, tree, folds, [...deliveryLocal], [...projectionOpen].map(([id, open]) => [id, [...open]])]);
  if (side === listed) return;
  const box = $("chats"), sideAt = box.scrollTop;
  const on = box.contains(document.activeElement) ? document.activeElement : null, spots = () => [...box.querySelectorAll("a, button:not(.put, .row-more, .sprout), input")], at = spots().indexOf(on);
  box.replaceChildren(...chatList(seat).filter(Boolean));
  box.scrollTop = sideAt;
  if (on) (sameIn(box, on) || (on.matches(".put, .row-more, .sprout") ? null : spots()[at]))?.focus({ preventScroll: true }); // never the button of another branch
  listed = side;
  keepRowMenu();
}

let asking = 0, askedAt = 0; // requests under way, and when the last one began
// What the screen asks for by itself is asked once at a time, and the longer the answer takes the longer it rests: asking a slow server more often makes it
// slower for everybody. What the user has just done or opened is asked for at once all the same.
const PATIENT = 60_000, REST = 3; // an answer is given up after so long; and so many times as long as it took the screen then rests, up to PATIENT
let restUntil = 0, busyUntil = 0, takeBack = null; // takeBack: stops the last thing asked
const resting = () => Date.now() < Math.max(restUntil, busyUntil);
let newest = null; // the last one asked: one that was overtaken is done when that is, so what follows it never sees an old state
const refresh = (force = false) => (newest = ask(force));
let lent = null; // the question for everything that was asked because the server told of a write, while it is on its way: { all, answered, at }
async function ask(force, heard = false) {
  writtenStop?.abort();
  writtenStop = null;
  const mine = ++turn, r = route(), had = wrote;
  const began = Date.now(), mayStop = (takeBack = new AbortController());
  foregroundGrace = began + 2500;
  prefetching?.abort(); // release a shared link for the screen's request
  asking += 1;
  askedAt = began;
  try {
    // a screen gone to meanwhile takes that answer rather than ask the same again, unless the user has written something since
    const all = !heard && lent?.answered === answeredWrites && Date.now() - lent.at < EVERY ? lent.all : api("state", undefined, mayStop.signal);
    if (heard) {
      lent = { all, answered: answeredWrites, at: Date.now() };
      all.finally(() => { if (lent?.all === all) lent = null; }).catch(() => {});
    }
    const detailReq = r.screen === "chat" ? api(chatPath(r), undefined, mayStop.signal) : r.screen === "task" ? api(`tasks/${r.id}`, undefined, mayStop.signal) : null;
    const releaseForeground = (reached) => {
      if (mine !== turn) return;
      foregroundGrace = 0;
      // An early foreground answer releases the grace. Do not leave its
      // delayed wake behind: after a subsequent network failure that timer
      // would otherwise restart an offline prefetch queue without new state.
      clearTimeout(prefetchTimer);
      prefetchTimer = null;
      prefetchDue = 0;
      if (reached) void prefetchNext();
    };
    Promise.all([all, detailReq]).then(() => releaseForeground(true), () => releaseForeground(false));
    if (detailReq) {
      // Let /api/state refresh the list and clear stale-action guards independently of slow chat/task detail
      all.then((nextState) => {
        if (mine !== turn) return; // a newer question's list speaks for itself
        revokeOnChange(nextState);
        if (route().key !== r.key) return;
        state = nextState;
        known = had;
        drawSidebar();
        // On an identity change, purge immediately but wait for the current
        // conversation to be confirmed before warming under the new identity.
        if (!prefetchIdentityPending) scheduleBranches(nextState);
      }).catch(() => {});
    }
    const [next, detail] = await Promise.all([all, detailReq]);
    if (mine !== turn) return newest;
    if (route().key !== r.key) return;
    state = next;
    revokeOnChange(next);
    prefetchIdentityPending = false;
    scheduleBranches(next);
    known = had;
    const previousLookup = writtenLookup;
    const canRetain = r.screen === "chat" && previousLookup && previousLookup.key === r.key && previousLookup.owner === detail?.chat?.who
      && previousLookup.gen === cacheGen && next.assistants.includes(previousLookup.owner) && !next.hidden?.includes(previousLookup.owner)
      && next.chats.some((c) => c.id === detail.chat.id && c.who === previousLookup.owner);
    writtenLookup = canRetain ? { ...previousLookup, data: detail, turn: mine } : null;
    const retainedLookup = writtenLookup;
    current = detail;
    keepShownAt(next, detail);
    for (const [id, at] of overCards) if (at < mine) { overCards.delete(id); drawn = ""; } // asked after they ended
    document.body.classList.remove("offline");
    if (r.screen === "chat") {
      if (shown !== r.key || !firstRead.has(r.id)) firstRead.set(r.id, readTo(r.id, detail.chat.read));
      detail.read0 = firstRead.get(r.id);
      noteVisit(r.id);
    }
    draw(force);
    if (retainedLookup && writtenLookup === retainedLookup) requestWrittenRefs(detail, new Set(retainedLookup.ids), true);
    if (unsure.size) lookUp();
  } catch (err) {
    if (mine !== turn) return newest;
    mayStop.abort(); // one of the two questions failed: the other is of no use alone and would go on beside the next ones
    if (route().key !== r.key) return;
    document.body.classList.add("offline");
    const refusedChat = r.screen === "chat" && (err.status === 403 || err.status === 404) && err.path?.startsWith("chats/");
    if (refusedChat) purgeBranch(r.id);
    if (!refusedChat && state && (shown === r.key || onScreen === r.key)) return;
    if (earlyShown(r)) {
      if (!err.status || err.status >= 500) return; // not reached, or too busy: what was read before stays, under the line that says so
      answers.delete(chatPath(r)); // it may not be read any more
    }
    if (state && isList(r)) { current = null; return draw(); } // what was there last, under the line that says so
    shown = onScreen = null;
    main.replaceChildren(h("div", { class: "calm" }, h("p", {}, err.told ? err.message : "연결하지 못했어요."), h("a", { class: "btn", href: "#chats" }, "대화로")));
  } finally {
    asking -= 1;
    restUntil = Date.now() + Math.min(PATIENT, REST * (Date.now() - began));
  }
}

/** The last thing asked is given up for a new question, so that two of them are never on their way. */
function askInstead() {
  const old = takeBack;
  refresh();
  old?.abort();
}

/** Someone may be about to answer in the conversation on the screen. After an hour without an answer it is no longer about seconds. */
const waitingHere = () => route().screen === "chat" && shown === route().key && Boolean(current) && current.messages.some((m) => m.waiting && !m.late) && state.assistants.includes(current.chat.who);

/* ---------- hearing of what is written ---------- */

// The server holds GET /api/wait until something is written, and answers with the number of the version alone. What is on the screen is then asked for as
// always. While that works everything is still asked for every QUIET: time passes, and others write beside the server. While it does not, every EVERY or SOON.
const QUIET = 30_000, HELD = 35_000, GAP = 1_000; // HELD: longer than the server holds a question
const PACES = { soon: { most: 10, each: SOON }, calm: { most: 3, each: EVERY } }; // asked at once so many times, and then once in `each`
const spent = { soon: { left: PACES.soon.most }, calm: { left: PACES.calm.most } }; // of those at once: how many are left
let shownAt = "", latest = ""; // versions, "start.count": what the screen was read at, and the newest the server has told of
let hearing = false, question = null, misses = 0, listenAt = 0, heardAt = 0; // question: the one under way; heardAt: when the screen last asked for being told
let through = false; // the last one was answered, so the next one may be left to be held

const startOf = (v) => v.slice(0, v.indexOf(".")), countOf = (v) => Number(v.slice(v.indexOf(".") + 1));

/** The screen is as old as the older of its answers. Without a mark on each, from a server that gives none, nothing is waited for. */
function keepShownAt(next, detail) {
  const marks = [next, detail].filter(Boolean).map((x) => x[READ_AT]);
  shownAt = marks.every((v) => v && startOf(v) === startOf(marks[0])) ? marks.reduce((a, b) => (countOf(a) <= countOf(b) ? a : b)) : "";
  if (shownAt && (startOf(latest) !== startOf(shownAt) || countOf(shownAt) > countOf(latest))) latest = shownAt;
}

/** May the screen ask now because it was told? Some go at once and then they are spaced out, so that a busy assistant does not keep it asking.
 * Only quiet gives them back: one for every `each` it did not ask, counted from the last time it did. */
function allowed() {
  const kind = waitingHere() ? "soon" : "calm", { most, each } = PACES[kind], p = spent[kind], now = Date.now();
  const left = Math.min(most, p.left + Math.floor((now - heardAt) / each));
  if (left < 1 || now - heardAt < GAP) return false;
  p.left = left - 1;
  heardAt = now;
  return true;
}

/** Told of something newer than what is on the screen: it is asked for, unless it may be on its way. Looked at again twice a second. */
function heed() {
  if (!shownAt || latest === shownAt || document.visibilityState !== "visible") return;
  if (asking || resting() || (underway && Date.now() - wroteAt < SOON)) return;
  // a server started anew: the screen catches up at once, which is not the news that is spaced out
  if ((startOf(latest) !== startOf(shownAt) && Date.now() - heardAt >= GAP) || allowed()) { heardAt = Date.now(); newest = ask(false, true); }
}

/** One question is kept open while the screen is looked at. */
async function listen() {
  if (question || !shownAt || Date.now() < listenAt || document.visibilityState !== "visible") return;
  const mine = (question = new AbortController()), asked = through ? latest : "", began = Date.now(); // "" is answered at once: is the way there?
  const limit = setTimeout(() => mine.abort("slow"), HELD);
  try {
    const r = await fetch(`/api/wait?v=${encodeURIComponent(asked)}`, { cache: "no-store", signal: mine.signal });
    if (r.status === 401) { listenAt = Date.now() + HELD; return toLogin(); }
    const v = r.ok ? (await r.json()).v : null;
    if (typeof v !== "string" || (v === asked && Date.now() - began < GAP)) throw new Error("not held"); // or it would be asked over and over
    if (asked) misses = 0;
    through = true;
    hearing = misses === 0; // after a failure, not before a question has been held again
    if (startOf(v) !== startOf(latest) || countOf(v) > countOf(latest)) latest = v; // an answer that was overtaken takes nothing back
    heed();
  } catch {
    if (mine.signal.reason === "hidden") return;
    hearing = through = false;
    misses += 1;
    listenAt = Date.now() + 1000 + Math.random() * Math.min(29_000, 1000 * 2 ** misses); // not all screens come back at one moment
  } finally {
    clearTimeout(limit);
    if (question === mine) question = null;
  }
}

/* ---------- a box that is being written in ---------- */

const PRESS = 5_000; // so long at most the screen waits for a pointer to come up
const STUCK = 30_000; // so long without a sign, and a syllable counts as done: an end that never comes holds nothing up for good
let composing = null; // { box, at }: the box a syllable is being put together in, and when that last went on
let later = false; // the screen waits for that syllable
let pressed = false, pressedAt = 0; // a pointer is down: what is under it must not be replaced before the click
/** Only while that very box has the keyboard: one that was taken away, or lost it, may never say that it is done. */
const composingIn = (box) => Boolean(box) && composing?.box === box && box.isConnected && document.activeElement === box && Date.now() - composing.at < STUCK;
const calm = (box) => new Promise((go) => { const look = () => (composingIn(box) ? setTimeout(look, 100) : go()); look(); });
/** What waited is drawn at once, after the last input of the syllable. */
const resume = () => setTimeout(() => { if (later && !pressed && !resizing && state && (onScreen === route().key || earlyShown(route()))) draw(); }, 50);
document.addEventListener("selectionchange", () => {
  if (later && !pressed && !composingIn(composing?.box) && !String(getSelection()) && state && (onScreen === route().key || earlyShown(route()))) draw();
});
const ended = (e) => { if (composing?.box === e.target) { composing = null; resume(); } };
addEventListener("compositionstart", (e) => { composing = { box: e.target, at: Date.now() }; }, true);
for (const type of ["compositionupdate", "keydown"]) addEventListener(type, (e) => { if (composing?.box === e.target) composing.at = Date.now(); }, true);
addEventListener("input", (e) => {
  if (composing?.box !== e.target) return;
  if (e.isComposing === false && e.inputType !== "insertCompositionText") ended(e); // plain typing: it ended without saying so
  else composing.at = Date.now();
}, true);
for (const type of ["compositionend", "blur"]) addEventListener(type, ended, true);
addEventListener("pointerdown", () => { pressed = true; pressedAt = Date.now(); }, true);
for (const type of ["pointerup", "pointercancel"]) addEventListener(type, () => { // the click comes a little later, and with a finger it goes to what is there by then
  const at = pressedAt;
  setTimeout(() => { if (pressedAt === at) { pressed = false; resume(); } }, 50);
}, true);

/** An element gets the attributes of the one drawn for its place; the height a text box was given stays. */
function dress(el, from) {
  for (const { name } of [...el.attributes]) if (name !== "style" && !from.hasAttribute(name)) el.removeAttribute(name);
  for (const { name, value } of from.attributes) if (name !== "style" && el.getAttribute(name) !== value) el.setAttribute(name, value);
}
/** The new screen is put around the box that has the keyboard, which is not taken out of the page even to be put back: the syllable being put together
 * in it would fall apart, also where the keyboard says nothing about composing. Its form stays with it and takes over what the new one would do.
 * false: the new screen has no such place for it, and main is as it was. */
function putAround(box, parts) {
  const to = h("div", {}, parts), twin = to.querySelector(`textarea[data-key="${CSS.escape(box.dataset.key)}"]`);
  const way = (el, top) => { const all = []; for (; el && el !== top; el = el.parentElement) all.unshift(el); return all; };
  const swapControls = Boolean(box.form && twin?.form && box.form.dataset.early !== twin.form.dataset.early);
  const kept = way(swapControls ? box : box.form, main), made = twin ? way(swapControls ? twin : twin.form, to) : [];
  if (!box.form || !twin?.form || made.length !== kept.length || kept.some((el, i) => el.tagName !== made[i].tagName)) return false;
  kept.forEach((el, i) => {
    const all = [...made[i].parentNode.childNodes], at = all.indexOf(made[i]);
    while (el.previousSibling) el.previousSibling.remove();
    while (el.nextSibling) el.nextSibling.remove();
    el.before(...all.slice(0, at));
    el.after(...all.slice(at + 1));
    dress(el, made[i]);
  });
  box.form.write = twin.form.write;
  if (!swapControls) {
    box.form.querySelector("[type=submit]").textContent = twin.form.querySelector("[type=submit]").textContent;
    dress(box, twin);
  }
  if (!composingIn(box) && box.value !== twin.value) { box.value = twin.value; box.dispatchEvent(new Event("fit")); } // changed by the program: sent, carried, or taken up again
  return true;
}

/* ---------- the screen ---------- */

/** The list above the tray keeps what is read where it is while the tray grows or shrinks. At its end there is then nothing to scroll back into, so room
 * is left below it (--hold), only as much as that place needs, and given up as the list is scrolled back. */
function holdList(list, at) {
  const hold = (px) => list.style.setProperty("--hold", `${px}px`), beyond = () => list.scrollHeight - list.clientHeight - at;
  hold(0);
  if (beyond() < 0) { hold(at + list.clientHeight); hold(at + list.clientHeight - beyond()); }
  if (list.scrollTop !== at) list.scrollTop = at;
}
function keepListPlace(change) {
  const list = $("chats"), at = list.scrollTop, row = list.contains(document.activeElement) && document.activeElement.matches(":focus-visible") && document.activeElement;
  const inSight = (el) => el.getBoundingClientRect().bottom <= listFoot() + 1, seen = row && inSight(row);
  change();
  holdList(list, at);
  if (seen && !inSight(row)) comeAboveTray(row); // the row with the keyboard does not go under the tray
}
/** Where the rows stop being seen: the foot of the list, or in the list panel, which scrolls as a whole, the tray stuck over it. */
function listFoot() {
  const tray = $("my-turn");
  return mobileListOpen && !tray.hidden ? tray.getBoundingClientRect().top : $("chats").getBoundingClientRect().bottom;
}
function comeAboveTray(row) {
  if (!mobileListOpen) return row.scrollIntoView({ block: "nearest" });
  const over = row.getBoundingClientRect().bottom - listFoot();
  if (over > 0) $("sidebar").scrollTop += over;
}
function trimHold() {
  const list = $("chats");
  if (parseFloat(list.style.getPropertyValue("--hold")) > 0) holdList(list, list.scrollTop);
}
/** "내 차례" at the foot of the sidebar, apart from the list: a line while there is nothing, its own scrolling where there is much. */
function drawSidebarTurn(items) {
  const box = $("my-turn"), stale = isListStale(), aside = (!phone.matches || mobileListOpen) && !stale; // stale: it claims neither items nor none
  const listItems = aside ? items : [];
  const sig = JSON.stringify([aside, stale, listItems.map(({ standalone, ...x }) => x), turnFolded, turnExpanded, !turnFolded && listItems.some((x) => x.href === location.hash) ? location.hash : ""]);
  if (sig === turnListed) return;
  const list = box.querySelector(".turn-list"), at = list?.scrollTop ?? 0, boxAt = box.scrollTop;
  const on = box.contains(document.activeElement) ? document.activeElement : null;
  keepListPlace(() => {
    box.hidden = !aside;
    box.classList.toggle("is-empty", aside && !listItems.length);
    box.classList.toggle("is-folded", listItems.length > 0 && turnFolded);
    box.replaceChildren(...(listItems.length ? turnAssistContent(listItems, false) : aside ? [h("p", { class: "turn-none" }, "내 차례", h("span", { class: "count" }, "0건"))] : []));
    const nextList = box.querySelector(".turn-list");
    if (nextList) nextList.scrollTop = at;
    box.scrollTop = boxAt;
  });
  if (on) (sameIn(box, on) || box).focus({ preventScroll: true }); // what had the keyboard is gone: it stays in the tray
  turnListed = sig;
}

function diagSignature() {
  const d = diagData(state);
  if (!d) return "none";
  const openKeys = [...opened].filter((k) => k === "diag" || k.startsWith("stuck/") || k === "standing-now" || k === "done" || k === "unplaced-now").sort();
  return JSON.stringify([d.stalled, d.standing, d.own, d.others, d.done, d.unplaced, state.assistants, openKeys, isListStale(), state.now.slice(0, 16)]);
}

function drawSidebarDiag() {
  const showSide = !phone.matches || mobileListOpen;
  const slot = $("diag-slot"), sig = showSide ? diagSignature() : "phone";
  if (sig === diagListed) return;
  const body = slot.querySelector(".diag-body"), at = body?.scrollTop ?? 0;
  const on = slot.contains(document.activeElement) ? document.activeElement : null;
  const el = showSide ? diagSection(false) : null;
  if (!el) {
    slot.hidden = true;
    slot.replaceChildren();
  } else {
    slot.hidden = false;
    slot.replaceChildren(el);
    const nextBody = slot.querySelector(".diag-body");
    if (nextBody) nextBody.scrollTop = at;
    if (on) sameIn(slot, on)?.focus({ preventScroll: true });
  }
  diagListed = sig;
}

function drawSidebarBanner() {
  const staleEl = $("sidebar-stale");
  if (staleEl) staleEl.hidden = !(mobileListOpen && phone.matches && isListStale());
  const lookEl = $("sidebar-look-check");
  if (lookEl) {
    const cardEl = mobileListOpen && phone.matches ? lookCheckCard() : null;
    if (cardEl) {
      lookEl.hidden = false;
      lookEl.replaceChildren(cardEl);
    } else {
      lookEl.hidden = true;
      lookEl.replaceChildren();
    }
  }
}

function drawSidebar() {
  if (!state) return;
  const r = route(), seat = r.screen === "new" ? r.key : r.id;
  const turnItems = myTurnItems(state);
  if (turnItems.length <= TURN_TOP) turnExpanded = false;
  $("give-open").hidden = !state.assistants.length;
  syncSettingsButton($("settings-open"));
  drawSidebarBanner();
  drawSidebarTurn(turnItems);
  syncSidebarChats(seat);
  drawSidebarDiag();
}

/** A folded list above the conversation keeps its scroll, and the keyboard its place in it, when the screen is drawn again. */
function draw(force = false) {
  richScreen();
  writtenWanted = null;
  writtenRefs = new Map(); // a preview or another route must never inherit a previous conversation's scope
  queueMicrotask(dropRoads); // whatever this takes off the screen
  const r = route(), same = shown === r.key;
  if (projectionRoute !== r.key) { projectionOpen.clear(); projectionRoute = r.key; }
  if (same && !force && (resizing || (pressed && Date.now() - pressedAt < PRESS))) { later = true; return; } // the click or resize would be lost with what it began on
  document.body.dataset.screen = r.screen === "new" ? "chat" : r.screen;
  const turnItems = myTurnItems(state);
  if (turnItems.length <= TURN_TOP) turnExpanded = false;
  document.title = turnItems.length ? `(${turnItems.length}) 갈피` : "갈피";
  $("give-open").hidden = !state.assistants.length;
  const brandHome = $("brand-home");
  if (brandHome) {
    if (r.screen === "chats") brandHome.setAttribute("aria-current", "page");
    else brandHome.removeAttribute("aria-current");
  }
  moveFolds();
  const seat = r.screen === "new" ? r.key : r.id;
  syncSettingsButton($("settings-open"));
  if (dialog.open && dialog.classList.contains("settings-dialog")) {
    const looksTitle = dialog.querySelector(".looks-open b");
    if (looksTitle) looksTitle.textContent = looksLabel();
  }
  drawSidebarBanner();
  drawSidebarTurn(turnItems);
  const side = JSON.stringify([state.assistants, state.assistant_order, state.hidden, state.brands, state.looks, state.look_proposals, state.look_check, state.projects, state.sibling_order, Object.keys(sprouts), state.chats.map(({ moved_at, last, cache_revision, ...c }) => ({ ...c, over: talksIn(c) })), seat, tree, folds, [...deliveryLocal], [...projectionOpen].map(([id, open]) => [id, [...open]])]);
  if (side !== listed) { // left alone while nothing in it changed, so the keyboard does not lose its place
    const box = $("chats"), sideAt = box.scrollTop;
    const on = box.contains(document.activeElement) ? document.activeElement : null, spots = () => [...box.querySelectorAll("a, button:not(.put, .row-more, .sprout), input")], at = spots().indexOf(on);
    box.replaceChildren(...chatList(seat).filter(Boolean));
    box.scrollTop = sideAt;
    if (on) (sameIn(box, on) || (on.matches(".put, .row-more, .sprout") ? null : spots()[at]))?.focus({ preventScroll: true }); // never the button of another branch
    listed = side;
    keepRowMenu();
  }
  drawSidebarDiag();
  drawTimes();
  for (const item of away) if (chat(item.id) && !chat(item.id).archived && !item.el.querySelector("button").disabled) dropAway(item); // open again from elsewhere: nothing left to take back
  if ((r.screen === "chat" || r.screen === "task") && !hasDetail(r)) {
    dropped = null;
    if (earlyShown(r) && earlyData?.key === r.key) {
      const focused = document.activeElement, inBox = focused?.matches("textarea") && focused.selectionEnd > focused.selectionStart;
      if (!force && ((pressed && Date.now() - pressedAt < PRESS) || (!inBox && String(getSelection())))) { later = true; return; }
      syncEarlyPanel(r);
      later = false;
      drawn = "";
      shown = onScreen = null;
      clearDrawnChat();
      return;
    }
    stopChatScrollWatch();
    mathWatch.disconnect();
    const before = r.screen === "chat" ? remembered(r) : null;
    const bodies = before && messageBodies(before);
    const meta = r.screen === "chat" ? chat(r.id) : null;
    const beside = before ? panelShown(before) : r.screen === "chat" && panelShownMeta(meta);
    document.body.classList.toggle("beside", beside);
    $("panel").hidden = !beside;
    applySidebarWidths();
    if (beside) {
      if (before) keepPlace($("panel-body"), () => $("panel-body").replaceChildren(...panelBody(before, button("접기", () => setFolded(true), "small"), true)));
      else $("panel-body").replaceChildren(...loadingPanelBody(meta, button("접기", () => setFolded(true), "small")));
    } else {
      $("panel-body").replaceChildren();
    }
    if (before) {
      main.replaceChildren(...earlyScreen(r, before, bodies).flat().filter(Boolean));
      fitBoxes(main);
      const sc = main.querySelector(".scroll.early");
      const entrySnap = (navMode === "pop" || navMode === "reload") && navCurrent && navRestoredEntryId !== navCurrent.entryId ? entryPlaces.get(navCurrent.entryId) : null;
      const restoredEntryPlace = entrySnap?.routeKey === r.key ? entrySnap.chatPlace : null;
      const savedPlace = restoredEntryPlace || chatScroll.get(r.id) || { kind: "bottom" };
      const useTarget = Boolean(r.message && (!restoredEntryPlace || sought === r.message));
      if (useTarget && sc) {
        const el = sc.querySelector(`[data-early="${CSS.escape(r.message)}"]`);
        if (el) el.scrollIntoView({ block: "center" });
        else sc.scrollTop = sc.scrollHeight;
      } else if (sc) {
        if (!restoreChatPlace(sc, savedPlace)) sc.scrollTop = sc.scrollHeight;
      }
      if (sc) watchChatScroll(sc, !useTarget && savedPlace.kind === "bottom");
      earlyData = { key: r.key, id: r.id, data: before, restoredTop: sc ? sc.scrollTop : 0, savedPlace, wide: wide.matches, useTarget };
    } else {
      earlyData = null;
      main.replaceChildren(...loadingScreen(r));
    }
    later = false;
    drawn = "";
    shown = onScreen = null;
    clearDrawnChat();
    return;
  }
  const quietChat = ({ moved_at, last, last_word, cache_revision, ...c }) => c; // last, last_word and cache_revision are not drawn here, and moved_at is updated in place by drawTimes
  const { now, chats, ...facts } = state, phoneChats = r.screen === "chats" && phone.matches;
  const shownData = current && (current.chat ? { ...current, now: 0, chat: quietChat(current.chat) } : { ...current, now: 0 });
  const beside = r.screen === "chat" && panelShown(current);
  const turnSig = JSON.stringify([turnItems.map(({ standalone, ...x }) => x), turnFolded, turnExpanded, isListStale()]);
  const look = phoneChats
    ? JSON.stringify([r.key, side, turnSig, diagSignature(), unsent, isListStale()])
    : JSON.stringify([r.key, r.message, r.from, facts, chats.map(quietChat), shownData, now.slice(0, 16), unsent, turnFolded, turnExpanded, beside, writtenLookup?.data === current && writtenLookup.refs.size ? [...writtenLookup.refs] : null]);
  if (!same || wide.matches) dropped = null;
  if (same && !force && look === drawn) { later = false; return; }
  const focused = document.activeElement, inBox = focused?.matches("textarea") && focused.selectionEnd > focused.selectionStart; // what is selected in a box stays with the box
  if (same && !force && sought !== r.message && !inBox && String(getSelection())) { later = true; return; } // do not pull text away while it is selected

  // Capture current scroll & focus BEFORE toggling #panel / body.beside so width changes cannot shift the anchor first.
  const scroll = main.querySelector(".scroll"), at = scroll?.scrollTop ?? 0;
  const wasEarly = earlyShown(r) && earlyData?.key === r.key;
  const wasEarlyTarget = Boolean(wasEarly && earlyData?.useTarget);
  const entrySnap = !same && (navMode === "pop" || navMode === "reload") && navCurrent && navRestoredEntryId !== navCurrent.entryId ? entryPlaces.get(navCurrent.entryId) : null;
  const restoredEntryPlace = entrySnap?.routeKey === r.key ? entrySnap.chatPlace : null;
  let placeToRestore = null;
  if (r.screen === "chat") {
    if (same && scroll) placeToRestore = captureChatPlace(scroll);
    else if (wasEarly && scroll) {
      const movedInEarly = Math.abs(scroll.scrollTop - earlyData.restoredTop) > 2;
      placeToRestore = movedInEarly ? captureChatPlace(scroll) : earlyData.savedPlace;
    } else if (restoredEntryPlace) {
      placeToRestore = restoredEntryPlace;
    } else if (chatScroll.has(r.id)) {
      placeToRestore = chatScroll.get(r.id);
    }
  }
  const active = main.contains(document.activeElement) ? document.activeElement : null, key = active?.dataset.key, caret = active?.selectionStart, writing = key && active.closest(".scroll") ? active.getBoundingClientRect().top : null; // in a card: it stays where it is, whatever comes above or below
  const held = (onScreen === r.key || wasEarly) && active?.matches("textarea[data-key]") ? active : null; // going elsewhere, nothing is held
  const onFold = same && r.screen === "chat" ? foldTitle(active) : null;
  const under = same && $("drop"), low = under && (under.querySelector(".by-step") || under).scrollTop, was = under && placeOf(under.querySelector(".by-step") || under), spot = "a, button, summary", nth = active?.closest("#under") ? [...$("under").querySelectorAll(spot)].indexOf(active) : -1;
  const boxes = (onScreen === r.key || wasEarly) ? [...main.querySelectorAll("textarea[data-key]")].filter((b) => b.value.trim() && !b.dataset.key.startsWith("new/")) : []; // also right after something was sent, which may have ended the card a box was in; those of a new branch are kept anyway
  const moved = same ? wides().filter(([, el]) => el.scrollLeft || el === active).map(([key, el]) => [key, el.scrollLeft, el === active]) : [];

  document.body.classList.toggle("beside", beside);
  $("panel").hidden = !beside;
  applySidebarWidths();
  if (r.screen === "chat" && current?.chat?.id === r.id) writtenRefs = indexWrittenRefs(current);
  if (r.screen === "chat" && current?.chat?.id === r.id && state.assistants.includes(current.chat.who) && !state.hidden?.includes(current.chat.who)) writtenWanted = new Set();
  const bodies = r.screen === "chat" && messageBodies(current);
  if (!same && !wasEarly) $("panel-body").replaceChildren();
  if (beside) keepPlace($("panel-body"), () => $("panel-body").replaceChildren(...panelBody(current, button("접기", () => setFolded(true), "small"))));
  else $("panel-body").replaceChildren();

  const view = r.screen === "chat" ? chatScreen(current, r, bodies) : r.screen === "new" ? newScreen(r) : r.screen === "task" ? taskScreen(current) : homeScreen(turnItems);
  const wanted = writtenWanted;
  writtenWanted = null;
  if (wanted && r.screen === "chat") {
    const prior = writtenLookup?.data === current ? writtenLookup.ids : [];
    const combined = new Set([...prior, ...wanted]);
    if (!prior.length || combined.size !== prior.length) requestWrittenRefs(current, combined, Boolean(prior.length));
  }
  const scrolls = (drop) => drop?.querySelector(".by-step") || drop;
  const parts = view.flat().filter(Boolean), stayed = Boolean(held) && putAround(held, parts); // stayed: the box is where it was
  if (!stayed) {
    if (composingIn(held)) { later = true; drawn = ""; return; } // no place for it in the new screen: that waits, the lists beside are drawn already
    if (!(wasEarly && scroll && keepScroll(scroll, parts))) main.replaceChildren(...parts);
  }
  earlyData = null;
  mathWatch.disconnect();
  for (const el of main.querySelectorAll(inlineMath)) if (!el.closest("a, button")) mathWatch.observe(el);
  fitBoxes(main);
  hangPictures();
  stillCards();
  later = false;
  drawn = look;
  if (moved.length) {
    const there = new Map(wides());
    for (const [key, left, on] of moved) {
      const el = there.get(key);
      if (el) el.scrollLeft = left;
      if (on && el?.matches(inlineMath)) el.tabIndex = -1; // restore before the observer runs
      if (on) el?.focus({ preventScroll: true });
    }
  }
  if ((same || wasEarly) && active && !key && active.closest(".chats, .page, .home-wrap, .head")) sameIn(main, active)?.focus({ preventScroll: true });
  onFold?.()?.focus({ preventScroll: true });
  if (low && $("drop")) scrolls($("drop")).scrollTop = low;
  if ($("drop")) placeSteps(scrolls($("drop")), was);
  if (active?.id === "strip") $("strip")?.focus({ preventScroll: true });
  if (nth >= 0) $("under")?.querySelectorAll(spot)[nth]?.focus({ preventScroll: true });
  const lost = boxes.filter((b) => !main.querySelector(`[data-key="${CSS.escape(b.dataset.key)}"]`));
  for (const b of lost) drafts.delete(b.dataset.key);
  if (lost.length) keepUnsent([...unsent, ...lost.map((b) => ({ text: b.value.trim(), why: refusals.get(b.dataset.key) || (reviewAttempts.get(b.dataset.key)?.asked
    ? "보냈는지 확인하지 못했어요. 대화에 남았는지 먼저 확인해 주세요." : "쓰는 동안 상황이 바뀌어 보내지 않았습니다."), to: b.dataset.to || null }))]);
  refusals.clear();
  const kept = unsentBox();
  if (kept) (main.querySelector(".scroll") || main.lastChild).before(kept);
  const body = main.querySelector(".scroll"), led = sought !== null && sought === r.message;
  const forceBottom = r.screen === "chat" && pinBottomFor === r.id;
  if (forceBottom) pinBottomFor = null;
  const suppressTarget = !led && ((wasEarly && !wasEarlyTarget) || Boolean(restoredEntryPlace));
  const explicitTarget = !suppressTarget && (!same || led) && r.message && ((/^[DCRP]-/.test(r.message) && $(`ask-${r.message}`)) || main.querySelector(".target"));
  const newLine = !same && (!placeToRestore || placeToRestore.kind === "bottom") && !r.message && !forceBottom && main.querySelector(".new-line");
  const target = explicitTarget || newLine;
  if (led && target) sought = null;
  if (led && target?.matches(".target")) { // read out where it leads, and go on from there by keyboard
    if (!stayed) { target.tabIndex = -1; target.focus({ preventScroll: true }); }
  }
  if (!stayed && target?.id) jump(r.message); // with the keyboard in a box, it stays there
  else if (target) target.scrollIntoView({ block: "center" });
  else if (r.screen === "chat") {
    if (writing !== null && same) body.scrollTop = at;
    else if (forceBottom) body.scrollTop = body.scrollHeight;
    else if (placeToRestore) { if (!restoreChatPlace(body, placeToRestore)) body.scrollTop = body.scrollHeight; }
    else body.scrollTop = body.scrollHeight;
  } else if (same) body.scrollTop = at;
  else if (r.screen === "chats") {
    const listTop = entrySnap?.routeKey === "chats" && typeof entrySnap.listScrollTop === "number" ? entrySnap.listScrollTop : listScroll.get(r.key);
    if (typeof listTop === "number") body.scrollTop = listTop;
  }
  if (key) {
    const box = main.querySelector(`[data-key="${CSS.escape(key)}"]`);
    if (box) {
      if (box !== held || !stayed) { // the one that stayed has both still
        box.focus({ preventScroll: true });
        box.setSelectionRange(caret, caret);
      }
      if (writing !== null && same) {
        body.scrollTop += box.getBoundingClientRect().top - writing;
        box.scrollIntoView({ block: "nearest" });
      }
    }
  } else if (!same && r.screen === "chats" && (!document.activeElement || document.activeElement === document.body)) {
    const sel = (entrySnap?.routeKey === "chats" && entrySnap.listFocus) || listFocus.get(r.key);
    if (sel) main.querySelector(sel)?.focus({ preventScroll: true });
  }
  if (r.screen === "chat" && body) {
    const placed = captureChatPlace(body);
    chatScroll.set(r.id, placed);
    watchChatScroll(body, placed?.kind === "bottom");
  } else {
    stopChatScrollWatch();
  }
  shown = onScreen = r.key;
  if (r.screen === "chat" && current?.chat?.id === r.id) {
    drawnChatId = r.id;
    drawnTop = current.messages?.findLast((m) => m.from !== "user")?.id ?? 0;
    if (noteSeen()) syncSidebarChats(seat);
  } else {
    clearDrawnChat();
  }
  if (navCurrent && navCurrent.routeKey === r.key) navRestoredEntryId = navCurrent.entryId;
  keepRowMenu();
  syncActiveSwipe();
  landEntry();
}

function applyRouteChange(from) {
  const r = route();
  if (r.screen === "chat" && prefetching?.path === chatPath(r) && !isChatMasked()) prefetching.abort();
  if (["chat", "new"].includes(r.screen) && !/^#(chat|new)\//.test(from)) cameFrom = "#chats";
  if (sought !== r.message) sought = null;
  picked = null;
  if (state) {
    if (r.screen === "new" && shown !== r.key) startNew(r.id, mayType()); // also by back, forward and the row of a draft
    else if (isList(r)) {
      if (shown !== r.key) { // render cached list immediately; stale actionable cards stay suppressed/disabled until live state arrives
        current = null;
        draw();
      }
    } else if ((r.screen === "chat" || r.screen === "task") && !hasDetail(r)) {
      current = null;
      draw();
    } else if (sought && hasDetail(r)) {
      draw();
    }
  }
  refresh();
}

function onRouteTransition(oldHash = null) {
  const st = history.state;
  if (location.hash === lastHandledHash && isOwnNavState(st) && st.entryId === lastHandledEntryId) return;
  const from = oldHash !== null ? oldHash : (navCurrent?.hash || "");
  bumpSeenEpoch();
  if (mobileListOpen) setMobileListOpen(false, { skipFocus: true, skipSeen: true, skipShield: true });
  clearDrawnChat();
  saveViewPlace();
  const r = route();
  if (entering && entering.key !== r.key) entering = null;
  if (isOwnNavState(st) && st.routeKey === r.key) {
    navCurrent = st;
    navSeqCounter = Math.max(navSeqCounter, st.seq);
    navMode = "pop";
    navRestoredEntryId = null;
    hydrateNavEntry(navCurrent);
  } else {
    const origin = pendingNavOrigin || (navCurrent ? navCurrent.type : "in-app");
    pendingNavOrigin = null;
    navSeqCounter += 1;
    const next = makeNavState({
      seq: navSeqCounter,
      entryId: newEntryId(navSeqCounter),
      r,
      hash: location.hash,
      origin,
      parentSeq: navCurrent ? navCurrent.seq : null,
      canPopBack: Boolean(navCurrent),
    });
    try { history.replaceState(next, "", location.href); } catch { /* ignore */ }
    navCurrent = next;
    navMode = "push";
    navRestoredEntryId = null;
  }
  lastHandledHash = location.hash;
  lastHandledEntryId = navCurrent.entryId;
  applyRouteChange(from);
}

// Only between entries of one hash: where the hash changes, "hashchange" follows, after the browser has dropped the focus of what is left.
addEventListener("popstate", () => { if (location.hash === lastHandledHash) onRouteTransition(); });
addEventListener("hashchange", (e) => onRouteTransition(new URL(e.oldURL).hash));
document.addEventListener("click", (e) => {
  if (phone.matches && Date.now() - panelClosedAt < PANEL_CLOSE_SHIELD_MS && main.contains(e.target)) {
    e.preventDefault();
    e.stopImmediatePropagation();
  }
}, true);
document.addEventListener("click", (e) => {
  if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
  const a = e.target?.closest?.('a[href^="#"]');
  if (!a) return;
  const href = a.getAttribute("href");
  if (a.classList.contains("back") && phone.matches) {
    e.preventDefault();
    goBack(href || "#chats");
    return;
  }
  if (mobileListOpen && phone.matches && a.closest(".sidebar")) {
    if (a.id === "brand-home") {
      e.preventDefault();
      return;
    }
    const dest = routeOfHash(href), cur = route();
    if (isSameDestination(href) || (cur.screen === "chat" && dest.screen === "chat" && dest.id === cur.id)) {
      e.preventDefault();
      setMobileListOpen(false);
      if (dest.message) {
        sought = String(dest.message);
        if (state) draw(true);
        if (/^[DCRP]-/.test(dest.message)) jump(dest.message);
      }
      return;
    }
    setMobileListOpen(false, { skipFocus: true, skipSeen: true, skipShield: true });
    pendingNavOrigin = "list";
    return;
  }
  if (isSameDestination(href)) {
    e.preventDefault();
    const r = routeOfHash(href);
    if (r.message) { sought = r.message; if (state) draw(true); }
    return;
  }
  if (a.classList.contains("brand")) pendingNavOrigin = "home";
  else if (a.closest(".sidebar, .home-wrap")) pendingNavOrigin = "list";
  else if (navCurrent) pendingNavOrigin = navCurrent.type;
});
addEventListener("keydown", (e) => {
  if (e.key === "Escape" && mobileListOpen && !dialog.open) {
    e.preventDefault();
    setMobileListOpen(false, { skipShield: true });
  }
});
// After the handlers above: one they took over (the branch already shown, the way back) does not go into anything.
document.addEventListener("click", (e) => {
  if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
  const a = e.target?.closest?.('a[href^="#chat/"]');
  if (a && !a.target) enter(a.getAttribute("href"));
});
phone.addEventListener("change", () => {
  if (!phone.matches && mobileListOpen) setMobileListOpen(false, { skipFocus: true, skipShield: true });
  trimAnswers();
  if (state) draw(true);
});
wide.addEventListener("change", () => { trimAnswers(); if (state) draw(true); });
document.addEventListener("visibilitychange", () => {
  bumpSeenEpoch();
  if (document.visibilityState === "visible") {
    if (noteSeen()) syncSidebarChats(route().screen === "new" ? route().key : route().id);
    askAgain();
    listen();
    return;
  }
  prefetching?.abort();
  question?.abort("hidden"); // a screen nobody looks at keeps no connection
  question = null;
});
addEventListener("online", () => { if (document.visibilityState === "visible") askAgain(); });
/** Back after being away. An answer on its way is given its time: only one out too long, as after a phone slept, is given up. */
function askAgain() {
  if (Date.now() < busyUntil) return;
  if (!asking) refresh();
  else if (Date.now() - askedAt >= 2 * EVERY) askInstead();
}
setInterval(() => { // an answer still on its way gets time to arrive: asking again would throw it away
  if (document.visibilityState !== "visible") return;
  if (asking && Date.now() - askedAt >= PATIENT) askInstead();
  else if (!asking && !resting() && Date.now() - askedAt >= (hearing && shownAt ? QUIET : waitingHere() ? SOON : EVERY)) refresh();
  else heed();
  // what waited for a pointer or a syllable that never said it was done is drawn now, without waiting for the next round
  if (later && !resizing && (!pressed || Date.now() - pressedAt >= PRESS) && !composingIn(composing?.box) && state && (onScreen === route().key || earlyShown(route()))) draw();
  listen();
}, 500);
$("give-open").addEventListener("click", giveDialog);
$("settings-open").addEventListener("click", (e) => settingsDialog(e.currentTarget));
$("mobile-list-close").addEventListener("click", () => setMobileListOpen(false));
// A row's width is fixed by its tree indentation, not by the tiers below. Keeping
// size containment off rows also lets WebKit preserve the mobile panel's scroll.
const responsiveRows = new Set();
const rowWidths = [264, 234, 230, 200, 162, 142, 132];
function setResponsiveWidth(el, width) {
  if (!width) return; // a hidden panel will be measured when it becomes visible
  if (el.classList.contains("chats")) el.classList.toggle("list-narrow", width <= 260);
  else for (const limit of rowWidths) el.classList.toggle(`row-w${limit}`, width <= limit);
}
// A button cannot stand inside the link of a row, so the pin lies over the place the line of the time holds for it.
function placePins(rows) {
  const at = rows.map((el) => {
    const slot = el.querySelector(":scope > .chat-row .pin-slot"), row = el.getBoundingClientRect();
    if (!slot || !row.width) return null;
    const box = slot.getBoundingClientRect();
    return [box.left - row.left, box.top - row.top];
  });
  rows.forEach((el, i) => { if (at[i]) { el.style.setProperty("--pin-x", `${at[i][0]}px`); el.style.setProperty("--pin-y", `${at[i][1]}px`); } });
}
const pendingResponsive = new Set();
let responsiveFrame = 0;
const responsiveWatch = new ResizeObserver((entries) => {
  for (const entry of entries) pendingResponsive.add(entry.target);
  if (responsiveFrame) return;
  // Tier changes can change an observed row's height. Write outside observer
  // delivery so that WebKit can deliver that size in the next rendering cycle.
  responsiveFrame = requestAnimationFrame(() => {
    responsiveFrame = 0;
    const nodes = [...pendingResponsive].filter((el) => el.isConnected && responsiveRows.has(el));
    pendingResponsive.clear();
    const lists = nodes.filter((el) => el.classList.contains("chats"));
    const rows = nodes.filter((el) => !el.classList.contains("chats"));
    const listWidths = lists.map(responsiveWidth);
    lists.forEach((el, i) => setResponsiveWidth(el, listWidths[i]));
    // A list tier changes indentation, so measure rows after applying it.
    const widths = rows.map(responsiveWidth);
    rows.forEach((el, i) => setResponsiveWidth(el, widths[i]));
    placePins(rows);
  });
});
function responsiveWidth(el) {
  const rect = el.getBoundingClientRect();
  if (!el.classList.contains("chats")) return rect.width;
  const css = getComputedStyle(el);
  return rect.width - parseFloat(css.paddingLeft) - parseFloat(css.paddingRight) - parseFloat(css.borderLeftWidth) - parseFloat(css.borderRightWidth);
}
function responsiveNodes(node) {
  if (node.nodeType !== Node.ELEMENT_NODE) return [];
  return [...(node.matches(".chats, .branch-row") ? [node] : []), ...node.querySelectorAll(".chats, .branch-row")];
}
function watchResponsive(nodes) {
  const fresh = nodes.filter((el) => el.isConnected && !responsiveRows.has(el));
  // Read the whole batch before writing any classes. Mutation observers run
  // before paint, so newly drawn rows do not first appear in the wide layout.
  const lists = fresh.filter((el) => el.classList.contains("chats"));
  const rows = fresh.filter((el) => !el.classList.contains("chats"));
  const listWidths = lists.map(responsiveWidth);
  lists.forEach((el, i) => setResponsiveWidth(el, listWidths[i]));
  const widths = rows.map(responsiveWidth);
  rows.forEach((el, i) => setResponsiveWidth(el, widths[i]));
  placePins(rows);
  fresh.forEach((el) => { responsiveRows.add(el); responsiveWatch.observe(el); });
}
// The mobile home list is a direct child of .home-wrap inside the main scroll.
// Inspect only those direct children when main replaces its screen; a chat's
// potentially large message subtree is never searched for responsive rows.
function mobileLists(node) {
  if (node.nodeType !== Node.ELEMENT_NODE) return [];
  if (node.matches(".chats")) return [node];
  const homes = node.matches(".home-wrap") ? [node] : node.matches(".scroll")
    ? [...node.children].filter((el) => el.matches(".home-wrap")) : [];
  return homes.flatMap((home) => [...home.children].filter((el) => el.matches(".chats")));
}
const responsiveMutations = new MutationObserver((changes) => {
  const added = new Set(), removed = new Set();
  for (const change of changes) {
    const target = change.target;
    const inList = target === $("chats") || Boolean(target.closest(".chats"));
    const atMobileListParent = target === main || target.matches(".home-wrap") ||
      (target.matches(".scroll") && target.parentElement === main);
    if (!inList && !atMobileListParent) continue;
    const collect = (nodes, out) => {
      for (const node of nodes) {
        const roots = inList ? [node] : mobileLists(node);
        for (const root of roots) for (const el of responsiveNodes(root)) out.add(el);
      }
    };
    collect(change.addedNodes, added);
    collect(change.removedNodes, removed);
  }
  for (const el of removed) if (!el.isConnected && responsiveRows.delete(el)) responsiveWatch.unobserve(el);
  watchResponsive([...added]);
});
responsiveMutations.observe($("chats"), { childList: true, subtree: true });
responsiveMutations.observe(main, { childList: true, subtree: true });
watchResponsive([...responsiveNodes($("chats")), ...[...main.children].flatMap(mobileLists).flatMap(responsiveNodes)]);
bindResizeHandles();
initNav();
refresh();
