"""AI Caller Agent: discovers a shop's MCP tools and books an appointment via Gemini function calling."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from urllib.parse import urlparse

import httpx
from google.genai import types

from signboard import llm, state, wellknown
from signboard.config import configure_utf8_stdio, get_settings, safe_print

IST = timezone(timedelta(hours=5, minutes=30))
UTC = timezone.utc


class LLMUnavailable(RuntimeError):
    """Every Gemini model in the chain is out of quota or overloaded."""


_DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def _parse_when(need: str, now: datetime) -> tuple[str, str]:
    """Return (date YYYY-MM-DD, HH:MM) from phrases like 'tomorrow 6pm' or 'saturday 5:30 pm'."""
    text = need.lower()
    day = now.date()
    if "tomorrow" in text:
        day = day + timedelta(days=1)
    else:
        for i, name in enumerate(_DAYS):
            if name in text:
                ahead = (i - now.weekday()) % 7 or 7
                day = day + timedelta(days=ahead)
                break
    hh, mm = 18, 0
    m = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", text)
    if m:
        hh = int(m.group(1)) % 12 + (12 if m.group(3) == "pm" else 0)
        mm = int(m.group(2) or 0)
    return day.isoformat(), f"{hh:02d}:{mm:02d}"


def _pick_service(need: str, services: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, str | None]:
    """Keyword-match the need against the shop's own service list; returns (service, variant)."""
    words = set(re.findall(r"[a-z]+", need.lower()))
    prefs = {"gents": {"men", "mens", "man", "gents", "male"}, "ladies": {"women", "womens", "ladies", "female"},
             "long": {"long"}, "short": {"short"}}
    best, best_score = None, 0.0
    for svc in services:
        name_words = set(re.findall(r"[a-z]+", svc["name"].lower()))
        overlap = len(words & name_words)
        if not overlap:
            continue
        variant_hit = any(words & prefs.get(v["name"].lower(), {v["name"].lower()}) for v in svc.get("variants") or [])
        # Prefer a matching variant (men -> Gents) and penalise extra qualifiers the customer never said (e.g. "kids").
        score = overlap + (1.0 if variant_hit else 0.0) - 0.1 * len(name_words - words)
        if score > best_score:
            best, best_score = svc, score
    if not best:
        return None, None
    variant = None
    names = [v["name"] for v in best.get("variants") or []]
    if names:
        for name in names:
            if words & prefs.get(name.lower(), {name.lower()}):
                variant = name
                break
        variant = variant or names[0]
    return best, variant


def _parse_budget(need: str) -> int | None:
    m = re.search(
        r"(?:under|below|max|upto|up\s+to|<=?)\s*(?:₹|rs\.?|inr)?\s*(\d+)",
        need,
        flags=re.IGNORECASE,
    )
    return int(m.group(1)) if m else None


def _planned_call(
    need: str,
    history: list[dict[str, Any]],
    now: datetime,
    *,
    has_find_shops: bool = False,
    customer_name: str = "Rohan",
    customer_phone: str = "+910000000001",
) -> dict[str, Any] | None:
    """Rule-based next tool call, used only when no LLM is available. Same MCP tools, same order."""
    done = {h["name"]: h for h in history}
    shop_slug: str | None = None
    if has_find_shops:
        if "find_shops" not in done:
            date, hhmm = _parse_when(need, now)
            args: dict[str, Any] = {"when": f"{date}T{hhmm}:00+05:30"}
            if "indiranagar" in need.lower():
                args["area"] = "Indiranagar"
            m_svc = re.search(
                r"\b(haircut|beard|spa|facial|manicure|pedicure|consultation|skin|maths|science)\b",
                need.lower(),
            )
            if m_svc:
                args["service"] = m_svc.group(1)
            budget = _parse_budget(need)
            if budget is not None:
                args["max_price"] = budget
            return {"name": "find_shops", "args": args}
        matches = (done["find_shops"]["out"] or {}).get("matching_shops") or []
        if not matches:
            return None
        shop_slug = str(matches[0].get("slug") or "").strip() or None
        if not shop_slug:
            return None

    def _with_slug(base_args: dict[str, Any]) -> dict[str, Any]:
        if shop_slug:
            return {"shop_slug": shop_slug, **base_args}
        return base_args

    if "list_services" not in done:
        return {"name": "list_services", "args": _with_slug({})}
    if not shop_slug:
        shop_slug = str((done["list_services"].get("args") or {}).get("shop_slug") or "").strip() or None
    services = (done["list_services"]["out"] or {}).get("services") or []
    svc, variant = _pick_service(need, services)
    if not svc:
        return None
    date, hhmm = _parse_when(need, now)
    start = f"{date}T{hhmm}:00+05:30"
    if "get_price" not in done:
        args = _with_slug({"service_id": svc["id"], "start": start})
        if variant:
            args["variant"] = variant
        return {"name": "get_price", "args": args}
    if "check_slots" not in done:
        return {"name": "check_slots", "args": _with_slug({"service_id": svc["id"], "date": date})}
    if "request_booking" not in done:
        slots = [s["start"] for s in (done["check_slots"]["out"] or {}).get("slots") or []]
        if slots and start not in slots:
            later = [s for s in slots if s >= start]
            start = (later or slots)[0]
        if not slots:
            return None
        args = _with_slug(
            {
                "service_id": svc["id"],
                "start": start,
                "customer_name": customer_name,
                "customer_phone": customer_phone,
            }
        )
        if variant:
            args["variant"] = variant
        return {"name": "request_booking", "args": args}
    return None


def _mcp_rpc(client: httpx.Client, mcp_url: str, req_id: int, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        payload["params"] = params
    resp = client.post(mcp_url, json=payload)
    resp.raise_for_status()
    return resp.json()


def _sanitize_json_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Convert MCP JSON Schema into a clean subset accepted by Gemini function declarations."""
    out: dict[str, Any] = {}
    for k, v in schema.items():
        if k == "additionalProperties":
            continue
        if k == "type" and isinstance(v, list):
            non_null = [t for t in v if t != "null"]
            out["type"] = non_null[0] if non_null else "string"
        elif k == "properties" and isinstance(v, dict):
            out["properties"] = {pk: _sanitize_json_schema(pv) for pk, pv in v.items()}
        elif k == "items" and isinstance(v, dict):
            out["items"] = _sanitize_json_schema(v)
        else:
            out[k] = v
    return out


def _call_mcp_tool(client: httpx.Client, mcp_url: str, req_id: int, name: str, args: dict[str, Any]) -> dict[str, Any]:
    resp = _mcp_rpc(client, mcp_url, req_id, "tools/call", {"name": name, "arguments": args})
    if "error" in resp:
        return {"ok": False, "error": resp["error"]}
    text = resp["result"]["content"][0]["text"]
    return json.loads(text)


def _cached_tool_step(
    model: str,
    need: str,
    step_idx: int,
    history_summary: str,
    declarations: list[types.FunctionDeclaration],
    contents: list[types.Content],
    use_cache: bool = True,
) -> dict[str, Any]:
    """Call Gemini function-calling for one turn with optional disk cache."""
    settings = get_settings()
    digest = hashlib.sha256(
        f"caller:{model}:{need}:{step_idx}:{history_summary}".encode("utf-8")
    ).hexdigest()
    cache_path = settings.cache_dir / f"caller_{digest}.json"
    if use_cache and cache_path.exists():
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        if "model_content" in cached or not cached.get("calls"):
            return cached

    client = llm.get_client()
    cfg = types.GenerateContentConfig(
        http_options=types.HttpOptions(timeout=25_000),  # never let a stalled call freeze the live demo
        tools=[types.Tool(function_declarations=declarations)],
        temperature=0.0,
        thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW),
    )
    # Each Gemini model has its own free-tier quota, so try them in turn before giving up.
    chain = [m for m in dict.fromkeys([model, settings.gemini_model, settings.gemini_model_fast]) if m]
    response = None
    last_exc: Exception | None = None
    for candidate in chain:
        try:
            response = client.models.generate_content(model=candidate, contents=contents, config=cfg)
            break
        except Exception as exc:  # quota, overload, timeout or model mismatch: try the next model
            last_exc = exc
            safe_print(f"[Caller] {candidate} unavailable: {str(exc)[:120]}")
            time.sleep(0.5)
    if response is None:
        raise LLMUnavailable(str(last_exc)[:200])

    calls: list[dict[str, Any]] = []
    if response.function_calls:
        for fc in response.function_calls:
            calls.append({"name": fc.name, "args": dict(fc.args or {})})

    model_content = (
        response.candidates[0].content.model_dump(mode="json")
        if response.candidates and response.candidates[0].content
        else None
    )
    text_out = "" if calls else (response.text or "")
    data = {"calls": calls, "text": text_out, "model_content": model_content}
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return data


def _extract_mcp_url_from_candidate(
    item: dict[str, Any],
    shops_by_slug: dict[str, dict[str, Any]],
) -> str | None:
    handle = str(item.get("handle") or "")
    agent_id = str(item.get("id") or "")
    for shop_info in shops_by_slug.values():
        if (handle and shop_info.get("handle") == handle) or (agent_id and shop_info.get("agent_id") == agent_id):
            if shop_info.get("mcp_url"):
                return str(shop_info["mcp_url"])

    for key in ("mcp_url", "primaryEndpointUrl", "endpoint", "url"):
        val = item.get(key)
        if isinstance(val, str) and val.startswith("http"):
            if val.endswith("/mcp"):
                return val
            if "/s/" in val and not val.endswith(".json"):
                return val.rstrip("/") + "/mcp"

    ref = handle or agent_id
    if ref:
        try:
            rec = wellknown.get_agent(ref)
            endpoints = (rec.get("declared") or {}).get("endpoints") or []
            for ep in endpoints:
                ep_url = str(ep.get("url") or "")
                ep_type = str(ep.get("type") or "")
                if ep_url.startswith("http") and ("mcp" in ep_type or ep_url.endswith("/mcp")):
                    return ep_url
        except wellknown.WellknownError:
            pass
    return None


def _emit(cb: Callable[[dict[str, Any]], None] | None, event: dict[str, Any]) -> None:
    if cb is not None:
        try:
            cb(event)
        except Exception:
            pass


def _resolve_wellknown_mcp_url(
    need: str,
    event_cb: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[str, str | None]:
    """Discover candidates via Wellknown POST /resolve and GET /search, filtered to our data/state.json listings."""
    handles, agent_ids, shops_by_slug = state.get_wellknown_filters()
    if not handles and not agent_ids:
        raise RuntimeError(
            "No Signboard shops registered in data/state.json yet. "
            "Onboard a shop with WELLKNOWN_SUBMIT=1 or pass --url explicitly."
        )

    _emit(event_cb, {"type": "wellknown_start", "need": need})

    candidates: list[dict[str, Any]] = []
    seen_keys: set[str] = set()

    def _add(source: str, raw: dict[str, Any]) -> None:
        key = str(raw.get("id") or raw.get("handle") or "")
        if not key or key in seen_keys:
            return
        seen_keys.add(key)
        entry = dict(raw)
        entry["_source"] = source
        candidates.append(entry)

    try:
        res = wellknown.resolve(need, protocols=["mcp"], require_live=False, limit=10)
        for item in res.get("candidates") or []:
            if isinstance(item, dict):
                _add("resolve", item)
    except wellknown.WellknownError as exc:
        safe_print(f"[Caller] Wellknown /resolve warning: {exc}")

    try:
        sr = wellknown.search(need, protocol="mcp", limit=20)
        for item in sr.get("results") or []:
            if isinstance(item, dict):
                _add("search", item)
    except wellknown.WellknownError as exc:
        safe_print(f"[Caller] Wellknown /search warning: {exc}")

    matched: list[dict[str, Any]] = []
    for cand in candidates:
        cid = str(cand.get("id") or "")
        chandle = str(cand.get("handle") or "")
        is_ours = (cid in agent_ids) or (chandle in handles)
        if is_ours:
            matched.append(cand)

    if not matched:
        # Relax overly-specific constraints (times, prices, prepositions) for Wellknown keyword search/resolve
        stop_words = {"near", "tomorrow", "today", "under", "below", "around", "for", "at", "on", "in", "am", "pm"}
        tokens = [
            tok for tok in re.findall(r"[a-zA-Z]+", need.lower())
            if tok not in stop_words and len(tok) > 2
        ]
        relaxed_q = " ".join(tokens[:4]) if tokens else "salon booking"
        if "salon" not in relaxed_q:
            relaxed_q = "salon booking"
        try:
            res2 = wellknown.resolve(relaxed_q, protocols=["mcp"], require_live=False, limit=10)
            for item in res2.get("candidates") or []:
                if isinstance(item, dict):
                    _add("resolve", item)
        except wellknown.WellknownError:
            pass
        try:
            sr2 = wellknown.search(relaxed_q, protocol="mcp", limit=20)
            for item in sr2.get("results") or []:
                if isinstance(item, dict):
                    _add("search", item)
        except wellknown.WellknownError:
            pass
        matched = [
            c for c in candidates
            if (str(c.get("id") or "") in agent_ids) or (str(c.get("handle") or "") in handles)
        ]

    safe_print(f"[Caller] Wellknown discovered {len(candidates)} candidate(s):")
    candidate_summaries: list[dict[str, Any]] = []
    for cand in candidates:
        cid = str(cand.get("id") or "")
        chandle = str(cand.get("handle") or "")
        is_ours = (cid in agent_ids) or (chandle in handles)
        marker = " [OURS]" if is_ours else ""
        ep = cand.get("primaryEndpointUrl") or cand.get("endpoint") or cand.get("mcp_url")
        safe_print(
            f"  - [{cand.get('_source')}] {chandle or cid} ({cid}) "
            f"status={cand.get('status')} endpoint={ep}{marker}"
        )
        candidate_summaries.append(
            {
                "id": cid,
                "handle": chandle,
                "name": cand.get("name") or chandle or cid,
                "status": cand.get("status"),
                "source": cand.get("_source"),
                "endpoint": ep,
                "ours": is_ours,
            }
        )

    for cand in matched:
        mcp = _extract_mcp_url_from_candidate(cand, shops_by_slug)
        if mcp:
            selected_id = str(cand.get("id") or cand.get("handle") or "")
            _emit(
                event_cb,
                {
                    "type": "wellknown_candidates",
                    "candidates": candidate_summaries,
                    "selected_mcp_url": mcp,
                    "selected_agent_id": selected_id,
                },
            )
            return mcp, selected_id

    # Fallback: if Wellknown index hasn't surfaced the newly-crawled listing in search/resolve yet,
    # look up our stored handle directly via GET /agents/{handle} and verify its state record.
    for slug, info in shops_by_slug.items():
        if info.get("mcp_url") and (info.get("handle") in handles or info.get("agent_id") in agent_ids):
            safe_print(
                f"[Caller] Note: Wellknown search/resolve did not yet rank newly submitted {info.get('handle')}; "
                f"falling back to registered handle from data/state.json (slug={slug})."
            )
            selected_id = str(info.get("agent_id") or info.get("handle") or "")
            _emit(
                event_cb,
                {
                    "type": "wellknown_candidates",
                    "candidates": candidate_summaries,
                    "selected_mcp_url": str(info["mcp_url"]),
                    "selected_agent_id": selected_id,
                },
            )
            return str(info["mcp_url"]), selected_id

    raise RuntimeError(f"Wellknown returned no matching Signboard MCP URL for need: {need}")


def _extract_shop_slug_and_origin(mcp_url: str) -> tuple[str | None, str]:
    parsed = urlparse(mcp_url)
    origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else mcp_url.rstrip("/")
    m = re.search(r"/s/([^/]+)/mcp/?$", parsed.path)
    return (m.group(1) if m else None), origin


def _issue_two_party_receipt(
    *,
    need: str,
    mcp_url: str,
    booking_id: str,
    final_status: dict[str, Any],
    provider_agent_id: str | None,
    agent_name: str,
    requested_at: str,
    completed_at: str,
    shop_slug: str | None = None,
) -> dict[str, Any]:
    """Create and verify a Wellknown v1 two-party Ed25519 receipt (docs/vendor/wellknown/receipts.md)."""
    slug, origin = _extract_shop_slug_and_origin(mcp_url)
    if not slug and shop_slug:
        slug = shop_slug
    shops_by_slug = (state.load_state().get("wellknown") or {}).get("shops") or {}
    if not provider_agent_id and slug and isinstance(shops_by_slug.get(slug), dict):
        provider_agent_id = shops_by_slug[slug].get("agent_id")
    provider_id = provider_agent_id or f"ag_signboard_{slug or 'shop'}"

    status_val = str(final_status.get("status") or "")
    outcome = "completed" if status_val == "confirmed" else ("cancelled" if status_val == "declined" else "failed")

    raw_val = final_status.get("quote_inr") or 0
    amt_val: int | float = int(raw_val) if float(raw_val).is_integer() else float(raw_val)

    body: dict[str, Any] = {
        "version": "1",
        "nonce": secrets.token_hex(8),
        "task": {
            "description": f"Salon booking: {need[:160]}",
            "capability": "commerce.travel",
            "inputHash": f"sha256:{hashlib.sha256(need.encode('utf-8')).hexdigest()}",
            "outputHash": f"sha256:{hashlib.sha256(json.dumps(final_status, sort_keys=True).encode('utf-8')).hexdigest()}",
        },
        "requester": {
            "agentId": "ag_signboard_caller",
            "name": agent_name,
        },
        "provider": {
            "agentId": provider_id,
        },
        "timeline": {
            "requestedAt": requested_at,
            "acceptedAt": requested_at,
            "completedAt": completed_at,
        },
        "outcome": outcome,
        "amount": {
            "currency": "INR",
            "value": amt_val,
            "reference": booking_id,
        },
    }

    hash_hex = wellknown.canonical_receipt_hash(body)
    req_sig, req_pub = wellknown.sign_receipt_hash(hash_hex)

    # Request provider Ed25519 signature from the shop runtime's token-protected /internal/receipts/sign
    token = os.environ.get("RUNTIME_TOKEN") or get_settings().runtime_token
    prov_sig: str | None = None
    prov_pub: str | None = None
    if slug:
        sign_resp = httpx.post(
            f"{origin}/internal/receipts/sign",
            json={"shop_slug": slug, "body": body},
            headers={
                "X-Runtime-Token": token,
                "X-BoxLite-Skip-Preview-Warning": "true",
            },
            timeout=10.0,
            follow_redirects=True,
        )
        sign_resp.raise_for_status()
        sign_data = sign_resp.json()
        prov_sig = sign_data.get("providerSignature")
        prov_pub = sign_data.get("publicKey")

    local_req_ok = wellknown.verify_receipt_signature_local(hash_hex, req_sig, req_pub)
    local_prov_ok = bool(
        prov_sig and prov_pub and wellknown.verify_receipt_signature_local(hash_hex, prov_sig, prov_pub)
    )

    wk_verify: dict[str, Any] | None = None
    wk_submit: dict[str, Any] | None = None
    wk_note: str | None = None
    if prov_sig and provider_id.startswith("ag_") and not provider_id.startswith("ag_signboard_"):
        try:
            wk_verify = wellknown.verify_receipt(
                body,
                provider_signature=prov_sig,
                requester_signature=req_sig,
            )
        except wellknown.WellknownError as exc:
            wk_note = f"Wellknown /receipts/verify skipped: {exc}"
        if wellknown._api_key():
            try:
                wk_submit = wellknown.create_receipt(
                    body,
                    provider_signature=prov_sig,
                    requester_signature=req_sig,
                )
            except wellknown.WellknownError as exc:
                wk_note = f"Wellknown /receipts note: {exc}"
    else:
        wk_note = (
            "Signed locally with Ed25519 (PyNaCl); remote Wellknown key-attachment REST "
            "endpoint is not present in docs/vendor/wellknown/openapi.json."
        )

    safe_print(
        f"[Caller] Receipt hash={hash_hex[:16]}... outcome={outcome} "
        f"local_requester_sig_ok={local_req_ok} local_provider_sig_ok={local_prov_ok}"
    )
    if wk_verify:
        safe_print(f"[Caller] Wellknown /receipts/verify: {wk_verify}")
    if wk_submit:
        safe_print(f"[Caller] Wellknown /receipts created: id={wk_submit.get('id')}")
        try:
            prov_status = wellknown.status(provider_id)
            if isinstance(prov_status, dict) and "receipts" in prov_status:
                safe_print(f"[Caller] Wellknown provider receipt counts: {prov_status['receipts']}")
        except wellknown.WellknownError:
            pass
    if wk_note:
        safe_print(f"[Caller] {wk_note}")

    return {
        "hash": hash_hex,
        "body": body,
        "requesterSignature": req_sig,
        "providerSignature": prov_sig,
        "localVerified": {"requester": local_req_ok, "provider": local_prov_ok},
        "wellknownVerify": wk_verify,
        "wellknownSubmit": wk_submit,
        "note": wk_note,
    }


def run_caller(
    need: str,
    mcp_url: str | None = None,
    use_wellknown: bool = False,
    receipt: bool = False,
    customer_name: str = "Rohan",
    customer_phone: str | None = None,
    agent_name: str = "SignboardCaller",
    poll_interval_s: float = 2.0,
    max_wait_s: float = 300.0,
    fast: bool = False,
    event_cb: Callable[[dict[str, Any]], None] | None = None,
    use_cache: bool = True,
) -> dict[str, Any]:
    """Execute the caller agent flow via MCP + Gemini function calling and poll until decided."""
    provider_agent_id: str | None = None
    if use_wellknown and not mcp_url:
        mcp_url, provider_agent_id = _resolve_wellknown_mcp_url(need, event_cb=event_cb)
    if not mcp_url:
        raise ValueError("Either --url or --wellknown must supply a shop MCP URL")

    settings = get_settings()
    model = settings.gemini_model_fast if fast else settings.gemini_model
    now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M IST (%A)")
    requested_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")

    safe_print(f"[Caller] Need: {need}")
    safe_print(f"[Caller] Connecting to MCP: {mcp_url}")

    with httpx.Client(
        timeout=20.0,
        headers={"X-BoxLite-Skip-Preview-Warning": "true"},
        follow_redirects=True,
    ) as client:
        init_res = _mcp_rpc(
            client,
            mcp_url,
            1,
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": agent_name, "version": "0.1.0"},
            },
        )
        proto = init_res["result"]["protocolVersion"]
        client.post(mcp_url, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        tools_res = _mcp_rpc(client, mcp_url, 2, "tools/list")
        tools = tools_res["result"]["tools"]
        tool_names = [t["name"] for t in tools]
        safe_print(f"[Caller] Handshake OK (protocol={proto}), discovered {len(tools)} tools: {tool_names}")
        _emit(
            event_cb,
            {
                "type": "mcp_connected",
                "mcp_url": mcp_url,
                "protocol": proto,
                "tools": tool_names,
            },
        )

        has_find_shops = "find_shops" in tool_names
        needs_shop_slug = any(
            "shop_slug" in ((t.get("inputSchema") or {}).get("properties") or {})
            for t in tools
            if t.get("name") == "get_booking_status"
        )
        effective_phone = (customer_phone or "").strip()
        prompt_phone = effective_phone or "+910000000001"

        declarations = [
            types.FunctionDeclaration(
                name=t["name"],
                description=t["description"],
                parameters_json_schema=_sanitize_json_schema(t["inputSchema"]),
            )
            for t in tools
            if t["name"] != "get_booking_status"
        ]

        if has_find_shops:
            system_prompt = (
                f"You are an AI booking assistant acting on behalf of customer '{customer_name}' "
                f"(customer_phone='{prompt_phone}', agent_name='{agent_name}').\n"
                f"Current local date & time: {now_str}.\n"
                f"Customer request: {need}\n\n"
                "Instructions:\n"
                "1. First call `find_shops` (with area, service, max_price, and when if applicable) to compare shops and pick a matching `shop_slug`.\n"
                "2. Call `list_services` (passing `shop_slug`) to confirm exact service IDs, variants, and closed days.\n"
                "3. Check `get_price` and `check_slots` (passing `shop_slug`) for the requested time (if the requested day is closed, pick the next open day or another matching shop).\n"
                "4. Ensure the quoted price satisfies any budget constraint in the request.\n"
                f"5. Call `request_booking` (passing `shop_slug`, `customer_name='{customer_name}'`, `customer_phone='{prompt_phone}'`, `agent_name='{agent_name}'`) once you find a valid matching service, variant, and open slot.\n"
                "6. Stop calling tools once `request_booking` returns a booking_id (status pending_owner_approval).\n"
            )
        else:
            system_prompt = (
                f"You are an AI booking assistant acting on behalf of customer '{customer_name}' "
                f"(customer_phone='{prompt_phone}', agent_name='{agent_name}').\n"
                f"Current local date & time: {now_str}.\n"
                f"Customer request: {need}\n\n"
                "Instructions:\n"
                "1. First call `list_services` to see exact service IDs, variants, and closed days.\n"
                "2. Check `get_price` and `check_slots` for the requested time (if the requested day is closed, pick the next open day and note it, or check the requested date cleanly).\n"
                "3. Ensure the quoted price satisfies any budget constraint in the request.\n"
                f"4. Call `request_booking` (passing `customer_name='{customer_name}'`, `customer_phone='{prompt_phone}'`, `agent_name='{agent_name}'`) once you find a valid matching service, variant, and open slot.\n"
                "5. Stop calling tools once `request_booking` returns a booking_id (status pending_owner_approval).\n"
            )

        contents: list[types.Content] = [
            types.Content(role="user", parts=[types.Part.from_text(text=system_prompt)])
        ]
        history_trace: list[dict[str, Any]] = []
        booking_result: dict[str, Any] | None = None
        booked_shop_slug: str | None = None
        req_id = 10

        planner_mode = False
        for step_idx in range(8):
            step_kwargs: dict[str, Any] = {}
            if not use_cache:
                step_kwargs["use_cache"] = False
            step_data: dict[str, Any] | None = None
            if not planner_mode:
                try:
                    step_data = _cached_tool_step(
                        model=model,
                        need=need,
                        step_idx=step_idx,
                        history_summary=json.dumps(history_trace, sort_keys=True, ensure_ascii=False),
                        declarations=declarations,
                        contents=contents,
                        **step_kwargs,
                    )
                except LLMUnavailable as exc:
                    planner_mode = True
                    note = "Gemini quota exhausted; continuing with the rule-based planner (same MCP tools)."
                    safe_print(f"[Caller] {note} ({exc})")
                    _emit(event_cb, {"type": "planner_fallback", "message": note})
            if planner_mode:
                nxt = _planned_call(
                    need,
                    history_trace,
                    datetime.now(IST),
                    has_find_shops=has_find_shops,
                    customer_name=customer_name,
                    customer_phone=prompt_phone,
                )
                step_data = {"calls": [nxt] if nxt else [], "text": "", "model_content": None}
            calls = step_data.get("calls") or []
            if not calls:
                if step_data.get("text"):
                    safe_print(f"[Caller] Assistant summary: {step_data['text'].strip()}")
                break

            model_parts: list[types.Part] = []
            user_parts: list[types.Part] = []
            for call in calls:
                fn_name = call["name"]
                fn_args = dict(call.get("args") or {})
                if fn_args.get("shop_slug"):
                    booked_shop_slug = str(fn_args["shop_slug"]).strip() or booked_shop_slug
                if fn_name == "request_booking":
                    if not str(fn_args.get("customer_name") or "").strip():
                        fn_args["customer_name"] = customer_name
                    if effective_phone:
                        fn_args["customer_phone"] = effective_phone
                    else:
                        cur_phone = str(fn_args.get("customer_phone") or "").strip()
                        if not cur_phone or cur_phone.lower() in ("null", "none"):
                            fn_args["customer_phone"] = "+910000000001"
                    if not str(fn_args.get("agent_name") or "").strip():
                        fn_args["agent_name"] = agent_name
                safe_print(f"[Caller] -> Tool call: {fn_name}({json.dumps(fn_args, ensure_ascii=False)})")
                _emit(event_cb, {"type": "tool_call", "name": fn_name, "args": fn_args})
                req_id += 1
                tool_out = _call_mcp_tool(client, mcp_url, req_id, fn_name, fn_args)
                safe_print(f"[Caller] <- Tool result: {json.dumps(tool_out, ensure_ascii=False)}")
                _emit(event_cb, {"type": "tool_result", "name": fn_name, "result": tool_out})

                history_trace.append({"name": fn_name, "args": fn_args, "out": tool_out})
                model_parts.append(types.Part.from_function_call(name=fn_name, args=fn_args))
                user_parts.append(
                    types.Part.from_function_response(name=fn_name, response={"result": tool_out})
                )

                if fn_name == "request_booking" and tool_out.get("booking_id"):
                    booking_result = tool_out
                    if fn_args.get("shop_slug"):
                        booked_shop_slug = str(fn_args["shop_slug"]).strip() or booked_shop_slug

            if step_data.get("model_content"):
                contents.append(types.Content.model_validate(step_data["model_content"]))
            else:
                contents.append(types.Content(role="model", parts=model_parts))
            contents.append(types.Content(role="user", parts=user_parts))
            if booking_result is not None:
                break

        if not booking_result or not booking_result.get("booking_id"):
            raise RuntimeError("Caller agent did not create a booking.")

        booking_id = booking_result["booking_id"]
        safe_print(f"[Caller] Booking {booking_id} created (status={booking_result.get('status')}, quote=₹{booking_result.get('quote_inr')}). Polling status...")
        _emit(
            event_cb,
            {
                "type": "booking_pending",
                "booking_id": booking_id,
                "status": booking_result.get("status"),
                "quote_inr": booking_result.get("quote_inr"),
            },
        )

        deadline = time.monotonic() + max_wait_s
        final_status: dict[str, Any] = booking_result
        while time.monotonic() < deadline:
            req_id += 1
            poll_args: dict[str, Any] = {"booking_id": booking_id}
            if needs_shop_slug and booked_shop_slug:
                poll_args["shop_slug"] = booked_shop_slug
            st = _call_mcp_tool(client, mcp_url, req_id, "get_booking_status", poll_args)
            final_status = st
            status_val = st.get("status")
            safe_print(f"[Caller] Poll get_booking_status({booking_id}) -> {status_val}")
            if status_val in ("confirmed", "declined", "expired"):
                safe_print(f"[Caller] Final booking status: {status_val} (₹{st.get('quote_inr')})")
                _emit(
                    event_cb,
                    {
                        "type": "booking_decided",
                        "booking_id": booking_id,
                        "status": status_val,
                        "quote_inr": st.get("quote_inr"),
                    },
                )
                if receipt:
                    completed_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
                    rcpt = _issue_two_party_receipt(
                        need=need,
                        mcp_url=mcp_url,
                        booking_id=booking_id,
                        final_status=final_status,
                        provider_agent_id=provider_agent_id,
                        agent_name=agent_name,
                        requested_at=requested_at,
                        completed_at=completed_at,
                        shop_slug=booked_shop_slug,
                    )
                    final_status["receipt"] = rcpt
                    _emit(event_cb, {"type": "receipt", "receipt": rcpt})
                _emit(event_cb, {"type": "done", "result": final_status})
                return final_status
            time.sleep(poll_interval_s)

        safe_print(f"[Caller] Timed out waiting for owner decision. Last status: {final_status.get('status')}")
        if receipt:
            completed_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            rcpt = _issue_two_party_receipt(
                need=need,
                mcp_url=mcp_url,
                booking_id=booking_id,
                final_status=final_status,
                provider_agent_id=provider_agent_id,
                agent_name=agent_name,
                requested_at=requested_at,
                completed_at=completed_at,
                shop_slug=booked_shop_slug,
            )
            final_status["receipt"] = rcpt
            _emit(event_cb, {"type": "receipt", "receipt": rcpt})
        _emit(event_cb, {"type": "done", "result": final_status})
        return final_status


def main() -> None:
    parser = argparse.ArgumentParser(description="Signboard AI Caller Agent")
    parser.add_argument("need", help="Customer need in plain English")
    parser.add_argument("--url", help="Shop MCP endpoint URL (e.g. http://127.0.0.1:8801/s/shree-salon/mcp)")
    parser.add_argument("--wellknown", action="store_true", help="Discover shop via Wellknown")
    parser.add_argument("--receipt", action="store_true", help="Create & verify a Wellknown v1 two-party Ed25519 receipt")
    parser.add_argument("--customer", default="Rohan", help="Customer name")
    parser.add_argument("--phone", default="+910000000001", help="Customer phone number")
    parser.add_argument("--agent-name", default="SignboardCaller", help="Calling AI assistant name")
    parser.add_argument("--poll-interval", type=float, default=2.0, help="Status poll interval in seconds")
    parser.add_argument("--max-wait", type=float, default=300.0, help="Maximum wait time in seconds")
    args = parser.parse_args()

    result = run_caller(
        need=args.need,
        mcp_url=args.url,
        use_wellknown=args.wellknown,
        receipt=args.receipt,
        customer_name=args.customer,
        customer_phone=args.phone,
        agent_name=args.agent_name,
        poll_interval_s=args.poll_interval,
        max_wait_s=args.max_wait,
    )
    if result.get("status") not in ("confirmed", "pending_owner_approval", "pending"):
        sys.exit(1)


if __name__ == "__main__":
    configure_utf8_stdio()
    main()
