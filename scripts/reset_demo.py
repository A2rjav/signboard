"""Thin wrapper script for `python scripts/reset_demo.py`."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from signboard.config import configure_utf8_stdio
from signboard.reset_demo import main

if __name__ == "__main__":
    configure_utf8_stdio()
    raise SystemExit(main())
