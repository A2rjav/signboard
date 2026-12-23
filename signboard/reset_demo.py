"""One-command demo reset for Signboard 2.0 video retakes."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import httpx

from signboard.config import get_settings
from signboard.demo_shops import get_demo_shop_bundles
from signboard.runtime.store import RuntimeStore


def reset_local_demo(
    *,
    db_path: Path | None = None,
    shops_dir: Path | None = None,
    approved_date: str = "2026-12-23",
) -> dict:
    """Reset local SQLite store and seed all 5 demo shops with zero bookings/holds."""
    store = RuntimeStore(db_path=db_path, shops_dir=shops_dir)
    cleared_bookings = store.reset_all_bookings()
    seeded_slugs: list[str] = []
    for spec, rules_source in get_demo_shop_bundles(approved_date=approved_date):
        store.upsert_shop(spec=spec, rules_source=rules_source)
        seeded_slugs.append(spec.slug)
    return {
        "ok": True,
        "cleared_bookings": cleared_bookings,
        "seeded_shops": seeded_slugs,
        "db_path": str(store.db_path),
    }


def reset_remote_demo(
    runtime_url: str,
    runtime_token: str,
    hub_url: str | None = None,
    approved_date: str = "2026-12-23",
) -> dict:
    """Push all 5 seeded demo shops to a running runtime HTTP server and reset bookings."""
    base = runtime_url.rstrip("/")
    headers = {"X-Runtime-Token": runtime_token}
    seeded: list[str] = []
    with httpx.Client(timeout=15.0) as client:
        for spec, rules_source in get_demo_shop_bundles(approved_date=approved_date):
            client.put(
                f"{base}/internal/shops/{spec.slug}",
                json={"spec": spec.model_dump(), "rules_source": rules_source},
                headers=headers,
            ).raise_for_status()
            client.post(
                f"{base}/internal/shops/{spec.slug}/reset-bookings",
                headers=headers,
            ).raise_for_status()
            seeded.append(spec.slug)
        if hub_url:
            try:
                client.post(
                    f"{hub_url.rstrip('/')}/api/demo/reset",
                    headers={"X-Admin-Token": runtime_token},
                )
            except httpx.HTTPError:
                pass
    return {"ok": True, "runtime_url": base, "seeded_shops": seeded}


def main() -> int:
    parser = argparse.ArgumentParser(description="Reset Signboard 2.0 demo shops & bookings")
    parser.add_argument("--runtime-url", help="Optional running runtime URL to sync over HTTP")
    parser.add_argument("--hub-url", help="Optional running hub URL to reset as well")
    parser.add_argument("--date", default="2026-12-23", help="approved_by_owner_on date (YYYY-MM-DD)")
    args = parser.parse_args()

    settings = get_settings()
    if args.runtime_url:
        res = reset_remote_demo(
            runtime_url=args.runtime_url,
            runtime_token=settings.runtime_token,
            hub_url=args.hub_url,
            approved_date=args.date,
        )
    else:
        res = reset_local_demo(approved_date=args.date)
    print(f"Demo reset complete: {len(res['seeded_shops'])} shops ready ({', '.join(res['seeded_shops'])}).")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
