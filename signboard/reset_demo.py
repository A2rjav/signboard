"""One-command demo reset for Signboard 2.0 video retakes."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import httpx

from signboard import state
from signboard.config import get_settings
from signboard.demo_shops import get_demo_shop_bundles
from signboard.runtime.store import RuntimeStore


def reset_local_demo(
    *,
    db_path: Path | None = None,
    shops_dir: Path | None = None,
) -> dict:
    """Reset local SQLite store, clear stale remote state, and seed all 5 demo shops."""
    state.clear_remote_deployment_state(
        (db_path.parent / "state.json") if db_path is not None else None
    )
    store = RuntimeStore(db_path=db_path, shops_dir=shops_dir)
    cleared_bookings = store.reset_all_bookings()
    seeded_slugs: list[str] = []
    for spec, rules_source in get_demo_shop_bundles():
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
) -> dict:
    """Push all 5 seeded demo shops to a running runtime HTTP server and reset bookings."""
    base = runtime_url.rstrip("/")
    headers = {"X-Runtime-Token": runtime_token}
    seeded: list[str] = []
    with httpx.Client(timeout=15.0) as client:
        for spec, rules_source in get_demo_shop_bundles():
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
    args = parser.parse_args()

    settings = get_settings()
    if args.runtime_url:
        res = reset_remote_demo(
            runtime_url=args.runtime_url,
            runtime_token=settings.runtime_token,
            hub_url=args.hub_url,
        )
    else:
        res = reset_local_demo()
    print(f"Demo reset complete: {len(res['seeded_shops'])} shops ready ({', '.join(res['seeded_shops'])}).")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
