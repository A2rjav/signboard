"""Onboarding pipeline orchestration (rules generation, staging, runtime promotion, Wellknown)."""

from __future__ import annotations

import logging
import os
from typing import Any, Callable

import httpx

from signboard import rules_gen, state, wellknown
from signboard.config import get_settings
from signboard.deploy import boxlite
from signboard.hub.whatsapp import HubEventBus
from signboard.models import CheckResult, ShopSpec, StagingReport
from signboard.staging import sandcovery
from signboard.staging.local import run_local_staging

logger = logging.getLogger(__name__)


def _select_staging_runner(
    staging_fn: Callable[[ShopSpec, str], StagingReport] | None,
) -> tuple[str, Callable[[ShopSpec, str], StagingReport]]:
    if staging_fn is not None:
        return "custom", staging_fn
    mode = os.environ.get("STAGING", "local").strip().lower()
    if mode == "sandcovery":
        return "sandcovery", sandcovery.run_sandcovery_staging
    return "local", run_local_staging


def run_rules_and_staging(
    spec: ShopSpec,
    owner_rules_text: str,
    bus: HubEventBus | None = None,
    staging_fn: Callable[[ShopSpec, str], StagingReport] | None = None,
) -> tuple[str, StagingReport]:
    """Generate rules.py, stage it, and auto-regenerate once if staging finds failures."""
    updated_spec = spec.model_copy(update={"owner_rules_text": owner_rules_text})
    mode, runner = _select_staging_runner(staging_fn)

    rules_source = rules_gen.generate_rules(updated_spec, owner_rules_text)
    if bus:
        bus.update_pipeline(
            "rules_generated",
            {"status": "done", "attempt": 1, "spec_version": updated_spec.spec_version},
        )

    def _run_once(current_rules: str) -> StagingReport:
        try:
            return runner(updated_spec, current_rules)
        except sandcovery.SandcoveryError as exc:
            msg = str(exc)
            logger.warning("Sandcovery staging failed: %s", msg)
            return StagingReport(
                provider="sandcovery",
                checks=[CheckResult(name="sandcovery_sandbox", passed=False, detail=msg)],
                failures=[msg],
            )

    report = _run_once(rules_source)
    attempts = [
        {
            "attempt": 1,
            "passed": len(report.failures) == 0,
            "failures": list(report.failures),
            "duration_s": report.duration_s,
            "sandbox_attempts": list(report.attempts),
        }
    ]

    if report.failures and (
        mode != "sandcovery"
        or not any(c.name == "sandcovery_sandbox" and not c.passed for c in report.checks)
    ):
        logger.info("Staging found %d failure(s); regenerating rules once...", len(report.failures))
        rules_source = rules_gen.generate_rules(
            updated_spec,
            owner_rules_text,
            failures=report.failures,
        )
        if bus:
            bus.update_pipeline(
                "rules_generated",
                {"status": "done", "attempt": 2, "spec_version": updated_spec.spec_version},
            )
        report = _run_once(rules_source)
        attempts.append(
            {
                "attempt": 2,
                "passed": len(report.failures) == 0,
                "failures": list(report.failures),
                "duration_s": report.duration_s,
                "sandbox_attempts": list(report.attempts),
            }
        )

    report = report.model_copy(update={"attempts": attempts})
    rules_gen.save_rules_version(updated_spec.slug, rules_source)
    state.save_staging_report(updated_spec.slug, report)

    if bus:
        bus.update_pipeline("staging", report.model_dump())

    return rules_source, report


def build_shop_wellknown_manifest(spec: ShopSpec, public_base: str) -> dict[str, Any]:
    """Build a Wellknown ManifestSubmission body from a shop's AgentCard and MCP endpoint."""
    from signboard.runtime.pages import build_shop_agent_card

    base = public_base.rstrip("/")
    card = build_shop_agent_card(spec, base)
    tags = ["salon", "booking", "mcp", spec.slug, spec.city.lower()]
    if spec.is_demo:
        tags.append("demo")
    return {
        "name": spec.name,
        "kind": "agent",
        "summary": str(card["description"])[:300],
        "description": str(card["description"])[:4000],
        "homepage": f"{base}/s/{spec.slug}",
        "publisher": {"name": spec.name, "url": f"{base}/s/{spec.slug}"},
        "protocols": ["mcp", "a2a"],
        "tags": tags,
        "endpoints": [
            {"url": f"{base}/s/{spec.slug}/mcp", "type": "mcp_streamable_http", "auth": "none"},
            {
                "url": f"{base}/s/{spec.slug}/.well-known/agent-card.json",
                "type": "a2a",
                "auth": "none",
            },
        ],
        "skills": [
            {
                "name": str(sk["name"]),
                "description": str(sk["description"]),
                "tags": list(sk.get("tags") or []),
            }
            for sk in card.get("skills") or []
        ],
    }


def submit_to_wellknown(
    spec: ShopSpec,
    public_base: str,
    runtime_url: str,
    runtime_token: str,
    *,
    bus: HubEventBus | None = None,
) -> dict[str, Any]:
    """Submit a promoted shop's AgentCard to Wellknown, verify well_known_file claim, and persist owner key."""
    card_url = f"{public_base.rstrip('/')}/s/{spec.slug}/.well-known/agent-card.json"
    extra_headers = {
        "X-Runtime-Token": runtime_token,
        "X-BoxLite-Skip-Preview-Warning": "true",
    }
    try:
        try:
            sub = wellknown.submit(card_url=card_url)
        except wellknown.WellknownError as exc:
            # Wellknown requires origin-root /.well-known/ for cardUrl; fall back to inline manifest
            # for multi-tenant /s/<slug>/ shops so the shop's own MCP + A2A URLs and DEMO metadata register.
            if exc.status_code == 422 or exc.code == "invalid_card_url":
                sub = wellknown.submit(manifest=build_shop_wellknown_manifest(spec, public_base))
            else:
                raise
        agent = sub.get("agent") or {}
        agent_id = agent.get("id")
        handle = agent.get("handle")
        target_ref = str(handle or agent_id or spec.slug)

        claim_start = wellknown.start_claim(target_ref, method="well_known_file")
        claim = claim_start.get("claim") or {}
        claim_id = str(claim.get("id") or "")
        instructions = claim.get("instructions") or {}
        snippet = str(instructions.get("snippet") or "").strip()
        verify_auth = str((claim.get("verify") or {}).get("authorization") or "").strip()

        if snippet:
            state.update_state({"wellknown": {"verify_tokens": {spec.slug: snippet}}})
            put_verify = httpx.put(
                f"{runtime_url.rstrip('/')}/internal/wellknown/verify",
                json={"snippet": snippet},
                headers=extra_headers,
                timeout=15.0,
                follow_redirects=True,
            )
            put_verify.raise_for_status()

        verify_res = wellknown.verify_claim(claim_id, verify_secret=verify_auth or None)
        claim_verified = bool(verify_res.get("verified"))

        api_key_obj = verify_res.get("apiKey") or {}
        minted_key = str(api_key_obj.get("plaintext") or "").strip()
        if minted_key:
            # Never print or emit the minted wk_live_ owner key; persist only in data/state.json.
            state.update_state({"wellknown": {"api_key": minted_key}})

        try:
            st = wellknown.status(target_ref)
            wk_status = str(st.get("status") or ("live" if claim_verified else "unknown"))
        except wellknown.WellknownError:
            wk_status = "live" if claim_verified else "submitted"

        try:
            httpx.patch(
                f"{runtime_url.rstrip('/')}/internal/shops/{spec.slug}/wellknown",
                json={"wellknown_status": wk_status, "wellknown_id": agent_id},
                headers=extra_headers,
                timeout=10.0,
                follow_redirects=True,
            ).raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("Failed to update Wellknown badge on runtime: %s", exc)

        shop_record = {
            "agent_id": agent_id,
            "handle": handle,
            "status": wk_status,
            "claimVerified": claim_verified,
            "claim_id": claim_id,
            "card_url": card_url,
            "mcp_url": f"{public_base.rstrip('/')}/s/{spec.slug}/mcp",
        }
        state.record_wellknown_shop(spec.slug, shop_record)

        timeline_payload = {
            "ok": True,
            "agent_id": agent_id,
            "handle": handle,
            "status": wk_status,
            "claimVerified": claim_verified,
            "card_url": card_url,
        }
        if bus:
            bus.update_pipeline("wellknown", timeline_payload)
        return timeline_payload
    except (wellknown.WellknownError, httpx.HTTPError) as exc:
        err_payload = {
            "ok": False,
            "status": "error",
            "agent_id": None,
            "handle": None,
            "claimVerified": False,
            "card_url": card_url,
            "error": str(exc),
        }
        if bus:
            bus.update_pipeline("wellknown", err_payload)
        return err_payload


def promote_to_runtime(
    spec: ShopSpec,
    rules_source: str,
    runtime_url: str | None = None,
    runtime_token: str | None = None,
    bus: HubEventBus | None = None,
) -> dict[str, Any]:
    """Push the validated shop bundle to the local or BoxLite runtime, and optionally submit to Wellknown."""
    settings = get_settings()
    deploy_mode = os.environ.get("DEPLOY", "local").strip().lower()
    token = runtime_token or os.environ.get("RUNTIME_TOKEN") or settings.runtime_token
    bundle = {"spec": spec.model_dump(), "rules_source": rules_source}

    if deploy_mode == "boxlite":
        try:
            hub_box = boxlite.ensure_hub_box()
            rt_box = boxlite.ensure_runtime_box(runtime_token=token)
            rt_url = str(rt_box["public_url"]).rstrip("/")
            public_base = rt_url
            if bus:
                bus.update_pipeline(
                    "boxlite",
                    {
                        "status": "done",
                        "box_id": rt_box["box_id"],
                        "name": rt_box.get("name", "signboard-runtime"),
                        "public_url": rt_url,
                        "auto_stop": rt_box.get("auto_stop", 0),
                        "hub_box": hub_box,
                    },
                )
            rt_resp = boxlite.promote(
                spec.slug,
                bundle,
                runtime_url=rt_url,
                runtime_token=token,
            )
        except (boxlite.BoxliteError, httpx.HTTPError) as exc:
            err = str(exc)
            if bus:
                bus.update_pipeline("boxlite", {"status": "error", "error": err})
            return {"ok": False, "slug": spec.slug, "error": err, "deploy_mode": "boxlite"}
    else:
        rt_url = (runtime_url or os.environ.get("RUNTIME_URL") or settings.runtime_url).rstrip("/")
        public_base = (os.environ.get("PUBLIC_BASE_URL") or rt_url).rstrip("/")
        resp = httpx.put(
            f"{rt_url}/internal/shops/{spec.slug}",
            json=bundle,
            headers={"X-Runtime-Token": token},
            timeout=15.0,
        )
        resp.raise_for_status()
        rt_resp = resp.json()

    live_url = f"{public_base}/s/{spec.slug}"
    mcp_url = f"{public_base}/s/{spec.slug}/mcp"

    result: dict[str, Any] = {
        "ok": True,
        "slug": spec.slug,
        "deploy_mode": deploy_mode,
        "runtime_url": rt_url,
        "live_url": live_url,
        "mcp_url": mcp_url,
        "runtime": rt_resp,
    }
    if bus:
        bus.update_pipeline("promoted", result)

    if os.environ.get("WELLKNOWN_SUBMIT", "0").strip() == "1":
        wk_res = submit_to_wellknown(
            spec,
            public_base=public_base,
            runtime_url=rt_url,
            runtime_token=token,
            bus=bus,
        )
        result["wellknown"] = wk_res

    return result
