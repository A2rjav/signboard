"""Shared pytest fixtures for Signboard unit and integration tests."""

from __future__ import annotations

import os

import pytest

os.environ["SIGNBOARD_SKIP_DOTENV"] = "1"  # must be set before signboard.config is imported

from signboard.models import Hours, Service, ShopSpec, Variant


# Values a developer keeps in a local .env must not leak into the tests: python-dotenv does not
# override a variable that is already set, so blanking them here keeps every run identical to a
# fresh clone with no .env (and guarantees no real model or Twilio call is made).
_LOCAL_ONLY_ENV = (
    "GEMINI_API_KEY",
    "OWNER_WHATSAPP_TO",
    "TWILIO_ACCOUNT_SID",
    "TWILIO_AUTH_TOKEN",
    "TWILIO_WHATSAPP_FROM",
    "WHATSAPP_CUSTOMER_ALLOWLIST",
    "PUBLIC_BASE_URL",
    "HUB_PUBLIC_URL",
    "RUNTIME_PUBLIC_URL",
)


@pytest.fixture(autouse=True)
def _no_local_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _LOCAL_ONLY_ENV:
        monkeypatch.setenv(name, "")


@pytest.fixture
def sample_spec() -> ShopSpec:
    return ShopSpec(
        slug="shree-salon",
        name="Shree Unisex Salon",
        area="Indiranagar",
        city="Bengaluru",
        phone_display="+91 98450 12345",
        hours=Hours(open="10:00", close="20:00", closed_days=[1], breaks=[]),
        chairs=2,
        owner_rules_text="Tuesday closed, after 7pm ₹50 extra, 2 chairs",
        services=[
            Service(
                id="haircut",
                name="Haircut",
                category="Hair & Grooming",
                price_inr=None,
                variants=[
                    Variant(name="Gents", price_inr=300),
                    Variant(name="Ladies", price_inr=500),
                ],
                duration_min=30,
                confidence=1.0,
            ),
            Service(
                id="beard-trim",
                name="Beard Trim & Styling",
                category="Hair & Grooming",
                price_inr=150,
                variants=[],
                duration_min=20,
                confidence=1.0,
            ),
            Service(
                id="hair-spa",
                name="Hair Spa",
                category="Hair Treatment & Colour",
                price_inr=None,
                variants=[
                    Variant(name="Short", price_inr=800),
                    Variant(name="Long", price_inr=1200),
                ],
                duration_min=45,
                confidence=0.95,
            ),
        ],
    )


SAMPLE_RULES_SOURCE = '''
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))

SERVICES = {
    "haircut": {"name": "Haircut", "price_inr": None, "variants": {"gents": 300, "ladies": 500}, "duration_min": 30},
    "beard-trim": {"name": "Beard Trim & Styling", "price_inr": 150, "variants": {}, "duration_min": 20},
    "hair-spa": {"name": "Hair Spa", "price_inr": None, "variants": {"short": 800, "long": 1200}, "duration_min": 45},
}
OPEN_HOUR, OPEN_MIN = 10, 0
CLOSE_HOUR, CLOSE_MIN = 20, 0
CLOSED_DAYS = {1}
CHAIRS = 2

def is_open(start_iso: str, duration_min: int) -> dict:
    if duration_min <= 0:
        return {"ok": False, "reason": "Duration must be positive"}
    try:
        dt = datetime.fromisoformat(start_iso)
    except ValueError:
        return {"ok": False, "reason": "Invalid start_iso"}
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    else:
        dt = dt.astimezone(IST)
    if dt.weekday() in CLOSED_DAYS:
        return {"ok": False, "reason": "Closed on Tuesday"}
    end_dt = dt + timedelta(minutes=duration_min)
    if end_dt.date() != dt.date():
        return {"ok": False, "reason": "Booking extends past closing"}
    open_dt = dt.replace(hour=OPEN_HOUR, minute=OPEN_MIN, second=0, microsecond=0)
    close_dt = dt.replace(hour=CLOSE_HOUR, minute=CLOSE_MIN, second=0, microsecond=0)
    if dt < open_dt or end_dt > close_dt:
        return {"ok": False, "reason": "Outside shop hours (10:00-20:00)"}
    return {"ok": True, "reason": None}

def capacity(start_iso: str) -> int:
    return CHAIRS

def quote(service_id: str, variant: str | None, start_iso: str, extras: list[str]) -> dict:
    svc = SERVICES.get(service_id.strip().lower())
    if svc is None:
        return {"ok": False, "price_inr": None, "breakdown": [], "reason": f"Unknown service: {service_id}"}
    open_res = is_open(start_iso, svc["duration_min"])
    if not open_res["ok"]:
        return {"ok": False, "price_inr": None, "breakdown": [], "reason": open_res["reason"]}
    dt = datetime.fromisoformat(start_iso)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    else:
        dt = dt.astimezone(IST)
    variants = svc["variants"]
    if variants:
        if not variant:
            return {"ok": False, "price_inr": None, "breakdown": [], "reason": f"Variant required: {list(variants.keys())}"}
        v_key = variant.strip().lower()
        base = variants.get(v_key)
        if base is None:
            for k, val in variants.items():
                if v_key in k or k in v_key:
                    base = val
                    break
        if base is None:
            return {"ok": False, "price_inr": None, "breakdown": [], "reason": f"Unknown variant: {variant}"}
        breakdown = [f"{svc['name']} ({variant}): ₹{base}"]
    else:
        if variant:
            return {"ok": False, "price_inr": None, "breakdown": [], "reason": f"Service does not have variant: {variant}"}
        base = svc["price_inr"]
        breakdown = [f"{svc['name']}: ₹{base}"]
    total = int(base)
    if dt.hour >= 19:
        total += 50
        breakdown.append("After 7 PM surcharge: ₹50")
    return {"ok": True, "price_inr": total, "breakdown": breakdown, "reason": None}

def unknown_policies() -> list[str]:
    return []
'''
