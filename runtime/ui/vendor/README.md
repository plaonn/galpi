# Vendored browser libraries

The web screen loads these from this server only. No build step and no address elsewhere.

| File | From | SHA-256 |
| --- | --- | --- |
| `mermaid.min.js` | [mermaid](https://github.com/mermaid-js/mermaid) 11.17.2, `dist/mermaid.min.js`, unchanged. MIT (`mermaid.LICENSE`) | `581ed7d74bd9048d0e3a91363927d72ef22942d7722546b27f7cc29e35390eb8` |
| `temml.min.js` | [Temml](https://github.com/ronkok/Temml) 0.14.1, `dist/temml.min.js`, unchanged. MIT (`temml.LICENSE`) | `1e43ebf42cc38da23ce77bc31fad7bce034998af75ca5123ecf60eeeaa0189af` |
| `temml.css` | Temml 0.14.1, `dist/Temml-Local.css`, less what needs a font file or a `data:` address, and less equation numbering | `8a80a6f8917355e2a3a105fea2334db64525d74566c5dd13c2f992e242a78ce4` |

The npm tarballs they were taken from matched the registry's `dist.integrity`:

- `mermaid@11.17.2` `sha512-V6K3C8EBdEsPFZXSKMJe6ppQOENxuHARr9GvHX4hh47lAbhMRD9qf4oEK7LoaRQxULMa80/qt5gHO73aCleBBg==`
- `temml@0.14.1` `sha512-g4mi74qfAvLPLxI6QRnIIxOVhy3q7cZPMrXFWyh0JOVM47yYWpz5zd7n+Sk+aPDEue/t9rvSnxSW7KKvYPJHRg==`

`THIRD_PARTY_NOTICES.txt` lists the packages inside `mermaid.min.js`, read from its source maps, with their license texts.

## Known advisories in what `mermaid.min.js` contains

The table lists 13 distinct published advisories for versions in the official build (npm advisory database, asked for exactly the bundled versions on 2026-12-30). Keep the listed modes and features disabled. Changing those constraints requires a new review.

| Bundled | Advisories | What keeps it out of reach |
| --- | --- | --- |
| DOMPurify 3.4.12 | GHSA-55q2-fjhq-7xh7, GHSA-6688-9rhm-gjv2, GHSA-c6gr-qvv4-5v3f, GHSA-cg2g-xh64-v4q7, GHSA-hrxw-jjj6-2g2j, GHSA-mrv2-3pqr-j5jr, GHSA-qm7q-q8h9-jg8q: the `SAFE_FOR_TEMPLATES`, `IN_PLACE` and XHTML parser modes | According to the source maps, nothing in the build outside DOMPurify names those options, and settings written in a diagram are not sent. |
| js-yaml 4.3.0 | GHSA-5p4m-2wfm-xmqj, GHSA-2883-xcg3-v3hh: CPU time on crafted YAML | Read only for front matter and for `@{ }` in flowchart, sequence and kanban. Neither is sent (`rich.js`, `richRefused`). |
| KaTeX 0.16.47 | GHSA-238p-pmpm-9mq7: trust bypass given prior prototype pollution | Formulas in diagrams (`$$`) are not sent. |
| lodash-es 4.17.23 | GHSA-r5fr-rjxr-66jc, GHSA-f23m-r3pf-42rh: `_.template`, `_.unset`, `_.omit`, `_.pullAt` | None of those functions is in the build (source map). |
| es-toolkit 1.45.1 | GHSA-mc5p-3gj7-h877: `compat/template` | That function is not in the build. |

Behind all of these the frame's policy lets no `eval`, `Function` or event attribute run, which `test_rich_ui.py` checks.

Mermaid 12.4.1 fixes some of these but adds elkjs (EPL-2.0) and is larger. Mermaid 13.0.0's minified build has no source map to list its contents from.

## Processing time

Opening a message shows Mermaid source first. A small visible simple flowchart may be requested automatically within a per-redraw budget; the picture button requests other eligible diagrams. Input gates in `rich.js` apply before the frame is requested, including limits on line length, word and edge counts and rejection of style directives. The frame can run synchronously on the UI thread. Its response timeout handles missing replies but cannot preempt layout. No upper bound on wall time or mobile performance is established.

## Containment

Mermaid runs in `/diagram`, a `sandbox="allow-scripts"` frame with opaque origin under `default-src 'none'` with two scripts pinned by hash. The parent allows frames from itself only. Generated SVG goes through a separate static-theme path. The frame strips filter definitions and omits animation rules. The parent checks the output before making a blob image, including rejecting reuse via `use`, mid markers and filters. The more restrictive written SVG path never accepts the generated theme.

WebKit can establish a TCP connection for a preconnect hint inserted into the frame despite CSP. Keep user markup and style controls out of Mermaid input. The tests check browser requests and accepted connections on a second loopback origin, including a TCP-only positive control. They cover specific synthetic inputs and cannot prove absence of all network paths.

To replace a version: take the file from the npm tarball, compare `dist.integrity`, redo the notices and the advisory table, and run `test_rich_ui.py`.
