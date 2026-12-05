# Plan 2026-12-05: mobile-friendly UI

Planned by Fable (read-only analysis at faab07e); decisions by the owner on 2026-12-05.
Goal: make the map page and the CAPTCHA solve page usable on a phone (~390x844) and a tablet
without changing the desktop layout. Plain CSS media queries plus two small JS files; no new
dependencies, no inline styles/scripts (CSP), existing DOM ids kept so desktop e2e tests pass.

## Owner decisions (2026-12-05)
- D1 Phone navigation: **bottom tab bar** Map | Listings (N) | Filters | Scrape, full-screen panels.
- D2 Compact breakpoint: `(max-width: 900px), (max-height: 500px)` (tablet portrait = phone layout).
- D3 CAPTCHA: **Fit / 100% zoom + "Move screen" toggle**, Done/Cancel always visible.
- D4 Typing into the remote browser: **add a text field** whose text is sent as key presses
  (`rfb.sendKey` per character, plus Enter/Backspace buttons). Never logged, never stored.
- D5 Deleting polygon points on touch: **"Remove points" toggle** (desktop right-click keeps working).
- Defaults taken: D6 36 px pin hit box on touch (same drawn size); D7 no hover cards on touch;
  D8 no PWA manifest; D9 touch sizes only for coarse pointers / compact layout.

## Findings that shape the work
- Viewport meta exists in index.html and captcha.html; add `viewport-fit=cover` (never
  `user-scalable=no`).
- Solve screen: the 1600x1000 Xvfb screen (`display.SCREEN`) fits a phone at ~0.24 scale: unusable.
  Zoom is client-side only; the remote window size must NOT change (scraping rule 5).
- `app.css` hides list columns with `@container (max-width: 480px)` + `nth-child`: switch to classes
  first or phone cards lose source/date/type.
- Leaflet 1.9.4 opens tooltips on click: on touch a tap would show tooltip and popup together.
- `resize.js` sets `#side` width inline: the compact layout needs `width: auto !important`.
- `list.js` writes bell errors to `#filter-message` (another tab on a phone).
- `#locate-address` (text input) is not covered by the input styling rule.
- Desktop e2e runs at 1200x800 / 1440x860, outside the breakpoint;
  `test_captcha_ui.py::test_phone_opens_discord_link_without_password` (390x760 touch) must keep passing.

## Breakpoints (two blocks at the end of app.css)
| Name | Query | Applies to |
|---|---|---|
| compact | `(max-width: 900px), (max-height: 500px)` | phones (both orientations), tablet portrait |
| touch sizing | `(pointer: coarse), (max-width: 900px), (max-height: 500px)` | compact + tablet landscape |

JS checks (`device.js`): `touch = matchMedia("(hover: none)").matches`, `compact()`.

## Phase 0: groundwork (no desktop change)
1. Meta tags (viewport-fit=cover, theme-color) in index.html and captcha.html.
2. New `js/device.js` (~10 lines): `window.mapperDevice = { touch, compact() }`, loaded after format.js.
3. Column classes `col-price, col-perm2, col-size, col-date, col-type, col-source` on th/td; rewrite
   the `@container` rules with them (`test_narrow_panel_hides_extra_columns` guards).
4. `html, body { height: 100dvh }` under `@supports`, `overscroll-behavior: none`,
   `button { touch-action: manipulation }`.

## Phase 1: CAPTCHA page (highest value)
5. captcha.html: wrap `#solve-screen` in `#solve-viewport`; add `#btn-zoom` ("Zoom in"/"Fit"),
   `#btn-move` (aria-pressed), and the D4 typing row: `<input id="solve-type" type="text"
   autocomplete="off" autocapitalize="off" spellcheck="false">` + "Send", "Enter", "Backspace".
6. Compact layout: `#solve-page` non-scrolling flex column, `height: 100dvh`, safe-area padding;
   `#solve-viewport { flex: 1; min-height: 0; overflow: auto; overscroll-behavior: contain }`;
   `#solve-bar` last, 48 px buttons, Cancel left, Done (filled) right, countdown between.
7. captcha.js: Zoom toggles `.zoomed` (`width: 1600px; max-width: none`); noVNC keeps
   `scaleViewport = true` and rescales to the container (1:1). On entering, scroll the wrapper to the
   browser window centre (constants from `browser.WINDOW_ARGS`, commented). Move toggles `.moving`
   (`pointer-events: none` on the screen) so touches pan instead of clicking. VNC mode only.
   Fallback if a real phone misbehaves: noVNC `scaleViewport=false; clipViewport=true; dragViewport`.
8. Typing (D4): Send sends each character with `rfb.sendKey(keysym, code)` (keysym = code point for
   Latin-1, else `0x01000000 + codepoint`), then clears the field; Enter sends XK_Return (0xff0d),
   Backspace XK_BackSpace (0xff08). Only while connected; the text never goes to the app server and
   is never logged.

## Phase 2: compact shell
9. Toolbar: `#btn-tools` ("Menu", aria-expanded) after `#region-picker`; wrap the rest in
   `#toolbar-tools` (`display: contents` on desktop).
10. `<nav id="tabbar">` with four `button[data-view=map|list|filters|scrape]`, hidden on desktop.
11. New `js/tabs.js` (~60 lines): sets `body[data-view]`, aria-pressed, opens the matching
    `<details>`; Menu toggles `body.tools-open`; `mapper:editing` sets `body.area-editing` + map view;
    `mapper:listing-picked` switches to the map; `mapper:listings` updates "Listings (N)".
12. Compact CSS: `#side` absolute over `#main` (map stays laid out, no invalidateSize juggling),
    one child panel per view, hide resizer/panel button/summaries; toolbar tools only when
    `tools-open` or `area-editing`; tab bar hidden while editing; safe-area insets.
13. status.js: `body.scrape-running` draws a dot on the Scrape tab; the CAPTCHA banner stays above `#main`.

## Phase 3: listings as cards, popups, pins
14. list.js: ninth cell `td.col-where` (title + address via textContent; hidden on desktop);
    dispatch `mapper:listing-picked` after select; bell errors also to `#dup-message`.
15. `<select id="list-sort">` (Newest, Price low-high, Price high-low, EUR/m2 low-high, Size
    large-small) in `#dup-bar`, synced with the table sort; hidden on desktop.
16. Card CSS: table/tbody block, thead hidden, rows as a 3-row grid (price + EUR/m2 + bell;
    title/address + pick box; size, type, source, date); sticky `#dup-bar` with a visible hint.
17. map.js: tooltip only when `!mapperDevice.touch`; popup `maxWidth: min(300, innerWidth - 40)`,
    content `max-height: 55dvh; overflow-y: auto`; on touch `iconSize [36,36]` with the drawn pin
    kept the same size (also `locate.js pinIcon`).

## Phase 4: touch sizing (also tablets)
18. Buttons/selects/inputs at least 44 px with 16 px font (no iOS zoom), `#locate-address` styled,
    checkboxes 22 px, labels/pills 44 px, mute/split/alert/locate buttons 44 px, popup close 40 px,
    resizer 24 px, CAPTCHA links as 44 px blocks, Scrape now/Stop 48 px side by side.
19. `@media (hover: none)`: neutralise sticky hover styles.

## Phase 5: area editing and Fix location on touch
20. Larger invisible vertex hit areas via `::after` on Geoman handles (verify the vendored CSS).
21. `#btn-remove-points` (D5): toggling re-enables Geoman with `removeVertexOn: "click"`; never let a
    polygon drop below 3 points (message instead); reword the help text.
22. Locate bar wraps: address full width, buttons below.

## Phase 6: docs
23. docs/TESTING.md mobile section + real-device checklist, PLAN.md checkboxes, README note.

## Tests (desktop suite unchanged)
- conftest: `phone_page` fixture (390x844, has_touch, is_mobile, dsf 2) and a `touch_drag` helper via
  CDP `Input.dispatchTouchEvent`.
- `tests/e2e/test_mobile_ui.py`: emulation sanity (compact + hover:none true); default view (map
  fills, tab bar, no horizontal scroll); listings cards, tap gives a popup inside the visible area;
  sort; filters (16 px inputs, pills work); hit sizes of 44 px in every view; marker tap gives a
  popup and no tooltip; area edit by touch incl. Remove points; Fix location drag; scrape tab with
  the fake-block hook (banner, running dot, Stop reachable); landscape 844x390; tablet 820x1180
  compact; tablet 1180x820 desktop layout with 24 px resizer; desktop guard at 1200x800.
- `tests/e2e/test_captcha_mobile_ui.py`: local mode (Done 44 px, inside viewport, no page scroll);
  VNC mode faked via `page.route` (zoom makes the viewport scrollable, Move disables pointer events,
  typing calls a stubbed `sendKey` with the right keysyms).
- No CSP violations on phone or desktop (`page.problems == []`).
- Real-device checklist (manual): a real solve on iOS Safari and Android Chrome (tap, slider, zoom,
  move, typing), the Discord in-app browser opening `#t=` links, rotation, Geoman on touch.

## Risks
- Desktop regressions from the toolbar wrapper / column classes: `display: contents`, all new rules
  in the two blocks, full desktop e2e every phase, desktop guard test.
- noVNC touch differences on real devices: fallback in step 7, device checklist.
- Playwright's hover:none emulation may need is_mobile: the sanity test fails loudly.
- `dvh` support: `@supports` fallback to 100%.
