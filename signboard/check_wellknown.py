"""Live smoke check for the Wellknown Network adapter.

Usage:
    python -m signboard.check_wellknown
    python -m signboard.check_wellknown --submit https://your-host/s/shree-salon/.well-known/agent-card.json
"""

from __future__ import annotations

import argparse
import os
import sys

from dotenv import load_dotenv

from signboard import wellknown
from signboard.config import configure_utf8_stdio, safe_print


def main() -> int:
    configure_utf8_stdio()

    load_dotenv()

    parser = argparse.ArgumentParser(description="Smoke-check Wellknown adapter")
    parser.add_argument("--submit", metavar="CARD_URL", help="Submit an Agent Card URL live")
    args = parser.parse_args()

    api_key = (os.environ.get("WELLKNOWN_API_KEY") or "").strip()
    safe_print("=== Wellknown Auth ===")
    if api_key:
        safe_print("WELLKNOWN_API_KEY: set (raises rate limits; required for POST /receipts & PATCH /agents/{id})")
    else:
        safe_print(
            "WELLKNOWN_API_KEY: not set (optional for search/resolve/submit/claims; "
            "get a key at https://wellknown.network/dashboard/keys or via an anonymous claim)"
        )

    safe_print("\n=== Live Search: 'salon booking' ===")
    try:
        sr = wellknown.search("salon booking", limit=3)
        safe_print(f"total={sr.get('total')} tookMs={sr.get('tookMs')}")
        for hit in sr.get("results", []):
            safe_print(
                f"  - {hit.get('handle')} ({hit.get('id')}) status={hit.get('status')} "
                f"protocols={hit.get('protocols')} endpoint={hit.get('primaryEndpointUrl')}"
            )
    except wellknown.WellknownError as exc:
        safe_print(f"Search failed: {exc}")
        return 1

    safe_print("\n=== Live Resolve: 'salon booking' ===")
    try:
        rr = wellknown.resolve("salon booking", require_live=False, limit=3)
        rec = rr.get("recommendation")
        safe_print(f"recommendation={rec}")
        for cand in rr.get("candidates", []):
            safe_print(
                f"  - {cand.get('handle')} callable={cand.get('callable')} "
                f"status={cand.get('status')} score={cand.get('score')}"
            )
    except wellknown.WellknownError as exc:
        safe_print(f"Resolve failed: {exc}")
        return 1

    safe_print("\n=== Submit + Claim Requirements (from docs) ===")
    safe_print("  1. Submit: POST https://wellknown.network/api/v1/submit with {'cardUrl': '...'} or {'manifest': {...}}")
    safe_print("     (Anonymous limit: 5/hr; creates unverified record + returns agent.handle and claimUrl)")
    safe_print("  2. Start claim: POST https://wellknown.network/api/v1/claims with {'agent': '<handle>', 'method': 'well_known_file'}")
    safe_print("     Returns claim.instructions.snippet ('wellknown-verify=<token>') and claim.verify.authorization (Bearer verifySecret).")
    safe_print("  3. Publish proof: for a sub-path cardUrl (https://host/s/<slug>/.well-known/agent-card.json),")
    safe_print("     serve https://host/.well-known/wellknown-verify.txt at the ORIGIN ROOT containing 'wellknown-verify=<token>'.")
    safe_print("  4. Verify: POST https://wellknown.network/api/v1/claims/<claim_id>/verify with Authorization: Bearer <verifySecret>")
    safe_print("     Returns verified=True and owner apiKey (wk_live_...) once; pass that key on later claims so all shops share one owner.")

    if args.submit:
        safe_print(f"\n=== Live Submit: {args.submit} ===")
        try:
            sub = wellknown.submit(card_url=args.submit)
            safe_print(f"status={sub.get('status')} agent={sub.get('agent')} claimUrl={sub.get('claimUrl')}")
            if sub.get("note"):
                safe_print(f"note={sub.get('note')}")
        except wellknown.WellknownError as exc:
            safe_print(f"Submit failed: {exc}")
            return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
