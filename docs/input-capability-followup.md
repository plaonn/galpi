# Input capability notes

Mouse overlays follow mouse pointer movement rather than a sticky `:hover` after a touch. Touch reveals the row menu in the same place; the first touch there works even when the mouse presentation had made the button transparent. A touch on a mouse-only shortcut goes to the row. Keyboard focus and the row menu retain the Pin path, including in the narrow list overlay.

The touch-target audit compared the previous CSS and the current interface at narrow and wide widths:

| Control | Previous touch rule | Current handling |
| --- | --- | --- |
| File menu and non-image staged-file removal | 40 × 40 px on the primary coarse pointer | 44 × 44 px when any coarse pointer is available; flex layout keeps the file name outside the button |
| Assignment button | Intended 40 px, but `.btn.small` took precedence at 38 px | 44 px on a primary coarse pointer; a 44 px vertical hit region on mixed fine-primary devices without changing its visible size |
| Row menu items | 44 px on the primary coarse pointer | 44 px when any coarse pointer is available |
| Compact row `⋯` | 44 × 28 px on touch-only layout; smaller overlay on mouse layout | Kept within the existing row so it does not cover the title, time, Pin or a neighboring row; its menu provides the larger Pin action |
| Pin beside time | 14 × 16 px visual control with a small expanded press region | Kept in place; Pin is also available through the row menu and by keyboard |
| Staged image removal | 34 × 34 px | Kept in the image corner to avoid enlarging the overlay over its preview |

Some compact controls remain smaller than 44 px where enlarging them would overlap another action. The table does not claim that every control in the application has a 44 px target. A device may also report incomplete pointer capabilities; an actual mouse can still reveal the menu and Pin by pointer movement, but a device reporting no hover capability keeps its touch-oriented row spacing.

Writing-space compression requires a focused editor, a substantial measured reduction in visible space and an unzoomed small viewport. It handles both a shrinking visual viewport and a layout viewport that shrinks after focus. Focusing an already short window does not by itself activate compression. A browser that has already resized before focus, or does not expose the reduction through these viewport measurements, needs device-specific verification.

Automation cannot establish physical device edge gestures, actual software-keyboard behaviour, screen-reader operation, or WebKit's native touch scrolling and pinch behaviour. Verify those on representative hardware before release.
