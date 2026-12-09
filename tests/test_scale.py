"""Production-shaped load: every endpoint the reader and admin fetch must
answer inside a budget at the REAL data size, not at a 3-row fixture size.

Why this file exists (v0.94.1): /api/categories?viewer=1 ran one LIKE scan
per category - O(tags x articles). At 3,095 post tags x 6,405 posts it took
40-56 s, and the sidebar's category chips sat empty for the whole of it.
Every other test was green, because no test had more than a handful of
tags. The shape here mirrors the live DB measured that day (posts, distinct
tags, ~2 tags per post, a dozen labelled feeds), with headroom.
"""
import random
import time

import pytest

from rssgate import db

N_FEEDS = 12
N_POSTS = 7000
N_TAGS = 3500
BUDGET_S = 1.5          # per request; the fixed code answers in ~0.05 s

# GET endpoints the two UIs call (viewer.js boot + heartbeat, admin.js
# panels). A new read endpoint belongs here.
ENDPOINTS = [
    "/api/resume",
    "/api/feeds",
    "/api/categories?viewer=1",
    "/api/categories",
    "/api/articles?limit=20&order=newest&prio=1&fresh=1",
    "/api/articles?limit=20&order=newest&category=tag7",
    "/api/articles?limit=20&order=newest&feed_category=label1",
    "/api/articles?limit=20&order=oldest",
    "/api/pulse?hw=0",
    "/api/status",
    "/api/workqueue",
    "/api/feed-errors",
    "/api/usage",
    "/api/llm/stats",
    "/api/maintenance",
    "/api/config",
]


@pytest.fixture()
def big(client):
    rnd = random.Random(7)
    conn = client.conn
    fids = []
    for i in range(N_FEEDS):
        f = db.add_feed(conn, f"https://f{i}.test/rss", "rss", f"Feed {i}",
                        categories=[f"label{i % 4}", "news"])
        fids.append(f["id"])
    rows = []
    for n in range(N_POSTS):
        tags = ",".join(f"tag{rnd.randrange(N_TAGS)}"
                        for _ in range(rnd.choice((0, 1, 2, 3, 4))))
        ts = f"2026-{1 + n % 12:02d}-{1 + n % 28:02d}T{n % 24:02d}:00:00+00:00"
        rows.append((rnd.choice(fids), f"g{n}", f"https://x.test/{n}",
                     f"Post {n}", ts, ts, "digest " * 40,
                     "hidden" if n % 80 == 0 else "ready", tags))
    conn.executemany(
        "INSERT INTO articles(feed_id, guid, link, title, published_at,"
        " fetched_at, summary, status, categories) VALUES(?,?,?,?,?,?,?,?,?)",
        rows)
    conn.commit()
    distinct = {t for r in rows for t in r[8].split(",") if t}
    assert len(distinct) > 3000          # the shape that broke
    return client


@pytest.mark.parametrize("url", ENDPOINTS)
def test_reader_endpoints_answer_within_budget_at_production_size(big, url):
    big.get(url)                         # warm (first-hit migrations, caches)
    t = time.perf_counter()
    r = big.get(url)
    took = time.perf_counter() - t
    assert r.status_code == 200, (url, r.status_code, r.data[:200])
    assert took < BUDGET_S, f"{url} took {took:.2f}s at production size"


def test_chip_counts_equal_what_the_filter_returns(big):
    """The count on a chip and the cards that chip opens are one rule
    (cat_has); spot-check post tags and every feed label."""
    cats = big.get("/api/categories?viewer=1").get_json()
    conn = big.conn
    for e in cats["post"][::300]:
        n = conn.execute(
            "SELECT COUNT(*) FROM articles a JOIN feeds f ON f.id=a.feed_id"
            " WHERE a.status != 'hidden' AND " + db._cat_post_sql(),
            (e["name"],)).fetchone()[0]
        assert n == e["count"], e
    for e in cats["feed"]:
        n = conn.execute(
            "SELECT COUNT(*) FROM articles a JOIN feeds f ON f.id=a.feed_id"
            " WHERE a.status != 'hidden' AND " + db._cat_feed_sql(),
            (e["name"],)).fetchone()[0]
        assert n == e["count"], e


def test_category_names_are_literal_not_like_patterns(conn):
    """'%' and '_' in a tag are characters, not wildcards (the old LIKE
    test matched 'a_c' against 'abc' and '100%' against '1000')."""
    f = db.add_feed(conn, "https://w.test/rss", "rss", "W")
    for guid, tags in (("1", ["abc"]), ("2", ["a_c"]), ("3", ["1000"]),
                       ("4", ["100%"]), ("5", ["Ärger"])):
        db.upsert_article(conn, f["id"], guid, f"https://w.test/{guid}",
                          guid, None, categories=tags)

    def hits(name):
        return [r[0] for r in conn.execute(
            "SELECT guid FROM articles WHERE " + db._cat_sql("categories")
            + " ORDER BY guid", (name,))]
    assert hits("a_c") == ["2"]
    assert hits("100%") == ["4"]
    assert hits("%") == []
    assert hits("ärger") == ["5"]       # casefold, not ASCII-only
