"use strict";
// Runs only in the frame that draws diagrams (web.py, /diagram): opaque origin, restrictive CSP, no way to the page above but these messages.
// It takes the text of one diagram and gives back the text of an SVG, which the page checks before it shows it as a picture.

mermaid.initialize({
  startOnLoad: false, securityLevel: "strict", suppressErrorRendering: true, theme: "neutral", fontFamily: "system-ui, sans-serif",
  htmlLabels: false, flowchart: { htmlLabels: false }, class: { htmlLabels: false }, maxTextSize: 1500, maxEdges: 40, gantt: { axisFormat: "%m-%d" },
  secure: ["secure", "securityLevel", "startOnLoad", "suppressErrorRendering", "maxTextSize", "maxEdges", "htmlLabels", "flowchart", "class", "theme", "themeCSS", "themeVariables", "fontFamily", "dompurifyConfig"],
});

addEventListener("message", async (e) => {
  if (e.source !== parent || typeof e.data?.source !== "string") return;
  const { id, source } = e.data;
  try {
    const held = document.createElement("template"); // parsed, never put in the page
    held.innerHTML = (await mermaid.render(`diagram-${id}`, source)).svg;
    // Only the bundled Gantt renderer's clock-dependent decoration. Leave
    // task dates and every other coordinate to the normal output checks.
    const first = source.split(/[\r\n]/).map((s) => s.trim()).find((s) => s && !s.startsWith("%%"));
    if (/^gantt(?![\w-])/.test(first || "")) {
      for (const marker of held.content.querySelectorAll("svg[aria-roledescription='gantt'] g.today")) {
        if (marker.childNodes.length === 1 && marker.firstChild.matches?.("line.today")) marker.remove();
      }
    }
    for (const link of held.content.querySelectorAll("a")) link.replaceWith(...link.childNodes); // a picture leads nowhere
    // The neutral theme includes unused animation rules and shadows even for a plain arrow.
    for (const filter of held.content.querySelectorAll("filter")) filter.remove();
    for (const style of held.content.querySelectorAll("style")) {
      const sheet = new CSSStyleSheet();
      sheet.replaceSync(style.textContent);
      const rules = [];
      for (const rule of sheet.cssRules) {
        if (!(rule instanceof CSSStyleRule) || rule.style.animation) continue;
        rule.style.removeProperty("filter");
        rule.style.removeProperty("transform");
        // The bundled git theme gives arrows round caps alongside dashed branches.
        if (/^gitGraph(?![\w-])/.test(first || "") && rule.selectorText === `#diagram-${id} .arrow`) rule.style.removeProperty("stroke-linecap");
        rules.push(rule.cssText);
      }
      style.textContent = rules.join("\n");
    }
    parent.postMessage({ id, svg: new XMLSerializer().serializeToString(held.content.querySelector("svg")) }, "*");
  } catch {
    parent.postMessage({ id }, "*");
  }
});

parent.postMessage({ ready: true }, "*");
