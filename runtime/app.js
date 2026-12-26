// Makes the read-only page feel like an app: the list stays, and a record opens beside it (wide) or over it (narrow).
// Every view is still the server's own HTML; if this file does not run, the same links work as ordinary pages.
// It only ever sends GET.
const HOME = "/records";
const RECORD = /^\/[TWMC]-\d+$/, TABS = ["tasks", "watches", "memos"], EVERY = 10_000;
const body = document.body, header = document.querySelector("header"), list = document.getElementById("list"), detail = document.getElementById("detail");
const wide = matchMedia("(min-width:900px) and (scripting:enabled)"), calm = matchMedia("(prefers-reduced-motion:reduce)"); // same as the style sheet
const seen = new Map(), loading = new Map(), scrolls = new Map(), tops = {}; // all in memory, gone with the browser tab
const drawn = new Map(); // element -> the view it shows
const fresh = new Set(); // records that changed and were not on screen since
let path = location.pathname, at = history.state?.n ?? 0, turn = 0, loads = 0, newest = 0;

const address = (url) => url.pathname + (url.pathname === HOME ? url.hash || "#tasks" : "");
const tabHere = () => path === HOME ? TABS.find((t) => "#" + t === location.hash) ?? "tasks" : { T: "tasks", W: "watches" }[path[1].toUpperCase()] ?? "memos";

function keep(path, doc, order) {
  const part = (id) => doc.getElementById(id).innerHTML;
  seen.set(path, { path, title: doc.title, html: part(path === HOME ? "list" : "detail") });
  if (order > newest) { // a prefetched record may be older than the bar on screen
    newest = order;
    put(header, { path: "", html: doc.querySelector("header").innerHTML });
    markTab();
  }
}

function load(path) {
  if (!loading.has(path)) {
    const order = ++loads;
    loading.set(path, (async () => {
      const r = await fetch(path);
      if (new URL(r.url).pathname === "/login") { location.assign("/login"); return new Promise(() => {}); }
      if (!r.ok && r.status !== 404) throw new Error(r.status);
      keep(path, new DOMParser().parseFromString(await r.text(), "text/html"), order);
    })().finally(() => loading.delete(path)));
  }
  return loading.get(path);
}

// Show a view. An update of the same view leaves what the reader opened or focused as it was.
function put(el, view) {
  const old = drawn.get(el);
  if (old?.path === view.path && old.html === view.html) return;
  const name = (d) => d.querySelector("summary").textContent.replace(/ \d+$/, "");
  const same = old?.path === view.path, open = new Set(same ? [...el.querySelectorAll("details[open]")].map(name) : []);
  const focus = same && el.contains(document.activeElement) ? document.activeElement.getAttribute("href") : null;
  const before = same && el === list ? cards() : null;
  el.innerHTML = view.html;
  drawn.set(el, view);
  for (const d of el.querySelectorAll("details")) d.open = open.has(name(d));
  if (before) compare(before);
  if (focus) el.querySelector(`a[href="${CSS.escape(focus)}"]`)?.focus({ preventScroll: true });
}

const cards = () => new Map([...list.querySelectorAll("[data-v]")].map((card) =>
  [card.querySelector("a.title").pathname, { card, v: card.dataset.v, shown: card.offsetHeight > 0, y: card.getBoundingClientRect().top }]));

// Let cards that moved slide to their new place, and remember which ones are new or changed.
function compare(before) {
  for (const [key, now] of cards()) {
    const old = before.get(key);
    if (old?.v !== now.v) fresh.add(key);
    if (old?.shown && now.shown && old.y !== now.y && !calm.matches) {
      now.card.animate([{ transform: `translateY(${old.y - now.y}px)` }, {}], { duration: 300, easing: "ease-out" });
    }
  }
}

// Mark each changed card once, when it is on screen.
function flash() {
  if (!fresh.size) return;
  for (const [key, { card, shown }] of cards()) {
    if (shown && fresh.delete(key)) card.animate([{ backgroundColor: "var(--new)" }, { backgroundColor: "var(--new)", offset: .4 }, {}], 3000);
  }
}

function markTab() {
  for (const a of header.querySelectorAll("nav a")) {
    if (a.hash === "#" + body.dataset.tab) {
      a.setAttribute("aria-current", "page");
      header.style.setProperty("--at", a.offsetLeft + "px"); // the line under the tab slides there
      header.style.setProperty("--wide", a.offsetWidth + "px");
    } else a.removeAttribute("aria-current");
  }
}

function draw() {
  const tab = tabHere(), other = tab !== body.dataset.tab;
  document.title = seen.get(path).title;
  if (seen.has(HOME)) put(list, seen.get(HOME));
  if (path !== HOME) put(detail, seen.get(path));
  else if (drawn.delete(detail)) detail.replaceChildren();
  body.toggleAttribute("data-open", path !== HOME);
  if (other) {
    tops[body.dataset.tab] = list.scrollTop;
    body.dataset.tab = tab;
    list.scrollTop = tops[tab] ?? 0;
    markTab();
  }
  for (const a of list.querySelectorAll("a.title")) {
    a.toggleAttribute("aria-current", a.pathname === path);
    if (a.pathname === path && other && wide.matches) a.scrollIntoView({ block: "nearest" });
  }
  flash();
  warm();
  return other;
}

// Fetch the records one can open from here, so opening them needs no wait.
async function warm() {
  const links = [...body.querySelectorAll("a[href]")].filter((a) => a.origin === location.origin && RECORD.test(a.pathname) && !a.closest("details:not([open])"));
  const paths = [...new Set(links.map((a) => a.pathname))].filter((p) => !seen.has(p)).slice(0, 30);
  const worker = async () => { while (paths.length) await load(paths.shift()).catch(() => {}); };
  await Promise.all([worker(), worker(), worker(), worker()]);
}

const ease = (el, x = 0) => calm.matches || el.animate([{ opacity: 0, transform: `translateX(${x}px)` }, {}], { duration: 180, easing: "ease-out" });

async function go(url, { save, dir, y = 0, animate = true }) {
  const mine = ++turn, known = seen.has(url.pathname);
  if (!known) {
    try { await load(url.pathname); } catch { return save ? location.assign(url) : location.reload(); }
    if (mine !== turn) return;
  }
  save?.();
  const moved = url.pathname !== path;
  const change = () => {
    path = url.pathname;
    const other = draw();
    if (!wide.matches) scrollTo(0, y);
    return other;
  };
  if (moved && !wide.matches && animate && !calm.matches && document.startViewTransition) {
    document.documentElement.dataset.dir = dir;
    await document.startViewTransition(change).updateCallbackDone;
  } else {
    if (change()) ease(list);
    if (moved && wide.matches) { detail.scrollTop = 0; ease(detail, path === HOME ? 0 : 16); }
  }
  if (known && moved) refresh();
}

async function refresh() {
  const here = path;
  try {
    await Promise.all([...new Set(wide.matches ? [HOME, here] : [here])].map(load));
    delete body.dataset.stale;
    if (here === path && !String(getSelection())) draw(); // do not pull text away while it is selected
  } catch {
    body.dataset.stale = "";
  }
}

addEventListener("click", (e) => {
  const a = e.target.closest?.("a[href]");
  if (!a || e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
  if (a.origin !== location.origin || !(a.pathname === HOME || RECORD.test(a.pathname))) return;
  e.preventDefault();
  const url = new URL(a.href), from = address(location), state = history.state ?? {}, record = url.pathname !== HOME;
  if (address(url) === from) return refresh();
  if (a.classList.contains("back") && state.up && state.list === address(url)) return history.go(-state.up);
  // `up`: how many steps back the list is. Browsing the list beside an open record adds no step, so one step back closes it.
  const save = () => {
    if (record && path !== HOME && wide.matches && list.contains(a)) return history.replaceState(state, "", url);
    scrolls.set(at, scrollY);
    const more = !record ? {} : path === HOME ? { up: 1, list: from } : state.up ? { up: state.up + 1, list: state.list } : {};
    history.pushState({ n: ++at, ...more }, "", url);
  };
  go(url, { save, dir: record ? "forward" : "back" });
});

addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !e.isComposing && path !== HOME) detail.querySelector(".back")?.click();
});

addEventListener("popstate", (e) => {
  const n = e.state?.n ?? 0, dir = n < at ? "back" : "forward";
  scrolls.set(at, scrollY);
  at = n;
  go(new URL(location.href), { dir, y: scrolls.get(n), animate: !e.hasUAVisualTransition }); // a swipe already moved the page
});

addEventListener("toggle", warm, true);
wide.addEventListener("change", () => { markTab(); refresh(); });
addEventListener("visibilitychange", () => document.visibilityState === "visible" && refresh());
setInterval(() => document.visibilityState === "visible" && refresh(), EVERY);
history.scrollRestoration = "manual";
keep(path, document, ++loads);
draw();
if (path !== HOME) load(HOME).then(() => { delete body.dataset.tab; draw(); }).catch(() => {});
