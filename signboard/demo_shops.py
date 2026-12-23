"""Five seeded demo shops for Signboard 2.0 (3 competing Indiranagar salons, 1 clinic, 1 tuition centre).

All five are explicitly marked is_demo=True with verification_label='Demo owner (team member)'
so no unearned 'verified' badge is ever shown.
"""

from __future__ import annotations

import json
from pathlib import Path

from signboard.config import PROJECT_ROOT, get_settings
from signboard.models import Hours, Service, ShopSpec, Variant


def get_demo_owner_id() -> str:
    """Return OWNER_WHATSAPP_TO from settings when set, else 'demo-owner'."""
    owner = get_settings().owner_whatsapp_to.strip()
    return owner if owner else "demo-owner"


def build_rules_source(
    spec: ShopSpec,
    *,
    surcharge_start_hour: int | None = None,
    surcharge_inr: int = 0,
    surcharge_label: str = "Evening surcharge",
) -> str:
    """Emit a clean AST-safe deterministic rules.py module for a ShopSpec."""
    services_dict: dict[str, dict] = {}
    for svc in spec.services:
        variants_map = {v.name.lower(): v.price_inr for v in svc.variants}
        services_dict[svc.id] = {
            "name": svc.name,
            "price_inr": svc.price_inr,
            "variants": variants_map,
            "duration_min": svc.duration_min,
        }
    open_h, open_m = [int(x) for x in spec.hours.open.split(":")]
    close_h, close_m = [int(x) for x in spec.hours.close.split(":")]
    latest_booking: tuple[int, int] | None = None
    if spec.hours.latest_booking:
        lb_h, lb_m = [int(x) for x in spec.hours.latest_booking.split(":")]
        latest_booking = (lb_h, lb_m)
    closed_days = sorted(set(spec.hours.closed_days))
    services_lit = json.dumps(services_dict, indent=4, ensure_ascii=False)
    # Replace JSON null/true/false with Python literals
    services_lit = (
        services_lit.replace(": null", ": None")
        .replace(": true", ": True")
        .replace(": false", ": False")
    )
    return f'''from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))

SERVICES = {services_lit}
OPEN_HOUR, OPEN_MIN = {open_h}, {open_m}
CLOSE_HOUR, CLOSE_MIN = {close_h}, {close_m}
LATEST_BOOKING = {latest_booking!r}
CLOSED_DAYS = {set(closed_days)!r}
CHAIRS = {spec.chairs}
SURCHARGE_START_HOUR = {surcharge_start_hour!r}
SURCHARGE_INR = {int(surcharge_inr)}
SURCHARGE_LABEL = {surcharge_label!r}
DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _parse_ist(start_iso: str) -> datetime:
    dt = datetime.fromisoformat(start_iso.strip())
    if dt.tzinfo is None:
        return dt.replace(tzinfo=IST)
    return dt.astimezone(IST)


def is_open(start_iso: str, duration_min: int) -> dict:
    if duration_min <= 0:
        return {{"ok": False, "reason": "Duration must be positive"}}
    try:
        dt = _parse_ist(start_iso)
    except ValueError:
        return {{"ok": False, "reason": "Invalid start_iso"}}
    if dt.weekday() in CLOSED_DAYS:
        return {{"ok": False, "reason": f"Closed on {{DAY_NAMES[dt.weekday()]}}"}}
    open_dt = dt.replace(hour=OPEN_HOUR, minute=OPEN_MIN, second=0, microsecond=0)
    close_dt = dt.replace(hour=CLOSE_HOUR, minute=CLOSE_MIN, second=0, microsecond=0)
    if dt < open_dt:
        return {{"ok": False, "reason": f"Outside hours ({{OPEN_HOUR:02d}}:{{OPEN_MIN:02d}}-{{CLOSE_HOUR:02d}}:{{CLOSE_MIN:02d}})"}}
    if LATEST_BOOKING is not None:
        latest_dt = dt.replace(hour=LATEST_BOOKING[0], minute=LATEST_BOOKING[1], second=0, microsecond=0)
        if dt > latest_dt:
            return {{"ok": False, "reason": f"After latest booking time ({{LATEST_BOOKING[0]:02d}}:{{LATEST_BOOKING[1]:02d}})"}}
        return {{"ok": True, "reason": None}}
    end_dt = dt + timedelta(minutes=duration_min)
    if end_dt.date() != dt.date():
        return {{"ok": False, "reason": "Booking extends past closing"}}
    if end_dt > close_dt:
        return {{"ok": False, "reason": f"Outside hours ({{OPEN_HOUR:02d}}:{{OPEN_MIN:02d}}-{{CLOSE_HOUR:02d}}:{{CLOSE_MIN:02d}})"}}
    return {{"ok": True, "reason": None}}


def capacity(start_iso: str) -> int:
    return CHAIRS


def quote(service_id: str, variant: str | None, start_iso: str, extras: list[str]) -> dict:
    key = (service_id or "").strip().lower()
    svc = SERVICES.get(key)
    if svc is None:
        return {{"ok": False, "price_inr": None, "breakdown": [], "reason": f"Unknown service: {{service_id}}"}}
    open_res = is_open(start_iso, svc["duration_min"])
    if not open_res["ok"]:
        return {{"ok": False, "price_inr": None, "breakdown": [], "reason": open_res["reason"]}}
    dt = _parse_ist(start_iso)
    variants = svc["variants"]
    if variants:
        if not variant:
            return {{"ok": False, "price_inr": None, "breakdown": [], "reason": f"Variant required: {{list(variants.keys())}}"}}
        v_key = variant.strip().lower()
        base = variants.get(v_key)
        if base is None:
            for k, val in variants.items():
                if v_key in k or k in v_key:
                    base = val
                    break
        if base is None:
            return {{"ok": False, "price_inr": None, "breakdown": [], "reason": f"Unknown variant: {{variant}}"}}
        breakdown = [f"{{svc['name']}} ({{variant}}): ₹{{base}}"]
    else:
        if variant:
            return {{"ok": False, "price_inr": None, "breakdown": [], "reason": f"Service does not have variant: {{variant}}"}}
        base = svc["price_inr"]
        breakdown = [f"{{svc['name']}}: ₹{{base}}"]
    total = int(base)
    if SURCHARGE_START_HOUR is not None and SURCHARGE_INR > 0 and dt.hour >= SURCHARGE_START_HOUR:
        total += SURCHARGE_INR
        breakdown.append(f"{{SURCHARGE_LABEL}}: ₹{{SURCHARGE_INR}}")
    return {{"ok": True, "price_inr": total, "breakdown": breakdown, "reason": None}}


def unknown_policies() -> list[str]:
    return []
'''


def get_demo_shop_bundles() -> list[tuple[ShopSpec, str]]:
    """Return all 5 demo shop (ShopSpec, rules_source) bundles without invented read-back proof."""
    bundles: list[tuple[ShopSpec, str]] = []
    demo_owner = get_demo_owner_id()

    # 1. Shree Unisex Salon (Indiranagar) — ₹300 haircut, +₹50 after 7pm, closed Tuesday
    shree_spec_path = PROJECT_ROOT / "demo" / "seeded_spec.json"
    shree_rules_path = PROJECT_ROOT / "demo" / "seeded_rules.py"
    if shree_spec_path.is_file():
        shree_spec = ShopSpec.model_validate_json(shree_spec_path.read_text(encoding="utf-8")).model_copy(
            update={
                "category_type": "salon",
                "owner_whatsapp": demo_owner,
                "is_demo": True,
                "approved_by_owner_on": None,
                "checked_count": 0,
                "checked_total": 0,
                "verification_label": "Demo owner (team member)",
            }
        )
    else:
        shree_spec = ShopSpec(
            slug="shree-unisex-salon",
            name="SHREE UNISEX SALON",
            area="Indiranagar",
            city="Bengaluru",
            category_type="salon",
            owner_whatsapp=demo_owner,
            hours=Hours(open="10:00", close="20:00", closed_days=[1], breaks=[]),
            chairs=2,
            owner_rules_text="Tuesday closed, after 7pm ₹50 extra, 2 chairs",
            is_demo=True,
            verification_label="Demo owner (team member)",
            services=[
                Service(
                    id="haircut-gents-ladies",
                    name="Haircut (Gents / Ladies)",
                    category="Hair & Grooming",
                    price_inr=None,
                    variants=[Variant(name="Gents", price_inr=300), Variant(name="Ladies", price_inr=500)],
                    duration_min=30,
                    confidence=1.0,
                ),
            ],
        )
    shree_rules = (
        shree_rules_path.read_text(encoding="utf-8")
        if shree_rules_path.is_file()
        else build_rules_source(shree_spec, surcharge_start_hour=19, surcharge_inr=50, surcharge_label="After 7pm surcharge")
    )
    bundles.append((shree_spec, shree_rules))

    # 2. Kora Cuts (Indiranagar) — ₹320 haircut, +₹100 after 6pm -> ₹420 at Sat 6pm (skipped for under ₹400!)
    kora_spec = ShopSpec(
        slug="kora-cuts-indiranagar",
        name="Kora Cuts (Demo)",
        area="Indiranagar",
        city="Bengaluru",
        category_type="salon",
        owner_whatsapp=demo_owner,
        hours=Hours(open="10:00", close="21:00", closed_days=[2], breaks=[]),
        chairs=2,
        owner_rules_text="Wednesday closed, after 6pm ₹100 peak-hour extra, 2 chairs",
        is_demo=True,
        verification_label="Demo owner (team member)",
        services=[
            Service(
                id="haircut",
                name="Haircut",
                category="Hair & Grooming",
                price_inr=None,
                variants=[Variant(name="Gents", price_inr=320), Variant(name="Ladies", price_inr=550)],
                duration_min=30,
                confidence=1.0,
            ),
            Service(
                id="beard-trim",
                name="Beard Trim",
                category="Hair & Grooming",
                price_inr=180,
                duration_min=20,
                confidence=1.0,
            ),
            Service(
                id="hair-spa",
                name="Hair Spa",
                category="Treatments",
                price_inr=900,
                duration_min=45,
                confidence=1.0,
            ),
        ],
    )
    bundles.append(
        (kora_spec, build_rules_source(kora_spec, surcharge_start_hour=18, surcharge_inr=100, surcharge_label="After 6pm peak surcharge"))
    )

    # 3. Metro Trim (Indiranagar) — ₹380 haircut, no evening surcharge, closed Sunday, 3 chairs
    metro_spec = ShopSpec(
        slug="metro-trim-indiranagar",
        name="Metro Trim Studio (Demo)",
        area="Indiranagar",
        city="Bengaluru",
        category_type="salon",
        owner_whatsapp=demo_owner,
        hours=Hours(open="09:30", close="20:30", closed_days=[6], breaks=[]),
        chairs=3,
        owner_rules_text="Sunday closed, flat rate all day (no evening surcharge), 3 chairs",
        is_demo=True,
        verification_label="Demo owner (team member)",
        services=[
            Service(
                id="haircut",
                name="Haircut",
                category="Hair & Grooming",
                price_inr=None,
                variants=[Variant(name="Gents", price_inr=380), Variant(name="Ladies", price_inr=600)],
                duration_min=30,
                confidence=1.0,
            ),
            Service(
                id="beard-trim",
                name="Beard Trim",
                category="Hair & Grooming",
                price_inr=200,
                duration_min=20,
                confidence=1.0,
            ),
        ],
    )
    bundles.append((metro_spec, build_rules_source(metro_spec)))

    # 4. Indiranagar Skin & Dental Clinic (Demo)
    clinic_spec = ShopSpec(
        slug="indiranagar-care-clinic",
        name="Indiranagar Care Clinic (Demo)",
        area="Indiranagar",
        city="Bengaluru",
        category_type="clinic",
        owner_whatsapp=demo_owner,
        hours=Hours(open="09:00", close="19:00", closed_days=[6], breaks=[]),
        chairs=2,
        owner_rules_text="Sunday closed, 2 consultation rooms, walk-in or appointment",
        is_demo=True,
        verification_label="Demo owner (team member)",
        services=[
            Service(
                id="general-consultation",
                name="General Consultation",
                category="Consultations",
                price_inr=500,
                duration_min=20,
                confidence=1.0,
            ),
            Service(
                id="follow-up-visit",
                name="Follow-Up Visit",
                category="Consultations",
                price_inr=300,
                duration_min=15,
                confidence=1.0,
            ),
            Service(
                id="skin-checkup",
                name="Skin Check-Up",
                category="Dermatology",
                price_inr=700,
                duration_min=30,
                confidence=1.0,
            ),
        ],
    )
    bundles.append((clinic_spec, build_rules_source(clinic_spec)))

    # 5. Indiranagar Tuition Centre (Demo)
    tuition_spec = ShopSpec(
        slug="indiranagar-study-hub",
        name="Indiranagar Study Hub (Demo)",
        area="Indiranagar",
        city="Bengaluru",
        category_type="tuition",
        owner_whatsapp=demo_owner,
        hours=Hours(open="15:00", close="20:00", closed_days=[6], breaks=[]),
        chairs=4,
        owner_rules_text="Sunday closed, 4 seats per doubt-clearing slot, 3 PM to 8 PM",
        is_demo=True,
        verification_label="Demo owner (team member)",
        services=[
            Service(
                id="maths-doubt-session",
                name="Maths Doubt Session",
                category="Classes 9-12",
                price_inr=400,
                duration_min=60,
                confidence=1.0,
            ),
            Service(
                id="science-doubt-session",
                name="Science Doubt Session",
                category="Classes 9-12",
                price_inr=350,
                duration_min=60,
                confidence=1.0,
            ),
        ],
    )
    bundles.append((tuition_spec, build_rules_source(tuition_spec)))

    return bundles
