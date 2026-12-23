"""Render docs/submission/cover_src.html to docs/submission/cover.png at 1280x720."""

import sys
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from signboard.config import configure_utf8_stdio, safe_print


def main() -> None:
    configure_utf8_stdio()
    repo_root = ROOT
    src_html = repo_root / "docs" / "submission" / "cover_src.html"
    out_png = repo_root / "docs" / "submission" / "cover.png"

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        try:
            page = browser.new_page(
                viewport={"width": 1280, "height": 720},
                device_scale_factor=1,
            )
            page.goto(src_html.as_uri(), wait_until="load")
            page.evaluate("() => document.fonts.ready")
            page.screenshot(path=str(out_png))
        finally:
            browser.close()

    safe_print(f"Rendered {out_png}")


if __name__ == "__main__":
    configure_utf8_stdio()
    main()
