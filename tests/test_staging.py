"""Tests for the staging contract suite and local subprocess runner."""

from __future__ import annotations

from signboard.models import ShopSpec
from signboard.staging.local import run_local_staging
from tests.conftest import SAMPLE_RULES_SOURCE


def test_local_staging_suite_all_checks_pass(sample_spec: ShopSpec) -> None:
    report = run_local_staging(sample_spec, SAMPLE_RULES_SOURCE)
    assert report.provider == "local"
    assert report.failures == [], f"Unexpected failures: {report.failures}"
    assert len(report.checks) == 7
    assert all(c.passed for c in report.checks)
    # sample_spec has haircut, beard-trim, hair-spa; missing facial, bridal, threading
    assert "bridal" in report.demand_gaps
    assert "facial" in report.demand_gaps
    assert "threading" in report.demand_gaps
