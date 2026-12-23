"""One-command demo reset for Signboard 2.0 video retakes."""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

import httpx

from signboard import state
from signboard.config import configure_utf8_stdio, get_settings, safe_print
from signboard.demo_shops import get_demo_shop_bundles
from signboard.runtime.store import RuntimeStore


def _raise_for_status_with_token_hint(resp: httpx.Response, var_name: str = "RUNTIME_TOKEN") -> None:
    if resp.status_code == 401:
        detail = ""
        try:
            detail = str(resp.json().get("detail") or "")
        except Exception:
            detail = resp.text.strip()
        raise RuntimeError(
            f"401 Unauthorized from {resp.request.url} ({detail or 'invalid or missing token'}). "
            f"Check {var_name} in your environment or .env so it matches the running server."
        )
    resp.raise_for_status()


def reset_local_demo(
    *,
    db_path: Path | None = None,
    shops_dir: Path | None = None,
) -> dict:
    """Reset local SQLite store, remove non-seed shops, clear stale remote state, and seed all 5 demo shops."""
    state.clear_remote_deployment_state(
        (db_path.parent / "state.json") if db_path is not None else None
    )
    store = RuntimeStore(db_path=db_path, shops_dir=shops_dir)
    cleared_bookings = store.reset_all_bookings()
    bundles = get_demo_shop_bundles()
    seed_slugs = {spec.slug for spec, _ in bundles}

    removed_shops: list[str] = []
    for existing in store.list_shops():
        slug = existing["slug"]
        if slug not in seed_slugs:
            if store.delete_shop(slug):
                removed_shops.append(slug)
    if store.shops_dir.is_dir():
        for child in sorted(store.shops_dir.iterdir()):
            if child.is_dir() and child.name not in seed_slugs:
                shutil.rmtree(child, ignore_errors=True)
                if child.name not in removed_shops:
                    removed_shops.append(child.name)

    seeded_slugs: list[str] = []
    for spec, rules_source in bundles:
        store.upsert_shop(spec=spec, rules_source=rules_source)
        seeded_slugs.append(spec.slug)
    return {
        "ok": True,
        "cleared_bookings": cleared_bookings,
        "seeded_shops": seeded_slugs,
        "removed_shops": removed_shops,
        "db_path": str(store.db_path),
    }


def reset_remote_demo(
    runtime_url: str,
    runtime_token: str,
    hub_url: str | None = None,
) -> dict:
    """Remove non-seed shops, push all 5 seeded demo shops to a running runtime HTTP server, and reset bookings."""
    base = runtime_url.rstrip("/")
    headers = {"X-Runtime-Token": runtime_token}
    bundles = get_demo_shop_bundles()
    seed_slugs = {spec.slug for spec, _ in bundles}
    seeded: list[str] = []
    removed: list[str] = []
    with httpx.Client(timeout=15.0) as client:
        existing_slugs: list[str] = []
        list_resp = client.get(f"{base}/internal/shops", headers=headers)
        if list_resp.status_code == 404:
            card_resp = client.get(f"{base}/.well-known/agent-card.json")
            if card_resp.status_code == 200:
                existing_slugs = [
                    str(s.get("slug") or "")
                    for s in (card_resp.json().get("shops") or [])
                    if isinstance(s, dict) and s.get("slug")
                ]
        else:
            _raise_for_status_with_token_hint(list_resp, "RUNTIME_TOKEN")
            existing_slugs = [
                str(s.get("slug") or "")
                for s in (list_resp.json().get("shops") or [])
                if isinstance(s, dict) and s.get("slug")
            ]

        for slug in existing_slugs:
            if slug and slug not in seed_slugs:
                del_resp = client.delete(f"{base}/internal/shops/{slug}", headers=headers)
                _raise_for_status_with_token_hint(del_resp, "RUNTIME_TOKEN")
                removed.append(slug)

        for spec, rules_source in bundles:
            put_resp = client.put(
                f"{base}/internal/shops/{spec.slug}",
                json={"spec": spec.model_dump(), "rules_source": rules_source},
                headers=headers,
            )
            _raise_for_status_with_token_hint(put_resp, "RUNTIME_TOKEN")
            post_resp = client.post(
                f"{base}/internal/shops/{spec.slug}/reset-bookings",
                headers=headers,
            )
            _raise_for_status_with_token_hint(post_resp, "RUNTIME_TOKEN")
            seeded.append(spec.slug)

        if hub_url:
            try:
                hub_resp = client.post(
                    f"{hub_url.rstrip('/')}/api/demo/reset",
                    headers={"X-Admin-Token": runtime_token},
                )
                if hub_resp.status_code == 401:
                    _raise_for_status_with_token_hint(hub_resp, "ADMIN_TOKEN / RUNTIME_TOKEN")
            except httpx.RequestError:
                pass
    return {"ok": True, "runtime_url": base, "seeded_shops": seeded, "removed_shops": removed}


def main() -> int:
    parser = argparse.ArgumentParser(description="Reset Signboard 2.0 demo shops & bookings")
    parser.add_argument("--runtime-url", help="Optional running runtime URL to sync over HTTP")
    parser.add_argument("--hub-url", help="Optional running hub URL to reset as well")
    args = parser.parse_args()

    settings = get_settings()
    try:
        if args.runtime_url:
            res = reset_remote_demo(
                runtime_url=args.runtime_url,
                runtime_token=settings.runtime_token,
                hub_url=args.hub_url,
            )
        else:
            res = reset_local_demo()
    except (RuntimeError, httpx.HTTPError) as exc:
        safe_print(f"Demo reset failed: {exc}", file=sys.stderr)
        return 1
    removed_note = f" (removed {len(res['removed_shops'])}: {', '.join(res['removed_shops'])})" if res.get("removed_shops") else ""
    safe_print(f"Demo reset complete: {len(res['seeded_shops'])} shops ready ({', '.join(res['seeded_shops'])}){removed_note}.")
    return 0


if __name__ == "__main__":
    configure_utf8_stdio()
    raise SystemExit(main())
