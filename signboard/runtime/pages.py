"""HTML booking page, JSON-LD, llms.txt, and A2A agent card generators."""

from __future__ import annotations

import html
import json
from typing import Any

from signboard.models import ShopSpec

_WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
DEMO_NOTICE_PREFIX = (
    "DEMO (fictional shop, built with Signboard for the Agent Stack 48 hackathon) – "
)


def _format_closed_days(closed_days: list[int]) -> str:
    names = [_WEEKDAY_NAMES[d] for d in closed_days if 0 <= d < 7]
    return ", ".join(names) if names else "Open all days"


def build_json_ld(spec: ShopSpec, base_url: str) -> dict[str, Any]:
    """Build schema.org HairSalon JSON-LD with OfferCatalog."""
    offers: list[dict[str, Any]] = []
    for svc in spec.services:
        if svc.variants:
            for var in svc.variants:
                offers.append(
                    {
                        "@type": "Offer",
                        "name": f"{svc.name} ({var.name})",
                        "price": var.price_inr,
                        "priceCurrency": spec.currency,
                        "itemOffered": {
                            "@type": "Service",
                            "name": f"{svc.name} - {var.name}",
                            "category": svc.category,
                        },
                    }
                )
        elif svc.price_inr is not None:
            offers.append(
                {
                    "@type": "Offer",
                    "name": svc.name,
                    "price": svc.price_inr,
                    "priceCurrency": spec.currency,
                    "itemOffered": {
                        "@type": "Service",
                        "name": svc.name,
                        "category": svc.category,
                    },
                }
            )

    day_names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    open_days = [day_names[i] for i in range(7) if i not in spec.hours.closed_days]

    data: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "HairSalon",
        "name": spec.name,
        "url": f"{base_url}/s/{spec.slug}",
        "address": {
            "@type": "PostalAddress",
            "addressLocality": spec.area or spec.city,
            "addressRegion": spec.city,
            "addressCountry": "IN",
        },
        "openingHoursSpecification": [
            {
                "@type": "OpeningHoursSpecification",
                "dayOfWeek": open_days,
                "opens": spec.hours.open,
                "closes": spec.hours.close,
            }
        ],
        "hasOfferCatalog": {
            "@type": "OfferCatalog",
            "name": f"{spec.name} Services",
            "itemListElement": offers,
        },
    }
    if spec.phone_display:
        data["telephone"] = spec.phone_display
    if spec.is_demo:
        data["description"] = f"{DEMO_NOTICE_PREFIX}{spec.name} is a fictional demo shop."
    return data


def render_booking_page(
    spec: ShopSpec,
    base_url: str,
    wellknown_status: str | None = None,
    booking_feedback: str | None = None,
) -> str:
    """Render mobile-first HTML booking page with inline CSS and schema.org JSON-LD."""
    json_ld_str = json.dumps(build_json_ld(spec, base_url), indent=2, ensure_ascii=False)
    closed_str = _format_closed_days(spec.hours.closed_days)

    badge_html = ""
    if wellknown_status:
        badge_html = (
            f'<span class="badge">Listed on Wellknown · {html.escape(wellknown_status)}</span>'
        )
    else:
        badge_html = '<span class="badge badge-muted">MCP &amp; A2A Ready</span>'

    service_rows: list[str] = []
    option_items: list[str] = []
    for svc in spec.services:
        if svc.variants:
            for var in svc.variants:
                label = f"{svc.name} ({var.name})"
                service_rows.append(
                    f'<li class="svc-item" data-service-id="{html.escape(svc.id)}" '
                    f'data-variant="{html.escape(var.name)}" data-price="{var.price_inr}">'
                    f'<span class="svc-name">{html.escape(label)}</span>'
                    f'<span class="svc-meta">{svc.duration_min} min</span>'
                    f'<span class="svc-price">₹{var.price_inr}</span>'
                    f"</li>"
                )
                val = f"{svc.id}::{var.name}"
                option_items.append(
                    f'<option value="{html.escape(val)}">{html.escape(label)} — ₹{var.price_inr}</option>'
                )
        elif svc.price_inr is not None:
            service_rows.append(
                f'<li class="svc-item" data-service-id="{html.escape(svc.id)}" '
                f'data-variant="" data-price="{svc.price_inr}">'
                f'<span class="svc-name">{html.escape(svc.name)}</span>'
                f'<span class="svc-meta">{svc.duration_min} min</span>'
                f'<span class="svc-price">₹{svc.price_inr}</span>'
                f"</li>"
            )
            option_items.append(
                f'<option value="{html.escape(svc.id)}">{html.escape(svc.name)} — ₹{svc.price_inr}</option>'
            )

    feedback_html = ""
    if booking_feedback:
        feedback_html = f'<div class="alert">{html.escape(booking_feedback)}</div>'

    demo_banner_html = ""
    if spec.is_demo:
        demo_banner_html = (
            '<div class="demo-banner" role="note">'
            "<strong>DEMO</strong> — Fictional shop built with Signboard for the Agent Stack 48 "
            "hackathon. Not a real salon; bookings are demonstration holds only."
            "</div>"
        )

    loc = ", ".join(p for p in [spec.area, spec.city] if p)
    mcp_url = f"{base_url}/s/{spec.slug}/mcp"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{html.escape(spec.name)} — Book Online</title>
  <link rel="icon" type="image/svg+xml" href="/favicon.svg" />
  <script type="application/ld+json">
{json_ld_str}
  </script>
  <style>
    :root {{
      --bg: #faf7f2;
      --card: #ffffff;
      --ink: #1f1a17;
      --muted: #6b625b;
      --accent: #7a1c2a;
      --accent-soft: #f5e8ea;
      --border: #e7dfd5;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      background: var(--bg);
      color: var(--ink);
      line-height: 1.5;
    }}
    .wrap {{ max-width: 680px; margin: 0 auto; padding: 16px; }}
    header {{
      background: var(--accent);
      color: #fff8ee;
      padding: 20px;
      border-radius: 14px;
      margin-bottom: 16px;
    }}
    h1 {{ margin: 0 0 6px; font-size: 1.5rem; }}
    .sub {{ margin: 0; font-size: 0.95rem; opacity: 0.92; }}
    .badge {{
      display: inline-block;
      margin-top: 10px;
      padding: 4px 10px;
      border-radius: 999px;
      font-size: 0.8rem;
      font-weight: 600;
      background: #fff3d1;
      color: #5c1922;
    }}
    .badge-muted {{ background: rgba(255,255,255,0.18); color: #fff; }}
    .card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 16px;
      margin-bottom: 16px;
    }}
    h2 {{ margin: 0 0 12px; font-size: 1.1rem; color: var(--accent); }}
    .svc-list {{ list-style: none; padding: 0; margin: 0; }}
    .svc-item {{
      display: flex;
      align-items: center;
      gap: 10px;
      padding: 10px 0;
      border-bottom: 1px solid var(--border);
    }}
    .svc-item:last-child {{ border-bottom: none; }}
    .svc-name {{ flex: 1; font-weight: 500; }}
    .svc-meta {{ font-size: 0.85rem; color: var(--muted); }}
    .svc-price {{ font-weight: 700; color: var(--accent); }}
    label {{ display: block; font-size: 0.9rem; font-weight: 600; margin: 10px 0 4px; }}
    input, select, textarea {{
      width: 100%;
      padding: 10px;
      border: 1px solid var(--border);
      border-radius: 8px;
      font: inherit;
    }}
    button {{
      margin-top: 14px;
      width: 100%;
      padding: 12px;
      background: var(--accent);
      color: #fff;
      border: none;
      border-radius: 10px;
      font-size: 1rem;
      font-weight: 600;
      cursor: pointer;
    }}
    .alert {{
      background: var(--accent-soft);
      border: 1px solid var(--accent);
      color: var(--accent);
      padding: 12px;
      border-radius: 10px;
      margin-bottom: 16px;
      font-weight: 500;
    }}
    .demo-banner {{
      background: #fff3cd;
      border: 2px solid #d97706;
      color: #78350f;
      padding: 12px 14px;
      border-radius: 12px;
      margin-bottom: 14px;
      font-size: 0.92rem;
    }}
    .footer-links {{ font-size: 0.82rem; color: var(--muted); text-align: center; }}
    .footer-links a {{ color: var(--accent); }}
  </style>
</head>
<body>
  <div class="wrap">
    {demo_banner_html}
    <header>
      <h1>{html.escape(spec.name)}</h1>
      <p class="sub">{html.escape(loc)} · Open {html.escape(spec.hours.open)}–{html.escape(spec.hours.close)} · Closed: {html.escape(closed_str)}</p>
      {badge_html}
    </header>

    {feedback_html}

    <section class="card">
      <h2>Services &amp; Rates</h2>
      <ul class="svc-list">
        {"".join(service_rows)}
      </ul>
    </section>

    <section class="card">
      <h2>Request a Booking</h2>
      <form method="post" action="/s/{html.escape(spec.slug)}/book">
        <label for="service_choice">Service</label>
        <select id="service_choice" name="service_choice" required>
          {"".join(option_items)}
        </select>

        <label for="start">Preferred Date &amp; Time (IST)</label>
        <input id="start" name="start" type="datetime-local" required />

        <label for="customer_name">Your Name</label>
        <input id="customer_name" name="customer_name" type="text" required placeholder="e.g. Rohan" />

        <label for="note">Notes (optional)</label>
        <textarea id="note" name="note" rows="2" placeholder="Any preference..."></textarea>

        <button type="submit">Request Booking</button>
      </form>
    </section>

    <p class="footer-links">
      For AI assistants: <a href="/s/{html.escape(spec.slug)}/llms.txt">llms.txt</a> ·
      <a href="/s/{html.escape(spec.slug)}/.well-known/agent-card.json">agent-card.json</a> ·
      MCP endpoint: <code>{html.escape(mcp_url)}</code>
    </p>
  </div>
</body>
</html>
"""


def render_llms_txt(spec: ShopSpec, base_url: str) -> str:
    """Render plain-text llms.txt facts for AI assistants."""
    closed_str = _format_closed_days(spec.hours.closed_days)
    loc = ", ".join(p for p in [spec.area, spec.city] if p)
    lines = [
        f"# {spec.name}",
    ]
    if spec.is_demo:
        lines.append(
            f"Note: {DEMO_NOTICE_PREFIX}not a real business; bookings are demonstration holds only."
        )
    lines.extend(
        [
            f"Location: {loc}" if loc else f"Shop: {spec.name}",
            f"Hours: {spec.hours.open} to {spec.hours.close} IST",
            f"Closed: {closed_str}",
            f"Chairs: {spec.chairs}",
            f"Currency: {spec.currency}",
            "",
            "## Services",
        ]
    )
    for svc in spec.services:
        if svc.variants:
            for var in svc.variants:
                lines.append(
                    f"- {svc.name} ({var.name}) [id={svc.id}, variant={var.name}]: ₹{var.price_inr} ({svc.duration_min} min)"
                )
        elif svc.price_inr is not None:
            lines.append(
                f"- {svc.name} [id={svc.id}]: ₹{svc.price_inr} ({svc.duration_min} min)"
            )

    if spec.owner_rules_text:
        lines.extend(["", "## Rules", spec.owner_rules_text])

    lines.extend(
        [
            "",
            "## How to Book",
            f"- Web page: {base_url}/s/{spec.slug}",
            f"- MCP Server (JSON-RPC POST): {base_url}/s/{spec.slug}/mcp",
            f"- A2A Agent Card: {base_url}/s/{spec.slug}/.well-known/agent-card.json",
            "- Bookings are created as pending_owner_approval until the shop owner confirms.",
        ]
    )
    return "\n".join(lines) + "\n"


def build_shop_agent_card(spec: ShopSpec, base_url: str) -> dict[str, Any]:
    """Build A2A AgentCard JSON matching Wellknown's current schema."""
    loc = ", ".join(p for p in [spec.area, spec.city] if p)
    sample_service = spec.services[0].name if spec.services else "Haircut"
    base_desc = (
        f"Booking and live pricing agent for {spec.name}"
        + (f" in {loc}" if loc else "")
        + f". Open {spec.hours.open}-{spec.hours.close} IST."
    )
    description = f"{DEMO_NOTICE_PREFIX}{base_desc}" if spec.is_demo else base_desc
    return {
        "name": spec.name,
        "description": description,
        "url": f"{base_url}/s/{spec.slug}",
        "version": f"0.1.{spec.spec_version}",
        "protocolVersion": "0.3.0",
        "documentationUrl": f"{base_url}/s/{spec.slug}/llms.txt",
        "provider": {
            "organization": spec.name,
            "url": f"{base_url}/s/{spec.slug}",
        },
        "capabilities": {
            "streaming": False,
            "pushNotifications": False,
            "stateTransitionHistory": False,
        },
        "defaultInputModes": ["text/plain", "application/json"],
        "defaultOutputModes": ["application/json", "text/plain"],
        "skills": [
            {
                "id": "list_services",
                "name": "List salon services and prices",
                "description": f"View services, variants, durations, and INR rates at {spec.name}.",
                "tags": ["salon", "pricing", "services", spec.slug],
                "examples": [f"What services does {spec.name} offer?"],
            },
            {
                "id": "get_price",
                "name": "Get dynamic service quote",
                "description": "Compute exact INR price for a service, variant, and time slot.",
                "tags": ["quote", "pricing", "inr"],
                "examples": [f"How much is {sample_service} tomorrow at 6 PM?"],
            },
            {
                "id": "check_slots",
                "name": "Check available appointment slots",
                "description": "List open booking times on a given date based on shop hours and chair capacity.",
                "tags": ["availability", "slots", "booking"],
                "examples": [f"What slots are free at {spec.name} tomorrow?"],
            },
            {
                "id": "request_booking",
                "name": "Request a salon appointment",
                "description": "Place a chair hold and request owner confirmation for a booking.",
                "tags": ["booking", "appointment", "reservation"],
                "examples": [f"Book {sample_service} tomorrow at 6 PM for Rohan."],
            },
        ],
        "additionalInterfaces": [
            {"transport": "mcp", "url": f"{base_url}/s/{spec.slug}/mcp"},
            {"transport": "http+json", "url": f"{base_url}/s/{spec.slug}"},
        ],
    }


def build_directory_agent_card(specs: list[ShopSpec], base_url: str) -> dict[str, Any]:
    """Build root A2A directory card listing all registered shops."""
    skills: list[dict[str, Any]] = []
    for spec in specs:
        loc = ", ".join(p for p in [spec.area, spec.city] if p)
        skill_desc = f"Services & bookings for {spec.name}" + (f" ({loc})" if loc else "")
        if spec.is_demo:
            skill_desc = f"{DEMO_NOTICE_PREFIX}{skill_desc}"
        skills.append(
            {
                "id": f"shop-{spec.slug}",
                "name": spec.name,
                "description": skill_desc,
                "tags": ["salon", "mcp", spec.slug, spec.city.lower()],
                "examples": [f"Check prices at {spec.name}"],
            }
        )
    if not skills:
        skills.append(
            {
                "id": "directory",
                "name": "Signboard Shop Directory",
                "description": "Directory of local shops onboarded on Signboard.",
                "tags": ["directory", "local-business", "mcp"],
                "examples": ["List available shops"],
            }
        )

    return {
        "name": "Signboard Local Business Directory",
        "description": "Multi-tenant MCP & A2A runtime for local service shops.",
        "url": base_url,
        "version": "0.1.0",
        "protocolVersion": "0.3.0",
        "capabilities": {
            "streaming": False,
            "pushNotifications": False,
            "stateTransitionHistory": False,
        },
        "defaultInputModes": ["text/plain", "application/json"],
        "defaultOutputModes": ["application/json", "text/plain"],
        "skills": skills,
        "shops": [
            {
                "slug": s.slug,
                "name": s.name,
                "is_demo": s.is_demo,
                "url": f"{base_url}/s/{s.slug}",
                "mcp_url": f"{base_url}/s/{s.slug}/mcp",
                "agent_card_url": f"{base_url}/s/{s.slug}/.well-known/agent-card.json",
            }
            for s in specs
        ],
    }
