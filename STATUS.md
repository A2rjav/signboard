# Signboard M1 Status

## What Works
- **Demo rate card**: `.\.venv\Scripts\python.exe demo\make_price_list.py` -> `demo/shree_salon.png` (14 services, Gents/Ladies & Short/Long variants, INR, 10 AM - 8 PM, Tuesday Closed).
- **Gemini extraction & disk cache**: `signboard/llm.py`, `signboard/extract.py` extract `ShopSpec` from `demo/shree_salon.png` via `gemini-3.5-flash` and cache JSON responses under `data/cache/`.
- **Rules generation & sandbox**: `signboard/rules_gen.py` generates `rules.py` with AST safety checks; `signboard/runtime/rules_worker.py` runs functions in an isolated subprocess (`env={}` + minimal Windows startup vars, 3s timeout).
- **Multi-tenant shop runtime**: `signboard/runtime/app.py` (port 8801) serves `/s/{slug}` (mobile HTML + `HairSalon` JSON-LD), `/s/{slug}/llms.txt`, `/s/{slug}/.well-known/agent-card.json`, `/.well-known/agent-card.json`, stateless MCP JSON-RPC `POST /s/{slug}/mcp` (official `mcp` `streamable_http_client` verified), and SQLite `BEGIN IMMEDIATE` slot holds.
- **Local staging suite**: `signboard/staging/local.py` + `suite.py` run all 7 contract checks against an ephemeral runtime subprocess.
- **Owner Hub & dashboard**: `signboard/hub/app.py` (port 8800) serves the 3-panel dashboard (WhatsApp mirror, pipeline timeline, live bookings) with SSE `/api/events`, `/api/mirror/send`, `/twilio/whatsapp`, and `/api/runtime-event`.
- **Caller agent & E2E**:
  - `.\.venv\Scripts\python.exe -m signboard.demo_e2e`
  - `.\.venv\Scripts\python.exe scripts\run_local.py`
  - `.\.venv\Scripts\python.exe -m signboard.caller_agent "Men's haircut near Indiranagar tomorrow 6pm under ₹400" --url http://127.0.0.1:8801/s/shree-unisex-salon/mcp`

## Test Results
- `.\.venv\Scripts\python.exe -m pytest -q`: **9 passed** (19.80s), covering LLM disk cache, rate-card reading/corrections, AST safety, `rules_worker` subprocess/timeout, HTML/JSON-LD/llms.txt/agent-card endpoints, official `mcp` `streamable_http_client`, 20-way parallel slot race (2 holds / 18 `slot_full`), 7-check local staging suite, Hub onboarding + auto-regen + booking approval, and caller agent flow.
- `.\.venv\Scripts\python.exe -m signboard.demo_e2e`: **passed** (26s cold / 18s cached) — photo -> reading -> `1` -> rules -> 7/7 staging checks -> runtime promoted -> Gemini caller booked `bk_0483501c90` (₹300) -> owner replied `1` -> caller observed `confirmed`.

## Known Gaps (Deferred to M2 / M3)
- Sandcovery staging runner, BoxLite Cloud deployment, and Wellknown live registration/discovery (`--wellknown`) are M2 scope.
- Live Twilio WhatsApp outbound delivery and Ed25519 signed receipts are M3 scope (`whatsapp.send` operates in mirror-only mode when Twilio creds are absent).

## SPEC.md Adjustments & Notes
- `models.ShopSpec` / `Service.duration_min`: changed `gt=0` to `ge=1` because `google-genai`'s `types.Schema` rejects JSON Schema `exclusiveMinimum` (`minimum` is supported).
- `llm.py` & `caller_agent.py`: enabled `ThinkingLevel.LOW` on Gemini 3.5 calls (default thinking caused >60s latency) and preserved `candidates[0].content` (`thought_signature`) across multi-turn function calls.
- `mcp` 2.3.0 client API uses `mcp.client.streamable_http.streamable_http_client` returning `(read_stream, write_stream)` and `InitializeResult.protocol_version`.
- `hub/conversation.py`: syncs `spec.chairs` when owner rules state `"N chairs"` / `"chairs: N"` so `spec`, `llms.txt`, and `rules.py` capacity stay consistent.
