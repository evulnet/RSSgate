# RSSgate

**Project page:** <https://rssgate.org/>

A self-hosted RSS feed manager with an AI-transcribed reader. Runs as a local
Python web app (default `http://127.0.0.1:8088`), fully configured from a single
YAML file. Desktop & mobile responsive, follows your OS dark-mode setting
automatically.

Two sides:

- **Viewer** (`/`) — an endless reverse-chronological scroller that *resumes
  where you left off*, with a feed-filter sidebar, per-feed unread counts and
  a New/Since date toggle. Every article is replaced by an LLM transcription
  of the linked page: important text kept, advertising and boilerplate
  stripped. When you reach the end you get **"You've seen it all!"** plus a
  friendly date picker to jump back through time.
- **Admin** (`/admin`, gear icon top-right of the viewer) — add feeds (RSS/Atom
  XML *and* bare web pages), manage categories, pick providers/models, tune
  polling and summarization, and watch your token spend.

## Quick start

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt
cp config.example.yaml config.yaml     # optional; defaults are generated
.venv/bin/python -m rssgate            # serves on http://127.0.0.1:8088

# optional, for sites behind bot checks (see "Fetching" below):
.venv/bin/pip install playwright && .venv/bin/python -m playwright install chromium
```

## Example feeds

[`examples/`](examples/) holds ready-to-add feeds with tuned settings. Each has
a `feed.json` and an `add-feed.sh` that sets it up on a running instance:

- [`huggingface-trending`](examples/huggingface-trending/) - newly trending
  Hugging Face models, digested into one line about what each model does.

## Feed types

| Type | Examples | Behavior |
|---|---|---|
| `feed` | `https://gizmodo.com/feed`, `https://feeds.arstechnica.com/arstechnica/index`, `https://feeds.npr.org/1001/rss.xml`, `https://baka.jp/feed.xml` | Parsed with `feedparser`. Conditional GET (ETag/Last-Modified) + guid dedupe. Feed-declared `<category>` tags are captured and shown as chips. |
| `page` (bare web page) | `https://lite.cnn.com/` (text-only CNN, no RSS anywhere on the page) | No structured feed: the page's article links are extracted with an LLM and treated like feed items. Skipped entirely when the page bytes haven't changed. Gets its own, longer poll timer. |
| `auto` | any URL | Probed once; result stored. |

## Post images (locally cached)

Cards show a hero thumbnail when one exists — **click any image for a
full-size lightbox** (served from the local cache, never re-downloaded).
The puller rejects avatars, author/comment user-pics, emojis, sprites,
logos and square-small images by inspecting the tag, its alt text, and
ancestor context; `POST /api/images/backfill {"force": true}` re-runs
extraction over already-enriched articles. RSSgate takes it from what the
feed *already declares* (media:thumbnail / og:image / image enclosures —
free) or, for raw & digested articles, from the page HTML it was fetching
anyway — **zero extra LLM tokens**. Every image is downloaded once, sniffed
for real image bytes (magic bytes, ≤5 MB), stored under
`<data_dir>/images/<sha256-of-URL>.<ext>` and served from our own
`GET /image/<name>` route (hash-named files only — no SSRF, no traversal,
immutable cache headers). On startup RSSgate runs one **backfill pass**
over your existing library (declared URLs are free; at most 40 pages are
re-fetched), and `POST /api/images/backfill` re-triggers it anytime.

## Token efficiency (the point of the design)

- An article is summarized **exactly once**; guid-dedupe means existing
  articles are never re-processed.
- Before any summarization, the article text is extracted and hashed. If an
  identical digest already exists (`body_hash` cache) it is reused — **zero
  tokens**.
- Bare pages are fetched with conditional GET and content-hash comparison; the
  discovery LLM call is skipped when the page is unchanged.
- `summarizer.max_input_chars` caps prompt size.
- Token usage per call is logged; the admin panel shows today / month / all-time,
  plus an LLM performance panel: digest queue depth & peak high-water mark,
  avg/min/max seconds per article, estimated drain time, cache-hit count
  (digests reused for zero tokens) and failed-digest counter. Stats auto-refresh
  every 15 s.
- **Work queue** (admin): live view of what the LLM is digesting right now,
  what it processed recently (status, finish time, wall-clock duration, tokens
  in/out) and how deep the backlog is. `GET /api/workqueue`. Items stuck in
  `processing` (e.g. after a crash) are auto-requeued after 15 minutes.
- **Parallel digesting**: `summarizer.concurrency` (default 2) runs that many
  digest workers in parallel. Reasoning-model endpoints spend most of their
  latency on hidden thinking tokens, so parallelism beats waiting.

## LLM providers

`llm.provider` in `config.yaml` (or the admin panel):

| provider | base_url | notes |
|---|---|---|
| `local` | e.g. `http://10.1.13.99:8000/v1` | Any OpenAI-compatible server. If it serves exactly **one model**, it is auto-selected; otherwise pick one in the admin panel. |
| `openai` | `https://api.openai.com/v1` | needs `api_key` |
| `openrouter` | `https://openrouter.ai/api/v1` | needs `api_key` |
| `anthropic` | – (Messages API) | needs `api_key` |

`llm.api_key` supports `env:VARNAME` so secrets can stay out of the file.
The key is never echoed to the browser (the API returns `***`).

### Tuning thinking tokens (local reasoning servers)

Digesting is extractive work — it does not benefit from chain-of-thought, and
thinking tokens dominate both cost and latency. For `provider: local`, RSSgate
by default sends `chat_template_kwargs: {enable_thinking: false}` with every
chat request (vLLM/SGLang-style servers), which on our hardware cut a gizmodo
digest from **51.8 s / 3,127 output tokens to 7.4 s / 405** with equal quality.
Set `llm.extra_body: {}` if your server rejects the parameter. The admin's
**Extra request body JSON** field accepts `{}` and the config API replaces this
free-form object as a whole, so it really clears the default. Mistral
tokenizers commonly reject `chat_template_kwargs`; omitting it makes the
request compatible, but this is not a separate Mistral reasoning switch.
Per-purpose
model overrides (`llm.model_summarize`, `llm.model_discover`) let a cheap
instruct model do the digesting while a reasoning model handles bare-page
discovery, when you have more than one model available.

## iPhone home-screen app (first-class)

RSSgate is designed to live on your phone's home screen. In Safari, open
your instance and use **Share &#8594; Add to Home Screen** — the app icon,
standalone chrome, pull-to-refresh and the top loading rail are all built
for this mode. What standalone gives you out of the box on plain HTTP:

- **Article taps open in Safari.** Links are cross-origin `target=_blank`,
  which iOS hands to Safari; RSSgate stays suspended with your scroll
  position intact for the swipe back.
- **Pull-to-refresh** works as a gesture (drag affordance on the pill,
  work indication on the top rail), as does the header refresh button.

**Serve it over a VPN (Tailscale Serve / WireGuard + TLS) and it levels
up.** iOS only exposes the powerful APIs in secure contexts, so an HTTPS
URL (Tailscale Serve's certificate, or any TLS you trust on the device)
unlocks:

- **Native share sheet for snapshots** — tap the snapshot button and the
  digest image goes straight to AirDrop, Messages, Notes, or any app,
  rendered at full share width with the source QR.
  Two buttons per post: **tall** (photo across the top, phone-friendly)
  and **wide** (magazine layout, photo and QR float in the text).
- **Clipboard writes** — the snapshot lands on the clipboard instead of
  the Files-app download fallback.
- **Offline reading** — a service worker keeps the app shell, the last
  API answers and the photos you've seen, so the stream still opens with no
  signal. Read marks taken offline queue in the browser and sync when the
  server answers again. An **offline** / **N pending** badge shows while
  marks are waiting. (Service workers need HTTPS; on plain `http://` this
  layer silently stays off.)

Over your tailnet this is zero-configuration: `tailscale serve --bg 8088`
and browse `https://<machine>.<tailnet>.ts.net`. Same machine, same
process, no port forwarding, no public exposure — and Serve talks to RSSgate
over loopback, so the default `127.0.0.1` bind needs no change.

## Desktop app (Chrome, Edge, Brave) and Safari on macOS

The same install-as-app idea works on a computer, and it is worth doing: the
reader opens in its own window with its own icon and taskbar entry, no address
bar, and links to articles open in your normal browser.

- **Chrome / Edge / Brave:** open your instance, then the address bar's
  **Install app** icon (Edge calls it **Apps &#8594; Install this site as an
  app**), or the menu &#8594; **Install / Save and launch**.
- **Safari on macOS:** **File &#8594; Add to Dock** (Safari 17 or newer). It
  opens as a standalone window the same way.

An installed window is a separate "tab" as far as the browser is concerned, so
RSSgate remembers your scroll position per window, and pull-to-refresh and the
loading rail behave exactly as on the phone. Over HTTPS (Tailscale Serve) the
share buttons hand the digest image to your system share target too.

One quirk worth knowing: an installed window can report **its own** dark-mode
state instead of your system's, so "follow the browser" may not match the rest
of your desktop. **Admin &#8594; Display &amp; sharing &#8594; Colour scheme**
pins it to always light or always dark for every page and every device; leave
it on **auto** to follow the browser.

## Reader UI: sidebar, New/Since modes

The sidebar is an independently scrollable column with three filter boxes:
**Feed Categories** (labels you assigned to feeds), **Feeds by Name**
(per-feed view with live unread counts that tick down as you read), and
**Post Categories** (tags the articles themselves carry). Boxes combine:
multiple chips within a box OR, different boxes AND.

The sidebar's feed order is yours: drag the **☰** grip on a row in
**Admin → Feeds** and both the admin table and the reader follow it. The
top bar's **✓** marks everything in the current scope (one feed, or all)
as read after a confirm that quotes the count. Posts that are mostly
photos (a photo blog entry with a caption) are published as-is with their
images and cost no tokens.

Every card ends with a **"Read the full article at <feed> ↗"** link to the
original page.

The viewer has a left sidebar (a slide-out drawer under 800 px):

- **Feeds list** — click a feed to filter the stream to it; “All feeds” to
  clear. Selection persists in the browser (localStorage), as do the mode and
  date. Resume-position saving only applies to the unfiltered New view.
- **Categories (multi-select)** — chips above the feed list, defaulting to
  “All”. Click any number of categories to OR them together (combined with
  the feed filter and New/Since modes); chip counts show matching articles.
  Selection persists in localStorage and the drawer stays open for
  multi-tapping on mobile. A chip matches a post’s **own tags**, or a label
  **you assigned to its feed** in the admin panel (that labels the whole
  feed). Feed-declared tags stay cosmetic: a news site’s 40-tag soup never
  drags untagged posts into every category view — untagged posts live under
  “All”. Matching is exact tag membership, never fuzzy substrings.
- **New / Since toggle** — *New* starts at the newest article and pages
  through your reading; *Since* puts a floor under the stream: it shows
  everything from your chosen date onward and politely stops there
  (“That’s everything since 2026-09-25”). Preset chips (24h / 7d / 30d /
  90d) make the common cases one tap; the “Jump to date” picker on the end
  banner simply switches into Since mode — one mental model.
- **Stream order** (admin → *Polling & summarizer → Article order*):
  *Newest first* is the classic reverse-chronological scroller; *Oldest
  first* turns the reader into a chronological catch-up list — you boot at
  your saved position and read forward to now, and “new” always appears at
  the end of the list. Keyset pagination is direction-aware; default is
  newest.

## Categories

Categories appear as chips on each article card, in three flavors:

- **Post categories** (solid chips, hover: “post categories”) — the category
  tags the *entry itself* carries in the feed XML, stored per article
  (`articles.categories`) at fetch time. Shown first when present.
- **Feed categories** (same chips, hover: “feed categories”) — the feed-declared
  union (`<category>`/`itunes:category`/`dc:subject` at channel level, else the
  union over recent entries). Used as fallback for articles that carry no tags
  of their own, and for bare-page items (which never have tags).
- **Your categories** (filled accent chips) — user-assigned per feed, managed
  entirely from the admin panel: assign per feed, and globally **create /
  rename / remove**. The reader's category chips filter on post tags and
  your feed labels (whole feed); the feed-declared union only decorates
  untagged cards.

## Feed discovery when the URL isn't a feed

In the admin panel you can paste *any* URL (a homepage, a newsroom page).
Clicking **Add feed** first probes it (`POST /api/feeds/probe`, no LLM):

1. URL itself parses as RSS/Atom → added directly.
2. Not a feed → the HTML is sniffed for `<link rel="alternate">` declarations
   (trusted), feed-ish links (`/rss`, `/feed.xml`, anchors labeled "RSS"),
   hosts named `feeds.`/`rss.` (subdomain heuristic — finds Ars Technica's
   real feeds from its info page), and finally well-known paths
   (`/feed`, `/rss.xml`, `/feed.xml`, `/atom.xml`). **Every heuristic
   candidate is verified by fetching it and parsing as XML** before being
   offered — so when RSSgate says "found a feed", it is one.
3. Nothing found → you're asked to confirm adding the URL as a **bare page**
   (LLM article discovery), or cancel. A bare page is never added silently.

## Fetching: pacing, blocks and bot checks

Every request to a feed, article or image host goes through one place
(`rssgate/net.py`):

- **Pacing.** Requests to one site are spaced `fetch.per_host_interval`
  seconds apart (default 3), across all threads.
- **Blocks.** A 403/429 pauses that *feed* for `fetch.block_backoff_minutes`
  (60), doubling on repeat up to 24 h. Its posts wait in the queue instead of
  failing. A successful fetch, or **Resume now** in the feed's settings, clears it.
- **Bot checks.** RSSgate deliberately presents itself as a browser so that
  public pages behind Cloudflare-style checks still load. The ladder, each
  step only if the previous one is still challenged:
  1. a browser-like User-Agent plus a per-site cookie jar (Cloudflare's
     `__cf_bm` cookie is echoed back, as a browser would);
  2. after `fetch.challenge_retry_seconds` (20; 0 disables) one retry with a
     full set of browser headers. If that retry fails on a site, it is skipped
     there for an hour;
  3. `fetch.browser_fallback` (on by default): the page is opened in headless
     Chromium with a persistent per-site profile (`fetch.browser_profile_dir`),
     automation markers hidden, cookie/consent walls dismissed by rules, and,
     when `fetch.llm_rescue` is on, up to `fetch.rescue_max_steps` steps where
     the model may only click a button text that exists on the page, wait, or
     give up. It can never type or submit anything. At most one browser launch
     per site every 10 minutes. Chromium keeps its own sandbox on, and it
     fetches the page and its scripts only: images, video and fonts are never
     downloaded.

  Step 3 needs Playwright and a Chromium build (the optional install line in
  Quick start); without them it is skipped and a warning is logged once.
  When every step fails, the post is shown from the feed's own text, labelled
  **feed excerpt**, and the page is retried later (after 6 h, 24 h, 72 h).
  After three checks in a row a feed (Auto or page-only) stops requesting pages and probes
  once a day. Feeds that keep hitting checks get a **browser-check site**
  badge in the admin panel. Some checks (TechPowerUp's fingerprint firewall)
  still don't pass.

The bot-check keys are set in `config.yaml` only; the admin panel edits the
User-Agent, pacing and backoff.

## Raw mode (per feed, zero LLM tokens)

Some feeds don't need an AI digest — a plain blog or a text-only site is
already clean reading. Uncheck **LLM** for a feed in the admin panel (or
`{"summarize": false}` to `PUT /api/feeds/<id>`) and RSSgate still does
everything that matters for free: fetches the page, strips ads/chrome with the
extractor, dedupes by content hash, and shows the cleaned text in the reader
with a dashed `raw` chip. Re-checking the box re-queues that feed's raw items
for proper digesting. Sponsored-filter behavior applies in both modes.

## Maintenance (retention & cache hygiene)

Admin panel → **Maintenance**:

- **Keep articles for** — *forever* (default) or 1/3/6/12/24 months. Older
  articles (any status) are deleted along with their image references.
- **Image cache cap** — unlimited by default. When set, each maintenance
  pass trims `<data_dir>/images` down to N MB: **orphans are pruned
  first** (nothing references them), and only if still over budget does
  it delete **oldest files first, referenced ones included**. An article
  whose cached image was trimmed renders without it at first — but heroes
  revive lazily: when a trimmed hero is requested again and its declared
  source URL was recorded, `/image` refetches it (the filename is the
  URL's sha256, so revival can never serve the wrong bytes) and the file
  re-enters the cache. Gallery-only images, whose URLs are not stored
  per-file, stay gone until re-digestion. The Status
  panel shows the live cache size, and the maintenance report records
  how many files/MB each trim freed.
- **Max images per article** — 1-8 (default 4: hero + 3 gallery).
- Orphaned cache files (no article references them) are always pruned.
- The startup **image backfill** also enriches older articles that were
  stored before galleries existed (hero-only rows get revisited).

Maintenance runs once at startup and every 6 hours, or on demand from the
panel / `POST /api/maintenance/run`. Reports show in the panel.

## Sponsored content filter (per feed)

Off by default. Tick **Ad filter** on a feed in the admin panel (or send
`{"hide_sponsored": true}` to `PUT /api/feeds/<id>`) and sponsored/sale posts
never enter your reader — and never reach the LLM either:

1. **Free pre-filter**: at digest time the item's title/link is checked against
   heuristics (`sponsored`, `now up to N% off`, `deal of the day`, `prime day`,
   `/sponsored/` URL paths…). Matches are marked `hidden` before the page is
   even fetched — zero tokens.
2. **Zero-cost second pass**: if the digest text itself starts by calling the
   piece a sponsored/promotional post, the article is hidden too (the digest is
   kept in the DB for audit).

Hidden articles are excluded from the viewer and stats; un-ticking the flag
brings them back: posts that were already digested return straight away (no
new LLM call), the rest re-enter the queue. Posts hidden by a category block
stay hidden. Detection is intentionally conservative — it errs toward
*showing* articles.

## Endless reader, resume & read state

The stream **always opens at the newest article** — "caught up" means what you
see. Three layers of state:

- **Continue reading** — your deepest scroll position `(ts, id)` is stored
  server-side (`POST /api/position` via `sendBeacon`). When it's older than
  the newest article, a "⤓ Continue reading from <date>" button appears to
  drop you back where you left off (`GET /api/resume` exposes it; `?fresh=1`
  on `/api/articles` is the at-newest opt-out of the resume bound).
- **Per-feed read cursors** (`feeds.last_read_ts`) — each read beacon sends
  `reads: {feed_id: newest_passed_card_ts}`, so every feed's cursor advances
  at the exact card you passed, in filtered *and* mixed views. The sidebar
  shows an unread pill per feed; unpassed cards carry a blue dot + accent
  bar and calm down once read.
- **Client prefs** — mode (New/Since), since-date and feed filter live in
  localStorage; view preferences, not read state.

Since mode floors the stream at `GET /api/articles?since_ts=…`; the date
picker on the end banner simply switches into Since mode.

## Development & tests

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m playwright install chromium   # browser tier + bot-check rung
.venv/bin/python -m pytest        # hermetic tier: no network, seconds
.venv/bin/python -m pytest -m ui  # real-browser tier, ~1 min
```

See [docs/API.md](docs/API.md) for the HTTP surface,
[AGENTS.md](AGENTS.md) for an agent-oriented map of the codebase, and
[CHANGELOG.md](CHANGELOG.md) for release history and the versioning policy
(major/minor/patch criteria — bump `rssgate.__version__` and tag every
release). The single source of truth for the current version is
`rssgate.__version__` / the `vX.Y.Z` git tags — the README deliberately
does not hardcode it.

## Security note

RSSgate has **no authentication**, so it binds `127.0.0.1` by default and
should stay that way. Reach it from your phone or another machine over a VPN —
`tailscale serve --bg 8088` publishes the loopback port over your tailnet with
TLS, which is also what unlocks the iOS share sheet and clipboard writes.
Changing `server.host` to `0.0.0.0` puts the app on every network the machine
is attached to, and the admin panel (and the LLM spend behind it) is then open
to anyone who can reach the port; if you must, put an authenticating reverse
proxy in front of it first.

## License

MIT — see [LICENSE](LICENSE).
