"""Onboarding pipeline orchestration (rules generation, staging, runtime promotion)."""

from __future__ import annotations

import logging
import os
from typing import Any, Callable

import httpx

from signboard import rules_gen
from signboard.config import get_settings
from signboard.hub.whatsapp import HubEventBus
from signboard.models import ShopSpec, StagingReport
from signboard.staging.local import run_local_staging

logger = logging.getLogger(__name__)


def run_rules_and_staging(
    spec: ShopSpec,
    owner_rules_text: str,
    bus: HubEventBus | None = None,
    staging_fn: Callable[[ShopSpec, str], StagingReport] | None = None,
) -> tuple[str, StagingReport]:
    """Generate rules.py, stage it, and auto-regenerate once if staging finds failures."""
    updated_spec = spec.model_copy(update={"owner_rules_text": owner_rules_text})
    runner = staging_fn or run_local_staging

    rules_source = rules_gen.generate_rules(updated_spec, owner_rules_text)
    if bus:
        bus.update_pipeline(
            "rules_generated",
            {"status": "done", "attempt": 1, "spec_version": updated_spec.spec_version},
        )

    report = runner(updated_spec, rules_source)
    attempts = [
        {
            "attempt": 1,
            "passed": len(report.failures) == 0,
            "failures": list(report.failures),
            "duration_s": report.duration_s,
        }
    ]

    if report.failures:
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
        report = runner(updated_spec, rules_source)
        attempts.append(
            {
                "attempt": 2,
                "passed": len(report.failures) == 0,
                "failures": list(report.failures),
                "duration_s": report.duration_s,
            }
        )

    report = report.model_copy(update={"attempts": attempts})
    rules_gen.save_rules_version(updated_spec.slug, rules_source)

    if bus:
        bus.update_pipeline("staging", report.model_dump())

    return rules_source, report


def promote_to_runtime(
    spec: ShopSpec,
    rules_source: str,
    runtime_url: str | None = None,
    runtime_token: str | None = None,
    bus: HubEventBus | None = None,
) -> dict[str, Any]:
    """Push the validated shop bundle to the shop runtime."""
    settings = get_settings()
    rt_url = (runtime_url or os.environ.get("RUNTIME_URL") or settings.runtime_url).rstrip("/")
    token = runtime_token or os.environ.get("RUNTIME_TOKEN") or settings.runtime_token
    public_base = (os.environ.get("PUBLIC_BASE_URL") or rt_url).rstrip("/")

    resp = httpx.put(
        f"{rt_url}/internal/shops/{spec.slug}",
        json={"spec": spec.model_dump(), "rules_source": rules_source},
        headers={"X-Runtime-Token": token},
        timeout=15.0,
    )
    resp.raise_for_status()
    live_url = f"{public_base}/s/{spec.slug}"
    mcp_url = f"{public_base}/s/{spec.slug}/mcp"

    result = {
        "ok": True,
        "slug": spec.slug,
        "live_url": live_url,
        "mcp_url": mcp_url,
        "runtime": resp.json(),
    }
    if bus:
        bus.update_pipeline("promoted", result)
    return result
