# AGENTS.md - working on RSSgate

Read this before changing anything. It is the map, the rules, and the scars.
Companion docs: `docs/TESTING.md` (test tiers and helpers), `docs/API.md`
(HTTP contract), `docs/POSTMORTEM-v0.84.0.md` (worked bug hunt: stacked
failures, fixture-first diagnosis, `error`-semantics), `CHANGELOG.md`
(history; one entry per release).

## What it is
A local-first RSS reader: Flask + SQLite (WAL), one YAML config, a background
scheduler that polls feeds and asks an LLM for article digests, a vanilla-JS
reader and admin page. Python >= 3.11. No frontend build step: two scripts
(`viewer.js`, `admin.js`), one stylesheet, two Jinja templates.

```
.venv/bin/python -m rssgate --config config.yaml   # serves the app (config sets host/port)
# LIVE server runs supervised: scripts/serve-loop.sh (respawns ~3s) guarded
# by scripts/ensure-serving.sh from cron (*/5). Kill the server and the loop
# restarts it; if the loop itself died, run the ensure script.
.venv/bin/python -m pytest                     # hermetic tier, seconds
.venv/bin/python -m pytest -m ui               # browser tier, ~1 min; REQUIRED for UI work
.venv/bin/python scripts/smoke-live.py           # tier 3: the LIVE app, after every restart
```
The live instance runs from `config.yaml` in the repo root (gitignored, has
`host: 0.0.0.0`). After editing Python or templates, restart it: Flask caches
templates and the scheduler holds imported code.

## Map
```
run.py              compat shim -> rssgate/serve.py:main (LIVE cmd is -m rssgate)
rssgate/
  serve.py          config -> create_app -> Scheduler -> maint loop -> flask
                    (launch as `python -m rssgate`: argv holds no "run.py",
                    immune to other projects' pkill -f run.py)
  config.py         DEFAULTS + deep-merge load/save, env: secrets, masked_config.
                    ui.*: order, snapshot_width, stream_width, read_delay,
                    hide_untranscribed, share_title (snapshot_width = WIDE
                    share width; share_title defaults OFF).
  db.py             ALL SQL. Schema + additive _migrate(). Keyset paging
                    (articles_page), claim_pending (UPDATE..RETURNING),
                    read cursors, category SQL (cat_has() = the ONE
                    membership rule, registered per connection; counts and
                    filters both use it), delete_* return image names,
                    release_files() = immediate orphan reclaim.
                    Index idx_articles_sort matches _TS_EXPR exactly - if you
                    change the sort expression, change the index with it.
  refresh.py        refresh_feed / summarize_pending: claim -> processing ->
                    (sponsored prefilter | raw mode | hash cache | LLM).
                    _cache_image: extract -> store -> imgstore.dedupe.
  scheduler.py      thread: requeue stale, poll due feeds, N workers, each
                    with its OWN connection. Re-reads config.yaml every tick
                    (config_path), so admin edits apply without a restart.
  maint.py          run_all every 6h + at boot: retention, orphan prune,
                    dedupe_galleries (idempotent repair), cache cap,
                    rearm_blocked_excerpts (ladder-expired teasers get
                    one more page try).
  imgstore.py       cache dir, store(url) (magic-byte sniff, sha256 name,
                    PIXEL FLOOR: both sides <100px = icon = refuse; only
                    when PIL can measure - unmeasurable bytes still store),
                    safe_path, ahash (8x8 centre-crop average hash),
                    dedupe(names) = THE hero/gallery duplicate rule.
  extract.py        article text + image candidates (og first, article-root
                    scoped content images, avatar/junk filters).
  net.py            THE outbound HTTP path: get() adds the User-Agent
                    (fetch.user_agent or DEFAULT_UA), paces requests per host
                    (fetch.per_host_interval), and keeps a per-host COOKIE JAR
                    (echoing __cf_bm back is what stops us looking like a bot).
                    On a bot check - a JS challenge (net.is_challenge) OR a
                    200-served interstitial (net.looks_like_botcheck; the
                    detector moved from refresh in v0.93.8 so the LADDER sees
                    both shapes - before that, a 200-interstitial site never
                    reached Chromium) - it retries ONCE after
                    fetch.challenge_retry_seconds with browser headers, then
                    optionally runs headless Chromium (fetch.browser_fallback,
                    10-min launch cooldown per host) and harvests its cookies;
                    a still-challenged response returns as-is = ONE attempt for
                    the streak logic. Retry/fallback are OFF until configure()
                    supplies them - hermetic tests keep 1-request semantics.
                    BLOCK_STATUSES = 403/429.
  fetcher.py        conditional GET, feed parsing, page fingerprint, probe.
                    safe_link(): entry links are resolved + http(s)-only at
                    ingest (feedparser passes javascript: through; viewer/
                    admin also href via escUrl). Stored-XSS guard, v0.93.3.
  browser.py        headless-Chromium last resort (from net._browser_fetch):
                    persistent per-host profile + Chrome channel + webdriver
                    scrub (rung 1), rules-based consent/modal dismissal (rung
                    2, no model), LLM rescue (rung 3) limited to a hard
                    allowlist - click-a-text-that-exists / wait / give_up,
                    max steps + wall-clock budget, NO typing/submitting ever.
                    The gate is the allowlist, not the model's judgment.
                    Chromium's sandbox stays ON (--no-sandbox only as a
                    logged fallback when no sandboxed launch starts) and
                    images/media/fonts are aborted (_route_subresource):
                    we read HTML only, so a page view is the document +
                    its scripts, not dozens of unpaced asset hits.
  llm.py            provider-agnostic client; no DB; raises LLMError.
  web.py            create_app(config_path, conn=None). Thin routes only, no
                    SQL. Input hygiene: _body() (JSON object or 400), _int(),
                    _strs(); /api/* errors are JSON, never an HTML 500
                    (tests/test_input_hygiene.py fuzzes every endpoint).
  templates/        viewer.html, admin.html (assets stamped ?v={{app_version}}
                    = CONTENT HASH of style.css+viewer.js+admin.js, not the
                    release version - a static edit busts the cache by
                    itself) + sw.js (rendered by /sw.js, no-store)
  static/viewer.js  stream, read tracking, PTR, pips, share renderer
  static/admin.js   panels, autosave, feed table + cog modal, nav spy
  static/style.css  CSS variables, light/dark via prefers-color-scheme
tests/              hermetic tests + test_ui_contract.py + test_ui_real.py
scripts/
  serve-loop.sh     supervisor: respawns `python -m rssgate` (~3s), adopts
                    an existing listener (manual start / test tier)
  ensure-serving.sh cron (*/5) watchdog for the loop; pgrep pattern is the
                    ABSOLUTE path (filmNotes' loop matches the generic one)
  smoke-live.py     tier 3: headless Chromium vs the LIVE app (real DB) -
                    renders feeds/cards/chips, every /api/* 2xx < 3 s.
                    Release step 5; exit 1 = do not report "shipped".
```

## Invariants (never break; most are test-enforced)
1. **Token discipline.** LLM only for new articles whose extracted-text hash
   has no cached digest. Unchanged pages, raw-mode feeds, sponsored and
   category-blocked items cost zero calls. Call-count tests guard this.
2. **Config is the source of truth.** Admin writes go `PUT /api/config` ->
   `config.check_types` (400 on a wrong-typed leaf; a string interval once
   saved fine and silently killed the scheduler) -> `_merge` ->
   `save_config`. No config in the DB. API keys leave the server
   only masked.
3. **All SQL lives in `db.py`.** Routes stay thin.
4. **Keyset cursors `(ts, id)`, never OFFSET.** Read cursors only move forward.
5. **Image references are the GC root.** Code that deletes articles or
   replaces images must hand the old filenames to `db.release_files` (which
   keeps files another article still references); maintenance sweeps orphans
   older than `maint.ORPHAN_GRACE_S` (1 h) - a worker stores a file BEFORE
   it writes the reference, and `imgstore.store` touches a file it reuses,
   so a sweep never deletes a hero that is on its way into a row.
6. **One SQLite connection per thread.** Background work (`/api/poll`,
   add-feed refresh, backfill, scheduler workers, maintenance) opens its own
   via `db.connect(db.path_of(conn))` - never a path rebuilt from config
   (under tests that pointed at a different database). Sharing the request
   connection with a thread corrupts commit state. The Scheduler thread
   opens its own in `run()` (serve.py hands it the request connection;
   until v0.93.4 it polled feeds on it).
   REQUEST threads too: create_app wraps its connection in `db.ThreadConn`
   (the creating thread keeps the original; every other thread gets its
   own handle, closed at teardown). Until v0.93.4 every Werkzeug request
   thread shared one handle and concurrent requests made `COUNT(*)` return
   no row - `/api/feeds`, `/api/status`, `/api/maintenance`,
   `/api/position` 500s in the tier log, and the real cause of the
   "named flaker" pillagree failures below
   (`test_concurrent_requests_do_not_share_a_connection`).
7. **`hidden` is terminal but reversible** (sponsored/category toggles);
   hidden items never reach `/api/articles` or stats. Reversal goes through
   `db.requeue_unblocked`: a row that already holds a digest returns
   `ready` (zero tokens), only undigested rows re-queue, and turning the
   sponsored filter off never un-hides a category-blocked post.
8. **UI contract** (`test_ui_contract.py`): `[hidden]{display:none
   !important}` exists and overlays ship hidden; every template id is used
   by its script; every emitted `data-act` has a handler; every `$('id')`
   resolves. If it fails, wire the thing - never weaken the test.
9. **Autosave doctrine.** Editable admin fields save themselves on
   `change` (single-field patch) and flash their label `cfg-saving` ->
   `cfg-ok`/`cfg-bad`; patches carry only the field that changed (a
   full-form Apply once re-queued every hidden post). Every global setting
   goes through admin.js `putConfig`/`autosave(id, toPatch)`; there is no
   Save button anywhere (the old one sent every field, so a stale tab could
   revert values saved elsewhere).
10. **Be polite to sites.** Every request to a feed/article/image host goes
   through `net.get` (UA + per-host pacing). A 403/429 from a site pauses
   the FEED (`db.feed_block`, doubling to 24h, cleared by a successful
   fetch or the cog modal's Resume now); paused feeds are skipped by the
   scheduler, refresh_all (which `/api/poll` = Refresh/pull-to-refresh
   now goes through; it polled paused feeds until v0.93.4) and
   claim_pending, and their posts stay `pending`
   instead of failing. Never hammer through a 403/429 BLOCK (that is the
   site rate-limiting us; backing off is the answer) and never rotate
   IPs/identities to dodge one.
   A bot CHALLENGE (Cloudflare "Just a moment", `net.is_challenge`) is a
   different thing - a machine check on a public page, not a "go away" -
   and getting past it is allowed: **looking like a real browser is fine
   and deliberate** (owner decision, 2026-11-10). That means a browser-like
   default UA, the browser-header retry, and the headless-Chromium rung
   with `navigator.webdriver` scrubbed, `AutomationControlled` off and the
   ` rssgate` UA token stripped (see "Bot-check ladder" below). Docs and
   the site must say so plainly - don't pretend otherwise. Politeness
   still binds every rung: pacing, one launch per host per 10 min, no
   bursts. When every rung fails the post is published from the feed's
   own text (`articles.feed_text`, `digest_source='excerpt'`, zero tokens,
   labelled "feed excerpt" on the card), or fails with "site requires a
   browser" if the feed had none.

## Key flows
- **Add feed:** probe -> POST /api/feeds -> background refresh -> upsert ->
  summarize_pending drains -> viewer.
- **Bare page:** conditional GET / hash guard -> unchanged stops; changed ->
  candidate links -> LLM picks articles (usage `discovery`).
- **Images:** `_cache_image` stores candidates (filename = sha256(url)[:24]),
  then `imgstore.dedupe` collapses byte twins and perceptual twins (<=
  `TWIN_BITS` of 64 on the centre crop). A gallery twin of the hero REPLACES
  the hero (og images are usually cropped drafts). Stored `images` column =
  all kept names, hero first; the viewer hides the hero from the gallery.
  `images_mode` filters at read time (no re-digest).
- **Read state:** dwell engine marks the topmost >=55%-visible unread card
  after `ui.read_delay` s -> beacon -> per-feed cursors (+ global in New/all).
  **One mark per scroll (v0.85.0):** after a dwell mark the engine stops
  until the reader MOVES - `dwellCredit` gates every `dwellArm` and is
  re-earned by a scroll, a focus return, or `restart()` (a fresh stream).
  Focus-gated (v0.83.0, never remove): dwell accrues only while the page is
  visible AND the window focused (`readerActive`, driven by blur/focus/
  visibilitychange); a background or unfocused window cancels the countdown
  and the timer restarts from zero on return - unfocused time is never
  reading credit.
  The old engine re-armed after every mark, so a still page read its whole
  visible stack one card per delay while only the top card was looked at
  (`test_dwell_marks_one_card_per_scroll`). Timer discipline: `curTimer` is
  0 iff a timer is PENDING - clear unconditionally at the top of `dwellArm`
  and in `restart` before dropping the handle (two bugs lived here: an
  early-return that cleared without zeroing, and a restart that zeroed
  without clearing; each leaked a live timer whose later fire marked the
  NEXT card, defeating the credit). Never gate the CLICK-to-read path (a
  click implies attention; gating it would break
  test_read_marking_is_honest). Seam: `window.__dwellState()`.
  **Mark all as read (v0.89.0):** top-bar ✓ (`#mark-read-btn`, left of ⟳)
  marks the SIDEBAR SCOPE (one feed or all) after a `confirm()` that
  quotes the pill count; `POST /api/mark_read {feed_id|0}` stamps
  `read_at` + advances cursors (cardless rows excluded - pill parity).
  n=0 never nags. Cards flip via `restart(true)`, pills via
  `renderFeedFilter()`. The header at 320px must fit brand + ALL pips (queue,
  fail, offline badge - `test_header_fits_with_every_pip_showing`) + 3 buttons
  (the ✓ overflowed by 12px once, visible only with the pip showing -
  media query hides the pip's word and trims padding under 400px).
  Unread-first (`prio=1`) applies to EVERY newest-first New view, INCLUDING a
  single feed (`store.feed`) and category filters - deliberately: a feed's pip
  links to that feed, and chronologically a late arrival (published 16:08,
  fetched 17:03) sat under eight read cards while the pip said "1 unread", so
  the reader looked broken. `since` mode and oldest order stay chronological.
- **Status pip tones are pipeline, not reading:** queued = `--muted`
  (`.pip-neutral`), held by an AI outage = `--warn`, failures = `--danger`.
  `--ok` green means success ONLY - never for pending work, which has no card
  to read (the queue pip used to wear `.pip-ok`, and a test docstring called
  that the spec; it is now `test_queued_pip_does_not_wear_the_unread_green`).
- **Content source** (`feeds.content_source`): `auto` = article page, with
  fallback to the feed's own text (`fetcher.entry_excerpt`, stored at ingest
  as `articles.feed_text`) when the page is a challenge or extracts to <120
  chars (`_use_excerpt`, >= `EXCERPT_MIN`); `feed` = never fetch article
  pages (teaser shown as-is, >= `FULLTEXT_MIN` chars digested by the LLM);
  `page` = never fall back. `articles.digest_source` records the outcome
  ('' page / 'excerpt' forced fallback / 'feed' chosen / 'image' photo-led)
  and drives the card chips and the admin "N from feed excerpt" badge.
  **Photo posts are content:** when BOTH text paths are under the floors but
  the page carries photos + >= `IMAGE_LED_MIN` chars, `refresh._publish_image_led`
  publishes as-is (longest text = summary, images cached, zero tokens,
  digest_source='image'); the photos are the junk guard - a stub has neither,
  and keeps failing. Image-led posts join the upgrade ladder
  (`db.due_upgrades` includes 'image') and are replaced in place if the page
  ever grows words. The extractor under this has two Ameba-born rules: when
  the <p> pass finds <120 chars, div text is harvested (leaf divs by <br>
  lines, parents by direct strings - bare-text blogs extract); AVATAR_RE
  carves out `user_images` (Ameba's content CDN) while user_avatar/user-pic
  stay rejected.
- **Auto adapts to bot checks.** Each detected check bumps
  `feeds.challenge_streak` (`db.feed_challenge`); at `STREAK_LIMIT` (3) Auto
  stops requesting article pages and uses the feed's text, allowing one page
  probe per `PROBE_HOURS` (24, `claim_page_probe` is atomic). Page-only
  feeds are gated the same way (v0.94.2; they used to fetch every queued
  post through the whole ladder): a gated post fails "retrying pages
  daily", the daily re-queue opens ONE probe. Any real page
  resets it (`feed_pages_ok`). Excerpt fallbacks get `upgrade_at` slots
  (`UPGRADE_HOURS` 6/24/72); the scheduler runs ONE `upgrade_excerpts` per
  tick, which replaces the excerpt with a real digest in place (status stays
  `ready`, read state ignored). A multi-day block can expire a post's ladder
  while the site still bot-checks - maintenance `rearm_blocked_excerpts`
  (v0.91.0) re-arms teaser-length excerpt posts (summary <200 chars, fetched
  <=30d, 50/run) so a lifted block actually heals them. ONCE per post:
  `articles.rearmed` (v0.93.4). The old guard, `upgrade_at IS NULL`, is
  re-set when a ladder expires, so the same teasers were re-armed every
  run for a month.
  TechPowerUp's check is a browser-fingerprint firewall (WebGL renderer,
  GPU limits, webdriver); the current Chromium rung does not pass it.
  Fingerprint work there is allowed if it is worth the effort - keep it
  in browser.py, behind the cooldown, and tested.
- **Bot-check ladder** (net.get -> browser.fetch; v0.92-0.93.3). Rungs,
  each only when the previous still sees a challenge:
  1. plain `net.get` with the per-host cookie jar (echoing `__cf_bm`);
  2. after `fetch.challenge_retry_seconds` (20; 0 = off) ONE retry with
     `BROWSER_HEADERS` - skipped for `RETRY_SKIP_S` (1 h) on a host where
     it just failed (`net._retry_useless`), so the worker-blocking sleep is
     paid once per host per hour, not once per post (v0.94.2);
  3. `fetch.browser_fallback` (default on): headless Chromium via
     Playwright, persistent per-host profile under
     `fetch.browser_profile_dir` (data/browser-profiles), system Chrome
     channel when installed, webdriver scrub; rules click consent walls
     (`WALL_RULES`, <=3 clicks); then, still stuck and `fetch.llm_rescue`,
     the model picks ONE allowlisted action per step (click a text that
     exists / wait / give up; `rescue_max_steps` 4, 45 s budget, no typing
     or submitting). Cookies for that host are harvested into the jar.
  Status comes from the FINAL main-frame navigation (a solved challenge is
  403-then-redirect; reporting goto()'s 403 paused feeds as blocked until
  v0.93.3 - `tests/test_browser_real.py`, ui tier, real Chromium).
  Requirements: `playwright` is in requirements-dev.txt only, plus
  `python -m playwright install chromium`; without it rung 3 silently
  returns None (logged once). Per-call cap: `net.get(..., recover=)` -
  `full` (article pages, bare pages), `headers` (feed XML: a browser-
  rendered feed is Chrome's XML viewer), `none` (images, and the admin's
  probe/discovery, which run on a request thread - the 20 s retry sleep
  hung them). Rescue tokens are logged as purpose `rescue` through
  `net.set_usage_sink` (serve.py opens its own connection per call).
  Known gaps: rung 2 still sleeps a worker 20 s the first time per host
  per hour; Chromium's script/XHR loads are not paced (images, media and
  fonts are never fetched); the harvested `cf_clearance` is bound to
  Chromium's UA/TLS, so it rarely helps later plain requests.
- **Every answered LLM call is billed** in `token_usage`, refusals and
  empty answers included (refusals went unlogged until v0.94.2). An empty
  digest goes through `fail(..., transient=True)`: counted, reasoned,
  retried up to `summarizer.max_retries`, then `error`.
- **LLM outage = hold, not fail.** `refresh.llm_unavailable` (connection
  errors, timeouts, 502/503/504) puts the post back untouched, records the
  outage in state (`llm_down_since/reason/next_try`, probe 15s doubling to
  5m) and stops the batch; `summarize_pending` claims nothing until the
  probe time, and the first success clears it. Viewer pip turns amber
  "waiting · AI offline"; admin Status explains. A real rejection (400 etc.)
  still fails the article. `fail()` alone decides pending-vs-error; never
  override its status afterwards (that bug silently disabled retries).
  The backend goes down for HOURS on purpose (model training windows), so
  every LLM path must hold, not degrade: bare-page DISCOVERY holds too
  (v0.93.5: no raw-link fallback published, fingerprint not stored, outage
  recorded, no call until the probe time - it used to add 15 nav links as
  articles and never re-read the page), and the browser RESCUE rung skips
  the model while `llm_down_since` is set (serve.py `_rescue_llm`; a call
  there has the client's 180 s timeout inside a live Chromium). A new LLM
  call site must answer "what happens during a 6-hour outage?" first.
- **Not-an-article guards:** `looks_like_botcheck` catches interstitials
  served as HTTP 200 (TechPowerUp's "drag the handle"); `is_refusal`
  catches the model saying the input wasn't an article (matched only in the
  first 300 chars - real digests can end with caveats). Refusals are never
  published and never served from the hash cache; maintenance
  `requeue_refusals` repairs old ones.
  `is_boilerplate` (v0.87.3) is the PRE-call gate for pages that extract
  long but say nothing: strips label lines (ending in ':'), markdown
  headings and `ARCHIVE_NOTICE_RE` lines ("This is a Techmeme archive
  page" - every Techmeme item link is a snapshot whose ~250-char notice
  cleared the 120 floor and shipped a refusal twice); if the rest is
  <120 chars the LLM is never asked: auto falls back to the feed excerpt
  (never image-led - nav text is not a summary and aggregator pages are
  full of thumbnails), page-mode fails with "page is navigation". The
  upgrade ladder treats boilerplate as still-not-ready (reschedules, zero
  tokens). Widened REFUSAL_RE covers "cannot produce a faithful digest",
  "no summary can be produced", "contains no article content", "consists
  entirely of" - the exact shipped phrasings.
- **Digest queue:** `claim_pending` takes the NEWEST pending post first
  (across feeds, skipping paused feeds), so a new feed's latest posts
  digest first and its backlog drips in at the paced rate.
- **Refresh:** button and pull-to-refresh share `doRefreshWork()`: POST
  /api/poll -> settle wait unless throttled -> restart stream -> refresh
  pips. The top rail (`#stream-progress`, min 400 ms) is the one busy signal.
  **Back to top (v0.86.0):** `#to-top` (fixed, outside #stream - restart()
  empties that node) appears past 1.5 screens; one tap jumps home and
  NEVER polls (nav only - refresh stays the sticky button's job). The
  `.brand` link mid-page is a jump, not a reload. The jump re-earns the
  dwell credit via its scroll event.

## Share card (viewer.js) - read before touching
```
renderCardPng(a, {style, width})   load hero + QR bitmaps, build env, DPR=2
  -> shareLayout(a, env)           PURE: measures text, returns
                                   {W, H, ops, geo:{rects, lines, ...}}
       layoutBanner | layoutFloat  one function per style; each card has
                                   two buttons: tall = banner @ TALL_W 640,
                                   wide = float @ ui.snapshot_width
                                   (SHARE_FORMATS in viewer.js)
  -> paintShare(ctx, L, assets)    dumb interpreter of ops (fill/img/text)
  -> window.__lastShareGeo         geometry seam for tests
```
- Layout code never draws; paint code never measures. A new style is a new
  `layoutX` returning the same shape; register it in `shareLayout`.
- `geo.rects` must include `hero`, `qr`, `caption`, `via`, `title`, `meta`
  when present, and `geo.lines` every digest line box. The browser suite
  checks every style for zero overlaps between text and graphics, pixels
  inside the rects (photo, QR modules, accent), and visible paragraph gaps.
- **banner** (the TALL button): full-bleed hero (natural ratio clamped 16:9..2.4:1,
  centre cover crop), title, meta, one digest column, hairline, footer
  (QR + "Read the full article" + domain | via RSSgate). Type scales with
  card width so phone-sized views stay readable.
- **float**: hero floats top-right of the digest; QR + caption sink to the
  digest's bottom-left via a fixed-point loop (place, re-wrap, re-place until
  stable); via bottom-right.
- The agent usually cannot SEE the PNG. Verify with geometry + pixel probes,
  and when the user judges the look, change one thing per iteration and ask.
- **Copy link** (`.readmore .copy-btn`, left of the read-more link, ready
  cards only - NOT the PNG share): native share sheet FIRST when the reader
  runs the app from a home-screen icon (`display-mode: standalone` or iOS
  `navigator.standalone`) with the article url; clipboard otherwise;
  off-screen textarea when the async clipboard is denied; an X flash when
  even that fails. A cancelled share is not a failure (no X). Delegation
  follows `.snap-btn` (class on a JS-emitted button, one `#stream` click
  listener); feedback is the glyph-flash idiom (\u2026 / \u2713 / \u2717,
  restore 1400 ms). Browser tests grant clipboard permissions and stub
  `navigator.share` / `navigator.standalone` / `execCommand` per path.
  Flash waits use the file's 6 s convention (3 s was flaky under tier load).
- **Native PNG share carries NO title by default** (`ui.share_title`, off):
  the share sheet gets the raw image, because targets that expect just a
  picture misbehave with a caption. The admin Display checkbox (autosaved,
  bool-validated, delivered via `/api/resume` like the other reader
  settings) re-adds `title: a.title`. Recorders in tests must note `title`
  vanishes through `JSON.stringify` when undefined - assert `'title' in d`,
  not the parsed key.

## Offline (service worker + write queue) - read before touching
- **Layers** (v0.90.0, ported from filmNotes via meta/skills/pwa-home-screen):
  `/sw.js` is a TEMPLATE route (no-store) baking `_asset_version()` into the
  cache name + precache URLs - a byte change is what re-registers on iOS.
  Lanes: `/api/*` GET network-first (cache = offline fallback ONLY; SWR there
  breaks read-your-writes; every fallback answer is stamped
  `X-RSSgate-Offline: 1`), `/image/*` cache-first in its own unversioned
  `rssgate-img` cache (capped 1500, survives deploys; sha256 filenames =
  never stale), shell/statics SWR. (Until v0.93.3 the lane said `/img/`,
  which is not a route - images silently rode SWR and every deploy
  wiped offline photos.) Non-GET and
  cross-origin are NEVER intercepted.
- **Writes queue in the page** (viewer.js `qAdd/qAll/qReplay`, IndexedDB
  `rssgate-offline/ops`): only replay-safe writes (position beacons,
  mark_read) - replay-twice is a no-op, so there is deliberately NO
  server-side sync_log/X-Client-Id dedupe (that layer exists in filmNotes
  because it CREATES rows). Replay on online/boot/visibilitychange AND on
  its own schedule - a queued op arms a 15s retry (a FAILED replay pass
  re-arms it too, v0.93.3) and a successful pulse
  tick flushes the queue in 2s (events lie asleep: the netOk-stuck incident
  had a focused tab queueing writes for hours with no event ever firing);
  4xx drops the op, 5xx/network keeps the whole queue. `sendBeacon` is kept for
  the online path only - a beacon on a lying-onLine network can be lost,
  which is self-healing (server never learned it -> card returns unread).
- **The badge (`#offline-badge`) is loud by design** (offline=amber,
  syncing/pending=neutral - never the reading green). The queue lives in
  ONE browser profile; Remove-App deletes unsynced marks.
- **`navigator.onLine` lies on iOS**: `netOk` (set by fetch TypeErrors,
  SW-stamped fallbacks via `swOffline(r)`, and the pulse tick) is the real
  signal; onLine only decorates. The SW never lets a GET reject, so
  without the stamp a cached /api/pulse 200 set netOk=true while the
  server was down and beacons were lost
  (`test_sw_fallback_still_reads_as_offline`). Caveat: a queued mark_read
  replays as "mark everything unread in scope NOW", so a late replay also
  covers posts that arrived after the tap - so the QUEUED copy carries
  `max_id` (`knownMaxId`: highest id from loaded cards and the pulse
  watermark) and `db.mark_scope_read` honours it (v0.93.4). The online tap
  stays unbounded (it is "now").
- **SW needs a secure context**: works on localhost (tier) and on the
  phone via the Caddy HTTPS hostname; raw `http://LAN-IP:8088` silently
  never registers (registration is `.catch`ed by design).
- **Browser tests + SW = context-level stubs**: `page.route` does NOT see
  the SW's inner network-first fetch, so `_new_page` mirrors every
  route/unroute onto the owning CONTEXT too. A stub registered directly on
  the page while the SW is live silently stops applying - 14 pulse tests
  failed at once when the SW landed, all from this.
- **Unverified on real hardware**: Add-to-Home-Screen re-install behind
  Caddy TLS, real airplane-mode reading, iOS badge behaviour. The tier
  proves the mechanism on Chromium/localhost only.

## Admin page (admin.html / admin.js)
- Sections are `section.panel#sec-*`, listed in `.sec-nav` under group labels
  (Overview / Reading / Sources / Processing). Keep nav order == section order.
  The nav spy is visual only; it never scrolls the page.
- Deep links `/admin#sec-*` are re-applied after the initial async renders
  (page height changes); viewer pips link to `#sec-queue` / `#sec-failures`.
- Model picker truthfulness: `loadConfig` keeps the saved `llm.model` even
  when `/api/models` no longer advertises it, marking it `(saved; unavailable)`
  rather than silently showing `auto`. `auto` means the saved value is actually
  empty; choosing it must fire the normal single-field autosave. A missing or
  failed model-list endpoint must not manufacture an auto selection either.
- `llm.extra_body` is free-form JSON with replacement semantics in
  `PUT /api/config`: an explicit `{}` clears the default
  `chat_template_kwargs` (needed by Mistral tokenizers), while ordinary
  nested config sections still deep-merge. Omitting that option makes the
  request compatible; it is not a claim of a Mistral reasoning switch.
- Card meta row: `.card-meta` is a wrapping flex row; the timestamp and both
  share buttons live in `.meta-actions` (one group, `order:1`, `flex:none`).
  Anything new on that row goes inside the group or before it - never
  between, or it splits the group again (test_share_buttons_stay_on_one_line_on_mobile).
- Default digest prompt = `_VOICE_RULE` + the rest in config.DEFAULTS; the
  rule keeps digests reporting content, not the document. A feed's custom
  `system_prompt` REPLACES the global prompt (only digest_length is always
  appended), so don't "restore" the voice rule there.
- Work queue wording lives server-side: `db.workqueue_snapshot` builds the
  `summary` sentence (counts are GLOBAL across feeds - never assert a fixed
  number in a browser test, the tier shares one session DB).
- Unread pill == stream visibility. `db.feed_unread(..., hide_statuses)` must
  receive the SAME tuple `/api/articles` withholds (web.py `_hide_statuses(cfg)`,
  from ui.hide_untranscribed); a queued post has no card, so it must not hold
  a pill. `error` posts DO render, so they count.
- `/api/pulse` counts MUST mirror `db.feed_unread` (both count ready+error,
  i.e. every post that renders a card; pending/processing in neither). The
  pill's 'new?' test and its printed number must use the SAME definition -
  mixing them shipped a pill reading "0 newer posts".
  (read cursor + the same _TS_EXPR): two unread numbers on one page that
  disagree is a bug (it read 714 where the UI said 1).
- Boot failure (backend down/restarting): viewer shows `#boot-error` + retries
  via `retryPulse`; `bootFailed` suppresses the initial load and PTR. Never
  leave the reader as a bare logo + empty sidebar.
- New-posts pill (viewer.js `pulseTick`): reads `GET /api/pulse` (read-only,
  never `/api/poll`) on `ui.pulse_minutes` (0 = off). The SERVER owns the
  number: `unread_since_total` = readable-unread posts newer than the reader's
  last-read marker (`resume_ts`, or the feed's own cursor when later); the
  client compares it to TWO watermarks (`pulseAcked`, and the IDENTITY one,
  `pulseSeenHw`, sent as `/api/pulse?hw=`): the FIRST answer of
  each page load raises the watermarks to themselves and stays silent (those posts
  are already at the top of the stream thanks to unread-first, so announcing
  them restates the screen and the tap does nothing); after that it shows when
  `p.new_since_id > 0` OR `n > pulseAcked`, and a tap raises the count to
  `pulseShown` and the id watermark to `pulseShownHw`. The IDENTITY trigger
  exists because a snapshot count cancels out (one read + one arrival = no
  news, so a post nobody has seen stays silent) and ratchets (the pill acked
  5, the reader read down to 2, the next arrival must beat the stale 5);
  article ids only grow and reads only shrink the set from below, so
  `high_water_id`/`new_since_id` are immune to both - the count stays as the
  label and as the trigger for queued posts that turn readable late. A stream
  restart or a
  tab return must NOT re-baseline - only a load does (`pulseBooted`). Net rule:
  the pill only ever speaks about posts that are not in front of you.
  `unread_total` (all pip-equal unread) stays in the response for parity;
  the pill must never print it. It NEVER scrolls or inserts.
  The node lives INSIDE `#stream` (a sibling of the stream is a flex item of
  `.layout` and steals column width - 291px observed) and is
  `position:absolute` (in flow it pushes the reader down). Because
  `restart()` does `stream.innerHTML=''`, the node is DETACHED by any Refresh
  or feed switch: `pulseEl`/`pulseBtn` are captured at parse time and
  `pulseBox()` re-prepends on demand, or the pill goes permanently mute for the
  session (`test_pulse_pill_survives_a_stream_restart`).
  Parity covers the hide flag too: with `ui.hide_untranscribed` off a queued
  post HAS a card, so `db.pulse` takes the same `hide_statuses` tuple as
  `feed_unread` (web passes `_hide_statuses`); a hard-coded status list was a
  latent divergence (`test_pulse_parity_honours_hide_untranscribed_off`).
  Failed checks back off on a ladder (2s/5s/15s, then the cadence, floor 60s)
  instead of drumming a fixed 2s at a dead server, and a non-OK or
  unparseable answer never becomes the baseline
  (`test_pulse_backs_off_when_the_server_is_down`). `every_minutes` is only
  honoured when finite: NaN passes `typeof === 'number'` and `setTimeout(NaN)`
  fires immediately - the once-per-round-trip storm in new clothes. A tick
  that THROWS after its fetch must still re-arm (`pulseArm` handles the
  rejection and counts it as a failure): the old `.then(pulseStart)` chain
  silently muted the pill for the session on one malformed answer
  (`test_pulse_survives_a_garbage_answer_with_no_manual_tick`). Browser
  `/api/pulse` route stubs must match `**/api/pulse**` - the client now
  appends `?hw=`. Watch item: the timing-sensitive pulse browser tests are
  now NAMED flakers (root cause found v0.93.4: the shared request
  connection, invariant 6 - re-check before blaming timing) - `test_pill_and_sidebar_pips_agree_when_it_speaks`
  failed two consecutive full-tier runs (v0.88.0) while passing in
  isolation and in every other tier run; earlier unnamed one-offs were
  almost certainly this family. v0.94.2: `test_pulse_pill_informs_without_disturbing`
  failed once (its "already here" card missing from an UNSCOPED page 1 of
  the shared tier DB), passed in isolation and on the next full run - it
  seeds into the global stream; convert it to `_scope()` when touched.
  Scheduling has ONE owner: `pulseArm()` ticks, then re-arms with
  `setTimeout(pulseArm, …)` (a NAMED callback, so the suite can shorten just
  that timer); `pulseTick` must never arm anything - when it called
  `schedulePulse` and that called the tick back, the interval never applied
  and `/api/pulse` was requested once per round trip (1,282 hits in 5s), while
  a cold page armed nothing at all and never polled. A test seam that drives a
  scheduled function directly is NOT coverage of the schedule: also assert the
  request rate and that it can fire with no manual tick.
  When the pill appears it re-reads the sidebar (`renderFeedFilter()`): that
  answer proves the pips are stale, and arrivals used to leave the pill at 45
  with every pip empty until a feed switch
  (`test_pill_and_sidebar_pips_agree_when_it_speaks`).
  Cross-device reads heal the same way in reverse: `read_at`/cursors live in
  the shared DB, so a phone's read is already truth - but an open desktop
  tab's pips are a render-time snapshot, and a DROP in unread is "nothing
  new" for the pill. `pulseTick` therefore compares the tick's per-feed
  unread vector (`p.feeds` `feed_id:unread`, already parity-enforced) to
  `pulsePipSig` and re-renders the sidebar only when it moved (the sig keeps
  idle minutes from rebuilding it). The browser test asserts BOTH the heal
  and the rate (idle ticks must not request `/api/feeds`). Limitation: with
  `ui.pulse_minutes=0` there is no heartbeat, so pips stay stale until a
  reload or feed switch; and a post read OUTSIDE RSSgate (the source site
  itself) has no signal - nothing here can know about it.
  Browser tests that assert the pill's visibility must stub `/api/pulse` (the
  tier shares one DB, so the real number is other tests' unread posts) and use
  `wait_for_function` for the hidden state - `wait_for_selector("[hidden]")`
  waits for *visible* and can never resolve.
  **A filtered stream says so (v0.94.0):** with any category chip on, an
  ended or empty stream shows `#filter-note` ("Filtered: showing only..."
  / "Nothing here matches the filter...") + `#filter-clear`, and never the
  add-feeds `#empty-hint`. Pills still count the whole feed - the note is
  what reconciles "12 unread" with an empty view.
  **Filters are shared across windows:** mode/since/feed/pcats/fcats live
  in localStorage, which an installed app window and a browser tab share.
  Each window must follow the others (`storage` listener -> redraw sidebar
  + `restart(true)`), and chip handlers read the LIVE store at click time,
  never the draw-time `sel` (v0.93.10; a stale window re-added a cleared
  "Movies" filter - `test_filter_state_stays_in_sync_across_windows`).
  **Sidebar scoping is a helper, not a click:** `pg.click(li)` can land on a
  node the debounced feed-sync just replaced, leaving the stream UNscoped and
  the probe card past page 1 of the shared tier (bit the chip, both copy-link
  and the pillagree tests; each passed in isolation, which proves nothing).
  Use `_scope(pg, fid, text)` - click until every visible card is yours and
  the text is on screen. The remaining bare `li` clicks in older tests are
  latent flakes; convert them when you touch those tests.
  `renderFeedFilter` retries `/api/feeds` ONCE (non-OK counts) because the
  heartbeat heals pips through it, and a swallowed hiccup used to leave the
  pillagree pip stale for the rest of the page's life (the tier's scheduler
  digests for real, so brief DB pressure is normal).
- Theme: `ui.theme` (auto|light|dark) is admin-editable (`cfg-theme`) and
  server-rendered into `data-theme`. Anything that differs by theme MUST be a
  CSS variable (the `--ok/--warn/--danger/--accent/--link` set) - a
  `@media (prefers-color-scheme)` rule cannot be overridden by the attribute.
  Only the `:root` OS block may use the media query.
- Status panel cells: add new items to the single `cells` list in
  `loadStatus` (reading order); it splits into two balanced rows itself.
  Manual refresh buttons use `withSpin(btn, work, dimEl)`.
- Destructive actions go in a `.danger-zone` with a plain-language note and
  a confirm().
- Feed rows are slim; per-feed settings live in the cog modal (`#cfg-modal`),
  autosaving per field. The feed filter appears past 8 feeds.
- Feed ORDER is reader-chosen (v0.87.0, drag UI v0.87.1): `feeds.sort_order`
  (additive column, backfilled from id, tiebreak `sort_order, id` in
  `db.list_feeds`) is the ONE order - admin table and viewer sidebar both
  follow `/api/feeds`. Rows carry a `\u2630` grip (`[data-act=grip]`, the
  contract test's unquoted selector form matters); POINTER events (not
  HTML5 draggable - mouse-only, untestable per-step) reorder rows live,
  and the FULL id list posts once on drop to `/api/feeds/reorder`
  (full-list semantics: partial lists are 400, never merged). A <5px
  pointer move is a click, not a drag: nothing posts. New feeds append
  (`MAX+1`). Browser test drags with a real mouse (scroll rows into view
  first - viewport coords!) and asserts click-does-nothing + reload
  persistence.

## Workflow and release checklist
1. Make the change. For patch scripts: assert every anchor exists
   (`assert old in s`) - a silent `str.replace` miss shipped fake fixes here.
2. `node --check` edited JS; `pyflakes rssgate tests` (known: in rssgate/
   only `web.refresh_all`, imported as a conftest stub seam; tests/ carries
   ~14 old unused-variable warnings - add none).
3. Hermetic tier green. For any template/CSS/JS change: browser tier green
   **twice** (a one-off failure that never repeats is a watch item; write
   it down).
4. Bump `__version__`, add the CHANGELOG entry (say what actually changed),
   commit, `git tag -a vX.Y.Z`, `git push --follow-tags`.
5. Restart the live server; confirm `/api/status` shows the version and,
   for UI changes, curl the served asset for a marker of the new code. The
   LIVE server is supervised (v0.88.0): **killing it is the whole restart** -
   `scripts/serve-loop.sh` respawns `python -m rssgate` within ~13 s. Kill
   by EXACT argv fields, never by pattern-matched pkill/grep joined into
   the chain (self-match scar), and never kill the loop during a release:
   ```
   kill $(ps -eo pid=,args= | awk '$2==".venv/bin/python" && $3=="-m" && $4=="rssgate"{print $1}')
   ```
   then wait ~15 s and verify with a curl of `/api/status` (and
   `ps -eo pid,args | grep "[r]ssgate"` showing ONE `-m rssgate` under ONE
   `serve-loop.sh`). Then **`.venv/bin/python scripts/smoke-live.py` must
   print SMOKE OK** - green tiers on fixture data shipped a reader whose
   chips never loaded (v0.94.0, 56 s endpoint on the real DB). If no respawn comes, the loop is dead:
   `sh scripts/ensure-serving.sh`. The server runs as `-m rssgate` on
   purpose: another project's `pkill -f run.py` killed us on 2026-10-21
   (filmNotes agent session, forensics in the session logs) - keep the
   module argv and never advertise `run.py` as the live command. `run.py`
   remains a compat shim for manual/dev starts; two servers can never
   collide (the loop adopts an existing listener).

Versioning: MAJOR = breaks a client/config; MINOR = new capability (endpoint,
param, admin feature, config key with default, additive column); PATCH = fix,
perf, docs, tests, polish. When unsure, cut smaller.

## Hard-won lessons
1. **Release from disk, not intent.** v0.52.0 shipped notes for a rewrite
   whose patch script died mid-chain. Grep the file and curl the served
   asset before writing the changelog.
2. **"No difference after reload" means doubt your logic first.** Assets are
   cache-busted; the v0.55.0 title span was dead because its escape clause
   fired on every 16:9 photo.
3. **Test the shape that breaks.** A span test without a photo passed while
   every real card failed. Use production-shaped fixtures (16:9 og image,
   long title, long digest).
4. **Derive probe coordinates from layout, never hand-tune them.** Share
   tests read `__lastShareGeo`; hard-coded pixels had to be re-aimed on
   every layout tweak and hid real regressions.
5. **Prove a test can fail.** Break the guarded code once (and restore it
   with a targeted edit, NOT `git checkout`, which wipes uncommitted work)
   and watch the test go red.
6. **Shared session DB = shared fate.** Browser tests that read global
   counts or another test's feed broke four times in one day. Seed with
   `_mkfeed()` and query by your own feed id.
7. **Wait for state, not time.** `wait_for_timeout(350)` and "any label is
   cfg-ok" were flaky; wait for the specific selector/condition.
8. **Read the real API shape.** `/api/status` is flat (`pending`, `errors`);
   a guessed nested `queue` object rendered pips that always showed 0.
9. **Idempotency is a feature.** A repair pass that rewrote every row on
   every run reported "232 repaired" for weeks; assert a second run is a no-op.
10. **CSS has no `//` comments.** One swallowed the next rule and hid the
    lightbox for five releases.
11. **Bursts get you banned.** Adding a 100-entry feed fetched every page
    back-to-back and TechPowerUp blocked the IP (feed included). Pacing and
    backoff are now in `net`/`db`; keep new fetch code on that path.
12. **Unchecked edits fail silently - for months.** Every CHANGELOG entry
    from v0.32 to v0.63 was lost: the release script's `str.replace`
    anchor no longer existed. `tests/test_release.py` now fails unless the
    newest CHANGELOG entry is `__version__`. Assert anchors in every edit.
13. **Same-size canary edits can run stale bytecode.** A revert that keeps
    the file size within the same second reuses the `.pyc`; clear
    `__pycache__` (or change the size) after a canary.
14. **A test seam is not coverage of the mechanism it bypasses.** The pill's
    tests all drove `window.__pulseTick()` by hand, so they stayed green while
    the scheduler that should call it was never armed at boot (no pill, ever)
    and, once a tab-return armed it, polled once per round trip - 1,282 hits
    in 5 seconds at a 60s setting. For anything time-driven, assert the
    request rate and that it can fire with no manual tick.
15. **A heredoc python block joined to the next command by a newline is not
    `&&`-guarded.** Three releases of edits here died mid-script (assert
    anchor) while the `sed`/`git commit` line after them still ran. Separate
    the invocations, or use the edit tool.
16. **Importing a test module is not running the tests.** A release step
    reported "release guard ok" from `python -c "import tests.test_release"`
    while the CHANGELOG format it guards was broken; pytest was green only
    BEFORE the changelog was written. After any release-hygiene write, run
    the guard as a test (`pytest tests/test_release.py`), not an import.
17. **`error` must mean "retrying can help."** The v0.84.0 rabbit post
    (photo blog: 16 words + 3 photos) sat `error` because it disagreed with
    digest floors - a missing STATUS, not a missing check. When a fix
    restores system behavior (the LLM came back), dormant races in tests
    that read live global state fire; freeze the state (one snapshot +
    route stub) instead of extending timeouts. Full story:
    `docs/POSTMORTEM-v0.84.0.md`.
18. **A diagnostic is production code.** Run it red on purpose before
    trusting a green (the v0.84.4 pillagree seam had a `NameError` and a
    wrong column that only ever reported "all good"). Same rule as test
    canaries, applied to the tools you write mid-hunt.
19. **A live service worker silently disables `page.route` stubs.** The SW
    makes API GETs happen INSIDE the worker, where page-level routes never
    fire - the whole pulse family failed at once when v0.90.0 landed.
    Stub via the owning CONTEXT (`_new_page` mirrors route/unroute); never
    "fix" such a failure by disabling the SW in tests - that tests an app
    the phone never runs.

20. **Fixture-sized data hides quadratic queries.** `category_list` ran one
    LIKE scan per tag: fine at 10 tags, 56 s at 3,095 tags x 6,405 posts,
    and the chip boxes stayed empty with no error anywhere. Every tier was
    green. Read paths get a production-shaped timing test
    (`tests/test_scale.py`), and a release is not done until the live smoke
    check passes against the real DB.

## Testing limitations / unverified
- 2026-12-20: the model-dropdown browser regression and two full Chromium
  tier runs passed. A synthetic screenshot was captured, but this interface
  could not display it for visual review; DOM state was checked instead
  (`retired-model`, `(saved; unavailable)`).
- Mistral compatibility was verified with `extra_body: {}` and a test prompt
  returning `OK`. A guaranteed no-reasoning mode was not verified; the
  Mistral tokenizer rejects the injected `chat_template_kwargs` in this setup.
- Articles already marked `error` by the old Mistral 400s were not mass
  re-queued. That is a separate owner decision, not part of the config fix.

## Known follow-ups (not started)
- systemd user unit for the live server.
- **No dev/prod serve switch - decided, don't re-litigate.** Werkzeug
  `app.run(threaded=True, debug=False)` + the in-process scheduler is
  deliberate at this scale (single reader, LAN, `/api/pulse` costs 2.7 ms).
  A "production mode" implies multi-worker serving, and N workers boot N
  schedulers -> double-fetching feeds (the invariant that already cost the
  TechPowerUp IP). If it is ever revisited: split the scheduler into its own
  process FIRST, then waitress with workers=1; and the mode must be the one
  the tiers actually boot, never an untested second path. Revisit triggers:
  a second machine, a second reader, or an internet-facing reverse proxy.
- Per-feed smart_block indicator in the cog modal; "Retry all failed".
- The browser tier is serial (~1 min); per-worker servers would allow xdist.
- `db.pulse` scans unread articles (no index serves `read_at IS NULL +
  status`); measured at the real size (939 rows) it is 2.7 ms median at the
  1-min cadence - noise. Revisit (partial index or lean mode) only if
  articles pass ~20k or fetch volume jumps an order of magnitude.
