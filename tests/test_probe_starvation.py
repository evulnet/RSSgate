"""Probe starvation (gizmodo 2026-12-03): while a feed is streaked, the
ONE page probe per 24 h is spent by whichever post claims it; every other
no-text post - and every post the daily re-queue re-queues - fails again
WITHOUT EVER FETCHING. "Retrying pages daily" was true for one post a
day. Fix: page_probe_at records the LAST probe (not the next-allowed),
a feed with error posts waiting may re-probe after a short budget, and
the daily bot-check re-queue opens the slot so its batch really tries."""
from rssgate import db, maint, refresh


class Page:
    def __init__(self, html):
        self.text, self.status_code, self.ok = html, 200, True
        self.content, self.headers = html.encode(), {"content-type":
                                                     "text/html"}
        self.cookies: dict = {}

    def close(self):
        pass


ARTICLE = "<html><body>" + "".join(
    f"<p>Paragraph {i}: the ministry announced a new infrastructure plan "
    f"covering {i * 11} districts with immediate effect and review.</p>"
    for i in range(9)) + "</body></html>"


class LLM:
    provider, model = "fake", "fake"

    def chat(self, messages, **k):
        return "A faithful digest of the announced plan and its scope.", \
            {"prompt_tokens": 9, "completion_tokens": 9}


def _serve(monkeypatch):
    hits: list = []

    def get(url, **kw):
        hits.append(url)
        return Page(ARTICLE)
    monkeypatch.setattr("requests.get", get)
    return hits


def _mk(conn, url, n):
    fid = db.add_feed(conn, url, type_="feed")["id"]
    ids = [db.upsert_article(conn, fid, f"g{i}", f"{url}/a/{i}", f"t{i}",
                             "2026-11-30T00:00:00Z", feed_text="")
           for i in range(n)]
    return fid, ids


def _streak(conn, fid):
    conn.execute("UPDATE feeds SET challenge_streak=4 WHERE id=?", (fid,))
    conn.commit()


def _advance(conn, fid, hours):
    """Simulate 'the last probe was N hours ago' whatever semantics the
    stored value carries."""
    conn.execute("UPDATE feeds SET page_probe_at = strftime("
                 "'%Y-%m-%dT%H:%M:%SZ', page_probe_at, ?) WHERE id=?",
                 (f"-{hours} hours", fid))
    conn.commit()


def test_waiting_errors_reprobe_before_the_day_is_up(conn, cfg, monkeypatch):
    from rssgate.config import load_config
    c = load_config(cfg)
    fid, ids = _mk(conn, "https://starve.test/feed", 2)
    _streak(conn, fid)
    hits = _serve(monkeypatch)
    # post 1 claims the probe and fails (stub refuses it below), becoming
    # the "waiting error"; post 2 arrives after the probe was spent
    conn.execute("UPDATE articles SET status='error', error_msg='site serves"
                 " a bot check and the feed has no text (retrying pages"
                 " daily) [attempt 1]' WHERE id=?", (ids[0],))
    conn.commit()
    assert db.claim_page_probe(conn, fid)          # spend the probe
    _advance(conn, fid, 21)                        # 21 h since that probe
    refresh.summarize_pending(conn, c, LLM(), limit=5)
    assert hits, ("an error post is waiting: the pending post must actually "
                  "probe the page instead of failing unfetched")
    st = conn.execute("SELECT status FROM articles WHERE id=?",
                      (ids[1],)).fetchone()["status"]
    assert st == "ready"


def test_no_waiting_errors_keeps_the_slow_budget(conn, cfg, monkeypatch):
    from rssgate.config import load_config
    c = load_config(cfg)
    fid, ids = _mk(conn, "https://quiet.test/feed", 1)
    _streak(conn, fid)
    hits = _serve(monkeypatch)
    assert db.claim_page_probe(conn, fid)
    _advance(conn, fid, 21)                        # nothing waiting: 24 h
    refresh.summarize_pending(conn, c, LLM(), limit=5)
    assert hits == [], "with nothing waiting the 24 h budget still binds"
    st = conn.execute("SELECT status FROM articles WHERE id=?",
                      (ids[0],)).fetchone()["status"]
    assert st == "error"


def test_daily_requeue_opens_the_probe(conn, cfg):
    fid, ids = _mk(conn, "https://requeue.test/feed", 1)
    conn.execute("UPDATE articles SET status='error', error_msg='site serves"
                 " a bot check and the feed has no text (retrying pages"
                 " daily) [attempt 1]' WHERE id=?", (ids[0],))
    _streak(conn, fid)
    assert db.claim_page_probe(conn, fid)          # probe spent today
    n = maint.requeue_botcheck_errors(conn)
    assert n == 1
    probe = conn.execute("SELECT page_probe_at FROM feeds WHERE id=?",
                         (fid,)).fetchone()["page_probe_at"]
    assert not probe, ("the re-queued batch needs a real page attempt today,"
                       " not an instant re-fail behind a spent probe")
