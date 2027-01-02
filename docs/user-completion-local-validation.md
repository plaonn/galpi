# User branch completion: local validation

This is synthetic local evidence, not a deployment or production-data check.

## Environment

macOS, Python 3.13.13 (CI pins 3.13.14), system SQLite 3.51.0, Playwright 1.66.1 (Chromium and WebKit). Each run used an exported copy of a commit, an isolated `HOME` and the loopback network guard in `scripts/guard`. The candidate includes `main` at `f55bc2f`.

## Combined runtime result

116 modules and 2,571 unique cases, no skips. One result is kept per module; nothing is counted twice.

| Source | Modules | Cases |
| --- | --- | --- |
| First full run, `df02909` | 59 | 500 |
| Second full run, `8015b39`, stopped once the earlier results could be reused | 44 | 1,923 |
| Narrow rerun of the other previously failing modules, `8015b39` | 13 | 148 |

`8015b39` differs from `df02909` in one tooltip string in `runtime/ui/ui.js`, one setup line in `runtime/test_ui.py` and added completion screen tests. The 59 modules taken from `df02909` were not run again.

Ten entries failed:

- `test_reader` (7) and `test_chat_delta` (1) assert that SQLite's `-wal` file is gone after closing. On this machine the system SQLite leaves that file even for a plain database opened and closed without Galpi. The same failures occur on `f55bc2f`.
- `test_narrow_sidebar_ui` (1) and `test_touch_gestures` (1) failed once during the parallel run. Both modules passed alone, 78 of 78.

Completion tests in the combined result: 23 domain cases in `test_user_completion`, and 13 screen cases run in both Chromium and WebKit in `test_user_completion_ui`, including 390 px touch completion, undo and resume.

## WebKit needs an awake display

The first full run had 176 failing entries, most of them WebKit click timeouts reporting `<html lang="ko">…</html> intercepts pointer events`. With the display asleep, this machine's WebKit could not click a single button on a blank page, while Chromium could. With the display kept awake (`caffeinate -d -u -i`) the same click passed, and so did the affected screen modules. Earlier local notes that recorded these as failures of the base revision describe this condition, not a defect in either revision.

Of those 176, three were caused by this change and are fixed: the archived mark's tooltip had changed, and one test still archived as an assistant.

## Not covered

- Linux CI shards, physical phones and real or production records.
- Writers of mixed versions. Older servers ignore completion events; see `runtime/README.md`.

## Open behavior, by code reading

- A completed branch with unfinished steps that nobody covers is still reported as left over. An archived branch was not. This change keeps pending work visible and leaves step handling to its own stage.
- A completed branch of a disconnected assistant has no resume button on screen, as an archived one has none. The undo notice shown right after completing still works.
