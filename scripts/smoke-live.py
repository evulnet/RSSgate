#!/usr/bin/env python3
"""Post-restart smoke check of the LIVE app in headless Chromium.

    .venv/bin/python scripts/smoke-live.py [http://127.0.0.1:8088]

Release checklist step 5. Loads the reader and the admin page against the
real database and fails (exit 1) unless:
  - no page error / console error,
  - every /api/* request the pages make answers 2xx within SLOW_S,
  - the reader renders its sidebar feeds, cards (or the empty hint),
    and BOTH category chip boxes when the server has categories.
Why: v0.94.0 shipped green tiers while the live chips never appeared - the
categories endpoint took 56 s on the real 6k-post DB. The tiers run on
fixture-sized data; this runs on yours. Read-only: it never polls or
marks anything (the dwell engine needs focus + time, and the page closes
first). Needs playwright + chromium (requirements-dev.txt).
"""
import sys
import time

from playwright.sync_api import sync_playwright

SLOW_S = 3.0
BOOT_WAIT_MS = 15000


def main(base: str) -> int:
    problems: list[str] = []
    timings: dict[str, float] = {}
    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context(service_workers="block")   # measure the server
        pg = ctx.new_page()
        started: dict = {}
        pg.on("pageerror", lambda e: problems.append(f"page error: {e}"))
        pg.on("console", lambda m: m.type == "error"
              and problems.append(f"console error: {m.text}"))
        pg.on("request", lambda r: started.__setitem__(r, time.monotonic()))

        def done(r):
            if "/api/" not in r.url or r.request not in started:
                return
            took = time.monotonic() - started[r.request]
            key = r.url.split(base, 1)[-1]
            timings[key] = max(timings.get(key, 0), took)
            if not (200 <= r.status < 300):
                problems.append(f"{r.status} from {key}")
            if took > SLOW_S:
                problems.append(f"slow: {key} took {took:.1f}s (> {SLOW_S}s)")
        pg.on("response", done)
        pg.on("requestfailed", lambda r: "/api/" in r.url and problems.append(
            f"request failed: {r.url} ({r.failure})"))

        pg.goto(base + "/")
        cats = pg.request.get(base + "/api/categories?viewer=1",
                              timeout=60000).json()
        try:
            pg.wait_for_function(
                """(want) => {
                  const q = s => document.querySelectorAll(s).length;
                  const stream = q('#stream .card') > 0
                    || !document.getElementById('empty-hint').hidden
                    || !document.getElementById('filter-note').hidden;
                  return q('#feed-filter li') > 0 && stream
                    && (!want.post || q('#cat-filter .chip') > 1)
                    && (!want.feed || q('#feedcat-filter .chip') > 1);
                }""",
                arg={"post": bool(cats.get("post")),
                     "feed": bool(cats.get("feed"))},
                timeout=BOOT_WAIT_MS)
        except Exception:
            state = pg.evaluate("""() => ({
              feeds: document.querySelectorAll('#feed-filter li').length,
              cards: document.querySelectorAll('#stream .card').length,
              postChips: document.querySelectorAll('#cat-filter .chip').length,
              feedChips: document.querySelectorAll('#feedcat-filter .chip').length,
              bootError: !document.getElementById('boot-error').hidden})""")
            problems.append(f"reader did not finish booting in "
                            f"{BOOT_WAIT_MS // 1000}s: {state}")
        pg.goto(base + "/admin")
        pg.wait_for_load_state("networkidle", timeout=30000)
        b.close()

    for k, v in sorted(timings.items(), key=lambda kv: -kv[1])[:6]:
        print(f"  {v:6.2f}s  {k}")
    if problems:
        print("SMOKE FAIL")
        for m in dict.fromkeys(problems):
            print("  -", m)
        return 1
    print(f"SMOKE OK ({len(timings)} api urls, slowest "
          f"{max(timings.values(), default=0):.2f}s)")
    return 0


if __name__ == "__main__":
    sys.exit(main((sys.argv[1] if len(sys.argv) > 1
                   else "http://127.0.0.1:8088").rstrip("/")))
