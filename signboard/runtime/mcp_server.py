"""Stateless MCP (JSON-RPC 2.0 over HTTP POST) server per shop."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from typing import Any

from signboard.models import Service, ShopSpec
from signboard.runtime import notify, rules_worker
from signboard.runtime.pages import DEMO_NOTICE_PREFIX
from signboard.runtime.store import IST, RuntimeStore, now_ist, parse_iso_ist

MCP_PROTOCOL_VERSION = "2025-06-18"
MAX_NOTE_LEN = 2000

TOOLS_SPEC: list[dict[str, Any]] = [
    {
        "name": "list_services",
        "description": "List all services, variants, durations, and base prices for this shop.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "get_price",
        "description": "Calculate an exact INR price quote for a service, optional variant, start datetime, and extras.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "service_id": {"type": "string", "description": "Service slug ID from list_services."},
                "variant": {"type": ["string", "null"], "description": "Optional variant name (e.g. Gents, Ladies, Short, Long)."},
                "start": {"type": ["string", "null"], "description": "Optional ISO-8601 datetime in IST (e.g. 2026-12-14T18:00:00+05:30)."},
                "extras": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of extra requests.",
                },
            },
            "required": ["service_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "check_slots",
        "description": "Check available appointment start times for a service on a given date (YYYY-MM-DD).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "service_id": {"type": "string", "description": "Service slug ID."},
                "date": {"type": "string", "description": "Date in YYYY-MM-DD format."},
            },
            "required": ["service_id", "date"],
            "additionalProperties": False,
        },
    },
    {
        "name": "request_booking",
        "description": "Request an appointment booking. Places a chair hold pending shop owner approval; never confirms immediately.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "service_id": {"type": "string", "description": "Service slug ID."},
                "variant": {"type": ["string", "null"], "description": "Optional variant name."},
                "start": {"type": "string", "description": "ISO-8601 start datetime in IST."},
                "customer_name": {"type": "string", "description": "Customer name."},
                "customer_phone": {"type": "string", "description": "Required customer phone or WhatsApp number (ask the customer for it before calling request_booking)."},
                "note": {"type": ["string", "null"], "description": "Optional note for the shop owner."},
                "agent_name": {"type": ["string", "null"], "description": "Optional name of the calling AI assistant."},
            },
            "required": ["service_id", "start", "customer_name", "customer_phone"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_booking_status",
        "description": "Check the current status of a booking by booking_id or short_code (e.g. A1).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "booking_id": {"type": "string", "description": "Booking ID or short code (e.g. A1) returned by request_booking."},
            },
            "required": ["booking_id"],
            "additionalProperties": False,
        },
    },
]


FIND_SHOPS_TOOL: dict[str, Any] = {
    "name": "find_shops",
    "description": (
        "Search all shops on this Signboard connector by area, service, max_price (INR), and optional "
        "appointment time (when). Accepts ISO-8601 datetimes or plain phrases like 'Saturday 6pm', "
        "'tomorrow morning', 'today evening', 'afternoon', or '18:30' (resolved in Asia/Kolkata IST and "
        "returned as resolved_when). Evaluates each shop's real rules (including evening surcharges and "
        "closed days) and returns both matching_shops and skipped_shops with reasons."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "area": {"type": ["string", "null"], "description": "Optional area or city filter (e.g. 'Indiranagar')."},
            "service": {"type": ["string", "null"], "description": "Optional service keyword (e.g. 'haircut', 'facial', 'maths')."},
            "max_price": {"type": ["integer", "null"], "description": "Optional maximum price in INR (checked against the quoted price at 'when')."},
            "when": {
                "type": ["string", "null"],
                "description": (
                    "Optional ISO-8601 datetime in IST (e.g. '2026-12-26T18:00:00+05:30') or plain phrase "
                    "such as 'Saturday 6pm', 'tomorrow morning', 'today evening', 'afternoon', or '18:30'."
                ),
            },
        },
        "additionalProperties": False,
    },
}


def _build_root_tools_spec() -> list[dict[str, Any]]:
    """Build unified /mcp tool list: find_shops + per-shop tools accepting shop_slug."""
    root_tools: list[dict[str, Any]] = [FIND_SHOPS_TOOL]
    for tool in TOOLS_SPEC:
        schema = json.loads(json.dumps(tool["inputSchema"]))
        props = schema.setdefault("properties", {})
        props["shop_slug"] = {
            "type": "string",
            "description": "Target shop slug (from find_shops).",
        }
        req = list(schema.get("required") or [])
        if "shop_slug" not in req:
            req.insert(0, "shop_slug")
        schema["required"] = req
        root_tools.append(
            {
                "name": tool["name"],
                "description": f"{tool['description']} Requires shop_slug on the unified /mcp connector.",
                "inputSchema": schema,
            }
        )
    return root_tools


ROOT_TOOLS_SPEC: list[dict[str, Any]] = _build_root_tools_spec()


def _match_service_for_search(spec: ShopSpec, service_query: str) -> tuple[Service, str | None] | None:
    """Return the best matching (service, variant_name) for a search query like 'haircut' or 'men's haircut'."""
    q = service_query.strip().lower()
    if not q:
        return (spec.services[0], spec.services[0].variants[0].name if spec.services[0].variants else None) if spec.services else None

    import re

    q_words = set(re.findall(r"[a-z]+", q))
    prefs = {
        "gents": {"men", "mens", "man", "gents", "male"},
        "ladies": {"women", "womens", "ladies", "female"},
        "short": {"short"},
        "long": {"long"},
    }
    best: tuple[float, Service, str | None] | None = None
    for svc in spec.services:
        name_l = svc.name.lower()
        hay = f"{svc.name} {svc.id} {svc.category}".lower()
        hay_words = set(re.findall(r"[a-z]+", hay))
        if q in hay:
            score = 5.0
        else:
            overlap = len(q_words & hay_words)
            if not overlap:
                continue
            score = float(overlap)
        # Prefer non-kids haircut if customer did not say kids
        if "kid" in name_l and "kid" not in q_words and "child" not in q_words:
            score -= 0.8
        # Prefer single haircut over combo unless combo requested
        if "combo" in name_l and "combo" not in q_words and "+" not in q:
            score -= 0.4
        variant: str | None = None
        if svc.variants:
            for v in svc.variants:
                aliases = prefs.get(v.name.lower(), {v.name.lower()})
                if q_words & aliases:
                    variant = v.name
                    score += 1.0
                    break
            variant = variant or svc.variants[0].name
        if best is None or score > best[0]:
            best = (score, svc, variant)
    if best is None:
        return None
    return best[1], best[2]


_WEEKDAY_PATTERNS: list[tuple[str, int]] = [
    (r"\b(?:monday|mon)\b", 0),
    (r"\b(?:tuesday|tues?|tue)\b", 1),
    (r"\b(?:wednesday|wed)\b", 2),
    (r"\b(?:thursday|thurs?|thu)\b", 3),
    (r"\b(?:friday|fri)\b", 4),
    (r"\b(?:saturday|sat)\b", 5),
    (r"\b(?:sunday|sun)\b", 6),
]


def _resolve_when(when_raw: str, *, now: datetime | None = None) -> datetime:
    """Resolve an ISO-8601 datetime or plain phrase (e.g. 'Saturday 6pm', '18:30', 'tomorrow evening') in IST."""
    raw = (when_raw or "").strip()
    if not raw:
        raise ValueError("Empty 'when' datetime")

    try:
        return parse_iso_ist(raw)
    except ValueError:
        pass

    cur = (now or now_ist()).astimezone(IST)
    text = raw.lower()

    day_kind: str | None = None
    target_wd: int | None = None
    if re.search(r"\btomorrow\b", text):
        day_kind = "tomorrow"
    elif re.search(r"\btoday\b", text):
        day_kind = "today"
    else:
        for pat, wd in _WEEKDAY_PATTERNS:
            if re.search(pat, text):
                day_kind = "weekday"
                target_wd = wd
                break

    hh_mm: tuple[int, int] | None = None
    m12 = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", text)
    m24 = re.search(r"\b(\d{1,2}):(\d{2})\b", text)
    if m12:
        h = int(m12.group(1))
        m = int(m12.group(2) or 0)
        if not (1 <= h <= 12 and 0 <= m < 60):
            raise ValueError(f"Invalid 'when' time in '{when_raw}'")
        hh = h % 12 + (12 if m12.group(3) == "pm" else 0)
        hh_mm = (hh, m)
    elif m24:
        h = int(m24.group(1))
        m = int(m24.group(2))
        if not (0 <= h <= 23 and 0 <= m < 60):
            raise ValueError(f"Invalid 'when' time in '{when_raw}'")
        hh_mm = (h, m)
    elif re.search(r"\bmorning\b", text):
        hh_mm = (10, 0)
    elif re.search(r"\bafternoon\b", text):
        hh_mm = (15, 0)
    elif re.search(r"\bevening\b", text):
        hh_mm = (18, 0)

    if day_kind is None and hh_mm is None:
        raise ValueError(f"Invalid 'when' datetime '{when_raw}'")

    if day_kind is not None and hh_mm is None:
        m_bare = re.search(r"\b(\d{1,2})\b", text)
        if m_bare:
            bare_h = int(m_bare.group(1))
            if 1 <= bare_h <= 12:
                raise ValueError(
                    f"Ambiguous time '{when_raw}': please specify e.g. '6pm' or an ISO datetime."
                )
            raise ValueError(
                f"Invalid 'when' time '{when_raw}': please specify e.g. '6pm' or an ISO datetime."
            )

    if day_kind == "today":
        if hh_mm is not None:
            hh, mm = hh_mm
            dt = datetime(cur.year, cur.month, cur.day, hh, mm, tzinfo=IST)
            if dt <= cur:
                raise ValueError(f"Invalid 'when' datetime '{when_raw}': requested time is in the past.")
            return dt
        if cur.hour < 15:
            return datetime(cur.year, cur.month, cur.day, 15, 0, tzinfo=IST)
        if cur.hour < 18:
            return datetime(cur.year, cur.month, cur.day, 18, 0, tzinfo=IST)
        nxt = (cur + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
        return nxt

    if day_kind == "tomorrow":
        d = (cur + timedelta(days=1)).date()
        hh, mm = hh_mm if hh_mm is not None else (12, 0)
        return datetime(d.year, d.month, d.day, hh, mm, tzinfo=IST)

    if day_kind == "weekday":
        assert target_wd is not None
        hh, mm = hh_mm if hh_mm is not None else (12, 0)
        ahead = (target_wd - cur.weekday()) % 7
        d = (cur + timedelta(days=ahead)).date()
        dt = datetime(d.year, d.month, d.day, hh, mm, tzinfo=IST)
        if dt <= cur:
            dt = dt + timedelta(days=7)
        return dt

    # Time-only phrase -> next matching moment today or tomorrow
    assert hh_mm is not None
    hh, mm = hh_mm
    dt = datetime(cur.year, cur.month, cur.day, hh, mm, tzinfo=IST)
    if dt <= cur:
        dt = dt + timedelta(days=1)
    return dt


def _execute_find_shops(store: RuntimeStore, args: dict[str, Any]) -> dict[str, Any]:
    area = str(args.get("area") or "").strip()
    service_query = str(args.get("service") or "").strip()
    raw_max_price = args.get("max_price")
    max_price = int(raw_max_price) if raw_max_price is not None and str(raw_max_price).strip() != "" else None
    when_raw = str(args.get("when") or "").strip() or None

    when_dt: datetime | None = None
    if when_raw:
        try:
            when_dt = _resolve_when(when_raw)
        except ValueError as exc:
            return {
                "ok": False,
                "error": str(exc),
                "resolved_when": None,
                "matching_shops": [],
                "skipped_shops": [],
            }

    matching: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for shop in store.list_shops():
        spec: ShopSpec = shop["spec"]
        rules_path = shop["rules_path"]
        loc = ", ".join(p for p in [spec.area, spec.city] if p)

        if area:
            loc_l = f"{spec.area} {spec.city}".lower()
            if area.lower() not in loc_l:
                skipped.append({"slug": spec.slug, "name": spec.name, "reason": f"Outside area '{area}' (located in {loc})."})
                continue

        matched_svc = _match_service_for_search(spec, service_query) if service_query else (
            (spec.services[0], spec.services[0].variants[0].name if spec.services[0].variants else None)
            if spec.services else None
        )
        if matched_svc is None:
            skipped.append({"slug": spec.slug, "name": spec.name, "reason": f"Does not offer '{service_query}'."})
            continue

        svc, variant = matched_svc
        check_iso = when_dt.isoformat() if when_dt else None
        quote_res = quote_service_booking(spec, rules_path, svc.id, variant, check_iso, [], check_past=False)
        if not quote_res.get("ok") or quote_res.get("price_inr") is None:
            skipped.append(
                {
                    "slug": spec.slug,
                    "name": spec.name,
                    "reason": quote_res.get("reason") or "Could not quote service at requested time.",
                }
            )
            continue

        price = int(quote_res["price_inr"])
        if max_price is not None and price > max_price:
            breakdown = "; ".join(quote_res.get("breakdown") or [])
            skipped.append(
                {
                    "slug": spec.slug,
                    "name": spec.name,
                    "quoted_price_inr": price,
                    "breakdown": quote_res.get("breakdown") or [],
                    "reason": (
                        f"{svc.name}" + (f" ({variant})" if variant else "")
                        + f" quoted ₹{price} (exceeds max_price ₹{max_price})"
                        + (f": {breakdown}" if breakdown else "")
                    ),
                }
            )
            continue

        matching.append(
            {
                "slug": spec.slug,
                "name": spec.name,
                "area": spec.area,
                "city": spec.city,
                "category_type": spec.category_type,
                "service_id": svc.id,
                "service_name": svc.name,
                "variant": variant,
                "quoted_price_inr": price,
                "breakdown": quote_res.get("breakdown") or [],
                "checked_summary": spec.checked_summary(),
                "approved_by_owner_on": spec.approved_by_owner_on,
                "verification_label": spec.display_trust_label(),
                "is_demo": spec.is_demo,
                "owner_rules_text": spec.owner_rules_text,
            }
        )

    matching.sort(key=lambda s: int(s["quoted_price_inr"]))
    resolved_iso = when_dt.isoformat() if when_dt else None
    return {
        "ok": True,
        "resolved_when": resolved_iso,
        "query": {"area": area or None, "service": service_query or None, "max_price": max_price, "when": resolved_iso},
        "matching_shops": matching,
        "skipped_shops": skipped,
    }


def _default_open_start_iso(spec: ShopSpec) -> str:
    """Pick the next open datetime at 11:00 (or shop open hour) for price lookups without a start time."""
    now = now_ist()
    open_h, open_m = [int(x) for x in spec.hours.open.split(":")]
    candidate_h = min(open_h + 1, 18) if open_h < 18 else open_h
    for offset in range(1, 9):
        day = (now + timedelta(days=offset)).date()
        if day.weekday() not in spec.hours.closed_days:
            dt = datetime(day.year, day.month, day.day, candidate_h, open_m, tzinfo=IST)
            return dt.isoformat()
    tomorrow = (now + timedelta(days=1)).date()
    return datetime(tomorrow.year, tomorrow.month, tomorrow.day, open_h, open_m, tzinfo=IST).isoformat()


def _find_service(spec: ShopSpec, service_id: str):
    key = service_id.strip().lower()
    for svc in spec.services:
        if svc.id.lower() == key or svc.name.lower() == key:
            return svc
    return None


def _parse_hhmm_tuple(value: str | None) -> tuple[int, int] | None:
    m = re.match(r"^(\d{1,2}):(\d{2})$", (value or "").strip())
    if not m:
        return None
    h, mn = int(m.group(1)), int(m.group(2))
    if 0 <= h <= 23 and 0 <= mn < 60:
        return h, mn
    return None


def _is_hours_blocker_reason(reason: str | None) -> bool:
    low = (reason or "").lower()
    return bool(
        re.search(
            r"\b(?:hours|operating|close|closing|closed|outside|open|duration|extends|past|beyond|latest|last booking|before opening|break)\b",
            low,
        )
    )


def _overlaps_spec_break(spec: ShopSpec, start_dt: datetime, duration_min: int) -> bool:
    end_dt = start_dt + timedelta(minutes=duration_min)
    for brk in spec.hours.breaks:
        s_hm = _parse_hhmm_tuple(brk.start)
        e_hm = _parse_hhmm_tuple(brk.end)
        if s_hm is None or e_hm is None:
            continue
        b_start = start_dt.replace(hour=s_hm[0], minute=s_hm[1], second=0, microsecond=0)
        b_end = start_dt.replace(hour=e_hm[0], minute=e_hm[1], second=0, microsecond=0)
        if start_dt < b_end and end_dt > b_start:
            return True
    return False


def check_booking_hours(
    spec: ShopSpec,
    rules_path: str | Any,
    start_dt: datetime,
    duration_min: int,
) -> dict[str, Any]:
    """Check open/latest-booking bounds and rules.py is_open; latest_booking is inclusive and wins over duration."""
    lb_hm = _parse_hhmm_tuple(spec.hours.latest_booking)
    if lb_hm is not None:
        lb_dt = start_dt.replace(hour=lb_hm[0], minute=lb_hm[1], second=0, microsecond=0)
        if start_dt > lb_dt:
            return {
                "ok": False,
                "reason": f"After latest booking time ({spec.hours.latest_booking})",
                "bypassed_rules_hours": False,
            }

    open_check = rules_worker.is_open(rules_path, start_dt.isoformat(), duration_min)
    if open_check.get("ok"):
        return {"ok": True, "reason": None, "bypassed_rules_hours": False}

    if lb_hm is not None:
        open_hm = _parse_hhmm_tuple(spec.hours.open) or (10, 0)
        open_dt = start_dt.replace(hour=open_hm[0], minute=open_hm[1], second=0, microsecond=0)
        lb_dt = start_dt.replace(hour=lb_hm[0], minute=lb_hm[1], second=0, microsecond=0)
        if (
            open_dt <= start_dt <= lb_dt
            and start_dt.weekday() not in spec.hours.closed_days
            and not _overlaps_spec_break(spec, start_dt, duration_min)
            and _is_hours_blocker_reason(open_check.get("reason"))
        ):
            return {"ok": True, "reason": None, "bypassed_rules_hours": True}

    return {
        "ok": False,
        "reason": open_check.get("reason") or "Shop is closed at requested time",
        "bypassed_rules_hours": False,
    }


def _quote_with_latest_booking_fallback(
    spec: ShopSpec,
    rules_path: str | Any,
    svc: Service,
    variant: str | None,
    start_dt: datetime,
    extras: list[str],
    *,
    bypassed_rules_hours: bool,
) -> dict[str, Any]:
    res = rules_worker.quote(rules_path, svc.id, variant, start_dt.isoformat(), extras)
    if res.get("ok") or not bypassed_rules_hours or not _is_hours_blocker_reason(res.get("reason")):
        return res
    open_hm = _parse_hhmm_tuple(spec.hours.open) or (10, 0)
    close_hm = _parse_hhmm_tuple(spec.hours.close) or (20, 0)
    open_dt = start_dt.replace(hour=open_hm[0], minute=open_hm[1], second=0, microsecond=0)
    close_dt = start_dt.replace(hour=close_hm[0], minute=close_hm[1], second=0, microsecond=0)
    probe_dt = min(start_dt, close_dt - timedelta(minutes=svc.duration_min))
    if probe_dt >= open_dt:
        probe_res = rules_worker.quote(rules_path, svc.id, variant, probe_dt.isoformat(), extras)
        if probe_res.get("ok"):
            return probe_res
    return res


def quote_service_booking(
    spec: ShopSpec,
    rules_path: str | Any,
    service_id: str,
    variant: str | None,
    when_iso: str | None,
    extras: list[str] | None = None,
    *,
    check_past: bool = False,
) -> dict[str, Any]:
    """Quote a service booking using the shop's rules engine (shared by MCP tools and read-back)."""
    svc = _find_service(spec, service_id)
    if svc is None:
        return {
            "ok": False,
            "available": False,
            "price_inr": None,
            "breakdown": [],
            "reason": f"Unknown service '{service_id}'",
        }

    bypassed_rules_hours = False
    if when_iso:
        try:
            start_dt = parse_iso_ist(str(when_iso))
        except ValueError:
            return {
                "ok": False,
                "available": False,
                "price_inr": None,
                "breakdown": [],
                "reason": f"Invalid start datetime '{when_iso}'",
            }
        if check_past and start_dt <= now_ist():
            return {
                "ok": False,
                "available": False,
                "price_inr": None,
                "breakdown": [],
                "reason": "Start time is in the past",
            }
        open_check = check_booking_hours(spec, rules_path, start_dt, svc.duration_min)
        if not open_check.get("ok"):
            return {
                "ok": False,
                "available": False,
                "price_inr": None,
                "breakdown": [],
                "reason": open_check.get("reason") or "Shop is closed at requested time",
            }
        bypassed_rules_hours = bool(open_check.get("bypassed_rules_hours"))
        res = _quote_with_latest_booking_fallback(
            spec,
            rules_path,
            svc,
            variant,
            start_dt,
            extras or [],
            bypassed_rules_hours=bypassed_rules_hours,
        )
    else:
        start_iso = _default_open_start_iso(spec)
        res = rules_worker.quote(rules_path, svc.id, variant, start_iso, extras or [])
    if not res.get("ok") or res.get("price_inr") is None:
        return {
            "ok": False,
            "available": False,
            "price_inr": None,
            "breakdown": res.get("breakdown", []),
            "reason": res.get("reason") or "Unable to quote service",
        }
    return {
        **res,
        "ok": True,
        "available": True,
        "price_inr": int(res["price_inr"]),
        "breakdown": list(res.get("breakdown") or []),
    }


def _execute_tool(
    store: RuntimeStore,
    slug: str,
    tool_name: str,
    args: dict[str, Any],
) -> dict[str, Any]:
    shop = store.get_shop(slug)
    if not shop:
        return {"ok": False, "error": f"Shop '{slug}' not found"}

    spec: ShopSpec = shop["spec"]
    rules_path = shop["rules_path"]

    if tool_name == "list_services":
        return {
            "ok": True,
            "shop_slug": spec.slug,
            "shop_name": spec.name,
            "area": spec.area,
            "city": spec.city,
            "category_type": spec.category_type,
            "currency": spec.currency,
            "chairs": spec.chairs,
            "hours": spec.hours.model_dump(),
            "approved_by_owner_on": spec.approved_by_owner_on,
            "checked_summary": spec.checked_summary(),
            "verification_label": spec.display_trust_label(),
            "services": [s.model_dump() for s in spec.services],
        }

    if tool_name == "get_price":
        service_id = str(args.get("service_id") or "").strip()
        variant = args.get("variant")
        if variant is not None:
            variant = str(variant).strip() or None
        start = args.get("start")
        extras = args.get("extras") or []
        if not isinstance(extras, list):
            extras = [str(extras)]
        extras = [str(e) for e in extras]

        res = quote_service_booking(
            spec,
            rules_path,
            service_id,
            variant,
            str(start) if start else None,
            extras,
            check_past=True,
        )
        if not res.get("ok"):
            return {
                "ok": False,
                "price_inr": None,
                "breakdown": res.get("breakdown", []),
                "reason": res.get("reason") or "Unable to quote service",
            }
        return {
            "ok": True,
            "price_inr": res["price_inr"],
            "breakdown": res.get("breakdown", []),
            "reason": res.get("reason"),
            "approved_by_owner_on": spec.approved_by_owner_on,
            "checked_summary": spec.checked_summary(),
            "verification_label": spec.display_trust_label(),
        }

    if tool_name == "check_slots":
        service_id = str(args.get("service_id") or "").strip()
        date_str = str(args.get("date") or "").strip()
        svc = _find_service(spec, service_id)
        if svc is None:
            return {"ok": False, "slots": [], "reason": f"Unknown service '{service_id}'"}
        try:
            target_date = datetime.strptime(date_str, "%Y-%m-%d").date()
        except ValueError:
            return {"ok": False, "slots": [], "reason": f"Invalid date '{date_str}', expected YYYY-MM-DD"}

        now = now_ist()
        if target_date < now.date():
            return {"ok": False, "slots": [], "reason": "Cannot check slots for a past date"}

        open_h, open_m = [int(x) for x in spec.hours.open.split(":")]
        close_h, close_m = [int(x) for x in spec.hours.close.split(":")]
        day_start = datetime(target_date.year, target_date.month, target_date.day, open_h, open_m, tzinfo=IST)
        day_end = datetime(target_date.year, target_date.month, target_date.day, close_h, close_m, tzinfo=IST)

        # Quick day-level open check via rules_worker
        mid_open = rules_worker.is_open(rules_path, day_start.isoformat(), svc.duration_min)
        if not mid_open.get("ok"):
            # Still check if it's only a break at opening vs full closed day
            noon = day_start.replace(hour=min(open_h + 2, close_h - 1))
            noon_open = rules_worker.is_open(rules_path, noon.isoformat(), svc.duration_min)
            if not noon_open.get("ok"):
                return {
                    "ok": False,
                    "date": date_str,
                    "slots": [],
                    "reason": mid_open.get("reason") or "Shop is closed on this date",
                }

        cap = rules_worker.capacity(rules_path, day_start.isoformat())
        slots: list[dict[str, Any]] = []
        cur = day_start
        step = timedelta(minutes=30)
        dur = timedelta(minutes=svc.duration_min)
        while cur + dur <= day_end:
            if cur > now:
                # Skip break intervals from spec directly to avoid excessive subprocess calls, then verify
                in_break = False
                for brk in spec.hours.breaks:
                    bh, bm = [int(x) for x in brk.start.split(":")]
                    eh, em = [int(x) for x in brk.end.split(":")]
                    b_start = cur.replace(hour=bh, minute=bm)
                    b_end = cur.replace(hour=eh, minute=em)
                    if cur < b_end and (cur + dur) > b_start:
                        in_break = True
                        break
                if not in_break:
                    active = store.count_active_holds(slug, cur.isoformat(), (cur + dur).isoformat())
                    free_chairs = max(0, cap - active)
                    if free_chairs > 0:
                        slots.append({"start": cur.isoformat(), "available_chairs": free_chairs})
            cur += step

        return {
            "ok": True,
            "date": date_str,
            "service_id": svc.id,
            "duration_min": svc.duration_min,
            "slots": slots,
        }

    if tool_name == "request_booking":
        service_id = str(args.get("service_id") or "").strip()
        variant = args.get("variant")
        if variant is not None:
            variant = str(variant).strip() or None
        start_raw = str(args.get("start") or "").strip()
        customer_name = str(args.get("customer_name") or "").strip()
        raw_phone = args.get("customer_phone")
        customer_phone = str(raw_phone).strip() if raw_phone is not None else ""
        note = str(args.get("note") or "")[:MAX_NOTE_LEN]
        agent_name = args.get("agent_name")
        if agent_name is not None:
            agent_name = str(agent_name).strip()[:100] or None

        if not customer_name:
            return {"status": "error", "message": "customer_name is required"}
        if not customer_phone or customer_phone.lower() in ("null", "none"):
            return {
                "status": "error",
                "message": "customer_phone is required. Please ask the customer for their phone number and pass customer_phone.",
            }

        svc = _find_service(spec, service_id)
        if svc is None:
            return {"status": "error", "message": f"Unknown service '{service_id}'"}

        try:
            start_dt = parse_iso_ist(start_raw)
        except ValueError:
            return {"status": "error", "message": f"Invalid start datetime '{start_raw}'"}

        if start_dt <= now_ist():
            return {"status": "error", "message": "Cannot request a booking in the past"}

        open_res = check_booking_hours(spec, rules_path, start_dt, svc.duration_min)
        if not open_res.get("ok"):
            return {
                "status": "closed",
                "message": open_res.get("reason") or "Shop is closed at requested time",
            }

        quote_res = _quote_with_latest_booking_fallback(
            spec,
            rules_path,
            svc,
            variant,
            start_dt,
            [],
            bypassed_rules_hours=bool(open_res.get("bypassed_rules_hours")),
        )
        if not quote_res.get("ok") or not quote_res.get("price_inr"):
            return {
                "status": "error",
                "message": quote_res.get("reason") or "Unable to compute price quote",
            }

        cap = rules_worker.capacity(rules_path, start_dt.isoformat())
        booking, status_code = store.create_booking_with_hold(
            shop_slug=slug,
            service_id=svc.id,
            variant=variant,
            start_iso=start_dt.isoformat(),
            duration_min=svc.duration_min,
            capacity_chairs=cap,
            customer_name=customer_name,
            customer_phone=customer_phone,
            customer_note=note,
            channel="agent",
            agent_name=agent_name,
            quote_inr=int(quote_res["price_inr"]),
        )
        if booking is None:
            return {
                "status": "slot_full",
                "message": "No chairs available for the requested slot.",
            }

        notify.notify_booking_requested(booking)
        return {
            "booking_id": booking.id,
            "short_code": booking.short_code,
            "expires_at": booking.expires_at,
            "status": "pending_owner_approval",
            "quote_inr": booking.quote_inr,
            "start": booking.start,
            "approved_by_owner_on": spec.approved_by_owner_on,
            "checked_summary": spec.checked_summary(),
            "verification_label": spec.display_trust_label(),
            "message": f"Booking request {booking.short_code or booking.id} created and sent to the shop owner for approval.",
        }

    if tool_name == "get_booking_status":
        booking_id = str(args.get("booking_id") or "").strip()
        booking = store.get_booking(booking_id)
        if booking is None or booking.shop_slug != slug:
            return {"status": "not_found", "message": f"Booking '{booking_id}' not found"}
        return {
            "booking_id": booking.id,
            "short_code": booking.short_code,
            "expires_at": booking.expires_at,
            "status": booking.status,
            "service_id": booking.service_id,
            "variant": booking.variant,
            "start": booking.start,
            "quote_inr": booking.quote_inr,
            "customer_name": booking.customer_name,
        }

    return {"ok": False, "error": f"Unknown tool '{tool_name}'"}


def handle_mcp_request(
    store: RuntimeStore,
    slug: str,
    payload: dict[str, Any],
) -> tuple[int, dict[str, Any] | None]:
    """Handle a single JSON-RPC 2.0 MCP payload. Returns (http_status, body_or_None)."""
    if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
        return 400, {
            "jsonrpc": "2.0",
            "id": payload.get("id") if isinstance(payload, dict) else None,
            "error": {"code": -32600, "message": "Invalid JSON-RPC 2.0 request"},
        }

    req_id = payload.get("id")
    method = payload.get("method")
    params = payload.get("params") or {}

    if not isinstance(method, str):
        return 400, {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32600, "message": "Missing method"},
        }

    # Notifications have no id
    if req_id is None:
        return 202, None

    if method == "initialize":
        shop = store.get_shop(slug)
        if not shop:
            return 404, {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32004, "message": f"Shop '{slug}' not found"},
            }
        spec: ShopSpec = shop["spec"]
        result: dict[str, Any] = {
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": f"signboard-{slug}", "version": "0.1.0"},
        }
        if spec.is_demo:
            result["instructions"] = (
                f"{DEMO_NOTICE_PREFIX}{spec.name} is a fictional demo shop; "
                "prices and bookings are for demonstration only."
            )
        return 200, {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": result,
        }

    if method == "ping":
        return 200, {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        shop = store.get_shop(slug)
        if not shop:
            return 404, {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32004, "message": f"Shop '{slug}' not found"},
            }
        return 200, {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": TOOLS_SPEC},
        }

    if method == "tools/call":
        tool_name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(tool_name, str) or not isinstance(arguments, dict):
            return 200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Invalid tools/call parameters"},
            }
        known_names = {t["name"] for t in TOOLS_SPEC}
        if tool_name not in known_names:
            return 200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Unknown tool: {tool_name}"},
            }
        try:
            result = _execute_tool(store, slug, tool_name, arguments)
            return 200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(result, ensure_ascii=False),
                        }
                    ],
                    "isError": False,
                },
            }
        except Exception as exc:
            err_payload = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            return 200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(err_payload, ensure_ascii=False),
                        }
                    ],
                    "isError": True,
                },
            }

    return 200, {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def handle_root_mcp_request(
    store: RuntimeStore,
    payload: dict[str, Any],
) -> tuple[int, dict[str, Any] | None]:
    """Handle unified root /mcp JSON-RPC 2.0 request (find_shops + per-shop tools via shop_slug)."""
    if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
        return 400, {
            "jsonrpc": "2.0",
            "id": payload.get("id") if isinstance(payload, dict) else None,
            "error": {"code": -32600, "message": "Invalid JSON-RPC 2.0 request"},
        }

    req_id = payload.get("id")
    method = payload.get("method")
    params = payload.get("params") or {}

    if not isinstance(method, str):
        return 400, {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32600, "message": "Missing method"},
        }

    if req_id is None:
        return 202, None

    if method == "initialize":
        return 200, {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "signboard-connector", "version": "2.0.0"},
                "instructions": (
                    "Unified Signboard MCP connector. Start with find_shops(area, service, max_price, when) "
                    "to compare checked local shops (including evening rules and closed days), then call "
                    "list_services, get_price, check_slots, request_booking, or get_booking_status with shop_slug."
                ),
            },
        }

    if method == "ping":
        return 200, {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return 200, {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": ROOT_TOOLS_SPEC},
        }

    if method == "tools/call":
        tool_name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(tool_name, str) or not isinstance(arguments, dict):
            return 200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Invalid tools/call parameters"},
            }
        known = {t["name"] for t in ROOT_TOOLS_SPEC}
        if tool_name not in known:
            return 200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Unknown tool: {tool_name}"},
            }
        try:
            if tool_name == "find_shops":
                result = _execute_find_shops(store, arguments)
            else:
                slug = str(arguments.get("shop_slug") or "").strip()
                if not slug:
                    result = {"ok": False, "error": "shop_slug is required on the unified /mcp connector."}
                else:
                    sub_args = {k: v for k, v in arguments.items() if k != "shop_slug"}
                    result = _execute_tool(store, slug, tool_name, sub_args)
            return 200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            err_payload = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            return 200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(err_payload, ensure_ascii=False)}],
                    "isError": True,
                },
            }

    return 200, {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }
