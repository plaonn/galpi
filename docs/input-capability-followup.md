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

## Swipe directions

A touch drag is named by its first direction after 8 px and keeps that name. Leftward on a replyable bubble replies (not from a link, button or list inside it). Rightward anywhere in the conversation opens the drawer, up to 760 px wide. The drag stays with the browser or the control when it starts on content that overflows sideways (in both directions, at either end), in the focused text box, within 24 px of a screen edge, after a press of more than 500 ms, or with a second finger or a text selection; the drawer also stays shut while the page is zoomed in. Closing the drawer from a branch row is unchanged.

Playwright WebKit is given synthetic pointer events, so native scrolling and pinch against these gestures are checked only with Chromium touch input. Safari and a physical Fold remain to be verified.

## Writing box on going into a branch

Going into a branch by a link or a button that opens it puts the keyboard in its writing box only where a key press writes: the main pointer is a mouse or trackpad and there is no touch screen, or there is one and the way in was by keyboard. A touch-first device never does, at any width. A link to one message or card, back and forward, a reload, an address opened directly and later redraws do not. A click or key press before the box arrives, an open dialog or menu, a text selection and a box already in use cancel it. Starting a new branch by hand focuses its box as before on every device; returning to a draft by history or its row now follows the rule above.

A screen reader on a desktop, a real hybrid device and a physical Fold remain to be verified; the hybrid case is tested by answering the `any-pointer` query by hand.
