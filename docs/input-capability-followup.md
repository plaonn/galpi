# Input capability follow-up

The current candidate does not finish the mixed-input and touch-target audit.

- The sidebar's hover, menu and Pin rules still depend on the primary `hover` and `pointer` media features. A touch-primary device with an available mouse may therefore not expose the same mouse actions. Simply changing those rules to `any-hover` or `any-pointer` also applies the mouse overlay to touch and can take presses from the row. The remaining work needs an input-modality transition with tests for touch and mouse on the same page, including the existing Pin/time and overlay geometry contracts.
- Existing coarse-pointer targets have not all been audited or expanded to 44 pixels. Some share crowded rows, so a blanket minimum size can overlap another control or change the agreed layout. Measure the hit regions and neighboring controls on each surface before enlarging them.
- Writing-space compression only reacts to a focused editable and a reduced, unzoomed visual viewport relative to the layout viewport. Browsers that resize both viewports together do not provide that signal here. Verify those browsers with a real software keyboard and adapt to measured available space without assuming every short window is a keyboard.
- Browser automation cannot establish physical device edge gestures, native keyboards, or WebKit's native touch scrolling and pinch behaviour. Check those on representative hardware before release.
