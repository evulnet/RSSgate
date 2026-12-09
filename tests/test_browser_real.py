"""Real headless Chromium against a local Cloudflare-shaped server (ui tier:
needs playwright + chromium). A challenge answers 403 and only THEN
redirects; reporting goto()'s 403 for the solved page made refresh pause the
feed as a site block (v0.93.3)."""
import http.server
import threading

import pytest

pytestmark = pytest.mark.ui


class _CF(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/ok"):
            body = ("<html><head><title>Real article</title></head><body>"
                    + "<p>word " * 600 + "</body></html>").encode()
            self.send_response(200)
        else:
            body = (b"<html><title>Just a moment...</title><script>"
                    b"setTimeout(()=>location.replace('/ok'),300)</script></html>")
            self.send_response(403)
        self.send_header("content-type", "text/html")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def test_solved_challenge_reports_the_final_status(tmp_path):
    pytest.importorskip("playwright")
    from rssgate import browser
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _CF)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        r = browser.fetch(f"http://127.0.0.1:{srv.server_port}/a", "127.0.0.1",
                          {"browser_profile_dir": str(tmp_path),
                           "llm_rescue": False})
    finally:
        srv.shutdown()
    assert r is not None, "chromium did not launch"
    assert "Real article" in r.text
    assert r.status_code == 200          # was 403 -> feed_block


class _Assets(http.server.BaseHTTPRequestHandler):
    hits: list = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        _Assets.hits.append(self.path)
        if self.path == "/a":
            body = (b"<html><body><p>Article text.</p>"
                    b"<img src='/pix.png'><video src='/clip.mp4'></video>"
                    b"<script src='/app.js'></script></body></html>")
            ctype = "text/html"
        elif self.path.startswith("/app.js"):
            body, ctype = (b"document.body.insertAdjacentHTML('beforeend',"
                           b"'<p>js ran</p>');"), "text/javascript"
        else:
            body, ctype = b"\x89PNG\r\n\x1a\n", "image/png"
        self.send_response(200)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def test_browser_rung_never_downloads_images_or_media(tmp_path):
    """Politeness binds Chromium's subresources too (v0.94.2): we read the
    HTML only, so images/media/fonts are aborted; scripts still run (the
    challenge IS a script). The browser also starts with its own sandbox."""
    pytest.importorskip("playwright")
    from rssgate import browser
    _Assets.hits = []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Assets)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        r = browser.fetch(f"http://127.0.0.1:{srv.server_port}/a", "127.0.0.1",
                          {"browser_profile_dir": str(tmp_path),
                           "llm_rescue": False})
    finally:
        srv.shutdown()
    assert r is not None and "Article text" in r.text
    assert "/app.js" in _Assets.hits and "js ran" in r.text
    assert "/pix.png" not in _Assets.hits and "/clip.mp4" not in _Assets.hits
    assert not browser._warned_sandbox, "fell back to --no-sandbox here"
