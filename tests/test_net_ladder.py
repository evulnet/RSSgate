"""The ladder's own spec says bot checks include interstitials served as
HTTP 200 (looks_like_botcheck) - but the ladder only escalated on
is_challenge (403/"Just a moment"), so a 200-interstitial never reached
the browser rung (gizmodo 2026-12: challenge hits climbed, Chromium never
ran). 200-interstitials must ride the same ladder, within the same
recover caps."""
from rssgate import net


class _R:
    def __init__(self, status_code=200, text="", ct="text/html"):
        self.status_code = status_code
        self.text = text
        self.headers = {"content-type": ct}
        self.cookies: dict = {}

    def close(self):
        pass


INTERSTITIAL = ("<html><head><title>Hold on</title></head><body>"
                "<p>Please drag the handle to verify you are human</p>"
                "</body></html>")


def _arm(monkeypatch, responses, browser_result=None):
    net.configure({"fetch": {"challenge_retry_seconds": 0.01,
                             "per_host_interval": 0,
                             "browser_fallback": True}})
    it = iter(responses)
    monkeypatch.setattr(net, "_send", lambda url, headers, kw: next(it))
    calls: list = []

    def fake_browser(url, host, timeout_s):
        calls.append(url)
        return browser_result
    monkeypatch.setattr(net, "_browser_fetch", fake_browser)
    monkeypatch.setattr(net, "_browser_last", {})
    return calls


def test_200_interstitial_escalates_to_browser(monkeypatch):
    calls = _arm(monkeypatch, [_R(text=INTERSTITIAL), _R(text=INTERSTITIAL)])
    r = net.get("https://bot.test/a", timeout=5)
    assert calls, "a 200-served bot-check interstitial must reach the " \
                  "browser rung, not just the 403 'Just a moment' shape"
    assert r.text == INTERSTITIAL          # still-challenged returns as-is


def test_interstitial_retry_can_clear_it(monkeypatch):
    good = _R(text="<p>the real article</p>")
    _arm(monkeypatch, [_R(text=INTERSTITIAL), good])
    r = net.get("https://bot.test/b", timeout=5)
    assert r.text == "<p>the real article</p>"


def test_headers_capped_call_never_opens_browser(monkeypatch):
    calls = _arm(monkeypatch, [_R(text=INTERSTITIAL), _R(text=INTERSTITIAL)])
    net.get("https://bot.test/feed", recover="headers", timeout=5)
    assert calls == []


def test_unconfigured_keeps_single_request(monkeypatch):
    net.configure({"fetch": {"challenge_retry_seconds": 0,
                             "per_host_interval": 0}})
    sent: list = []

    def counting_send(url, headers, kw):
        sent.append(url)
        return _R(text=INTERSTITIAL)
    monkeypatch.setattr(net, "_send", counting_send)
    monkeypatch.setattr(net, "_browser_last", {})
    net.get("https://bot.test/c", timeout=5)
    assert len(sent) == 1, "hermetic single-request semantics preserved"
