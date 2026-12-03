"""The browser rung must not fail silently: a None-returning fetch that
logs nothing made "did the browser ladder even run?" unanswerable during
the gizmodo intermittent-check episode (2026-12-03)."""
import logging
import sys
import types


def test_browser_fetch_failure_is_logged(monkeypatch, tmp_path, caplog):
    from rssgate import browser
    fake_pkg = types.ModuleType("playwright")
    fake_api = types.ModuleType("playwright.sync_api")

    def boom(*a, **k):
        raise RuntimeError("chromium exploded")
    fake_api.sync_playwright = boom
    fake_pkg.sync_api = fake_api
    monkeypatch.setitem(sys.modules, "playwright", fake_pkg)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_api)
    with caplog.at_level(logging.WARNING, logger="rssgate.browser"):
        out = browser.fetch("https://x.test/a", "x.test",
                            {"browser_profile_dir": str(tmp_path / "p")})
    assert out is None
    assert any("browser fetch failed" in r.getMessage() and "chromium exploded"
               in r.getMessage() for r in caplog.records), \
        "the swallow must name the url and the reason"
