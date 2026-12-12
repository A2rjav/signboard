"""AI Caller Agent: discovers a shop's MCP tools and books an appointment via Gemini function calling."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from google.genai import types

from signboard import llm
from signboard.config import get_settings

IST = timezone(timedelta(hours=5, minutes=30))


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
) -> dict[str, Any]:
    """Call Gemini function-calling for one turn with disk cache."""
    settings = get_settings()
    digest = hashlib.sha256(
        f"caller:{model}:{need}:{step_idx}:{history_summary}".encode("utf-8")
    ).hexdigest()
    cache_path = settings.cache_dir / f"caller_{digest}.json"
    if cache_path.exists():
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        if "model_content" in cached or not cached.get("calls"):
            return cached

    client = llm.get_client()
    response = client.models.generate_content(
        model=model,
        contents=contents,
        config=types.GenerateContentConfig(
            tools=[types.Tool(function_declarations=declarations)],
            temperature=0.0,
            thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW),
        ),
    )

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


def _resolve_wellknown_mcp_url(need: str) -> str:
    try:
        from signboard import wellknown
    except ImportError as exc:
        raise RuntimeError("Wellknown adapter is not available in this milestone.") from exc

    res = wellknown.resolve(need)
    candidates = res.get("candidates") or res.get("results") or []
    for item in candidates:
        mcp = item.get("mcp_url") or item.get("url")
        if mcp:
            return mcp
    raise RuntimeError(f"Wellknown resolve returned no MCP URL for need: {need}")


def run_caller(
    need: str,
    mcp_url: str | None = None,
    use_wellknown: bool = False,
    customer_name: str = "Rohan",
    agent_name: str = "SignboardCaller",
    poll_interval_s: float = 2.0,
    max_wait_s: float = 300.0,
    fast: bool = False,
) -> dict[str, Any]:
    """Execute the caller agent flow via MCP + Gemini function calling and poll until decided."""
    if use_wellknown and not mcp_url:
        mcp_url = _resolve_wellknown_mcp_url(need)
    if not mcp_url:
        raise ValueError("Either --url or --wellknown must supply a shop MCP URL")

    settings = get_settings()
    model = settings.gemini_model_fast if fast else settings.gemini_model
    now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M IST (%A)")

    print(f"[Caller] Need: {need}")
    print(f"[Caller] Connecting to MCP: {mcp_url}")

    with httpx.Client(timeout=20.0) as client:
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
        print(f"[Caller] Handshake OK (protocol={proto}), discovered {len(tools)} tools: {[t['name'] for t in tools]}")

        declarations = [
            types.FunctionDeclaration(
                name=t["name"],
                description=t["description"],
                parameters_json_schema=_sanitize_json_schema(t["inputSchema"]),
            )
            for t in tools
            if t["name"] != "get_booking_status"
        ]

        system_prompt = (
            f"You are an AI booking assistant acting on behalf of customer '{customer_name}' (agent_name='{agent_name}').\n"
            f"Current local date & time: {now_str}.\n"
            f"Customer request: {need}\n\n"
            "Instructions:\n"
            "1. First call `list_services` to see exact service IDs, variants, and closed days.\n"
            "2. Check `get_price` and `check_slots` for the requested time (if the requested day is closed, pick the next open day and note it, or check the requested date cleanly).\n"
            "3. Ensure the quoted price satisfies any budget constraint in the request.\n"
            "4. Call `request_booking` once you find a valid matching service, variant, and open slot.\n"
            "5. Stop calling tools once `request_booking` returns a booking_id (status pending_owner_approval).\n"
        )

        contents: list[types.Content] = [
            types.Content(role="user", parts=[types.Part.from_text(text=system_prompt)])
        ]
        history_trace: list[dict[str, Any]] = []
        booking_result: dict[str, Any] | None = None
        req_id = 10

        for step_idx in range(8):
            step_data = _cached_tool_step(
                model=model,
                need=need,
                step_idx=step_idx,
                history_summary=json.dumps(history_trace, sort_keys=True, ensure_ascii=False),
                declarations=declarations,
                contents=contents,
            )
            calls = step_data.get("calls") or []
            if not calls:
                if step_data.get("text"):
                    print(f"[Caller] Assistant summary: {step_data['text'].strip()}")
                break

            model_parts: list[types.Part] = []
            user_parts: list[types.Part] = []
            for call in calls:
                fn_name = call["name"]
                fn_args = dict(call.get("args") or {})
                if fn_name == "request_booking":
                    fn_args.setdefault("customer_name", customer_name)
                    fn_args.setdefault("agent_name", agent_name)
                print(f"[Caller] -> Tool call: {fn_name}({json.dumps(fn_args, ensure_ascii=False)})")
                req_id += 1
                tool_out = _call_mcp_tool(client, mcp_url, req_id, fn_name, fn_args)
                print(f"[Caller] <- Tool result: {json.dumps(tool_out, ensure_ascii=False)}")

                history_trace.append({"name": fn_name, "args": fn_args, "out": tool_out})
                model_parts.append(types.Part.from_function_call(name=fn_name, args=fn_args))
                user_parts.append(
                    types.Part.from_function_response(name=fn_name, response={"result": tool_out})
                )

                if fn_name == "request_booking" and tool_out.get("booking_id"):
                    booking_result = tool_out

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
        print(f"[Caller] Booking {booking_id} created (status={booking_result.get('status')}, quote=₹{booking_result.get('quote_inr')}). Polling status...")

        deadline = time.monotonic() + max_wait_s
        final_status: dict[str, Any] = booking_result
        while time.monotonic() < deadline:
            req_id += 1
            st = _call_mcp_tool(client, mcp_url, req_id, "get_booking_status", {"booking_id": booking_id})
            final_status = st
            status_val = st.get("status")
            print(f"[Caller] Poll get_booking_status({booking_id}) -> {status_val}")
            if status_val in ("confirmed", "declined", "expired"):
                print(f"[Caller] Final booking status: {status_val} (₹{st.get('quote_inr')})")
                return final_status
            time.sleep(poll_interval_s)

        print(f"[Caller] Timed out waiting for owner decision. Last status: {final_status.get('status')}")
        return final_status


def main() -> None:
    parser = argparse.ArgumentParser(description="Signboard AI Caller Agent")
    parser.add_argument("need", help="Customer need in plain English")
    parser.add_argument("--url", help="Shop MCP endpoint URL (e.g. http://127.0.0.1:8801/s/shree-salon/mcp)")
    parser.add_argument("--wellknown", action="store_true", help="Discover shop via Wellknown")
    parser.add_argument("--customer", default="Rohan", help="Customer name")
    parser.add_argument("--agent-name", default="SignboardCaller", help="Calling AI assistant name")
    parser.add_argument("--poll-interval", type=float, default=2.0, help="Status poll interval in seconds")
    parser.add_argument("--max-wait", type=float, default=300.0, help="Maximum wait time in seconds")
    args = parser.parse_args()

    result = run_caller(
        need=args.need,
        mcp_url=args.url,
        use_wellknown=args.wellknown,
        customer_name=args.customer,
        agent_name=args.agent_name,
        poll_interval_s=args.poll_interval,
        max_wait_s=args.max_wait,
    )
    if result.get("status") not in ("confirmed", "pending_owner_approval", "pending"):
        sys.exit(1)


if __name__ == "__main__":
    import sys as _sys
    _sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
