"""Stateless MCP (JSON-RPC 2.0 over HTTP POST) server per shop."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from signboard.models import ShopSpec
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
                "note": {"type": ["string", "null"], "description": "Optional note for the shop owner."},
                "agent_name": {"type": ["string", "null"], "description": "Optional name of the calling AI assistant."},
            },
            "required": ["service_id", "start", "customer_name"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_booking_status",
        "description": "Check the current status of a booking by booking_id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "booking_id": {"type": "string", "description": "Booking ID returned by request_booking."},
            },
            "required": ["booking_id"],
            "additionalProperties": False,
        },
    },
]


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
            "currency": spec.currency,
            "chairs": spec.chairs,
            "hours": spec.hours.model_dump(),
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

        svc = _find_service(spec, service_id)
        if svc is None:
            return {"ok": False, "price_inr": None, "breakdown": [], "reason": f"Unknown service '{service_id}'"}

        if start:
            try:
                start_dt = parse_iso_ist(str(start))
            except ValueError:
                return {"ok": False, "price_inr": None, "breakdown": [], "reason": f"Invalid start datetime '{start}'"}
            if start_dt <= now_ist():
                return {"ok": False, "price_inr": None, "breakdown": [], "reason": "Start time is in the past"}
            open_check = rules_worker.is_open(rules_path, start_dt.isoformat(), svc.duration_min)
            if not open_check.get("ok"):
                return {
                    "ok": False,
                    "price_inr": None,
                    "breakdown": [],
                    "reason": open_check.get("reason") or "Shop is closed at requested time",
                }
            start_iso = start_dt.isoformat()
        else:
            start_iso = _default_open_start_iso(spec)

        res = rules_worker.quote(rules_path, svc.id, variant, start_iso, extras)
        if not res.get("ok"):
            return {
                "ok": False,
                "price_inr": None,
                "breakdown": res.get("breakdown", []),
                "reason": res.get("reason") or "Unable to quote service",
            }
        return res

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
        note = str(args.get("note") or "")[:MAX_NOTE_LEN]
        agent_name = args.get("agent_name")
        if agent_name is not None:
            agent_name = str(agent_name).strip()[:100] or None

        if not customer_name:
            return {"status": "error", "message": "customer_name is required"}

        svc = _find_service(spec, service_id)
        if svc is None:
            return {"status": "error", "message": f"Unknown service '{service_id}'"}

        try:
            start_dt = parse_iso_ist(start_raw)
        except ValueError:
            return {"status": "error", "message": f"Invalid start datetime '{start_raw}'"}

        if start_dt <= now_ist():
            return {"status": "error", "message": "Cannot request a booking in the past"}

        open_res = rules_worker.is_open(rules_path, start_dt.isoformat(), svc.duration_min)
        if not open_res.get("ok"):
            return {
                "status": "closed",
                "message": open_res.get("reason") or "Shop is closed at requested time",
            }

        quote_res = rules_worker.quote(rules_path, svc.id, variant, start_dt.isoformat(), [])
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
            "status": "pending_owner_approval",
            "quote_inr": booking.quote_inr,
            "start": booking.start,
            "message": "Booking request created and sent to the shop owner for approval.",
        }

    if tool_name == "get_booking_status":
        booking_id = str(args.get("booking_id") or "").strip()
        booking = store.get_booking(booking_id)
        if booking is None or booking.shop_slug != slug:
            return {"status": "not_found", "message": f"Booking '{booking_id}' not found"}
        return {
            "booking_id": booking.id,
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
