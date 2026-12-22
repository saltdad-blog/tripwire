"""Capture dashboard screenshots from a recorded run with headless Chromium.

Usage:
    python scripts/screenshot.py [runs/<run-id>] [docs/screenshots]

Requires: pip install playwright && playwright install chromium
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from werkzeug.serving import make_server  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from tripwire.dashboard import ReplayStore, create_app, latest_run_dir, load_frames  # noqa: E402


def main() -> None:
    run_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else latest_run_dir()
    out_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "docs" / "screenshots"
    out_dir.mkdir(parents=True, exist_ok=True)
    if not run_dir:
        sys.exit("no recorded run // pass runs/<run-id>")
    frames = load_frames(run_dir)

    store = ReplayStore(frames)
    app = create_app(store)
    server = make_server("127.0.0.1", 8799, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    errors: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1600, "height": 1000}, device_scale_factor=1)
        page.on("console", lambda m: errors.append("console: " + m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append("pageerror: " + str(e)))
        page.goto("http://127.0.0.1:8799/", wait_until="load")

        # 1) the handoff moment: A's scar blocks B in <100 ms
        page.wait_for_function("document.getElementById('blockMs').textContent !== '—'", timeout=30000)
        page.wait_for_timeout(350)
        page.screenshot(path=str(out_dir / "01_handoff_block.png"), full_page=True)

        # 2) conflict resolved + scar promoted
        page.wait_for_function(
            "document.querySelectorAll('.conflict-card.resolved').length >= 1 && "
            "document.querySelectorAll('.scar-card .chip-teal').length >= 1",
            timeout=30000,
        )
        page.wait_for_timeout(600)
        page.screenshot(path=str(out_dir / "02_conflict_resolved.png"), full_page=True)

        # 2b) fresh session re-check after promotion: still blocked from collective memory
        page.wait_for_function(
            "document.querySelectorAll('.tl-item.t-post_promotion_check').length >= 1", timeout=30000
        )
        page.wait_for_timeout(500)
        page.screenshot(path=str(out_dir / "04_collective_memory_recheck.png"), full_page=True)

        # 3) run complete
        page.wait_for_function("document.getElementById('pillPhase').textContent === 'done'", timeout=40000)
        page.wait_for_timeout(500)
        page.screenshot(path=str(out_dir / "03_run_complete.png"), full_page=True)
        browser.close()
    server.shutdown()
    print("screenshots →", out_dir)
    print("page errors:", errors if errors else "none")


if __name__ == "__main__":
    main()
