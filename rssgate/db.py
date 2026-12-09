"""SQLite persistence layer for RSSgate."""
from __future__ import annotations

import datetime
import re
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS feeds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT NOT NULL UNIQUE,
    title TEXT DEFAULT '',
    description TEXT DEFAULT '',
    type TEXT NOT NULL DEFAULT 'auto',      -- auto | feed | page
    categories TEXT NOT NULL DEFAULT '',    -- user assigned, comma separated
    auto_categories TEXT NOT NULL DEFAULT '',-- declared by the feed itself
    enabled INTEGER NOT NULL DEFAULT 1,
    added_at TEXT NOT NULL,
    last_fetched_at TEXT,
    last_status TEXT,
    etag TEXT,
    last_modified TEXT,
    content_hash TEXT
);
CREATE TABLE IF NOT EXISTS articles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    feed_id INTEGER NOT NULL REFERENCES feeds(id) ON DELETE CASCADE,
    guid TEXT NOT NULL,
    link TEXT NOT NULL,
    title TEXT DEFAULT '',
    published_at TEXT,
    fetched_at TEXT NOT NULL,
    body_hash TEXT,
    summary TEXT,
    status TEXT NOT NULL DEFAULT 'pending', -- pending | ready | error
    tokens_in INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    summarized_at TEXT,
    UNIQUE(feed_id, guid)
);
CREATE INDEX IF NOT EXISTS idx_articles_ts ON articles(published_at, id);
CREATE INDEX IF NOT EXISTS idx_articles_sort
    ON articles(COALESCE(published_at, fetched_at), id);
CREATE TABLE IF NOT EXISTS token_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,
    ts TEXT NOT NULL,
    provider TEXT,
    model TEXT,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS state (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    # ONE membership rule for comma-string category columns, shared by the
    # filters (WHERE cat_has(col, ?)) and the chip counts (category_list,
    # which runs the same _cat_member in Python): a count that disagrees
    # with the view it opens is a bug. Replaced a LIKE '%,x,%' that treated
    # '%'/'_' in a tag as wildcards and was ASCII-only case-insensitive.
    conn.create_function("cat_has", 2, _cat_member, deterministic=True)
    if ":memory:" not in path:
        conn.execute("PRAGMA journal_mode=WAL")  # concurrent web + scheduler writes
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(feeds)")}
    if "hide_sponsored" not in cols:
        conn.execute("ALTER TABLE feeds ADD COLUMN hide_sponsored INTEGER NOT NULL DEFAULT 0")
    if "content_source" not in cols:      # auto | feed | page
        conn.execute("ALTER TABLE feeds ADD COLUMN content_source TEXT"
                     " NOT NULL DEFAULT 'auto'")
    if "challenge_streak" not in cols:    # bot checks in a row (auto mode)
        conn.execute("ALTER TABLE feeds ADD COLUMN challenge_streak INTEGER"
                     " NOT NULL DEFAULT 0")
    if "page_probe_at" not in cols:       # streak>=3: next allowed page probe
        conn.execute("ALTER TABLE feeds ADD COLUMN page_probe_at TEXT")
    if "challenge_at" not in cols:        # site serves a browser check
        conn.execute("ALTER TABLE feeds ADD COLUMN challenge_at TEXT")
    if "challenge_hits" not in cols:
        conn.execute("ALTER TABLE feeds ADD COLUMN challenge_hits INTEGER"
                     " NOT NULL DEFAULT 0")
    if "backoff_until" not in cols:       # site-block pause (403/429)
        conn.execute("ALTER TABLE feeds ADD COLUMN backoff_until TEXT")
    if "backoff_level" not in cols:
        conn.execute("ALTER TABLE feeds ADD COLUMN backoff_level INTEGER"
                     " NOT NULL DEFAULT 0")
    if "images_mode" not in cols:
        conn.execute("ALTER TABLE feeds ADD COLUMN images_mode TEXT NOT NULL"
                     " DEFAULT 'auto'")
    if "summarize" not in cols:
        conn.execute("ALTER TABLE feeds ADD COLUMN summarize INTEGER NOT NULL DEFAULT 1")
    if "digest_length" not in cols:
        conn.execute("ALTER TABLE feeds ADD COLUMN digest_length TEXT NOT NULL"
                     " DEFAULT 'default'")
    if "category_block" not in cols:
        conn.execute("ALTER TABLE feeds ADD COLUMN category_block TEXT NOT NULL"
                     " DEFAULT ''")
    if "smart_block" not in cols:
        conn.execute("ALTER TABLE feeds ADD COLUMN smart_block INTEGER NOT"
                     " NULL DEFAULT 0")
    if "system_prompt" not in cols:
        conn.execute("ALTER TABLE feeds ADD COLUMN system_prompt TEXT NOT NULL"
                     " DEFAULT ''")
    if "custom_title" not in cols:
        conn.execute("ALTER TABLE feeds ADD COLUMN custom_title TEXT NOT NULL"
                     " DEFAULT ''")
    if "sort_order" not in cols:          # reader-chosen order (admin ▲▼);
        conn.execute("ALTER TABLE feeds ADD COLUMN sort_order INTEGER NOT NULL"
                     " DEFAULT 0")         # tiebreak by id keeps a never-
        conn.execute("UPDATE feeds SET sort_order = id")   # reordered library
        # stable at exactly the insertion order it already had
    if "attempts" not in [r["name"] for r in conn.execute(
            "PRAGMA table_info(articles)")]:
        conn.execute("ALTER TABLE articles ADD COLUMN attempts INTEGER"
                     " NOT NULL DEFAULT 0")
    if "sync_deletes" not in cols:
        conn.execute("ALTER TABLE feeds ADD COLUMN sync_deletes INTEGER"
                     " NOT NULL DEFAULT 0")
    if "max_input_chars" not in cols:
        conn.execute("ALTER TABLE feeds ADD COLUMN max_input_chars INTEGER"
                     " NOT NULL DEFAULT 0")
    if "error_msg" not in [r["name"] for r in conn.execute(
            "PRAGMA table_info(articles)")]:
        conn.execute("ALTER TABLE articles ADD COLUMN error_msg TEXT"
                     " NOT NULL DEFAULT ''")
    if "last_read_ts" not in cols:
        conn.execute("ALTER TABLE feeds ADD COLUMN last_read_ts TEXT")
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(articles)")}
    if "upgrade_at" not in cols:         # excerpt -> retry the page then
        conn.execute("ALTER TABLE articles ADD COLUMN upgrade_at TEXT")
    if "upgrade_tries" not in cols:
        conn.execute("ALTER TABLE articles ADD COLUMN upgrade_tries INTEGER"
                     " NOT NULL DEFAULT 0")
    if "read_at" not in cols:            # per-article read mark
        conn.execute("ALTER TABLE articles ADD COLUMN read_at TEXT")
    if "feed_text" not in cols:          # the feed's own excerpt/content
        conn.execute("ALTER TABLE articles ADD COLUMN feed_text TEXT")
    if "digest_source" not in cols:      # '' = page/LLM, 'excerpt' = feed text,
                                         # 'image' = photo-led thin post
        conn.execute("ALTER TABLE articles ADD COLUMN digest_source TEXT"
                     " NOT NULL DEFAULT ''")
    if "categories" not in cols:
        conn.execute("ALTER TABLE articles ADD COLUMN categories TEXT NOT NULL DEFAULT ''")
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(articles)")}
    if "llm_ms" not in cols:
        conn.execute("ALTER TABLE articles ADD COLUMN llm_ms INTEGER NOT NULL DEFAULT 0")
    if "started_at" not in cols:
        conn.execute("ALTER TABLE articles ADD COLUMN started_at TEXT")
    if "image_url" not in cols:
        conn.execute("ALTER TABLE articles ADD COLUMN image_url TEXT")
    if "image" not in cols:
        conn.execute("ALTER TABLE articles ADD COLUMN image TEXT")
    if "images" not in cols:
        conn.execute("ALTER TABLE articles ADD COLUMN images TEXT NOT NULL DEFAULT ''")
    if "rearmed" not in cols:            # maint.rearm_blocked_excerpts: once
        conn.execute("ALTER TABLE articles ADD COLUMN rearmed INTEGER NOT NULL DEFAULT 0")


def norm_ts(value):
    """Normalize any feed/HTTP timestamp (ISO with Z/+00:00/offsets, RFC 822)
    to canonical 'YYYY-MM-DDTHH:MM:SSZ' UTC — matching now_iso(). Every
    timestamp comparison in this app is a string comparison, so everything
    stored must share this one format. Unparseable values pass through."""
    if not value:
        return None
    s = str(value).strip()
    dt = None
    try:
        dt = datetime.datetime.fromisoformat(s)
    except ValueError:
        try:
            from email.utils import parsedate_to_datetime
            dt = parsedate_to_datetime(s)
        except Exception:  # noqa: BLE001
            return s
    if dt is None:
        return s
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def cursor_ts(value):
    """norm_ts for values that become CURSORS (feed last_read_ts, resume_ts):
    unparseable -> None instead of passing through. A client-sent "zzz"
    sorted after every timestamp, so the forward-only cursor froze the feed
    at 0 unread for good."""
    out = norm_ts(value)
    if not out or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", out):
        return None
    return out


def path_of(conn) -> str:
    """The database FILE behind a connection - background threads must open
    their OWN connection to it (never share a handle across threads)."""
    return conn.execute("PRAGMA database_list").fetchone()["file"]


class ThreadConn:
    """One SQLite connection PER THREAD behind one handle (invariant 6, for
    the request path). Werkzeug serves each request on its own thread, and
    every route used to share the single connection create_app was given:
    interleaved cursors on one handle made `SELECT COUNT(*)` come back
    with no row (`fetchone()` None -> /api/feeds 500), the root of the
    pillagree "flake". The creating thread keeps the original connection
    (tests seed through it and the test client runs on that thread); any
    other thread lazily opens its own to the same file, closed by
    release() at request teardown."""

    def __init__(self, conn: sqlite3.Connection):
        import threading
        self._home = conn
        self._home_tid = threading.get_ident()
        self._path = path_of(conn)
        self._local = threading.local()
        self._ident = threading.get_ident

    def _conn(self) -> sqlite3.Connection:
        if self._ident() == self._home_tid:
            return self._home
        c = getattr(self._local, "c", None)
        if c is None:
            c = self._local.c = connect(self._path)
        return c

    def release(self) -> None:
        c = getattr(self._local, "c", None)
        if c is not None:
            self._local.c = None
            c.close()

    def __getattr__(self, name):
        return getattr(self._conn(), name)

    def __enter__(self):
        return self._conn().__enter__()

    def __exit__(self, *exc):
        return self._conn().__exit__(*exc)


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    _migrate(conn)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(token_usage)")}
    if "duration_ms" not in cols:
        conn.execute("ALTER TABLE token_usage ADD COLUMN duration_ms INTEGER NOT NULL DEFAULT 0")
    if "purpose" not in cols:
        conn.execute("ALTER TABLE token_usage ADD COLUMN purpose TEXT DEFAULT 'summarize'")
    _normalize_timestamps(conn)
    conn.commit()


def _normalize_timestamps(conn: sqlite3.Connection) -> None:
    """One-time (idempotent) migration: rewrite every stored timestamp to
    canonical UTC. Fixes cross-format cursor comparisons."""
    for r in conn.execute("SELECT id, published_at FROM articles"
                          " WHERE published_at IS NOT NULL").fetchall():
        n = norm_ts(r["published_at"])
        if n and n != r["published_at"]:
            conn.execute("UPDATE articles SET published_at=? WHERE id=?", (n, r["id"]))
    for r in conn.execute("SELECT id, last_read_ts FROM feeds"
                          " WHERE last_read_ts IS NOT NULL").fetchall():
        n = norm_ts(r["last_read_ts"])
        if n and n != r["last_read_ts"]:
            conn.execute("UPDATE feeds SET last_read_ts=? WHERE id=?", (n, r["id"]))
    for key in ("resume_ts", "oldest_seen"):
        v = get_state(conn, key)
        if v:
            n = norm_ts(v)
            if n and n != v:
                set_state(conn, key, n)


def now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- feeds

def parse_categories(raw: str) -> list[str]:
    return [c.strip() for c in (raw or "").split(",") if c.strip()]


def add_feed(conn, url: str, type_: str = "auto", title: str = "",
             categories: list[str] | None = None) -> sqlite3.Row:
    """Insert and return the new feed row."""
    cur = conn.execute(
        "INSERT INTO feeds(url, type, title, categories, added_at, sort_order)"
        " VALUES(?,?,?,?,?,(SELECT COALESCE(MAX(sort_order), -1) + 1 FROM feeds))",
        (url, type_, title, ",".join(categories or []), now_iso()))
    conn.commit()
    row = conn.execute("SELECT * FROM feeds WHERE id=?", (cur.lastrowid,)).fetchone()
    if row is None:  # defensive: shared-connection interleaving
        row = conn.execute("SELECT * FROM feeds WHERE url=?", (url,)).fetchone()
    if row is None:
        raise RuntimeError("feed insert failed")
    return row


def list_feeds(conn) -> list[sqlite3.Row]:
    # sort_order is reader-chosen (admin ▲▼ -> /api/feeds/reorder); the id
    # tiebreak means never-reordered feeds keep their insertion order
    return list(conn.execute("SELECT * FROM feeds ORDER BY sort_order, id"))


def reorder_feeds(conn, ids: list[int]) -> None:
    """Assign sort_order = position. ids must be EXACTLY the set of existing
    feed ids (the admin page always sends the full visible order): a partial
    list would merge two orderings with undefined results."""
    have = {r["id"] for r in conn.execute("SELECT id FROM feeds")}
    if len(ids) != len(set(ids)) or set(ids) != have:
        raise ValueError("reorder must list every feed id exactly once")
    for pos, fid in enumerate(ids):
        conn.execute("UPDATE feeds SET sort_order=? WHERE id=?", (pos, fid))
    conn.commit()


def get_feed(conn, feed_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM feeds WHERE id=?", (feed_id,)).fetchone()


def update_feed(conn, feed_id: int, **fields) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    conn.execute(f"UPDATE feeds SET {cols} WHERE id=?", (*fields.values(), feed_id))
    conn.commit()


def delete_feed(conn, feed_id: int) -> None:
    conn.execute("DELETE FROM articles WHERE feed_id=?", (feed_id,))
    conn.execute("DELETE FROM feeds WHERE id=?", (feed_id,))
    conn.commit()


def _cat_member(raw, name) -> int:
    """Exact, case-insensitive (casefold) membership of `name` in the
    comma-string `raw`. Registered on every connection as cat_has()."""
    if not raw or not name:
        return 0
    k = str(name).strip().casefold()
    return int(any(c.casefold() == k for c in parse_categories(raw)))


def _cat_sql(col: str) -> str:
    """Exact-membership test for a comma-string category column (one bound
    parameter: the category name). See _cat_member."""
    return f"cat_has({col}, ?)"


def _cat_post_sql() -> str:
    """Post Categories box: the article's OWN tags only."""
    return _cat_sql("a.categories")


def _cat_feed_sql() -> str:
    """Feed Categories box: user-assigned feed labels only (matches every
    post of a labeled feed). feeds.auto_categories stays display-fallback:
    a news feed's tag soup must never drag untagged posts into category
    views. Untagged posts live under 'All'."""
    return _cat_sql("f.categories")


def _variant_map(rows) -> dict[str, str]:
    """casefold-key -> display variant: the spelling that appears most often
    across the given comma-strings (ties: case-sensitive alphabetical)."""
    from collections import Counter
    freq: Counter = Counter()
    for raw in rows:
        freq.update(parse_categories(raw))
    best: dict[str, tuple] = {}
    for name, n in freq.items():
        k = name.casefold()
        rank = (n, name[0].isupper(), name)   # frequent, then Title-case wins
        if k not in best or rank > best[k]:
            best[k] = rank
    return {k: v[2] for k, v in best.items()}


def feed_category_state(conn, feed_id: int) -> list[dict]:
    """Every category this feed has ever declared (post tags + feed-declared
    union), with article counts and whether it is currently allowed.
    Powers the admin per-feed allow list; new arrivals default to allowed."""
    feed = get_feed(conn, feed_id)
    if not feed:
        return []
    blocked = {c.casefold() for c in parse_categories(
        feed["category_block"] if "category_block" in feed.keys() else "")}
    from collections import Counter
    freq: Counter = Counter()
    spell: dict[str, str] = {}
    for r in conn.execute("SELECT categories FROM articles WHERE feed_id=?"
                         " AND categories != ''", (feed_id,)):
        for c in parse_categories(r["categories"]):
            freq[c.casefold()] += 1
            spell.setdefault(c.casefold(), c)
    for c in parse_categories(feed["auto_categories"]):
        freq.setdefault(c.casefold(), 0)
        spell.setdefault(c.casefold(), c)
    out = [{"name": spell[k], "count": n, "allowed": k not in blocked}
           for k, n in freq.items()]
    out.sort(key=lambda x: (-x["count"], x["name"].casefold()))
    return out


def hide_blocked_categories(conn, feed_id: int) -> int:
    """Pre-LLM category filter: queued articles whose own tags hit the
    feed's block list are hidden (zero tokens). Returns rows hidden."""
    feed = get_feed(conn, feed_id)
    blocked = parse_categories(feed["category_block"]) if feed else []
    n = 0
    for name in blocked:
        cur = conn.execute(
            "UPDATE articles SET status='hidden' WHERE feed_id=? AND"
            " status='pending' AND " + _cat_sql("categories"), (feed_id, name))
        n += cur.rowcount
    conn.commit()
    return n


def requeue_unblocked(conn, feed_id: int,
                      keep_sponsored_hidden: bool = True) -> int:
    """After (un)blocking categories: hidden rows that no longer hit the
    block list (and are not sponsored-hidden) come back. Rows that already
    hold a digest (hidden AFTER digesting: sponsored digest, ready-sweep,
    smart block) return 'ready' at zero tokens; the rest are re-queued."""
    feed = get_feed(conn, feed_id)
    if not feed:
        return 0
    blocked = {c.casefold() for c in parse_categories(feed["category_block"])}
    from .refresh import is_sponsored, SPONSORED_DIGEST_RE
    n = 0
    for a in conn.execute("SELECT id, title, link, summary, categories"
                          " FROM articles WHERE feed_id=? AND status='hidden'",
                          (feed_id,)).fetchall():
        cats = {c.casefold() for c in parse_categories(a["categories"])}
        if cats & blocked:
            continue
        if (keep_sponsored_hidden and feed["hide_sponsored"] and
                (is_sponsored(a["title"], a["link"]) or
                 SPONSORED_DIGEST_RE.search((a["summary"] or "")[:400]))):
            continue
        conn.execute("UPDATE articles SET status=? WHERE id=?",
                     ("ready" if (a["summary"] or "").strip() else "pending",
                      a["id"]))
        n += 1
    conn.commit()
    return n


def requeue_ready(conn, feed_id: int) -> int:
    """User-confirmed re-processing: every digested (or failed) article of a
    feed goes back to the queue with its body_hash cleared, so the new LLM
    settings (or new custom prompt / digest length) genuinely apply instead
    of hitting the hash cache. Summaries are dropped and regenerate."""
    cur = conn.execute(
        "UPDATE articles SET status='pending', summary=NULL, body_hash=NULL,"
        " llm_ms=0, started_at=NULL WHERE feed_id=? AND status IN"
        " ('ready','error')", (feed_id,))
    conn.commit()
    return cur.rowcount


def release_files(conn, names) -> int:
    """Immediate orphan prevention: when an image stops being referenced by
    the article that owned it, delete the file NOW - unless another article
    still references it. Maintenance stays as a belt-and-braces sweeper."""
    import os
    from . import imgstore
    d = imgstore.directory()
    if not d:
        return 0
    gone = 0
    for n in set(names):
        if not n or n == "-" or not imgstore.safe_path(n):
            continue
        ref = conn.execute(
            "SELECT 1 FROM articles WHERE image=? OR ',' || images || ','"
            " LIKE ?", (n, f"%,{n},%")).fetchone()
        if ref:
            continue                      # shared with a live article
        try:
            os.unlink(os.path.join(d, n))
            gone += 1
        except OSError:
            pass
    return gone


def prune_vanished(conn, feed_id: int, keep_keys: set, key: str = "guid") -> int:
    """Snapshot feeds (trending lists, breaking-news pages): delete this
    feed's articles whose `key` (guid or link) is absent from a SUCCESSFUL,
    NON-EMPTY latest fetch. Safety: never prune on an empty key set."""
    if not keep_keys or key not in ("guid", "link"):
        return 0
    qs = ",".join("?" * len(keep_keys))
    cur = conn.execute(
        f"DELETE FROM articles WHERE feed_id=? AND {key} NOT IN ({qs})",
        (feed_id, *keep_keys))
    conn.commit()
    return cur.rowcount


def feed_files(conn, feed_id: int) -> set:
    """Image filenames owned by a feed's articles (for delete-time release)."""
    out: set[str] = set()
    for r in conn.execute("SELECT image, images FROM articles WHERE feed_id=?",
                          (feed_id,)):
        if r["image"]:
            out.add(r["image"])
        for n in (r["images"] or "").split(","):
            if n and n != "-":
                out.add(n)
    return out


def recent_errors(conn, limit: int = 20) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT a.id, a.title, a.link, a.error_msg, a.attempts,"
        " CASE WHEN COALESCE(f.custom_title,'') != '' THEN f.custom_title"
        "      ELSE f.title END AS feed_title, a.feed_id"
        " FROM articles a JOIN feeds f ON f.id=a.feed_id"
        " WHERE a.status='error' ORDER BY a.id DESC LIMIT ?",
        (limit,)).fetchall()


TRANSIENT_RE = None  # set in refresh to avoid re-import; see refresh.TRANSIENT_RE


def feed_counts(conn, feed_id: int) -> dict:
    """Per-feed article tallies for the admin table, one query."""
    r = conn.execute(
        "SELECT COUNT(*) n,"
        " SUM(status='hidden') hid, SUM(status='ready') rdy,"
        " SUM(status='ready' AND digest_source='excerpt') exc,"
        " SUM(status='ready' AND digest_source='excerpt'"
        "     AND upgrade_at IS NOT NULL) upg"
        " FROM articles WHERE feed_id=?", (feed_id,)).fetchone()
    return {"article_count": r["n"] or 0, "hidden_count": r["hid"] or 0,
            "ready_count": r["rdy"] or 0, "excerpt_count": r["exc"] or 0,
            "upgrade_pending": r["upg"] or 0}


def category_list(conn) -> dict:
    """Two independent lists for the viewer's two boxes, each with visible
    counts, case-insensitive (modal spelling wins), zero-count omitted:
      'post': categories declared BY the posts themselves,
      'feed': categories the USER assigned to feeds (counts cover that feed's
              posts). A post can appear in both boxes' result sets.

    ONE pass over articles + feeds, counted in Python with the same
    casefold rule as cat_has(). It used to run a COUNT(*) LIKE scan per
    category: O(tags x articles), 40-56 s at 3,095 tags x 6,405 posts, and
    the sidebar chips sat empty until it answered (v0.94.1,
    tests/test_scale.py)."""
    from collections import Counter
    post_rows = conn.execute(
        "SELECT categories, status FROM articles WHERE categories != ''"
    ).fetchall()
    post_variants = _variant_map(r["categories"] for r in post_rows)
    post_counts: Counter = Counter()
    for r in post_rows:
        if r["status"] != "hidden":
            post_counts.update({c.casefold() for c in
                                parse_categories(r["categories"])})
    feeds = conn.execute(
        "SELECT f.categories, COUNT(a.id) n FROM feeds f"
        " LEFT JOIN articles a ON a.feed_id=f.id AND a.status != 'hidden'"
        " WHERE f.categories != '' GROUP BY f.id").fetchall()
    feed_variants = _variant_map(r["categories"] for r in feeds)
    feed_counts: Counter = Counter()
    for r in feeds:
        for c in {c.casefold() for c in parse_categories(r["categories"])}:
            feed_counts[c] += r["n"]

    def listed(variants, counts):
        return [{"name": variants[k], "count": counts[k]}
                for k in sorted(variants) if counts[k]]

    return {"post": listed(post_variants, post_counts),
            "feed": listed(feed_variants, feed_counts)}


def all_categories(conn) -> list[dict]:
    """Distinct user-assigned categories with usage counts, case-insensitive
    grouping (modal spelling displayed)."""
    variants = _variant_map(
        r["categories"] for r in conn.execute(
            "SELECT categories FROM feeds WHERE categories != ''"))
    counts = {k: 0 for k in variants}
    for row in conn.execute("SELECT categories FROM feeds"):
        for cat in {c.casefold() for c in parse_categories(row["categories"])}:
            counts[cat] += 1
    return sorted(({"name": variants[k], "count": counts[k]}
                   for k in variants if counts[k]),
                  key=lambda d: d["name"].casefold())


def rename_category(conn, old: str, new: str) -> int:
    """Rename (or create-and-reassign) a category across all feeds.
    Case-insensitive on both ends: every stored variant of `old` is replaced."""
    old_cf = old.casefold()
    touched = 0
    for row in conn.execute("SELECT id, categories FROM feeds"):
        cats = parse_categories(row["categories"])
        if any(c.casefold() == old_cf for c in cats):
            cats = [new if c.casefold() == old_cf else c for c in cats]
            # dedupe (case-insensitively), preserve order
            seen: list[str] = []
            seen_cf = set()
            for c in cats:
                if c.casefold() not in seen_cf:
                    seen.append(c)
                    seen_cf.add(c.casefold())
            conn.execute("UPDATE feeds SET categories=? WHERE id=?",
                         (",".join(seen), row["id"]))
            touched += 1
    conn.commit()
    return touched


def remove_category(conn, name: str) -> int:
    """Remove a category everywhere, case-insensitively (all stored variants)."""
    name_cf = name.casefold()
    touched = 0
    for row in conn.execute("SELECT id, categories FROM feeds"):
        cats = parse_categories(row["categories"])
        if any(c.casefold() == name_cf for c in cats):
            cats = [c for c in cats if c.casefold() != name_cf]
            conn.execute("UPDATE feeds SET categories=? WHERE id=?",
                         (",".join(cats), row["id"]))
            touched += 1
    conn.commit()
    return touched


# ---------------------------------------------------------------- articles

def upsert_article(conn, feed_id: int, guid: str, link: str, title: str,
                   published_at: str | None, categories: list[str] | None = None,
                   image_url: str | None = None,
                   feed_text: str | None = None) -> int | None:
    """Insert a new article (with its own category tags and any declared hero
    image URL). Returns its id, or None if already known -- known articles get
    refreshed category tags only."""
    cats = ",".join(categories or [])
    published_at = norm_ts(published_at) if published_at else None
    known = conn.execute("SELECT 1 FROM articles WHERE feed_id=? AND guid=?",
                         (feed_id, guid)).fetchone()
    if known:
        if cats:
            conn.execute("UPDATE articles SET categories=? WHERE feed_id=? AND guid=?",
                         (cats, feed_id, guid))
        if feed_text:                     # fill in, never clobber
            conn.execute("UPDATE articles SET feed_text=? WHERE feed_id=? AND"
                         " guid=? AND COALESCE(feed_text, '') = ''",
                         (feed_text, feed_id, guid))
        conn.commit()
        return None
    cur = conn.execute(
        "INSERT INTO articles(feed_id, guid, link, title, published_at, fetched_at,"
        " categories, image_url, feed_text, status)"
        " VALUES(?,?,?,?,?,?,?,?,?, 'pending')",
        (feed_id, guid, link, title, published_at, now_iso(), cats, image_url,
         feed_text or None))
    conn.commit()
    return cur.lastrowid


_TS_EXPR = "COALESCE(published_at, fetched_at)"
# Read = this article was marked (read_at), or it predates the feed's legacy
# read cursor (history from before per-article marks). New marks never move
# the cursor, so reading a feed's newest post no longer "reads" its backlog.
UNREAD_EXPR = ("CASE WHEN a.read_at IS NOT NULL THEN 0"
               " WHEN COALESCE(f.last_read_ts, '') = '' THEN 1"
               " WHEN COALESCE(a.published_at, a.fetched_at) > f.last_read_ts"
               " THEN 1 ELSE 0 END")


def articles_page(conn, before_ts: str | None = None, before_id: int | None = None,
                  limit: int = 20, feed_id: int | None = None,
                  category: str | None = None, since_ts: str | None = None,
                  order: str = "newest",
                  feed_category: str | None = None,
                  unread_first: bool = False,
                  before_u: int | None = None,
                  hide_statuses: tuple = ()) -> list[sqlite3.Row]:
    """Page of articles. order='newest': reverse-chronological, cursor is an
    exclusive UPPER bound (older-than). order='oldest': chronological, cursor
    is an exclusive LOWER bound (newer-than) — the catch-up flow.
    Optionally floored at since_ts (inclusive)."""
    where, params = ["a.status NOT IN ('hidden','dropped')"], []
    if hide_statuses:
        where.append(f"a.status NOT IN ({','.join('?' * len(hide_statuses))})")
        params.extend(hide_statuses)
    if since_ts is not None:
        where.append(f"{_TS_EXPR} >= ?")
        params.append(since_ts)
    if before_ts is not None:
        if order == "oldest":
            where.append(f"({_TS_EXPR} > ? OR ({_TS_EXPR} = ? AND a.id > ?))")
            params += [before_ts, before_ts, before_id or 0]
        elif unread_first and before_u is not None:
            # priority keyset: cursor is the tuple (unread, ts, id)
            where.append(
                f"({UNREAD_EXPR} < ? OR ({UNREAD_EXPR} = ? AND"
                f" ({_TS_EXPR} < ? OR ({_TS_EXPR} = ? AND a.id < ?))))")
            params += [before_u, before_u, before_ts, before_ts,
                       before_id or 0]
        else:
            where.append(f"({_TS_EXPR} < ? OR ({_TS_EXPR} = ? AND a.id < ?))")
            params += [before_ts, before_ts, before_id or 0]
    if feed_id:
        where.append("a.feed_id = ?")
        params.append(feed_id)
    def _multi(values, sql_frag):
        if not values:
            return
        vals = ([values] if isinstance(values, str)
                else [v for v in values if v])
        if not vals:
            return
        ors = []
        for c in vals:
            ors.append(sql_frag)
        where.append("(" + " OR ".join(ors) + ")")
        params.extend(vals)

    _multi(category, _cat_post_sql())          # AND across boxes
    _multi(feed_category, _cat_feed_sql())     # OR within each box
    dirn = "ASC" if order == "oldest" else "DESC"
    order_by = (f"{UNREAD_EXPR} DESC, ts DESC, a.id DESC"
                if (unread_first and order == "newest")
                else f"ts {dirn}, a.id {dirn}")
    rows = conn.execute(
        f"""SELECT a.id, a.title, a.link, a.summary, a.status,
                   {_TS_EXPR.replace('published_at', 'a.published_at').replace('fetched_at', 'a.fetched_at')} AS ts,
                   a.published_at, a.fetched_at, a.tokens_in, a.tokens_out,
                   f.id AS feed_id,
                   CASE WHEN COALESCE(f.custom_title, '') != ''
                        THEN f.custom_title ELSE f.title END AS feed_title,
                   f.description AS feed_description,
                   f.categories AS categories, f.auto_categories AS auto_categories,
                   a.categories AS post_categories, a.image AS image,
                   a.images AS gallery, a.digest_source AS digest_source,
                   f.summarize AS feed_summarize,
                   f.images_mode AS images_mode,
                   {UNREAD_EXPR} AS unread
            FROM articles a JOIN feeds f ON f.id = a.feed_id
            WHERE {' AND '.join(where)}
            ORDER BY {order_by} LIMIT ?""",
        (*params, limit),
    ).fetchall()
    return rows


def set_article(conn, article_id: int, **fields) -> None:
    cols = ", ".join(f"{k}=?" for k in fields)
    conn.execute(f"UPDATE articles SET {cols} WHERE id=?", (*fields.values(), article_id))
    conn.commit()


def claim_pending(conn, limit: int = 1) -> list[sqlite3.Row]:
    """Atomically move up to `limit` pending articles to 'processing'.
    Safe with concurrent workers: a row can only be claimed once."""
    cur = conn.execute(
        "UPDATE articles SET status='processing', started_at=? WHERE id IN"
        " (SELECT a.id FROM articles a JOIN feeds f ON f.id=a.feed_id"
        "  WHERE a.status='pending' AND f.enabled=1"
        "    AND COALESCE(f.backoff_until, '') <= ?"     # site-paused feeds wait
        "  ORDER BY COALESCE(a.published_at, a.fetched_at) DESC, a.id DESC"
        "  LIMIT ?)"                                      # newest news first
        " RETURNING *",
        (now_iso(), now_iso(), limit))
    rows = cur.fetchall()
    conn.commit()
    return rows


STREAK_LIMIT = 3            # bot checks in a row before Auto stops fetching
PROBE_HOURS = 24            # then: one page probe per this many hours


def _iso_in(hours: float) -> str:
    return (datetime.datetime.now(datetime.timezone.utc)
            + datetime.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def feed_challenge(conn, feed_id: int) -> None:
    """A site answered with a bot check instead of the article. Counts the
    streak; at STREAK_LIMIT, Auto stops requesting pages and probes once per
    PROBE_HOURS. Never a block/backoff - waiting on the queue won't help."""
    conn.execute("UPDATE feeds SET challenge_at=?, challenge_hits=challenge_hits+1,"
                 " challenge_streak=challenge_streak+1 WHERE id=?",
                 (now_iso(), feed_id))
    conn.execute("UPDATE feeds SET page_probe_at=? WHERE id=? AND"
                 " challenge_streak>=? AND COALESCE(page_probe_at, '') <= ?",
                 (_iso_in(PROBE_HOURS), feed_id, STREAK_LIMIT, now_iso()))
    conn.commit()


def feed_pages_ok(conn, feed_id: int) -> None:
    """A real article page came back: the streak is over."""
    conn.execute("UPDATE feeds SET challenge_streak=0, page_probe_at=NULL"
                 " WHERE id=? AND (challenge_streak>0 OR page_probe_at IS NOT NULL)",
                 (feed_id,))
    conn.commit()


def feed_pages_skipped(feed) -> bool:
    """Auto mode is using feed text because the site keeps serving checks
    (and no probe is due)."""
    keys = feed.keys()
    if "challenge_streak" not in keys or feed["challenge_streak"] < STREAK_LIMIT:
        return False
    return bool(feed["page_probe_at"] and feed["page_probe_at"] > now_iso())


def claim_page_probe(conn, feed_id: int, hours: int = PROBE_HOURS) -> bool:
    """Atomically take a page probe for a streaked feed. page_probe_at
    records the LAST probe; `hours` is the wait since. A feed whose error
    posts are WAITING passes a short budget: with one probe per 24 h and
    no-text posts arriving all day, every one of them failed UNFETCHED
    (gizmodo 2026-12: the fail queue backed up while the ladder sat behind
    a spent probe)."""
    n = conn.execute("UPDATE feeds SET page_probe_at=? WHERE id=? AND"
                     " challenge_streak>=? AND COALESCE(page_probe_at, '')"
                     " <= ?",
                     (now_iso(), feed_id, STREAK_LIMIT, _iso_in(-hours)
                      )).rowcount
    conn.commit()
    return n > 0


def errors_waiting(conn, feed_id: int) -> int:
    """Posts this feed has sitting in error - the signal to probe sooner."""
    return conn.execute("SELECT COUNT(*) c FROM articles WHERE feed_id=?"
                        " AND status='error'", (feed_id,)).fetchone()["c"]


def reset_page_probe(conn, feed_id: int) -> None:
    """Open the probe slot now: the daily bot-check re-queue calls this so
    the re-queued batch gets a real page attempt, not an instant re-fail
    behind a probe spent hours ago."""
    conn.execute("UPDATE feeds SET page_probe_at=NULL WHERE id=?",
                 (feed_id,))
    conn.commit()


UPGRADE_HOURS = (6, 24, 72)  # excerpt -> retry the article page after...


def schedule_upgrade(conn, aid: int, tries: int) -> None:
    """Excerpt posts retry their page later; after the last slot, stop."""
    at = _iso_in(UPGRADE_HOURS[tries]) if tries < len(UPGRADE_HOURS) else None
    conn.execute("UPDATE articles SET upgrade_at=?, upgrade_tries=? WHERE id=?",
                 (at, tries, aid))
    conn.commit()


def mark_rearmed(conn, aid: int) -> None:
    conn.execute("UPDATE articles SET rearmed=1 WHERE id=?", (aid,))


def due_upgrades(conn, limit: int = 1) -> list[sqlite3.Row]:
    """Excerpt- and image-led posts whose page retry is due, newest first,
    skipping feeds that are paused or currently skipping pages (unless a
    probe is due)."""
    now = now_iso()
    return list(conn.execute(
        "SELECT a.* FROM articles a JOIN feeds f ON f.id=a.feed_id"
        " WHERE a.status='ready' AND a.digest_source IN ('excerpt','image')"
        "   AND a.upgrade_at IS NOT NULL AND a.upgrade_at <= ?"
        "   AND f.enabled=1 AND f.content_source='auto'"
        "   AND COALESCE(f.backoff_until, '') <= ?"
        "   AND (f.challenge_streak < ? OR COALESCE(f.page_probe_at, '') <= ?)"
        " ORDER BY COALESCE(a.published_at, a.fetched_at) DESC LIMIT ?",
        (now, now, STREAK_LIMIT, now, limit)))


def feed_paused(feed) -> bool:
    """True while a site-block backoff is in force for this feed row."""
    keys = feed.keys() if hasattr(feed, "keys") else feed
    return bool("backoff_until" in keys and feed["backoff_until"]
                and feed["backoff_until"] > now_iso())


def feed_block(conn, feed_id: int, base_minutes: float = 60) -> str:
    """Pause a feed after the site refused us (403/429). Doubles per repeat
    (capped at 24h); a successful feed fetch resets it. Returns until-ISO."""
    row = conn.execute("SELECT backoff_level FROM feeds WHERE id=?",
                       (feed_id,)).fetchone()
    level = (row["backoff_level"] if row else 0) + 1
    minutes = min(24 * 60, base_minutes * 2 ** (level - 1))
    until = (datetime.datetime.now(datetime.timezone.utc)
             + datetime.timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute("UPDATE feeds SET backoff_until=?, backoff_level=? WHERE id=?",
                 (until, level, feed_id))
    conn.commit()
    return until


def feed_unblock(conn, feed_id: int) -> None:
    conn.execute("UPDATE feeds SET backoff_until=NULL, backoff_level=0"
                 " WHERE id=?", (feed_id,))
    conn.commit()


def requeue_stale_processing(conn, older_than_minutes: int = 15) -> int:
    """Crashed mid-run items go back to the queue. The cutoff is built with
    now_iso() - comparing the canonical '...T...Z' timestamps against
    sqlite's datetime() format ('... ...') is a string comparison that is
    NEVER true (T > space), which silently disabled this sweep (v0.28.1)."""
    import datetime as _dt
    cutoff = (_dt.datetime.now(_dt.timezone.utc)
              - _dt.timedelta(minutes=older_than_minutes)
              ).strftime("%Y-%m-%dT%H:%M:%SZ")
    cur = conn.execute(
        "UPDATE articles SET status='pending' WHERE status='processing'"
        " AND started_at < ?", (cutoff,))
    conn.commit()
    return cur.rowcount


def workqueue_snapshot(conn, current_window_min: int = 2, recent_limit: int = 12) -> dict:
    """What the LLM is doing now, what it did recently, and what's next."""
    def rows(sql, params=()):
        return [dict(r) for r in conn.execute(sql, params)]
    current = rows(
        "SELECT a.id, a.title, a.started_at, a.link, f.title AS feed_title"
        " FROM articles a JOIN feeds f ON f.id=a.feed_id"
        " WHERE a.status='processing'")
    recent = rows(
        "SELECT a.id, a.title, a.status, a.summarized_at, a.llm_ms,"
        " a.tokens_in, a.tokens_out, f.title AS feed_title"
        " FROM articles a JOIN feeds f ON f.id=a.feed_id"
        " WHERE a.status IN ('ready','error')"
        " ORDER BY COALESCE(a.summarized_at, a.fetched_at) DESC LIMIT ?", (recent_limit,))
    ahead = conn.execute(
        "SELECT COUNT(*) c FROM articles WHERE status='pending'").fetchone()["c"]
    working = conn.execute(
        "SELECT COUNT(*) c FROM articles WHERE status='processing'").fetchone()["c"]
    # what is waiting, per feed, with the state that explains it
    waiting = rows(
        "SELECT f.id AS feed_id,"
        " COALESCE(NULLIF(f.custom_title, ''), NULLIF(f.title, ''), f.url) AS feed_title,"
        " COUNT(*) AS n, f.enabled, f.backoff_until, MIN(a.fetched_at) AS oldest"
        " FROM articles a JOIN feeds f ON f.id=a.feed_id WHERE a.status='pending'"
        " GROUP BY f.id ORDER BY n DESC")
    # the next posts a worker will claim - SAME order and filters as
    # claim_pending (keep the two in step)
    up_next = rows(
        "SELECT a.id, a.title, a.link,"
        " COALESCE(NULLIF(f.custom_title, ''), NULLIF(f.title, ''), f.url) AS feed_title"
        " FROM articles a JOIN feeds f ON f.id=a.feed_id"
        " WHERE a.status='pending' AND f.enabled=1"
        "   AND COALESCE(f.backoff_until, '') <= ?"
        " ORDER BY COALESCE(a.published_at, a.fetched_at) DESC, a.id DESC LIMIT 8",
        (now_iso(),))
    # one sentence a human can act on: what is running, what waits, what is
    # paused, and whether any feed has NEVER been summarized (fresh add)
    paused_now = [w for w in waiting
                  if (w["backoff_until"] or "") > now_iso()]
    never = conn.execute(
        "SELECT COUNT(*) c FROM feeds WHERE enabled=1 AND"
        " COALESCE(NULLIF(custom_title,''), NULLIF(title,''), url) NOT IN"
        " (SELECT DISTINCT COALESCE(NULLIF(f2.custom_title,''),"
        "   NULLIF(f2.title,''), f2.url) FROM articles a"
        "   JOIN feeds f2 ON f2.id=a.feed_id WHERE a.status='ready')"
    ).fetchone()["c"]
    one = lambda n, sing, plur: sing if n == 1 else plur
    bits = []
    if working:
        bits.append(f"{working} summarizing now")
    if ahead:
        bits.append(f"{ahead} queued ahead")
    if paused_now:
        bits.append(f"{len(paused_now)} "
                    f"{one(len(paused_now), 'is', 'are')} paused by "
                    f"{one(len(paused_now), 'its site', 'their sites')}"
                    f" and will resume on their own")
    if never:
        bits.append(f"{never} enabled "
                    f"{one(never, 'feed has', 'feeds have')} no digested posts "
                    f"yet (still fetching, or nothing new found)")
    return {"current": current, "recent": recent,
            "working": working, "queue_ahead": ahead,
            "waiting": waiting, "up_next": up_next,
            "paused_count": len(paused_now), "never_summarized": never,
            "summary": "; ".join(bits) if bits else "nothing in the queue"}


def find_summary_by_hash(conn, body_hash: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT summary FROM articles WHERE body_hash=? AND summary IS NOT NULL "
        "AND status='ready' LIMIT 1", (body_hash,)).fetchone()


# ---------------------------------------------------------------- state / usage

def article_needing_image(conn, name: str) -> str | None:
    """Declared source URL for a trimmed hero, if we know one."""
    row = conn.execute(
        "SELECT image_url FROM articles WHERE image=? AND image_url IS NOT NULL"
        " AND image_url <> '' LIMIT 1", (name,)).fetchone()
    return row["image_url"] if row else None


def newest_ts(conn) -> str | None:
    r = conn.execute("SELECT COALESCE(published_at, fetched_at) ts FROM articles"
                     " ORDER BY COALESCE(published_at, fetched_at) DESC"
                     " LIMIT 1").fetchone()
    return r["ts"] if r else None


def pulse(conn, since_ts: str = "", hide_statuses: tuple = (),
          above_id: int = 0) -> dict:
    """Cheap 'anything new?' facts for the reader's quiet pill. READ-ONLY:
    it never fetches feeds - new posts reach the DB via the scheduler's own
    paced polling, and a background refresh from the browser would turn a
    polite reader into a crawler (rule 10).

    Counts mirror feed_unread EXACTLY (same read-cursor semantics, same
    _TS_EXPR, same hide_statuses from web._hide_statuses): an unread figure
    that disagrees with the sidebar pills on the same page is worse than none
    (it once read 714 where the UI said 1). The visible set is derived the
    same way as feed_unread's - never-visible statuses are out, plus whatever
    the caller withholds - so ui.hide_untranscribed=off (queued posts DO get
    a card) cannot leave the pill blind while the pip already counts them.
    A pill printing '0 newer posts' once meant its 'new?' test and its
    printed number used different definitions.

    `since_ts` is the reader's last-read marker (global `resume_ts`): each
    feed also reports `unread_since`, the readable-unread posts newer than
    max(that marker, the feed's own cursor). The pill announces THAT, not
    "what grew since this page loaded" - a reader who reloads a lot would
    otherwise never hear from it, since their reload baseline already
    contains the batch they reloaded into.

    `above_id` is the pill's IDENTITY watermark: `new_since_id` counts
    readable-unread-since-marker posts with id beyond it, and
    `high_water_id` is the set's max id. A snapshot count cannot be the
    trigger - it cancels out (one read + one arrival = no news) and it
    ratchets (after a read-down the next arrival must beat a stale ack).
    Article ids only grow, and reads only shrink the set from BELOW, so a
    watermark advancing proves a post nobody has seen exists."""
    marker = since_ts or ""
    vis = "a.status NOT IN ('hidden','dropped')"
    params: list = [marker, marker, above_id, marker, *hide_statuses]
    if hide_statuses:
        vis += " AND a.status NOT IN (%s)" % ",".join("?" * len(hide_statuses))
    rows = conn.execute(  # fetchall below: totals re-iterate the rows, and a
        "SELECT f.id fid,"  # live cursor hands the SECOND pass nothing
        " COALESCE(NULLIF(f.custom_title,''),NULLIF(f.title,''),f.url) title,"
        " COUNT(*) n, MAX(" + _TS_EXPR + ") ts,"
        " SUM(CASE WHEN " + _TS_EXPR + " > MAX(COALESCE(f.last_read_ts, ''), ?)"
        "     THEN 1 ELSE 0 END) n_since,"
        " SUM(CASE WHEN " + _TS_EXPR + " > MAX(COALESCE(f.last_read_ts, ''), ?)"
        "     AND a.id > ? THEN 1 ELSE 0 END) n_above,"
        " MAX(CASE WHEN " + _TS_EXPR + " > MAX(COALESCE(f.last_read_ts, ''), ?)"
        "     THEN a.id END) hw"
        " FROM articles a JOIN feeds f ON f.id=a.feed_id"
        " WHERE " + vis + " AND a.read_at IS NULL"
        " AND " + _TS_EXPR + " > COALESCE(f.last_read_ts, '')"
        " GROUP BY f.id ORDER BY n_since DESC, n DESC", params).fetchall()
    by_feed = [{"feed_id": x["fid"], "title": x["title"], "unread": x["n"],
                "unread_since": x["n_since"], "ts": x["ts"] or ""} for x in rows]
    hws = [x["hw"] for x in rows if x["hw"] is not None]
    nvis = vis.replace("a.", "")
    newest = conn.execute(
        "SELECT MAX(" + _TS_EXPR + ") ts FROM articles WHERE " + nvis,
        list(hide_statuses)).fetchone()["ts"] or ""
    return {"newest_ts": newest, "ready_total": conn.execute(
        "SELECT COUNT(*) c FROM articles WHERE status='ready'").fetchone()["c"],
        "unread_total": sum(f["unread"] for f in by_feed),
        "unread_since_total": sum(f["unread_since"] for f in by_feed),
        "high_water_id": max(hws) if hws else 0,
        "new_since_id": sum(x["n_above"] for x in rows),
        "since_ts": marker, "feeds": by_feed}


def status_counts(conn) -> dict:
    """Feed totals + article counts by status, for /api/status."""
    f = conn.execute("SELECT COUNT(*) n, SUM(enabled=1) on_ FROM feeds").fetchone()
    by = {r["status"]: r["c"] for r in conn.execute(
        "SELECT status, COUNT(*) c FROM articles"
        " WHERE status IN ('pending','processing','ready','error')"
        " GROUP BY status")}
    return {"feeds": f["n"] or 0, "feeds_enabled": f["on_"] or 0, "by_status": by}


def feed_ready_articles(conn, feed_id: int) -> list[sqlite3.Row]:
    return list(conn.execute("SELECT id, title, link, summary FROM articles"
                             " WHERE feed_id=? AND status='ready'", (feed_id,)))


def set_status(conn, ids, status: str) -> int:
    ids = list(ids)
    for i in ids:
        conn.execute("UPDATE articles SET status=? WHERE id=?", (status, i))
    conn.commit()
    return len(ids)


def unhide_feed(conn, feed_id: int) -> int:
    """Sponsored filter switched OFF: its hidden posts come back - but not
    the category-blocked ones (they used to), and a post that already has
    a digest returns READY (re-queueing it re-billed the LLM)."""
    return requeue_unblocked(conn, feed_id, keep_sponsored_hidden=False)


def retry_article(conn, aid: int) -> bool:
    n = conn.execute("UPDATE articles SET status='pending', attempts=0,"
                     " error_msg='' WHERE id=?", (aid,)).rowcount
    conn.commit()
    return n > 0


def drop_article(conn, aid: int) -> bool:
    n = conn.execute("UPDATE articles SET status='dropped' WHERE id=?",
                     (aid,)).rowcount
    conn.commit()
    return n > 0


def retry_failed(conn) -> int:
    """Re-queue every failed article with a fresh attempt budget."""
    n = conn.execute("UPDATE articles SET status='pending', attempts=0,"
                     " started_at=NULL WHERE status='error'").rowcount
    conn.commit()
    return n


def requeue_articles(conn, ids) -> int:
    """Send ready articles back through digestion from scratch (clears the
    digest and its content hash so the cache can't hand it back)."""
    ids = list(ids)
    for i in ids:
        conn.execute("UPDATE articles SET status='pending', summary=NULL,"
                     " body_hash=NULL, digest_source='', attempts=0,"
                     " started_at=NULL WHERE id=?", (i,))
    conn.commit()
    return len(ids)


def delete_articles_status(conn, status: str) -> tuple[int, set[str]]:
    """Delete all articles with the given terminal status.
    Returns (deleted_count, referenced image filenames)."""
    rows = conn.execute(
        "DELETE FROM articles WHERE status=?"
        " RETURNING image, images", (status,)).fetchall()
    conn.commit()
    files: set[str] = set()
    for r in rows:
        if r["image"]:
            files.add(r["image"])
        for name in (r["images"] or "").split(","):
            if name and name != "-":
                files.add(name)
    return len(rows), files


def delete_old_articles(conn, months: int) -> tuple[int, set[str]]:
    """Delete articles older than `months` (approx 30.44-day months) across
    all statuses. Returns (deleted_count, image filenames they referenced)."""
    if months <= 0:
        return 0, set()
    days = int(months * 30.44)
    cutoff = (datetime.datetime.now(datetime.timezone.utc)
              - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    expr = "COALESCE(published_at, fetched_at)"
    rows = conn.execute(
        f"DELETE FROM articles WHERE {expr} < ?"
        " RETURNING image, images", (cutoff,)).fetchall()
    conn.commit()
    files: set[str] = set()
    for r in rows:
        if r["image"]:
            files.add(r["image"])
        for name in (r["images"] or "").split(","):
            if name:
                files.add(name)
    return len(rows), files


def referenced_images(conn) -> set[str]:
    """Every image filename any article still references."""
    out: set[str] = set()
    for r in conn.execute("SELECT image, images FROM articles"
                          " WHERE image IS NOT NULL OR images != ''"):
        if r["image"]:
            out.add(r["image"])
        for name in (r["images"] or "").split(","):
            if name and name != "-":       # '-' = tried, no images
                out.add(name)
    return out


def clear_image_refs(conn, pruned: set[str]) -> None:
    """Null/drop references to deleted cache files."""
    if not pruned:
        return
    for r in conn.execute("SELECT id, image, images FROM articles"
                          " WHERE image IS NOT NULL OR images != ''"):
        img = None if (not r["image"] or r["image"] in pruned) else r["image"]
        names = [n for n in (r["images"] or "").split(",")
                 if n and n not in pruned]
        joined = ",".join(names)
        if img != r["image"] or joined != (r["images"] or ""):
            conn.execute("UPDATE articles SET image=?, images=? WHERE id=?",
                         (img, joined, r["id"]))
    conn.commit()


def set_state(conn, key: str, value: str) -> None:
    if key in ("resume_ts", "oldest_seen") and value:
        value = norm_ts(value)
    conn.execute("INSERT INTO state(key,value) VALUES(?,?)"
                 " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
    conn.commit()


def get_state(conn, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def log_usage(conn, provider: str, model: str, prompt: int, completion: int,
              duration_ms: int = 0, purpose: str = "summarize") -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO token_usage(day, ts, provider, model, prompt_tokens,"
        " completion_tokens, total_tokens, duration_ms, purpose)"
        " VALUES(?,?,?,?,?,?,?,?,?)",
        (now[:10], now, provider, model, prompt, completion, prompt + completion,
         duration_ms, purpose))
    conn.commit()


def mark_articles_read(conn, ids) -> int:
    """Per-article read marks (dwell, click, scrolled fully past)."""
    # isascii: str.isdigit() accepts "²", which int() then rejects (500)
    ids = [int(i) for i in ids if str(i).isascii() and str(i).isdigit()][:500]
    if not ids:
        return 0
    q = ",".join("?" * len(ids))
    n = conn.execute(f"UPDATE articles SET read_at=? WHERE id IN ({q})"
                     " AND read_at IS NULL", (now_iso(), *ids)).rowcount
    conn.commit()
    return n


def article_exists(conn, aid: int) -> bool:
    """Does this article row exist? Guards resume pointers against naming a
    since-deleted post (redigest / sync_deletes remove rows under an open tab)."""
    return conn.execute("SELECT 1 FROM articles WHERE id=?", (aid,)).fetchone() is not None


def mark_feed_read(conn, feed_id: int, ts: str) -> None:
    """Advance one feed's read cursor (canonical UTC strings); forward only."""
    ts = cursor_ts(ts)
    if not ts or not feed_id:
        return
    conn.execute("UPDATE feeds SET last_read_ts=? WHERE id=?"
                 " AND (last_read_ts IS NULL OR last_read_ts < ?)", (ts, feed_id, ts))
    conn.commit()


def mark_scope_read(conn, feed_id: int = 0, max_id: int = 0) -> int:
    """'Mark all as read' (0 = every feed): stamp read_at on every unread
    CARD in scope and advance each affected feed's cursor to its newest
    post. Cardless rows (hidden/dropped/pending/processing) are excluded -
    they render nothing, so they never inflate the confirmed number (the
    pill-parity rule). Cursors only move forward (invariant 4).
    max_id > 0 bounds the sweep to posts the reader's page knew about: a
    queued tap replayed hours later must not read what arrived since."""
    where = ("read_at IS NULL AND status NOT IN"
             " ('hidden','dropped','pending','processing')")
    params: list = []
    if feed_id:
        where += " AND feed_id=?"
        params.append(feed_id)
    bound, bparams = "", []
    if max_id > 0:
        where += " AND id<=?"
        params.append(max_id)
        bound, bparams = " AND id<=?", [max_id]
    n = conn.execute(f"UPDATE articles SET read_at=? WHERE {where}",
                     (now_iso(), *params)).rowcount
    feeds = [feed_id] if feed_id else [
        r["id"] for r in conn.execute("SELECT id FROM feeds")]
    for fid in feeds:
        row = conn.execute(
            f"SELECT MAX({_TS_EXPR}) t FROM articles WHERE feed_id=?"
            " AND status NOT IN ('hidden','dropped')" + bound,
            (fid, *bparams)).fetchone()
        if row and row["t"]:
            ts = norm_ts(row["t"])
            if ts:
                conn.execute("UPDATE feeds SET last_read_ts=? WHERE id=?"
                             " AND (last_read_ts IS NULL OR last_read_ts < ?)",
                             (ts, fid, ts))
    conn.commit()
    return n


def feed_unread(conn, feed_id: int, last_read_ts: str | None,
                hide_statuses: tuple = ()) -> int:
    """Articles newer than the feed's read cursor (never-read feeds: all).
    Mirrors articles_page's visibility filter EXACTLY - anything without a
    card must never hold a pill hostage: hidden/dropped always, plus
    pending/processing when ui.hide_untranscribed is on (callers pass the
    same tuple api_articles computes). A queued post with no card is not
    unread: during a large re-run the pill counted 144 posts the stream
    never showed."""
    sql = ("SELECT COUNT(*) c FROM articles WHERE feed_id=?"
           " AND status NOT IN ('hidden','dropped') AND read_at IS NULL"
           " AND " + _TS_EXPR + " > COALESCE(?, '')")
    params: list = [feed_id, last_read_ts]
    if hide_statuses:
        sql += f" AND status NOT IN ({','.join('?' * len(hide_statuses))})"
        params.extend(hide_statuses)
    return conn.execute(sql, params).fetchone()["c"]


def bump_state_max(conn, key: str, value: int) -> int:
    """High-water mark state: keep the largest value ever seen."""
    cur = int(get_state(conn, key, "0") or 0)
    if value > cur:
        set_state(conn, key, str(value))
        return value
    return cur


def incr_state(conn, key: str, delta: int = 1) -> int:
    cur = int(get_state(conn, key, "0") or 0) + delta
    set_state(conn, key, str(cur))
    return cur


def llm_stats(conn) -> dict:
    """Performance snapshot for the admin panel."""
    def one(sql, params=()):
        return conn.execute(sql, params).fetchone()
    q = one("SELECT COUNT(*) c FROM articles WHERE status='pending'")["c"]
    errors = one("SELECT COUNT(*) c FROM articles WHERE status='error'")["c"]
    peak = bump_state_max(conn, "queue_peak", q)
    cache_hits = int(get_state(conn, "cache_hits", "0") or 0)
    s = one("SELECT COUNT(*) n, COALESCE(AVG(duration_ms),0) avg_ms,"
            " COALESCE(MIN(duration_ms),0) min_ms, COALESCE(MAX(duration_ms),0) max_ms"
            " FROM (SELECT duration_ms FROM token_usage"
            "       WHERE purpose='summarize' AND duration_ms > 0"
            "       ORDER BY id DESC LIMIT 50)")
    t = one("SELECT COUNT(*) calls, COALESCE(SUM(total_tokens),0) tokens"
            " FROM token_usage WHERE day = date('now')")
    avg_s = s["avg_ms"] / 1000.0
    last = one("SELECT ts FROM token_usage ORDER BY id DESC LIMIT 1")["ts"]
    return {
        "queue": q, "queue_peak": peak, "errors": errors,
        "cache_hits": cache_hits,
        "calls_today": t["calls"], "tokens_today": t["tokens"],
        "avg_seconds": round(avg_s, 1), "min_seconds": round(s["min_ms"] / 1000.0, 1),
        "max_seconds": round(s["max_ms"] / 1000.0, 1),
        "est_drain_minutes": round(q * avg_s / 60.0, 1) if q else 0,
        "last_call_ts": last,
    }


def usage_totals(conn) -> dict:
    def total(where: str, params: tuple = ()) -> int:
        row = conn.execute(
            f"SELECT COALESCE(SUM(total_tokens),0) t FROM token_usage WHERE {where}",
            params).fetchone()
        return row["t"]
    today = total("day = date('now')")
    month = total("substr(day,1,7) = strftime('%Y-%m','now')")
    alltime = total("1=1")
    return {"today": today, "month": month, "all_time": alltime}
