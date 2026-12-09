"""Review follow-ups (v0.94.2): each test pins one fix from the code review.
Header retry cost, Chromium sandbox order, refusal/empty-digest accounting,
un-hide without re-billing, orphan-prune grace, page-mode probe gate."""
import logging
import os
import sys
import time
import types

from rssgate import browser, db, maint, net, refresh
from rssgate.config import load_config

CF_HTML = "<html><head>Just a moment... cloudflare</head></html>"
CHECK = ("<html><body><h2>Automated bot check in progress</h2><p>This should "
         "only take a few seconds. If you have issues, please do contact us, "
         "we want to learn about any problems.</p><p>Drag the handle to the "
         "target</p></body></html>")
REAL = ("<html><body><article>" + "".join(
    f"<p>Paragraph {i}: the studio laid off {i * 7} people before launch.</p>"
    for i in range(25)) + "</article></body></html>")


class Resp:
    def __init__(self, status=200, text=REAL):
        self.status_code, self.ok, self.text = status, status < 400, text
        self.content = text.encode()
        self.headers = {"content-type": "text/html"}
        self.cookies = {}

    def __enter__(self): return self
    def __exit__(self, *a): return False
    def iter_content(self, n): yield b""


# ---- 1. the 20 s header retry is paid once per host per hour -------------
def test_header_retry_is_skipped_on_a_host_where_it_just_failed(monkeypatch):
    net.configure({"fetch": {"per_host_interval": 0,
                             "challenge_retry_seconds": 20,
                             "browser_fallback": False}})
    sleeps, sent = [], []
    monkeypatch.setattr(net.time, "sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr("requests.get", lambda url, **k: (
        sent.append(url), Resp(403, CF_HTML))[1])
    try:
        for i in range(5):
            r = net.get(f"https://cf.test/{i}")
            assert r.status_code == 403
        assert sleeps == [20], "one wasted sleep, not one per post"
        assert len(sent) == 5 + 1
        net.get("https://other.test/x")              # per host, not global
        assert len(sleeps) == 2
        # the skip expires: the retry is tried again (it may work now)
        net._retry_useless["cf.test"] = time.monotonic() - 1
        net.get("https://cf.test/again")
        assert len(sleeps) == 3
    finally:
        net.configure({"fetch": {"per_host_interval": 0,
                                 "challenge_retry_seconds": 0,
                                 "browser_fallback": False}})


def test_a_working_header_retry_keeps_being_used(monkeypatch):
    net.configure({"fetch": {"per_host_interval": 0,
                             "challenge_retry_seconds": 20,
                             "browser_fallback": False}})
    sleeps, n = [], [0]
    monkeypatch.setattr(net.time, "sleep", lambda s: sleeps.append(s))

    def get(url, headers=None, **k):          # plain fails, browser headers pass
        n[0] += 1
        return Resp(200) if "upgrade-insecure-requests" in (headers or {}) else \
            Resp(403, CF_HTML)
    monkeypatch.setattr("requests.get", get)
    try:
        for i in range(3):
            assert net.get(f"https://ok.test/{i}").status_code == 200
        assert len(sleeps) == 3 and "ok.test" not in net._retry_useless
    finally:
        net.configure({"fetch": {"per_host_interval": 0,
                                 "challenge_retry_seconds": 0,
                                 "browser_fallback": False}})


# ---- 2/3. Chromium starts sandboxed; --no-sandbox only as a logged fallback
def _fake_playwright(monkeypatch, sandbox_works):
    launches = []

    class Page:
        main_frame = object()
        def on(self, *a): pass
        def goto(self, *a, **k): return types.SimpleNamespace(status=200)
        def wait_for_timeout(self, ms): pass
        def content(self): return REAL

    class Ctx:
        routed = None
        def route(self, pat, fn): Ctx.routed = fn
        def add_init_script(self, s): pass
        def add_cookies(self, c): pass
        def new_page(self): return Page()
        def cookies(self, url): return []
        def close(self): pass

    class Chromium:
        def launch_persistent_context(self, profile, **kw):
            launches.append(kw["args"])
            if "--no-sandbox" not in kw["args"] and not sandbox_works:
                raise RuntimeError("No usable sandbox!")
            return Ctx()

    class PW:
        chromium = Chromium()
        def __enter__(self): return self
        def __exit__(self, *a): return False

    api = types.ModuleType("playwright.sync_api")
    api.sync_playwright = PW
    pkg = types.ModuleType("playwright")
    pkg.sync_api = api
    monkeypatch.setitem(sys.modules, "playwright", pkg)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", api)
    monkeypatch.setattr(browser, "clear_walls", lambda page: 0)
    monkeypatch.setattr(browser, "_warned_sandbox", False)
    return launches, Ctx


def test_chromium_launches_with_its_sandbox(monkeypatch, tmp_path):
    launches, ctx = _fake_playwright(monkeypatch, sandbox_works=True)
    r = browser.fetch("https://x.test/a", "x.test",
                      {"browser_profile_dir": str(tmp_path)})
    assert r is not None
    assert launches == [["--disable-blink-features=AutomationControlled"]]
    assert ctx.routed is browser._route_subresource


def test_no_sandbox_is_a_logged_fallback(monkeypatch, tmp_path, caplog):
    launches, _ = _fake_playwright(monkeypatch, sandbox_works=False)
    with caplog.at_level(logging.WARNING, logger="rssgate.browser"):
        r = browser.fetch("https://x.test/a", "x.test",
                          {"browser_profile_dir": str(tmp_path)})
    assert r is not None
    assert [("--no-sandbox" in a) for a in launches] == [False, False, True]
    assert any("--no-sandbox" in m.getMessage() for m in caplog.records)


def test_route_aborts_images_media_fonts_only():
    out = []

    class Route:
        def __init__(self, kind):
            self.request = types.SimpleNamespace(resource_type=kind)
        def abort(self): out.append("abort")
        def continue_(self): out.append("go")
    for kind in ("image", "media", "font", "document", "script", "xhr",
                 "fetch", "stylesheet"):
        browser._route_subresource(Route(kind))
    assert out == ["abort"] * 3 + ["go"] * 5


# ---- 4/5. every answered call is billed; an empty answer goes via fail() --
class OneAnswer:
    provider, model = "fake", "fake"

    def __init__(self, text):
        self.text = text

    def chat(self, messages, **k):
        return self.text, {"prompt_tokens": 70, "completion_tokens": 30}


def _one_post(conn, monkeypatch, html=REAL, src="auto", feed_text=None):
    monkeypatch.setattr("requests.get", lambda url, **k: Resp(200, html))
    fid = db.add_feed(conn, "https://p.test/feed", type_="feed")["id"]
    db.update_feed(conn, fid, content_source=src)
    aid = db.upsert_article(conn, fid, "g", "https://p.test/1", "T",
                            "2026-12-01T00:00:00Z", feed_text=feed_text)
    return fid, aid


def test_refusal_tokens_are_logged(conn, cfg, monkeypatch):
    _one_post(conn, monkeypatch)
    llm = OneAnswer("I cannot produce a faithful digest: the page contains"
                    " no article content.")
    refresh.summarize_pending(conn, load_config(cfg), llm)
    assert db.usage_totals(conn)["today"] == 100


def test_empty_digest_goes_through_fail_and_is_retried(conn, cfg, monkeypatch):
    _, aid = _one_post(conn, monkeypatch)
    c = load_config(cfg)
    refresh.summarize_pending(conn, c, OneAnswer("   "))
    a = conn.execute("SELECT * FROM articles WHERE id=?", (aid,)).fetchone()
    assert a["status"] == "pending" and a["attempts"] == 1
    assert "empty digest" in a["error_msg"]
    assert db.usage_totals(conn)["today"] == 100
    for _ in range(5):                       # bounded by max_retries
        refresh.summarize_pending(conn, c, OneAnswer(""))
    a = conn.execute("SELECT * FROM articles WHERE id=?", (aid,)).fetchone()
    assert a["status"] == "error" and "empty digest" in a["error_msg"]


# ---- 6. un-hiding does not re-bill, and keeps category blocks ------------
def test_unhide_restores_digested_posts_ready_and_keeps_category_blocks(conn):
    fid = db.add_feed(conn, "https://u.test/feed")["id"]
    ids = [db.upsert_article(conn, fid, g, f"https://u.test/{g}", "T", None,
                             categories=cats)
           for g, cats in (("dig", []), ("raw", []), ("blk", ["deals"]))]
    conn.execute("UPDATE articles SET status='hidden' WHERE feed_id=?", (fid,))
    conn.execute("UPDATE articles SET summary='a digest' WHERE id IN (?,?)",
                 (ids[0], ids[2]))
    db.update_feed(conn, fid, hide_sponsored=1, category_block="deals")
    db.unhide_feed(conn, fid)
    st = [conn.execute("SELECT status FROM articles WHERE id=?",
                       (i,)).fetchone()[0] for i in ids]
    assert st == ["ready", "pending", "hidden"]


# ---- 7. a fresh cache file is never pruned as an orphan ------------------
def test_orphan_prune_spares_files_whose_reference_may_be_in_flight(conn, tmp_path):
    from rssgate import imgstore
    d = tmp_path / "img"
    imgstore.init(str(d))
    fresh = d / ("f" * 24 + ".png")
    old = d / ("0" * 24 + ".png")
    for f in (fresh, old):
        f.write_bytes(b"\x89PNG\r\n\x1a\n")
    t = time.time() - maint.ORPHAN_GRACE_S - 60
    os.utime(old, (t, t))
    n, _ = maint.prune_orphans(conn)
    assert n == 1 and fresh.exists() and not old.exists()


def test_store_cache_hit_refreshes_the_grace_window(tmp_path):
    from rssgate import imgstore
    import hashlib
    d = tmp_path / "img"
    imgstore.init(str(d))
    url = "https://i.test/a.png"
    f = d / (hashlib.sha256(url.encode()).hexdigest()[:24] + ".png")
    f.write_bytes(b"\x89PNG\r\n\x1a\n")
    os.utime(f, (1, 1))
    assert imgstore.store(url) == f.name
    assert f.stat().st_mtime > time.time() - 60


# ---- 8. page-mode feeds are probe-gated like auto ------------------------
def test_page_mode_bot_check_streak_probes_instead_of_fetching_every_post(
        conn, cfg, monkeypatch):
    hits = []
    monkeypatch.setattr("requests.get", lambda url, **k: (
        hits.append(url), Resp(200, CHECK))[1])
    c = load_config(cfg)
    fid = db.add_feed(conn, "https://pg.test/feed", type_="feed")["id"]
    db.update_feed(conn, fid, content_source="page")
    for i in range(8):
        db.upsert_article(conn, fid, f"g{i}", f"https://pg.test/{i}", "t",
                          f"2026-11-{10 + i:02d}T00:00:00Z")
    for _ in range(8):
        refresh.summarize_pending(conn, c, OneAnswer("x"), limit=1)
    assert db.get_feed(conn, fid)["challenge_streak"] >= db.STREAK_LIMIT
    assert len(hits) == db.STREAK_LIMIT, "streaked page feed kept fetching"
    msgs = [r[0] for r in conn.execute(
        "SELECT error_msg FROM articles WHERE feed_id=? AND status='error'",
        (fid,))]
    assert len(msgs) == 8
    assert sum("retrying pages daily" in m for m in msgs) == 8 - db.STREAK_LIMIT
    # the daily re-queue opens ONE probe: one page fetch, not eight
    conn.execute("UPDATE state SET value='' WHERE key='botcheck_requeued'")
    conn.commit()
    assert maint.requeue_botcheck_errors(conn) == 8
    n = len(hits)
    for _ in range(8):
        refresh.summarize_pending(conn, c, OneAnswer("x"), limit=1)
    assert len(hits) == n + 1
