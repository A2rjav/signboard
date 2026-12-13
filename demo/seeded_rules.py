import datetime
from datetime import datetime, timedelta, timezone

SHOP_SPEC = {
    "slug": "shree-unisex-salon",
    "name": "SHREE UNISEX SALON",
    "area": "Indiranagar",
    "city": "Bengaluru",
    "phone_display": "+91 98450 12345",
    "services": [
        {
            "id": "haircut-gents-ladies",
            "name": "Haircut (Gents / Ladies)",
            "category": "Hair & Grooming",
            "price_inr": None,
            "variants": [
                {"name": "Gents", "price_inr": 300},
                {"name": "Ladies", "price_inr": 500}
            ],
            "duration_min": 30
        },
        {
            "id": "kids-haircut-under-12-yrs",
            "name": "Kids Haircut (Under 12 yrs)",
            "category": "Hair & Grooming",
            "price_inr": 200,
            "variants": [],
            "duration_min": 30
        },
        {
            "id": "beard-trim-styling",
            "name": "Beard Trim & Styling",
            "category": "Hair & Grooming",
            "price_inr": 150,
            "variants": [],
            "duration_min": 20
        },
        {
            "id": "classic-shave",
            "name": "Classic Shave",
            "category": "Hair & Grooming",
            "price_inr": 120,
            "variants": [],
            "duration_min": 20
        },
        {
            "id": "haircut-beard-combo",
            "name": "Haircut + Beard Combo",
            "category": "Hair & Grooming",
            "price_inr": 400,
            "variants": [],
            "duration_min": 45
        },
        {
            "id": "hair-wash-blow-dry-short-long",
            "name": "Hair Wash & Blow Dry (Short / Long)",
            "category": "Hair & Grooming",
            "price_inr": None,
            "variants": [
                {"name": "Short", "price_inr": 250},
                {"name": "Long", "price_inr": 400}
            ],
            "duration_min": 30
        },
        {
            "id": "hair-spa-short-long",
            "name": "Hair Spa (Short / Long)",
            "category": "Hair Treatment & Colour",
            "price_inr": None,
            "variants": [
                {"name": "Short", "price_inr": 800},
                {"name": "Long", "price_inr": 1200}
            ],
            "duration_min": 45
        },
        {
            "id": "global-hair-colour-short-long",
            "name": "Global Hair Colour (Short / Long)",
            "category": "Hair Treatment & Colour",
            "price_inr": None,
            "variants": [
                {"name": "Short", "price_inr": 1500},
                {"name": "Long", "price_inr": 2400}
            ],
            "duration_min": 60
        },
        {
            "id": "root-touch-up",
            "name": "Root Touch-Up",
            "category": "Hair Treatment & Colour",
            "price_inr": 900,
            "variants": [],
            "duration_min": 45
        },
        {
            "id": "keratin-treatment-short-long",
            "name": "Keratin Treatment (Short / Long)",
            "category": "Hair Treatment & Colour",
            "price_inr": None,
            "variants": [
                {"name": "Short", "price_inr": 2500},
                {"name": "Long", "price_inr": 4000}
            ],
            "duration_min": 60
        },
        {
            "id": "head-oil-massage-30-min",
            "name": "Head Oil Massage (30 min)",
            "category": "Hair Treatment & Colour",
            "price_inr": 350,
            "variants": [],
            "duration_min": 30
        },
        {
            "id": "clean-up-facial",
            "name": "Clean-Up Facial",
            "category": "Skin & Beauty",
            "price_inr": 700,
            "variants": [],
            "duration_min": 45
        },
        {
            "id": "gold-glow-facial",
            "name": "Gold Glow Facial",
            "category": "Skin & Beauty",
            "price_inr": 1400,
            "variants": [],
            "duration_min": 60
        },
        {
            "id": "eyebrow-upper-lip-threading",
            "name": "Eyebrow & Upper Lip Threading",
            "category": "Skin & Beauty",
            "price_inr": 100,
            "variants": [],
            "duration_min": 15
        }
    ],
    "hours": {
        "open": "10:00",
        "close": "20:00",
        "closed_days": [1],
        "breaks": []
    },
    "chairs": 2
}

IST = timezone(timedelta(hours=5, minutes=30))

def _parse_iso(start_iso: str):
    try:
        dt = datetime.fromisoformat(start_iso)
    except Exception:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    else:
        dt = dt.astimezone(IST)
    return dt

def is_open(start_iso: str, duration_min: int) -> dict:
    if duration_min is None or duration_min <= 0:
        return {"ok": False, "reason": "Duration must be greater than 0 minutes."}
    
    dt = _parse_iso(start_iso)
    if dt is None:
        return {"ok": False, "reason": "Invalid ISO-8601 datetime format."}
    
    # Closed days (1 = Tuesday in spec / Python 1=Tuesday)
    if dt.weekday() in SHOP_SPEC["hours"]["closed_days"]:
        return {"ok": False, "reason": "Shop is closed on Tuesdays."}
    
    open_hour, open_min = map(int, SHOP_SPEC["hours"]["open"].split(":"))
    close_hour, close_min = map(int, SHOP_SPEC["hours"]["close"].split(":"))
    
    start_time = dt.time()
    open_time = datetime.combine(dt.date(), datetime.min.time()).replace(hour=open_hour, minute=open_min).time()
    
    end_dt = dt + timedelta(minutes=duration_min)
    close_dt = datetime.combine(dt.date(), datetime.min.time()).replace(hour=close_hour, minute=close_min, tzinfo=IST)
    
    if start_time < open_time:
        return {"ok": False, "reason": "Requested time is before opening hours (10:00 AM)."}
    
    if end_dt > close_dt:
        return {"ok": False, "reason": "Service duration extends beyond closing time (8:00 PM)."}
        
    return {"ok": True, "reason": None}

def quote(service_id: str, variant: str | None, start_iso: str, extras: list[str]) -> dict:
    service = None
    for s in SHOP_SPEC["services"]:
        if s["id"].lower() == service_id.lower():
            service = s
            break
            
    if not service:
        return {"ok": False, "price_inr": None, "breakdown": [], "reason": f"Service '{service_id}' not found."}
    
    matched_variant_price = None
    variant_name = None
    
    if service["variants"]:
        if not variant:
            valid_variants = ", ".join([v["name"] for v in service["variants"]])
            return {"ok": False, "price_inr": None, "breakdown": [], "reason": f"Variant is required. Valid options: {valid_variants}"}
        for v in service["variants"]:
            if variant.lower() in v["name"].lower() or v["name"].lower() in variant.lower():
                matched_variant_price = v["price_inr"]
                variant_name = v["name"]
                break
        if matched_variant_price is None:
            valid_variants = ", ".join([v["name"] for v in service["variants"]])
            return {"ok": False, "price_inr": None, "breakdown": [], "reason": f"Invalid variant '{variant}'. Valid options: {valid_variants}"}
        base_price = matched_variant_price
    else:
        if variant:
            return {"ok": False, "price_inr": None, "breakdown": [], "reason": f"Service '{service['name']}' does not accept variants."}
        base_price = service["price_inr"]
        
    open_check = is_open(start_iso, service["duration_min"])
    if not open_check["ok"]:
        return {"ok": False, "price_inr": None, "breakdown": [], "reason": open_check["reason"]}
        
    dt = _parse_iso(start_iso)
    total_price = base_price
    breakdown = []
    
    item_label = f"{service['name']} ({variant_name})" if variant_name else service["name"]
    breakdown.append(f"Base price for {item_label}: ₹{base_price}")
    
    if dt.hour >= 19:
        total_price += 50
        breakdown.append("After 7 PM surcharge: ₹50")
        
    return {
        "ok": True,
        "price_inr": total_price,
        "breakdown": breakdown,
        "reason": None
    }

def capacity(start_iso: str) -> int:
    return SHOP_SPEC["chairs"]

def unknown_policies() -> list[str]:
    return []
