"""Export docs/submission/slides.html to a 1920x1080 PDF via system Chrome."""

import sys
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from signboard.config import configure_utf8_stdio, safe_print

SLIDES_HTML = ROOT / "docs" / "submission" / "slides.html"
SLIDES_PDF = ROOT / "docs" / "submission" / "slides.pdf"


def main() -> None:
    configure_utf8_stdio()
    if not SLIDES_HTML.exists():
        raise FileNotFoundError(f"Missing slides HTML: {SLIDES_HTML}")

    SLIDES_PDF.parent.mkdir(parents=True, exist_ok=True)
    file_url = SLIDES_HTML.resolve().as_uri()

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        try:
            page = browser.new_page(viewport={"width": 1920, "height": 1080})
            page.goto(file_url, wait_until="networkidle")
            page.evaluate("() => document.fonts.ready")
            page.emulate_media(media="print")
            page.pdf(
                path=str(SLIDES_PDF),
                width="1920px",
                height="1080px",
                print_background=True,
                prefer_css_page_size=True,
                margin={"top": "0px", "right": "0px", "bottom": "0px", "left": "0px"},
            )
        finally:
            browser.close()

    safe_print(f"Exported {SLIDES_PDF}")


if __name__ == "__main__":
    configure_utf8_stdio()
    main()
