# Testing

Four layers, from fast and offline to manual and live. Run everything from the repo root.

| Layer | Command | Network | When |
|---|---|---|---|
| Unit + fixture tests | `uv run pytest` | none | every change; must be green at every commit |
| Browser (e2e) tests | `uv run pytest -m e2e` | none (map tiles are stubbed) | before a gate / after UI changes |
| Live smoke tests | `uv run pytest -m live -k <site>` | real sites | by hand, one site at a time |
| Manual checks | this file | LAN / real sites | after deploying |

Lint and format: `uv run ruff check . && uv run ruff format --check .` (both must be clean).

## 1. Unit and fixture tests

`uv run pytest` (default; the `live` and `e2e` markers are deselected in `pyproject.toml`).
About 590 tests, around 40 seconds.

- `tests/unit/`: pure logic (geometry, dedupe, settings, security middleware, notifier payloads,
  runner, CAPTCHA state machine, migrations, API routes through FastAPI's test client).
- `tests/sources/test_<site>.py`: each source's parser against saved, redacted pages in
  `tests/sources/fixtures/<site>/`. Never edit a fixture to make a test pass unless the site's
  markup really changed.
- `tests/unit/test_check_fixtures.py` runs the fixture redaction checker (below) over every
  committed fixture.

One test file or one test: `uv run pytest tests/unit/test_security.py -q`,
`uv run pytest -k aruodas -q`.

### Fixture checker

```
uv run python scripts/check_fixtures.py     # exit 0 = no personal data found
```

Scans `tests/sources/fixtures/` for phone numbers, emails, seller/agent names, nonces, API keys.
Run it before committing any new fixture; git history keeps whatever you commit.

## 2. Browser tests (e2e)

One-time: `uv run playwright install chromium`.

```
uv run pytest -m e2e
```

Starts a real uvicorn process on a free port with a temporary data directory and fixture-derived
listings, drives it with headless Chromium (polygon editing, filters, list/map sync, popups, the
CAPTCHA page) and tears it down. Map tiles are replaced by a blank PNG, so no internet is needed.

### Mobile

`tests/e2e/test_mobile_ui.py` and `tests/e2e/test_captcha_mobile_ui.py` run the same app in an
emulated phone (390x844, touch, 2x pixels; `phone_page` in `tests/e2e/conftest.py`), plus tablet
sizes and a desktop guard. They check the layout switch (tab bar, cards, sort menu), tap sizes
(44 px), popups and pins on touch, area editing by touch including "Remove points", "Fix location"
by dragging, and the CAPTCHA page: one-screen layout that opens zoomed (Fit / Move screen), and the typing field.
`touch_drag` in the conftest sends real touch events through the DevTools protocol.

The remote CAPTCHA screen cannot run without Xvfb, so those tests answer the API calls themselves
and replace noVNC by a small recording stand-in: they prove the page logic, not noVNC's own touch
handling. That is what the checklist below is for.

**Real-device checklist (manual, an emulator cannot replace these)**
- [ ] iPhone (Safari) and Android (Chrome): open the map, switch all four tabs, rotate the phone
      in each: nothing scrolls sideways, the tab bar stays at the bottom, no zoom on tapping a field.
- [ ] Tap a listing card: the map opens with its popup fully on screen; tap a pin: popup, no hover
      card; the popup scrolls when it is long; the pin is easy to hit.
- [ ] Edit the area with a finger: drag a corner, drag a midpoint to add one, "Remove points"
      then tap a corner; Save. "Fix location": drag the pin, Save.
- [ ] A real CAPTCHA solve on each phone: open the Discord link (also from Discord's in-app
      browser: the `#t=` part must survive), tap a checkbox, drag a slider with Move screen off,
      Zoom in / Move screen / Fit, type text with the field and Send, Enter, Backspace (try
      `ąčęėįšųūž` and an uppercase letter: check they appear in the remote browser), then Done.
      If noVNC taps or drags misbehave on a device, the fallback is in the phase-1 notes of
      `docs/plans/2026-12-05-mobile-friendly.md` (clip the viewport instead of scaling).
- [ ] Tablet portrait gets the phone layout; tablet landscape the desktop layout with a wider
      (24 px) panel handle.

## 3. Live smoke tests

```
uv run pytest -m live -k domoplius       # one site
```

Each test loads **one** real page through the same browser module the app uses, then checks that
the parser still understands it. They are rate limited like a real run and use the persistent
profile in `data/browser/<site>/`. Do not loop them and do not run all of them at once.

Failures mean the site's markup (or your network) changed: compare with the fixtures and, if the
site really changed, capture new fixtures following `docs/adding-a-source.md`.

**A SKIP is not a failure.** `aruodas` and `skelbiu` sit behind PerimeterX and Cloudflare. A
headless load is normally challenged (HTTP 403); the test then skips with the reason
"blocked ... solve it manually". That mirrors the app, which records the source as *blocked* and
starts the manual-solve flow. It only turns into a pass after a human solved the challenge in the
same profile (section 6).

## 4. Manual UI checklist

Start the app (`bash scripts/build.sh`, or uvicorn) with some data: either a scrape
(`SOURCES=domoplius,kampas,capital SCRAPE_MAX_PAGES=1 SCRAPE_MAX_DETAILS=2`) or an existing
database. Log in, then tick each item:

**Regions**
- [ ] The region dropdown sits left of "Search area" and lists Palanga, Neringa, Vilnius, Kaunas,
      Klaipėda, Šiauliai, Panevėžys; Kaunas is selected (and active) on a fresh database, and the
      map opens on Kaunas.
- [ ] Choosing Palanga flies the map there, draws Palanga's draft polygon, shows only Palanga
      listings and puts `?region=palanga` in the URL; a reload keeps Palanga; opening
      `/?region=kaunas` goes back to Kaunas even though the server remembered Palanga.
- [ ] The first selection shows "Palanga activated ... Scrape now?"; the button scrapes only Palanga
      (status panel shows Palanga rows only; Kaunas' panel still shows Kaunas' last run).
- [ ] **Scrape daily** switch: turning off the only active region is refused (message, switch
      snaps back); with two active regions each can be turned off and on.
- [ ] Edit area / Save / Revert in Palanga does not change Kaunas' polygon or listing set.
- [ ] A daily run with Kaunas + Palanga active scrapes both (per-source rows per region), and a
      Discord message for a Palanga listing starts with `[Palanga]`.
- [ ] Neringa's draft polygon covers Nida and Juodkrantė along the spit.

**Map and polygon**
- [ ] The polygon is drawn along the coast; markers are clustered when zoomed out and split when
      zooming in.
- [ ] Marker colours differ per type (apartment / house / land); approximate locations, new
      listings and price drops look distinct.
- [ ] Edit mode: **add a vertex** (drag a midpoint handle), **move a vertex**, **remove a vertex**
      (right-click it), **draw a new** polygon (it merges into a single polygon).
- [ ] **Save** -> reload the page -> the edited polygon persists and the listing set changes
      accordingly (listings outside disappear from map and list).
- [ ] **Cancel** discards edits (polygon returns to the saved one).
- [ ] History/**Revert** restores an earlier polygon version.

**Listings**
- [ ] Filters (price min/max, type, area, source, status new / price dropped / removed) narrow
      both the map and the list; clearing them restores everything.
- [ ] **Ignore price alerts**: the popup button ("Ignore price alerts" / "Watch price alerts") and
      the bell in a list row mute/unmute the property; the pin and row turn faded with a muted
      bell, Show "Ignored" / "Not ignored" filter accordingly (and survive a reload). After a
      price drop on an ignored property, Scrape now sends no price-drop message
      (`event=notify_suppressed reason=price_alerts_ignored` in the logs); new-listing alerts
      are unaffected.
- [ ] **Alerts in bulk**: with a filter on (for example Show "Not ignored"), "Select all shown"
      ticks every row; "Turn alerts off (N)" mutes them all at once (the rows fade, the message
      says how many), "Turn alerts on (N)" restores them; ticking a few rows changes only
      those. On a phone the same bar sits at the top of the Listings tab. "Mark as duplicates"
      asks for confirmation when more than 5 rows are ticked.
- [ ] The list is sortable by every column; clicking a row highlights and centres its marker;
      clicking a marker highlights the row (list/map stay in sync).
- [ ] Hovering a marker shows a card: thumbnail, price, type, m2 / ares, address.
- [ ] Clicking a marker opens a popup with link(s) to the original listing(s). The link opens in
      a new tab. A property listed on two sites shows one marker with both links and prices.
- [ ] **Mark all seen** clears the "new" highlighting (it is per browser, stored in localStorage).

**Operations**
- [ ] **Scrape now** starts a run; the status panel shows it running, then the per-site result
      (counts, errors); pressing it twice does not start two runs.
- [ ] A blocked site shows in the status panel with a solve link `/captcha/<site>`.
- [ ] Scraped text containing HTML (try a listing title with `<b>x</b>`; the e2e suite has one)
      is shown literally, never rendered.

## 5. Discord notification test

1. Put a webhook URL in `.env` (`DISCORD_WEBHOOK_URL`, or the secrets file) and restart.
2. Trigger a notification. Easiest without waiting for real data: do the simulated CAPTCHA block
   below; its "CAPTCHA needed" message goes to Discord and contains the solve link. Alternatively
   delete one listing from the DB (`sqlite3 data/mapper.db "delete from listings where id=(select min(id) from listings)"`),
   then Scrape now: it is announced as a new listing.
3. Check Discord for the message and that the link opens the app.
4. `docker compose logs app | grep notify` should show `event=notify_sent`. The webhook URL must
   not appear anywhere in the logs (`docker compose logs app | grep -c discord.com/api` -> 0).
5. With an empty webhook, the same action logs `event=notify_skipped reason=no_webhook`.

More than 5 new listings in one run are sent as a single digest message.

## 6. CAPTCHA flow test

### Simulated block (no real site needed)

Uses a fake source that is blocked once, then succeeds after you click Done. It only activates
when **both** variables below are set, so it cannot be switched on by accident.

`docker-compose.test.yml` (keep it out of git; delete it afterwards):

```yaml
services:
  app:
    environment:
      MAPPER_TESTING: "1"
      MAPPER_TEST_FAKE_BLOCK: headed   # "1" = no browser at all, "headed" = real headed Chromium + noVNC
```

```
docker compose -f docker-compose.yml -f docker-compose.test.yml up -d --build
```

Then, in the UI:

1. **Scrape now**. The status panel shows source `fakeblock` as blocked, with a solve link.
2. Open `/captcha/fakeblock`. With `headed` you see an orange "Fake CAPTCHA challenge" page inside
   the noVNC view and can click on it. With `1` there is no browser; the page still loads.
3. Click **Done**. The run resumes and stores the listing "Test flat after CAPTCHA".
4. Phone check: copy the Discord link (`.../captcha/fakeblock#t=...`) into a browser that has
   never logged in (a private window or the phone). The page works with no password prompt; the
   same URL without `#t=...` shows an error, and `/`, `/api/listings` still ask for the password.
5. Negative checks: the noVNC WebSocket with a wrong `Origin` is refused; a wrong or finished
   link token gets 401 (five in a row lock the IP out like wrong passwords); leaving it alone for
   `CAPTCHA_TIMEOUT_MIN` skips the site.

The automated version of this is `tests/e2e/test_captcha_ui.py` and `tests/unit/test_captcha.py`.

### Real challenge (aruodas.lt / skelbiu.lt): confirmed by the owner 2026-12-05

The owner reported that scraping and the CAPTCHA confirmation work, from a PC and a phone, with no
source errors (how long the cookies last was not recorded). It can only be tested by a human
against the real sites (they block headless access, so this cannot be automated or faked). To
repeat it:

1. Deploy as in `DEPLOYMENT.md` with a working `PUBLIC_BASE_URL` and Discord webhook.
2. Set `SOURCES=aruodas,skelbiu` (or leave empty for all), then **Scrape now**.
3. Expected: both sources are marked blocked, Discord posts `/captcha/aruodas` and
   `/captcha/skelbiu` links.
4. Open the link, solve the challenge in the noVNC view until the real result page shows, click
   **Done**.
5. Expected: the run continues with that site and stores listings (check the status panel counts
   and that listings from that source appear on the map).
6. Repeat once the next day (profile cookie persistence): the site should be fetched without a new
   challenge, or with one quick solve.

## 7. Release checks (what the final gate runs)

```
uv run ruff check . && uv run ruff format --check .
uv run pytest
uv run pytest -m e2e
uv run python scripts/check_fixtures.py
uv export --format requirements-txt --no-hashes > req.txt && uvx pip-audit -r req.txt   # then delete req.txt
bash scripts/build.sh && docker compose ps    # healthy
```
