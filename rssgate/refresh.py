"""Refresh feeds/pages and summarize. All LLM work is guarded by change detection."""
from __future__ import annotations

import hashlib
import logging
import re
import time

from . import db
from . import imgstore
from .config import LENGTH_TARGETS
from .extract import extract_article_text, extract_images, page_title
from .fetcher import fetch_feed, fetch_page, discover_page_articles, probe
from .llm import LLMError

log = logging.getLogger("rssgate.refresh")

LENGTH_TARGETS = LENGTH_TARGETS  # re-export for tests

SPONSORED_TITLE_RE = re.compile(
    r"\b(sponsored|promo\b|promotional|paid partnership|in partnership with"
    r"|partner content|gift guide|deal of the day|deal alert|daily ?deals?"
    r"|now (up to )?\d+% ?off|up to \d+% off|prime day|black friday"
    r"|cyber monday|save \d+%|on sale|discount code|best deal)\b", re.I)
SPONSORED_LINK_RE = re.compile(r"/(sponsored|deals?|partner-?content)/", re.I)
SPONSORED_DIGEST_RE = re.compile(
    r"(sponsored (promotional )?(piece|post|article|content)|"
    r"promotional piece|paid partnership|this (article|post) is sponsored)", re.I)


def is_sponsored(title: str, link: str) -> bool:
    """Deterministic, free pre-filter: obvious sponsored/sale posts by title or URL."""
    return bool(SPONSORED_TITLE_RE.search(title or "")
                or SPONSORED_LINK_RE.search(link or ""))


SMART_BLOCK_RE = re.compile(
    r"^(partners?( |-)?content|partners?|sponsored( content)?|branded"
    r" content|promoted( content)?|paid content|advertorial(s)?)$", re.I)


def smart_category_block(conn, feed, declared: list[str]) -> int:
    """Smart default: feeds that DECLARE ad categories (Gizmodo's
    'Partners') get them pre-blocked on first ingest - zero tokens, visible
    in the gear census, and permanently user-owned once the admin touches
    the block list (explicit edits set smart_block=2 = user-owned).

    smart_block: 0 = untouched (auto may seed), 1 = seeded by smart default,
    2 = user took ownership (never auto-manage again, even when empty)."""
    if feed["category_block"] or feed["smart_block"] != 0:
        return 0
    hits = [c.strip() for c in declared if SMART_BLOCK_RE.match(c.strip())]
    if not hits:
        return 0
    db.update_feed(conn, feed["id"], category_block=",".join(hits),
                   smart_block=1)
    from .db import _cat_sql
    n = 0
    for h in hits:
        n += conn.execute(
            "UPDATE articles SET status='hidden' WHERE feed_id=?"
            " AND status IN ('pending','ready') AND " + _cat_sql("categories"),
            (feed["id"], h)).rowcount
    conn.commit()
    if n:
        log.info("smart category block %s on feed %s: %d hidden",
                 hits, feed["id"], n)
    return n


def _purpose_model(cfg, key: str) -> str:
    return (cfg.get("llm", {}).get(key) or "").strip()


def _backoff_minutes(cfg) -> float:
    try:
        return max(1.0, float(cfg.get("fetch", {}).get("block_backoff_minutes", 60)))
    except (TypeError, ValueError):
        return 60.0


def refresh_feed(conn, feed, cfg, llm=None) -> str:
    """Fetch one feed/page. Returns a status string. Never summarizes here;
    new articles are queued as 'pending' for the summarizer."""
    url, feed_id = feed["url"], feed["id"]
    ftype = feed["type"]
    if ftype == "auto":
        ftype = probe(url)
        db.update_feed(conn, feed_id, type=ftype)

    if ftype == "feed":
        res = fetch_feed(url, feed["etag"], feed["last_modified"])
        if not res["ok"] and res.get("challenge"):
            db.feed_challenge(conn, feed_id)
            status = ("browser check blocks this site (Cloudflare-style) -"
                      " try Content source: Feed text only")
            db.update_feed(conn, feed_id, last_fetched_at=db.now_iso(),
                           last_status=status)
            return status
        if not res["ok"] and res.get("status") in (403, 429):
            until = db.feed_block(conn, feed_id, _backoff_minutes(cfg))
            status = (f"blocked by site (HTTP {res['status']}),"
                      f" paused until {until}")
            db.update_feed(conn, feed_id, last_fetched_at=db.now_iso(),
                           last_status=status)
            return status
        if res["ok"] and feed["backoff_level"]:
            db.feed_unblock(conn, feed_id)        # site talks to us again
        if not res["ok"]:
            status = f"error: {res.get('error', res.get('status'))}"
            db.update_feed(conn, feed_id, last_fetched_at=db.now_iso(), last_status=status)
            return status
        if res.get("not_modified"):
            db.update_feed(conn, feed_id, last_fetched_at=db.now_iso(),
                           last_status="not modified")
            return "not modified"
        meta = res["meta"]
        smart_category_block(conn, feed, meta["categories"])
        db.update_feed(conn, feed_id,
                       title=meta["title"] or feed["title"],
                       description=meta["description"] or feed["description"],
                       auto_categories=",".join(meta["categories"]),
                       etag=res.get("etag"), last_modified=res.get("last_modified"),
                       content_hash=res["fingerprint"],
                       last_fetched_at=db.now_iso(), last_status="ok")
        added = 0
        for e in res["entries"]:
            if db.upsert_article(conn, feed_id, e["guid"], e["link"], e["title"],
                                 e["published_at"], e.get("categories"),
                                 e.get("image"), feed_text=e.get("excerpt")):
                added += 1
        if "category_block" in feed.keys() and feed["category_block"]:
            hidden = db.hide_blocked_categories(conn, feed_id)
            if hidden:
                log.info("feed %s: %d hidden by category filter", url, hidden)
        if "sync_deletes" in feed.keys() and feed["sync_deletes"] and res["entries"]:
            files = db.feed_files(conn, feed_id)
            gone = db.prune_vanished(conn, feed_id,
                                    {e["guid"] for e in res["entries"]})
            if gone:
                db.release_files(conn, files)
                log.info("feed %s: %d vanished entries pruned", url, gone)
        log.info("feed %s: %d new articles", url, added)
        return f"ok ({added} new)"

    # bare page: skip everything unless the page content actually changed
    res = fetch_page(url, feed["etag"], feed["last_modified"])
    if not res["ok"] and res.get("challenge"):
        db.feed_challenge(conn, feed_id)
        status = "browser check blocks this site (Cloudflare-style)"
        db.update_feed(conn, feed_id, last_fetched_at=db.now_iso(), last_status=status)
        return status
    if not res["ok"] and res.get("status") in (403, 429):
        until = db.feed_block(conn, feed_id, _backoff_minutes(cfg))
        status = f"blocked by site (HTTP {res['status']}), paused until {until}"
        db.update_feed(conn, feed_id, last_fetched_at=db.now_iso(), last_status=status)
        return status
    if res["ok"] and feed["backoff_level"]:
        db.feed_unblock(conn, feed_id)
    if not res["ok"]:
        status = f"error: {res.get('error', res.get('status'))}"
        db.update_feed(conn, feed_id, last_fetched_at=db.now_iso(), last_status=status)
        return status
    if res.get("not_modified") or res["fingerprint"] == feed["content_hash"]:
        db.update_feed(conn, feed_id, last_fetched_at=db.now_iso(),
                       last_status="not modified")
        return "not modified"
    if llm is None:
        return "error: LLM required for bare pages"
    # LLM outage (training windows): HOLD, exactly like the digest queue.
    # Never publish the unfiltered link fallback and never store the new
    # fingerprint - then the next poll after the outage discovers for real.
    # (Before v0.93.5 an outage added up to 15 raw nav links as articles,
    # recorded the hash so the page was never re-read, and with
    # sync_deletes pruned real posts missing from that junk list.)
    held = "waiting: AI offline (page re-read when it is back)"
    if not llm_may_try(conn):
        db.update_feed(conn, feed_id, last_fetched_at=db.now_iso(),
                       last_status=held)
        return held
    disc_started = time.perf_counter()
    disc = discover_page_articles(res["html"], url, llm,
                                  model=_purpose_model(cfg, "model_discover"))
    disc_ms = int((time.perf_counter() - disc_started) * 1000)
    if disc.get("error") is not None and llm_unavailable(disc["error"]):
        mark_llm_down(conn, f"{type(disc['error']).__name__}: {disc['error']}")
        db.update_feed(conn, feed_id, last_fetched_at=db.now_iso(),
                       last_status=held)
        return held
    if disc.get("answered"):
        mark_llm_up(conn)             # the model answered: outage over
    db.log_usage(conn, llm.provider, llm.model or "auto",
                 disc["usage"]["prompt_tokens"], disc["usage"]["completion_tokens"],
                 duration_ms=disc_ms, purpose="discovery")
    added = 0
    for item in disc["items"]:
        if db.upsert_article(conn, feed_id, item["link"], item["link"],
                             item.get("title", ""), None):
            added += 1
    if "sync_deletes" in feed.keys() and feed["sync_deletes"] and disc["items"]:
        files = db.feed_files(conn, feed_id)
        gone = db.prune_vanished(conn, feed_id,
                                 {i["link"] for i in disc["items"]}, key="link")
        if gone:
            db.release_files(conn, files)
            log.info("page %s: %d vanished entries pruned", url, gone)
    db.update_feed(conn, feed_id,
                   title=page_title(res["html"]) or feed["title"],
                   etag=res.get("etag"), last_modified=res.get("last_modified"),
                   content_hash=res["fingerprint"],
                   last_fetched_at=db.now_iso(), last_status="ok")
    log.info("page %s: %d new articles", url, added)
    return f"ok ({added} new)"


def refresh_all(conn, cfg, llm=None) -> list[str]:
    results = []
    for feed in db.list_feeds(conn):
        if feed["enabled"] and not db.feed_paused(feed):
            try:                 # one broken feed must not end the sweep
                results.append(f"{feed['url']}: {refresh_feed(conn, feed, cfg, llm)}")
            except Exception:  # noqa: BLE001
                log.exception("refresh of feed %s failed", feed["id"])
    return results


# Length directives control LENGTH only; WHAT to include belongs to the
# prompt (global or the feed's custom one). The old terse text also said
# "stating only what happened", which beat a feed prompt asking for model
# capabilities and produced "X emerged as a trending release".
DIGEST_DIRECTIVES = {
    "terse": " LENGTH: the digest must be ONE sentence of at most 20 words."
             " Spend those words on the content the instructions above ask"
             " for, not on the fact that the item was published.",
    "normal": " OVERRIDE: write a digest of about 150 words.",
    "detailed": " OVERRIDE: write a thorough digest of 300-500 words with"
                " concrete facts, numbers and named entities.",
}


TRANSIENT_RE = re.compile(
    r"(429|rate.?limit|timeout|timed out|connection|reset by peer|"
    r"temporar|try again|502|503|504|overloaded)", re.I)


def fail(conn, cfg, article_id: int, why: str,
         transient: bool | None = None) -> str:
    """Record a transcription failure. Counts attempts; TRANSIENT failures
    (429s, timeouts, 5xx, connection resets) go back to 'pending' for an
    automatic retry on the next tick - the 30s scheduler tick is the back-
    off - until summarizer.max_retries is exhausted, then 'error'.
    The reason is always stored (shown in admin Failures). Returns the
    resulting status."""
    conn.execute("UPDATE articles SET attempts=attempts+1 WHERE id=?",
                 (article_id,))
    attempts = conn.execute("SELECT attempts FROM articles WHERE id=?",
                            (article_id,)).fetchone()["attempts"]
    max_retries = int(cfg.get("summarizer", {}).get("max_retries", 2))
    if transient is None:
        transient = bool(TRANSIENT_RE.search(str(why)))
    retry = transient and attempts <= max_retries
    status = "pending" if retry else "error"
    db.set_article(conn, article_id, status=status,
                   error_msg=(f"{str(why)[:400]} [attempt {attempts}"
                              f"{', retrying' if retry else ''}]"))
    return status


# ---- LLM backend outage: hold the queue instead of failing it -------------
ARTICLE_REJECT_STATUSES = (400, 413, 422)   # the request itself was bad


def llm_unavailable(exc) -> bool:
    """The LLM BACKEND can't serve (down, restarting, route/model missing
    mid-maintenance, auth broken, overloaded) - as opposed to rejecting THIS
    request. Backend errors say nothing about the article, so they hold the
    queue instead of counting against it. Only 400/413/422 fail an article.
    (A 404 from /v1/models during backend maintenance caused 46 failures.)"""
    import requests
    if isinstance(exc, (requests.ConnectionError, requests.Timeout)):
        return True
    if not isinstance(exc, LLMError):
        return False
    m = re.search(r"\((\d{3})\)", str(exc))
    return not (m and int(m.group(1)) in ARTICLE_REJECT_STATUSES)


def llm_down_state(conn) -> dict:
    return {"since": db.get_state(conn, "llm_down_since", ""),
            "reason": db.get_state(conn, "llm_down_reason", ""),
            "next_try": db.get_state(conn, "llm_next_try", "")}


def mark_llm_down(conn, why: str) -> None:
    """Record an outage and schedule the next probe (15s doubling, max 5m)."""
    import datetime
    n = int(db.get_state(conn, "llm_down_count", "0") or 0) + 1
    if not db.get_state(conn, "llm_down_since", ""):
        db.set_state(conn, "llm_down_since", db.now_iso())
        log.warning("LLM backend unavailable, holding the queue: %s", why)
    wait = min(300, 15 * 2 ** (n - 1))
    nxt = (datetime.datetime.now(datetime.timezone.utc)
           + datetime.timedelta(seconds=wait)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.set_state(conn, "llm_down_count", str(n))
    db.set_state(conn, "llm_down_reason", str(why)[:300])
    db.set_state(conn, "llm_next_try", nxt)


def mark_llm_up(conn) -> None:
    if db.get_state(conn, "llm_down_since", ""):
        log.warning("LLM backend is back; resuming the queue")
    for k in ("llm_down_since", "llm_down_reason", "llm_next_try",
              "llm_down_count"):
        db.set_state(conn, k, "")


def llm_may_try(conn) -> bool:
    nxt = db.get_state(conn, "llm_next_try", "")
    return not nxt or nxt <= db.now_iso()


# Bot-check / interstitial detection lives in net (the ladder escalates on
# it too); refresh keeps the name for its pre-LLM gates.
from .net import looks_like_botcheck

# The model telling us the input was not an article - never publish/cache it.
REFUSAL_RE = re.compile(
    r"(does not contain (a |an |any )?(news |actual |substantive )?"
    r"(article|news|information)|cannot be summari[sz]ed|no (factual )?digest "
    r"(can|could) be (generated|produced)|(bot|security) (check|verification)"
    r" (notice|page|message|prompt)|was not successfully retrieved"
    r"|cannot (produce|write|generate|offer|provide) (a |an |the )?"
    r"(faithful |accurate |useful |meaningful |reliable )?(digest|summary)"
    r"|no (summary|digest) can be (produced|generated|written)"
    r"|contains no (article|news|actual|real|substantive|usable) content"
    r"|consists entirely of)", re.I)


ARCHIVE_NOTICE_RE = re.compile(
    r"(this is a .*archive page|how the site appeared|snapshot date"
    r"|most current version .*available|to view an earlier snapshot"
    r"|archive (page|notice|snapshot))", re.I)


def is_refusal(digest: str) -> bool:
    """A refusal LEADS with it; a real digest may end with a caveat like
    "...therefore cannot be summarized" and must not be thrown away."""
    d = digest or ""
    return len(d) < 1500 and bool(REFUSAL_RE.search(d[:300]))


def is_boilerplate(text: str) -> bool:
    """A page that extracts long but says nothing: Techmeme item pages are
    walls of "Reporter / Source :" label lines plus nav, and every item
    link is an ARCHIVE snapshot whose own ~250-char notice was enough to
    clear the 120-char floor and reach the LLM (which correctly refused -
    twice, in two phrasings, once shipping). Strip label lines (anything
    ending in ':'), markdown headings and archive/snapshot notices; if what
    remains cannot fill a paragraph, there is no article here and the LLM
    must not be asked (zero tokens)."""
    body = [ln for ln in (text or "").splitlines()
            if len(ln.strip()) > 2 and not ln.strip().endswith(":")
            and not ln.strip().startswith("#")
            and not ARCHIVE_NOTICE_RE.search(ln)]
    return sum(len(ln) for ln in body) < 120


def system_prompt(cfg, feed=None) -> str:
    """Global prompt, or the feed's CUSTOM one when set (optional override;
    {length} works in both). The per-feed digest-length directive is always
    appended so the select keeps authority even over custom prompts."""
    summ = cfg["summarizer"]
    target = LENGTH_TARGETS.get(summ.get("length", "medium"), "200-300 words")
    custom = ""
    if feed is not None and "system_prompt" in feed.keys():
        custom = (feed["system_prompt"] or "").strip()
    base = (custom or summ["system_prompt"]).replace("{length}", target)
    dl = feed["digest_length"] if (feed is not None
                                   and "digest_length" in feed.keys()) else "default"
    return base + DIGEST_DIRECTIVES.get(dl, "")


def _cache_image(conn, art, page_html: str):
    """Cache an article's images: page-extracted candidates first (og:image
    + plausible content imgs, avatar-filtered); the feed-declared URL is only
    a fallback when the page yields nothing (feeds can declare site icons).
    Writes image (hero), image_url and images (comma list; a trailing '-'
    entry marks 'page tried, single image only'). Returns the stored name
    list or None. Never raises."""
    try:
        decl = art["image_url"] if "image_url" in art.keys() else None
        urls = extract_images(page_html or "", art["link"])[:imgstore.per_post()]
        if not urls and decl:
            urls = [decl]
        if not urls:
            return None
        pairs = [(u, n) for u in urls if (n := imgstore.store(u))]
        if not pairs:
            return None
        # hero/gallery dedupe: one rule set, shared with maintenance
        url_of = {n: u for u, n in pairs}
        kept, orphan_extra = imgstore.dedupe([n for _, n in pairs])
        keep = [(url_of[n], n) for n in kept]
        urls = [u for u, _ in keep]
        names = [n for _, n in keep]
        old = set()
        if art["image"]:
            old.add(art["image"])
        for n in (art["images"] or "").split(","):
            if n and n != "-":
                old.add(n)
        db.set_article(conn, art["id"], image=names[0], image_url=urls[0],
                       images=",".join(names))
        db.release_files(conn, (old - set(names))
                           | set(orphan_extra))  # reclaim
        return names
    except Exception:  # noqa: BLE001 - images are decorative
        return None


def backfill_images(conn, cfg, limit: int = 150, page_fetches: int = 40,
                    force: bool = False) -> int:
    """Zero-token catch-up/enrichment for stored articles.

    Non-force: declared heroes are re-saved for free; articles WITHOUT
    declared metadata get their page fetched (budgeted) for og/content
    images; tried pages are marked so the budget always advances.
    Force: page-extract everything, repairing poisoned image_url values
    (e.g. avatars saved as heroes by pre-v1.9 backfills)."""
    from . import net
    imgstore.set_per_post(cfg.get("maintenance", {}).get("images_per_post", 4))
    cond = "status IN ('ready','error')" if force else (
        "status IN ('ready','error')"
        " AND (image IS NULL OR COALESCE(images,'') IN ('','-')"
        "      OR images NOT LIKE '%,%')")          # singles w/o marker retry
    rows = conn.execute(
        f"SELECT * FROM articles WHERE {cond}"
        " ORDER BY COALESCE(published_at, fetched_at) DESC, id DESC LIMIT ?",
        (limit,)).fetchall()
    stored = fetched = 0
    for art in rows:
        imgs = art["images"] or ""
        decl = art["image_url"] or None
        if not force:
            if imgs == "-" or imgs.endswith(",-"):
                continue                      # done, nothing more available
            if decl:
                if art["image"] or "," in imgs:
                    continue                  # hero (or gallery) already stored
                if _cache_image(conn, art, ""):
                    stored += 1               # free declared hero
                continue
        if not art["link"]:
            continue
        if fetched >= page_fetches:
            break
        try:
            fetched += 1
            resp = net.get(art["link"], timeout=25)
            names = _cache_image(conn, art, resp.text if resp.ok else "")
            if names and len(names) > 1:
                stored += 1
            elif names:                        # single: mark done-no-gallery
                db.set_article(conn, art["id"], images=names[0] + ",-")
                stored += 1
            else:
                db.set_article(conn, art["id"], images="-")   # no retry
        except Exception:  # noqa: BLE001
            continue
    log.info("image backfill: %d enriched (%d pages fetched)", stored, fetched)
    return stored


EXCERPT_MIN = 80     # shorter feed text isn't worth a card on its own
FULLTEXT_MIN = 600   # feed text at least this long is digested like a page
IMAGE_LED_MIN = 24   # a photo post still needs a few words (any language)


def _publish_image_led(conn, art, page_html: str, text: str) -> bool:
    """Publish a legitimately thin post (the photo-blog genre) when the page
    carries PHOTOS and a few words: zero tokens, the images are the card and
    the longest available text (page vs feed) is the summary. The photo
    requirement is also the junk guard - a cookie-banner stub has neither,
    and keeps failing. digest_source='image' cards re-enter the page-upgrade
    ladder: if the post ever grows words, a real digest replaces it in
    place."""
    ft = (art["feed_text"] if "feed_text" in art.keys() else "") or ""
    best = text if len(text) >= len(ft) else ft
    best = best.strip()
    if len(best) < IMAGE_LED_MIN:
        return False
    # The extractor marks headings with "## " for the LLM; this text goes to
    # the READER verbatim, so the markdown cue must come off (it once shipped
    # every photo post's card as "## title").
    summary = "\n".join(ln[3:].strip() if ln.startswith("## ") else ln
                        for ln in best.split("\n")).strip()
    if len(summary) < IMAGE_LED_MIN:
        return False
    if not _cache_image(conn, art, page_html):
        return False                     # no photos: a stub, not a photo post
    db.set_article(conn, art["id"], summary=summary, status="ready",
                   digest_source="image", summarized_at=db.now_iso(), llm_ms=0,
                   body_hash=hashlib.sha256(summary.encode()).hexdigest())
    db.schedule_upgrade(conn, art["id"], 0)   # the page may grow words later
    return True


def _use_excerpt(conn, art) -> bool:
    """Publish the feed-provided text as the post (zero tokens) when the
    article page is unusable. Returns False if the feed carried too little."""
    ft = (art["feed_text"] if "feed_text" in art.keys() else "") or ""
    if len(ft) < EXCERPT_MIN:
        return False
    db.set_article(conn, art["id"], summary=ft, status="ready",
                   digest_source="excerpt", summarized_at=db.now_iso(),
                   body_hash=hashlib.sha256(ft.encode()).hexdigest(), llm_ms=0)
    db.schedule_upgrade(conn, art["id"], 0)   # retry the real page later
    return True


def upgrade_excerpts(conn, cfg, llm, limit: int = 1) -> int:
    """Excerpt posts retry their article page on a schedule (db.UPGRADE_HOURS:
    6h, 24h, 3 days). When a real page comes back, a proper digest replaces
    the excerpt IN PLACE (the card never disappears from the stream). Read
    status doesn't matter. Streaked feeds only try via their daily probe.
    Returns the number of posts upgraded."""
    from . import net
    if not llm_may_try(conn):
        return 0
    upgraded = 0
    for art in db.due_upgrades(conn, limit):
        feed = db.get_feed(conn, art["feed_id"])
        tries = (art["upgrade_tries"] or 0) + 1
        if feed["challenge_streak"] >= db.STREAK_LIMIT and \
                not db.claim_page_probe(conn, feed["id"]):
            continue                      # another worker took today's probe
        try:
            resp = net.get(art["link"], timeout=30)
        except Exception:  # noqa: BLE001 - network blip: just try later
            db.schedule_upgrade(conn, art["id"], tries)
            continue
        if net.is_challenge(resp):
            db.feed_challenge(conn, feed["id"])
            db.schedule_upgrade(conn, art["id"], tries)
            continue
        if resp.status_code in net.BLOCK_STATUSES:
            db.feed_block(conn, feed["id"], _backoff_minutes(cfg))
            db.schedule_upgrade(conn, art["id"], tries)
            continue
        if not resp.ok:
            db.schedule_upgrade(conn, art["id"], tries)
            continue
        cap = cfg["summarizer"]["max_input_chars"]
        if feed["max_input_chars"]:
            cap = min(cap, feed["max_input_chars"])
        text = extract_article_text(resp.text, cap)
        if looks_like_botcheck(text):
            db.feed_challenge(conn, feed["id"])
            db.schedule_upgrade(conn, art["id"], tries)
            continue
        if len(text) < 120 or is_boilerplate(text):
            # still no article (or only a label wall): stay an excerpt and
            # ride the ladder - never spend tokens on navigation
            db.schedule_upgrade(conn, art["id"], tries)
            continue
        db.feed_pages_ok(conn, feed["id"])          # the site lets us in again
        body_hash = hashlib.sha256(text.encode()).hexdigest()
        usage, dur_ms = {"prompt_tokens": 0, "completion_tokens": 0}, 0
        if not feed["summarize"]:
            digest = text                           # raw mode: zero tokens
        else:
            cached = db.find_summary_by_hash(conn, body_hash)
            if cached and not is_refusal(cached["summary"]):
                digest = cached["summary"]
            else:
                user = (f"Feed: {feed['title'] or feed['url']}\n"
                        f"Article: {art['title']}\nSource: {art['link']}\n\n{text}")
                t0 = time.perf_counter()
                try:
                    digest, usage = llm.chat(
                        [{"role": "system", "content": system_prompt(cfg, feed)},
                         {"role": "user", "content": user}],
                        max_tokens=int(cfg["summarizer"].get("max_output_tokens", 4000)),
                        model=_purpose_model(cfg, "model_summarize"))
                except Exception as exc:  # noqa: BLE001
                    if llm_unavailable(exc):
                        mark_llm_down(conn, f"{type(exc).__name__}: {exc}")
                        return upgraded     # excerpt stays; retried later
                    db.schedule_upgrade(conn, art["id"], tries)
                    continue
                mark_llm_up(conn)
                dur_ms = int((time.perf_counter() - t0) * 1000)
                db.log_usage(conn, llm.provider, llm.model or "auto",
                             usage["prompt_tokens"], usage["completion_tokens"],
                             duration_ms=dur_ms, purpose="summarize")
                if is_refusal(digest):
                    db.feed_challenge(conn, feed["id"])
                    db.schedule_upgrade(conn, art["id"], tries)
                    continue
        if not (digest or "").strip():
            db.schedule_upgrade(conn, art["id"], tries)
            continue
        _cache_image(conn, art, resp.text)
        db.set_article(conn, art["id"], summary=digest.strip(), digest_source="",
                       body_hash=body_hash, upgrade_at=None,
                       summarized_at=db.now_iso(), llm_ms=dur_ms,
                       tokens_in=usage["prompt_tokens"],
                       tokens_out=usage["completion_tokens"])
        upgraded += 1
    return upgraded


def summarize_pending(conn, cfg, llm, limit: int = 5) -> int:
    """Run claimed articles through the LLM exactly once, unless their content
    hash shows we already have a digest for identical text (cache hit = 0 tokens).
    Claims atomically, so multiple worker threads may call this concurrently."""
    imgstore.set_per_post(cfg.get("maintenance", {}).get("images_per_post", 4))
    done = 0
    if not llm_may_try(conn):          # backend down: leave the queue alone
        return 0
    rows = db.claim_pending(conn, limit)
    for art in rows:
        try:
            feed = db.get_feed(conn, art["feed_id"])
            if feed and feed["category_block"]:
                acats = {c.casefold() for c in db.parse_categories(art["categories"])}
                blocked = {c.casefold() for c in
                           db.parse_categories(feed["category_block"])}
                if acats & blocked:      # blocked since claim: don't spend tokens
                    db.set_article(conn, art["id"], status="hidden")
                    continue
            if feed and feed["hide_sponsored"] and is_sponsored(art["title"], art["link"]):
                db.set_article(conn, art["id"], status="hidden")  # 0 tokens spent
                continue
            from . import net
            src = (feed["content_source"] if feed and "content_source" in
                   feed.keys() else "auto") or "auto"
            cap = cfg["summarizer"]["max_input_chars"]
            if feed and "max_input_chars" in feed.keys() and feed["max_input_chars"]:
                cap = min(cap, feed["max_input_chars"])   # per-feed tighter cap
            if src == "feed":
                # feed text only: never touch the article page
                ft = (art["feed_text"] or "") if "feed_text" in art.keys() else ""
                if len(ft) < EXCERPT_MIN:
                    fail(conn, cfg, art["id"], "feed provides no text"
                         " (content source: feed text only)")
                    continue
                db.set_article(conn, art["id"], digest_source="feed")
                if len(ft) < FULLTEXT_MIN:            # a teaser: show as-is
                    db.set_article(conn, art["id"], summary=ft, status="ready",
                                   summarized_at=db.now_iso(), llm_ms=0,
                                   body_hash=hashlib.sha256(ft.encode()).hexdigest())
                    _cache_image(conn, art, "")
                    done += 1
                    continue
                text, page_html = ft[:cap], ""
            else:
                if feed and \
                        feed["challenge_streak"] >= db.STREAK_LIMIT and \
                        not db.claim_page_probe(
                            conn, feed["id"],
                            hours=2 if db.errors_waiting(conn, feed["id"])
                            else db.PROBE_HOURS):
                    # site keeps serving bot checks: use the feed's text now,
                    # upgrade later when a probe gets through. Page mode is
                    # gated too (it fetched every queued post through the
                    # whole ladder, and the daily re-queue made that 50)
                    if src == "auto" and _use_excerpt(conn, art):
                        done += 1
                    elif src == "page":
                        fail(conn, cfg, art["id"], "site serves a bot check"
                             " (page-only feed; retrying pages daily)")
                    else:
                        fail(conn, cfg, art["id"], "site serves a bot check and"
                             " the feed has no text (retrying pages daily)")
                    continue
                resp = net.get(art["link"], timeout=30)
                if net.is_challenge(resp):
                    db.feed_challenge(conn, art["feed_id"])
                    # browser-only page: the feed's own text is all we can get
                    if src == "auto" and _use_excerpt(conn, art):
                        done += 1
                    else:
                        fail(conn, cfg, art["id"], "site requires a browser"
                             " (bot challenge)" + ("" if src == "page" else
                                                   " and the feed has no text"))
                    continue
                if resp.status_code in net.BLOCK_STATUSES:
                    # the SITE refuses us: pause the whole feed, keep the post
                    # queued (not failed) - burning the backlog deepens bans
                    until = db.feed_block(conn, art["feed_id"], _backoff_minutes(cfg))
                    db.set_article(conn, art["id"], status="pending", started_at=None)
                    log.warning("feed %s blocked by site (HTTP %s); paused until %s",
                                art["feed_id"], resp.status_code, until)
                    continue
                if not resp.ok:
                    transient = resp.status_code == 429 or resp.status_code >= 500
                    fail(conn, cfg, art["id"],
                         f"fetch HTTP {resp.status_code}"
                         + (" (transient)" if transient else ""))
                    continue
                text = extract_article_text(resp.text, cap)
                if looks_like_botcheck(text):
                    # bot check served as a normal 200 page (TechPowerUp's
                    # "drag the handle"): same handling as a JS challenge
                    db.feed_challenge(conn, art["feed_id"])
                    if src == "auto" and _use_excerpt(conn, art):
                        done += 1
                    else:
                        fail(conn, cfg, art["id"],
                             "site served a bot check instead of the article")
                    continue
                if len(text) < 120 or is_boilerplate(text):
                    # boilerplate (label walls) joins the too-short path BUT
                    # never image-led: its "summary" would be nav text and
                    # aggregator pages are full of thumbnail photos
                    boiler = len(text) >= 120
                    if src == "auto":
                        if _use_excerpt(conn, art):
                            done += 1                     # page empty, feed text
                            continue
                        if not boiler and _publish_image_led(conn, art, resp.text, text):
                            done += 1              # photo post: images ARE it
                            continue
                    fail(conn, cfg, art["id"],
                         "page is navigation, not an article" if boiler
                         else f"extracted text too short ({len(text)} ch)")
                    continue
                page_html = resp.text
                if feed and feed["challenge_streak"]:
                    db.feed_pages_ok(conn, feed["id"])
                if "digest_source" in art.keys() and art["digest_source"]:
                    db.set_article(conn, art["id"], digest_source="")
            _cache_image(conn, art, page_html)
            body_hash = hashlib.sha256(text.encode()).hexdigest()
            if feed and not feed["summarize"]:
                # raw mode: cleaned extracted text IS the digest (zero tokens)
                if feed["hide_sponsored"] and SPONSORED_DIGEST_RE.search(text[:400]):
                    db.set_article(conn, art["id"], status="hidden")
                    continue
                db.set_article(conn, art["id"], summary=text, status="ready",
                                body_hash=body_hash, summarized_at=db.now_iso(),
                                llm_ms=0)
                done += 1
                continue
            cached = db.find_summary_by_hash(conn, body_hash)
            if cached and not is_refusal(cached["summary"]):
                db.set_article(conn, art["id"], summary=cached["summary"],
                               status="ready", body_hash=body_hash,
                               summarized_at=db.now_iso(), llm_ms=0)
                db.incr_state(conn, "cache_hits")  # zero-token reuse counter
                done += 1
                continue
            if feed and not feed["summarize"]:
                # raw mode: cleaned extracted text IS the digest (zero tokens)
                if feed["hide_sponsored"] and SPONSORED_DIGEST_RE.search(text[:400]):
                    db.set_article(conn, art["id"], status="hidden")
                    continue
                db.set_article(conn, art["id"], summary=text,
                               status="ready", body_hash=body_hash,
                               summarized_at=db.now_iso(), llm_ms=0)
                done += 1
                continue
            user = (f"Feed: {feed['title'] or feed['url']}\n"
                    f"Article: {art['title']}\nSource: {art['link']}\n\n{text}")
            t0 = time.perf_counter()
            try:
                digest, usage = llm.chat(
                    [{"role": "system", "content": system_prompt(cfg, feed)},
                     {"role": "user", "content": user}],
                    max_tokens=int(cfg["summarizer"].get("max_output_tokens", 4000)),
                    model=_purpose_model(cfg, "model_summarize"))
            except Exception as exc:  # noqa: BLE001
                if llm_unavailable(exc):
                    # backend down: not this article's fault - put it back
                    # untouched and stop; the next probe decides when to resume
                    mark_llm_down(conn, f"{type(exc).__name__}: {exc}")
                    db.set_article(conn, art["id"], status="pending",
                                   started_at=None)
                    break
                raise
            mark_llm_up(conn)
            dur_ms = int((time.perf_counter() - t0) * 1000)
            # every answered call is billed, INCLUDING refusals and empty
            # answers: they cost the same tokens (they used to go unlogged)
            db.log_usage(conn, llm.provider, llm.model or "auto",
                         usage["prompt_tokens"], usage["completion_tokens"],
                         duration_ms=dur_ms, purpose="summarize")
            if is_refusal(digest):
                # the model says the input wasn't an article (bot check,
                # error page): don't publish or cache that "digest"
                db.feed_challenge(conn, art["feed_id"])
                if not ((feed["content_source"] if "content_source" in feed.keys()
                         else "auto") == "auto" and _use_excerpt(conn, art)):
                    fail(conn, cfg, art["id"],
                         "the model reported the page held no article")
                else:
                    done += 1
                continue
            if not (digest or "").strip():
                # reasoning models can burn the whole budget thinking. A
                # retry can help (sampling differs), so it goes through
                # fail() like every failure: counted, reasoned, retried
                # up to max_retries (it used to set 'error' with no message)
                fail(conn, cfg, art["id"], "the model returned an empty digest"
                     " (output budget spent before answering?)",
                     transient=True)
                continue
            if feed and feed["hide_sponsored"] and SPONSORED_DIGEST_RE.search(digest[:400]):
                # the model itself flagged it as sponsored: hide, keep digest
                # on file for audit, never render in the viewer
                db.set_article(conn, art["id"], summary=digest.strip(),
                               status="hidden", body_hash=body_hash,
                               llm_ms=dur_ms, summarized_at=db.now_iso())
                continue
            db.set_article(conn, art["id"], summary=digest.strip(), status="ready",
                           body_hash=body_hash, tokens_in=usage["prompt_tokens"],
                           tokens_out=usage["completion_tokens"], llm_ms=dur_ms,
                           summarized_at=db.now_iso())
            done += 1
        except Exception as exc:  # noqa: BLE001
            # fail() decides pending (transient retry) vs error - don't
            # override it (it used to force 'error', so retries never ran)
            fail(conn, cfg, art["id"], f"{type(exc).__name__}: {exc}")
            log.warning("summarize failed for %s: %s", art["link"], exc)
    return done
