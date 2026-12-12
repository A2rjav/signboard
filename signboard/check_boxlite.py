"""Smoke check for the BoxLite Cloud REST adapter.

Usage:
    python -m signboard.check_boxlite
"""

from __future__ import annotations

import os
import sys
import time

import httpx
from dotenv import load_dotenv

from signboard.deploy import boxlite


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    load_dotenv()
    api_key = (os.environ.get("BOXLITE_API_KEY") or "").strip()
    if not api_key:
        print("=== BoxLite Auth Missing ===")
        print("Needed: BOXLITE_API_KEY in .env (starts with blk_live_...)")
        print("Where to get it:")
        print("  https://app.boxlite.ai -> API Keys -> Create Key")
        print("  (REST base URL: https://api.boxlite.ai, optional override via BOXLITE_REST_URL)")
        print("Skipping live box create/public-url check.")
        return 1

    name = f"signboard-check-{int(time.time())}"
    box_id: str | None = None
    try:
        info = boxlite.ensure_box(name, auto_stop_minutes=0)
        box_id = str(info.get("id") or info.get("box_id"))
        print(f"box id={box_id} name={info.get('name', name)} auto_stop={info.get('auto_stop')}")

        boxlite.exec(
            box_id,
            "nohup python3 -m http.server 18080 --bind 0.0.0.0 > /tmp/check_http.log 2>&1 &",
            wait=False,
        )
        url = boxlite.public_url(box_id, 18080)
        print(f"public_url={url}")

        # Doc: docs/vendor/boxlite/llms-full.txt (cloud/managed-domains):
        #   X-BoxLite-Skip-Preview-Warning: true skips the preview notice for scripted requests.
        last_err: str | None = None
        for _ in range(15):
            try:
                resp = httpx.get(
                    url,
                    headers={"X-BoxLite-Skip-Preview-Warning": "true"},
                    timeout=10.0,
                    follow_redirects=True,
                )
                print(f"GET {url} -> {resp.status_code}")
                break
            except httpx.HTTPError as exc:
                last_err = str(exc)
                time.sleep(1.0)
        else:
            print(f"GET {url} failed: {last_err}")
            return 1

        try:
            auto_stop_res = boxlite.set_auto_stop(box_id, 0)
            print(f"auto_stop_check={auto_stop_res}")
        except boxlite.BoxliteError as exc:
            print(f"auto_stop_check={exc}")

        return 0
    except boxlite.BoxliteError as exc:
        print(f"BoxLite check failed: {exc}")
        return 1
    finally:
        if box_id:
            try:
                boxlite.remove_box(box_id, force=True)
                print(f"removed {box_id}")
            except boxlite.BoxliteError as exc:
                print(f"cleanup failed for {box_id}: {exc}")


if __name__ == "__main__":
    raise SystemExit(main())
