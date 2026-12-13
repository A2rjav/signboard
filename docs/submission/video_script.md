# Signboard — 3-Minute Demo Video Script

Target runtime: **3:00** · Spoken word budget: **< 420 words** (301 spoken words; 321 with optional fallback line).
Sponsors named on screen while their product is active: **Gemini**, **Sandcovery**, **BoxLite**, **Wellknown**.

---

## Beat 1 · 0:00–0:25 — Caller-Agent Hook
**On Screen:**
- Split frame: left shows a Sooner-style AI caller agent dialing a local salon phone number; right shows a stylist mid-haircut ignoring a ringing phone.
- Quick flash of real headlines/posts: Stefanina's Pizzeria (fake AI deals, Live 5 News 2025), Justdial (no leads, r/india), Practo (50% fees + ₹23k/mo, r/india).
- Title card: **Signboard: AI agents book, not ring.**

**Voice-Over:**
> AI caller agents like Google's "Ask for Me" and Sooner have started phoning small shops while stylists are mid-haircut. Meanwhile, AI summaries invent fake prices, and aggregators take heavy commissions. Existing booking endpoints assume developers and dashboards. Signboard is built for a salon owner who only has a laminated rate card and WhatsApp.

---

## Beat 2 · 0:25–0:55 — WhatsApp Photo & Owner Rules
**On Screen:**
- Public Hub Dashboard (`https://8800-d-54786a3949576b747a504631.proxy.boxlite.ai/`) phone mirror (note on screen: *Twilio credentials are configured (`twilio_configured: true`), but the Twilio trial WhatsApp number only allows pre-approved templates for outbound messages, so the demo drives the same webhook engine through the hub's in-browser phone mirror; fictional demo salon SHREE UNISEX SALON, `is_demo=True`*).
- Owner uploads `demo/shree_salon.png` (14 services, Indiranagar, Bengaluru).
- **On-screen sponsor badge: `Gemini (gemini-3.5-flash)`** while `extract.py` reads the card.
- Mirror shows: *"I read: 1) Haircut (Gents) ₹300, Ladies ₹500 ... Reply 1 to approve, or e.g. 2=200."*
- Owner replies `1`, then sends rules: `"Tuesday closed, after 7pm ₹50 extra, 2 chairs"`.

**Voice-Over:**
> The owner sends one photo of their rate card. Gemini reads every service and variant, and asks the owner to verify the reading with a single reply: `1`. Next, the owner texts shop rules in plain language—closed Tuesday, ₹50 extra after 7 PM, two chairs.

---

## Beat 3 · 0:55–1:30 — Sandcovery Staging (7/7 Gate)
**On Screen:**
- Timeline panel on Hub Dashboard showing live Sandcovery staging (`sandcovery (ec2)`, route strategy `fastest`, sandbox boot `35.4s`).
- **On-screen sponsor badge: `Sandcovery`** while `sandcovery.py` boots `rules.py` inside the sandbox.
- **Attempt 1 passes 7/7 checks in `99.43s`**: `mcp_handshake_and_tools` (5 tools), `exact_service_quotes` (19 items), `surface_consistency` (HTML = JSON-LD = `llms.txt` = MCP), `closed_and_outside_hours_refused`, `edge_cases_and_safety` (6 edge cases), `parallel_slot_race` (20 parallel -> `2` holds, `18` `slot_full`, `chairs=2`), and `never_auto_confirms`.
- Lower-third safety-net note: *If a check fails, Signboard regenerates the rules once and asks the owner.*

**Voice-Over:**
> Generated pricing code is untrusted, so we never put it straight online. Signboard boots the shop inside a Sandcovery sandbox and runs seven real MCP and HTTP checks—including exact quotes, cross-surface price parity, prompt-injection fuzzing, and a twenty-parallel-booking race test. Attempt one passes all seven checks in 99.43 seconds—and if a check fails, Signboard regenerates the rules once and asks the owner.

---

## Beat 4 · 1:30–1:55 — Live on BoxLite & Claimed on Wellknown
**On Screen:**
- **On-screen sponsor badge: `BoxLite`** — terminal/dashboard shows box `wvlfjmrWADrq` (`auto_stop=0`) and browser opens `https://8801-d-77766c666a6d725741447271.proxy.boxlite.ai/s/shree-unisex-salon` (showing the `DEMO` banner, prices, JSON-LD, and `llms.txt`).
- **On-screen sponsor badge: `Wellknown`** — browser shows `https://wellknown.network/agents/shree-unisex-salon` (`ag_3aduuu33ppjz`), `claimVerified=true` (`cl_capnbhx3bdjz`), `status=live` (`p50Ms=116`), and 5 observed MCP tools.

**Voice-Over:**
> Next, Signboard promotes the shop to BoxLite Cloud—giving the owner a public booking link for their WhatsApp bio today, with zero LLM or Twilio keys inside the runtime box. It also registers and verifies the shop on Wellknown, exposing five live MCP tools and an A2A Agent Card.

---

## Beat 5 · 1:55–2:40 — Caller Books via Wellknown, Owner Replies `1`
**On Screen:**
- Terminal runs `python -m signboard.caller_agent "Men's haircut near Indiranagar tomorrow 6pm under ₹400" --wellknown --receipt`.
- **On-screen sponsor badges: `Wellknown` (discovery + receipts) & `BoxLite` (live MCP)**.
- Terminal prints 20 Wellknown candidates, connects to `shree-unisex-salon`, calls `list_services`, `get_price` (`₹300`), `check_slots`, and `request_booking` -> `bk_1e1d4e5f01` (`pending_owner_approval`).
- Hub phone mirror pops the alert: *"New booking request 🔔 Rohan (via SignboardCaller) · ₹300. Reply 1 to confirm, 2 to decline."*
- Owner types `1`. Caller prints `Final booking status: confirmed (₹300)` and submits two-party Ed25519 receipt `rc_gx32b4dqu2d3` (overlay note: *Local Ed25519 signatures valid; Wellknown `/receipts/verify` returns `verified=false` since no key-registration endpoint exists*).
- *(Optional planner-fallback beat)* If Gemini quota is exhausted (or 25s timeout triggers fallback), the caller switches to a rule-based planner that calls the same MCP tools in order (`list_services` -> `get_price` -> `check_slots` -> `request_booking`), logged directly in the event stream.

**Voice-Over:**
> Now a caller agent looks up Indiranagar salons on Wellknown first instead of dialing. It checks real prices and open chairs over MCP, and creates a pending hold for ₹300. It can never auto-confirm. The owner's chat buzzes, they reply `1`, and the caller confirms—logging a signed two-party receipt.
>
> *(Optional line)* If Gemini quota runs out, a rule-based planner takes over and calls the exact same MCP tools in order.

---

## Beat 6 · 2:40–3:00 — Close & Adoption Path
**On Screen:**
- Clean summary card:
  - **Zero commission** (unlike Justdial / Practo)
  - **Owner keeps final say** (`1` to confirm)
  - **Today:** WhatsApp bio link stops "price?" chats
  - **Tomorrow:** Wellknown + ONDC agent traffic via SMB channels like myOperator

**Voice-Over:**
> Zero commissions, no dashboard to learn, and the shop owner keeps the final say on every booking. Today it stops repetitive price messages from a WhatsApp bio link; tomorrow it connects local shops to Wellknown and ONDC agent traffic. Signboard: AI agents book, not ring.
