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
    *,
    feedback_is_error: bool | None = None,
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

    categories: list[str] = []
    service_rows: list[str] = []
    option_items: list[str] = []
    for svc in spec.services:
        cat = (svc.category or "Services").strip() or "Services"
        if cat not in categories:
            categories.append(cat)
        if svc.variants:
            for var in svc.variants:
                label = f"{svc.name} ({var.name})"
                val = f"{svc.id}::{var.name}"
                service_rows.append(
                    f'<li class="svc-item" data-service-id="{html.escape(svc.id)}" '
                    f'data-variant="{html.escape(var.name)}" data-price="{var.price_inr}" '
                    f'data-category="{html.escape(cat)}" data-choice="{html.escape(val)}" '
                    f'tabindex="0" role="button" aria-label="Select {html.escape(label)} ₹{var.price_inr}">'
                    f'<div class="svc-main">'
                    f'<span class="svc-name">{html.escape(label)}</span>'
                    f'<span class="svc-cat-tag">{html.escape(cat)}</span>'
                    f'</div>'
                    f'<span class="svc-meta">{svc.duration_min} min</span>'
                    f'<span class="svc-price">₹{var.price_inr}</span>'
                    f"</li>"
                )
                option_items.append(
                    f'<option value="{html.escape(val)}">{html.escape(label)} — ₹{var.price_inr}</option>'
                )
        elif svc.price_inr is not None:
            service_rows.append(
                f'<li class="svc-item" data-service-id="{html.escape(svc.id)}" '
                f'data-variant="" data-price="{svc.price_inr}" '
                f'data-category="{html.escape(cat)}" data-choice="{html.escape(svc.id)}" '
                f'tabindex="0" role="button" aria-label="Select {html.escape(svc.name)} ₹{svc.price_inr}">'
                f'<div class="svc-main">'
                f'<span class="svc-name">{html.escape(svc.name)}</span>'
                f'<span class="svc-cat-tag">{html.escape(cat)}</span>'
                f'</div>'
                f'<span class="svc-meta">{svc.duration_min} min</span>'
                f'<span class="svc-price">₹{svc.price_inr}</span>'
                f"</li>"
            )
            option_items.append(
                f'<option value="{html.escape(svc.id)}">{html.escape(svc.name)} — ₹{svc.price_inr}</option>'
            )

    cat_pills = ['<button type="button" class="cat-pill active" data-cat="all">All</button>']
    for cat in categories:
        cat_pills.append(
            f'<button type="button" class="cat-pill" data-cat="{html.escape(cat)}">{html.escape(cat.title())}</button>'
        )

    feedback_html = ""
    if booking_feedback:
        inferred_err = feedback_is_error if feedback_is_error is not None else (
            not booking_feedback.startswith("Booking request ")
        )
        cls = "alert alert-error" if inferred_err else "alert alert-success"
        icon = (
            '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"></circle><line x1="12" y1="8" x2="12" y2="12"></line><line x1="12" y1="16" x2="12.01" y2="16"></line></svg>'
            if inferred_err
            else '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"></path><polyline points="22 4 12 14.01 9 11.01"></polyline></svg>'
        )
        feedback_html = f'<div class="{cls}" role="status">{icon}<span>{html.escape(booking_feedback)}</span></div>'

    demo_banner_html = ""
    if spec.is_demo:
        demo_banner_html = (
            '<div class="demo-banner" role="note">'
            '<span class="demo-pill">DEMO</span>'
            "<span><strong>Fictional shop</strong> built with Signboard for the Agent Stack 48 "
            "hackathon. Not a real salon; bookings are demonstration holds only.</span>"
            "</div>"
        )

    loc = ", ".join(p for p in [spec.area, spec.city] if p)
    mcp_url = f"{base_url}/s/{spec.slug}/mcp"
    closed_days_json = json.dumps(spec.hours.closed_days)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{html.escape(spec.name)} — Book Online</title>
  <link rel="icon" type="image/svg+xml" href="/favicon.svg" />
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;500&family=Playfair+Display:wght@600;700&family=Plus+Jakarta+Sans:wght@400;500;600;700&display=swap" rel="stylesheet" />
  <script type="application/ld+json">
{json_ld_str}
  </script>
  <style>
    :root {{
      --sb-red: #8B1E22;
      --sb-red-dark: #5E1215;
      --sb-red-soft: #F9EBEA;
      --sb-cream: #F5EBDD;
      --sb-cream-light: #FCF6EC;
      --sb-white: #FFFFFF;
      --sb-brass: #B8925A;
      --sb-brass-light: #D9B77E;
      --sb-brass-soft: #F4E7CE;
      --sb-dark: #1F1410;
      --sb-muted: #5A4338;
      --sb-border: #DFCBB0;
      --sb-ok: #1E663A;
      --sb-ok-bg: #E7F5EC;
      --sb-err: #9B1C1F;
      --sb-err-bg: #FDECEC;
      --font-display: "Playfair Display", Georgia, "Times New Roman", serif;
      --font-sans: "Plus Jakarta Sans", system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
      --font-mono: "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, monospace;
    }}
    *, *::before, *::after {{ box-sizing: border-box; }}
    html, body {{
      max-width: 100%;
      overflow-x: clip;
    }}
    body {{
      margin: 0;
      font-family: var(--font-sans);
      font-size: 15px;
      background: var(--sb-cream);
      color: var(--sb-dark);
      line-height: 1.5;
      -webkit-font-smoothing: antialiased;
    }}
    :focus-visible {{
      outline: 2px solid var(--sb-brass);
      outline-offset: 2px;
    }}
    .wrap {{
      width: 100%;
      max-width: 1100px;
      margin: 0 auto;
      padding: 18px 18px 36px;
    }}
    .demo-banner {{
      max-width: 100%;
      background: var(--sb-brass-soft);
      border: 1.5px solid var(--sb-brass);
      color: #4A310B;
      padding: 10px 14px;
      border-radius: 12px;
      margin-bottom: 14px;
      font-size: 0.88rem;
      display: flex;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
    }}
    .demo-banner > span {{
      min-width: 0;
      max-width: 100%;
      overflow-wrap: anywhere;
    }}
    .demo-pill {{
      display: inline-block;
      background: var(--sb-red);
      color: var(--sb-cream-light);
      font-size: 0.72rem;
      font-weight: 700;
      letter-spacing: 0.05em;
      padding: 2px 7px;
      border-radius: 4px;
    }}

    header {{
      max-width: 100%;
      background: linear-gradient(180deg, var(--sb-red) 0%, var(--sb-red-dark) 100%);
      color: var(--sb-cream-light);
      padding: 24px 24px 20px;
      border-radius: 16px;
      border-bottom: 4px solid var(--sb-brass);
      margin-bottom: 18px;
      box-shadow: 0 8px 24px rgba(31, 20, 16, 0.12);
    }}
    .header-top {{
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 14px;
      flex-wrap: wrap;
    }}
    .header-top > div {{
      min-width: 0;
      max-width: 100%;
    }}
    .shop-eyebrow {{
      font-size: 0.78rem;
      font-weight: 600;
      color: var(--sb-brass-light);
      letter-spacing: 0.04em;
      text-transform: uppercase;
      margin-bottom: 4px;
    }}
    h1 {{
      margin: 0 0 8px;
      font-family: var(--font-display);
      font-size: clamp(1.55rem, 3vw, 2.15rem);
      font-weight: 700;
      line-height: 1.15;
      color: var(--sb-cream);
      overflow-wrap: anywhere;
    }}
    .meta-pills {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      margin-top: 8px;
    }}
    .meta-pill {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      max-width: 100%;
      padding: 4px 11px;
      border-radius: 999px;
      background: rgba(31, 20, 16, 0.28);
      border: 1px solid rgba(217, 183, 126, 0.42);
      color: var(--sb-cream-light);
      font-size: 0.82rem;
      font-weight: 500;
      overflow-wrap: anywhere;
    }}
    .badge {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      max-width: 100%;
      padding: 5px 12px;
      border-radius: 999px;
      font-size: 0.8rem;
      font-weight: 700;
      background: var(--sb-cream);
      color: var(--sb-red-dark);
      border: 1px solid var(--sb-brass-light);
      overflow-wrap: anywhere;
    }}
    .badge-muted {{
      background: rgba(245, 235, 221, 0.16);
      color: var(--sb-cream-light);
      border-color: rgba(217, 183, 126, 0.5);
    }}

    .alert {{
      max-width: 100%;
      display: flex;
      align-items: flex-start;
      gap: 10px;
      padding: 13px 16px;
      border-radius: 12px;
      margin-bottom: 18px;
      font-weight: 600;
      font-size: 0.94rem;
    }}
    .alert > span {{ min-width: 0; overflow-wrap: anywhere; }}
    .alert svg {{ flex-shrink: 0; margin-top: 2px; }}
    .alert-success {{
      background: var(--sb-ok-bg);
      border: 1.5px solid #8AD1A6;
      color: var(--sb-ok);
    }}
    .alert-error {{
      background: var(--sb-err-bg);
      border: 1.5px solid #E5A0A2;
      color: var(--sb-err);
    }}

    .shop-layout {{
      display: grid;
      grid-template-columns: minmax(0, 1.2fr) minmax(0, 0.85fr);
      gap: 20px;
      align-items: start;
    }}
    @media (max-width: 860px) {{
      .shop-layout {{ grid-template-columns: minmax(0, 1fr); }}
    }}

    .card {{
      min-width: 0;
      max-width: 100%;
      background: var(--sb-white);
      border: 1px solid var(--sb-border);
      border-radius: 16px;
      padding: 18px;
      box-shadow: 0 2px 10px rgba(31, 20, 16, 0.05);
    }}
    .booking-card-sticky {{
      position: sticky;
      top: 16px;
      background: var(--sb-cream-light);
      border: 1.5px solid var(--sb-brass);
    }}
    @media (max-width: 860px) {{
      .booking-card-sticky {{ position: static; }}
    }}
    .card-head {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
      margin-bottom: 12px;
    }}
    h2 {{
      margin: 0;
      font-family: var(--font-display);
      font-size: 1.25rem;
      color: var(--sb-red-dark);
    }}
    .hint-text {{
      font-size: 0.82rem;
      color: var(--sb-muted);
    }}

    .cat-bar {{
      display: flex;
      gap: 6px;
      flex-wrap: wrap;
      margin-bottom: 12px;
    }}
    .cat-pill {{
      width: auto;
      margin: 0;
      min-height: 36px;
      padding: 5px 12px;
      border-radius: 999px;
      border: 1px solid var(--sb-border);
      background: var(--sb-cream-light);
      color: var(--sb-muted);
      font-size: 0.82rem;
      font-weight: 600;
      cursor: pointer;
    }}
    .cat-pill:hover {{ background: var(--sb-brass-soft); color: var(--sb-dark); }}
    .cat-pill.active {{
      background: var(--sb-red);
      border-color: var(--sb-red);
      color: var(--sb-cream-light);
    }}

    .svc-list {{ list-style: none; padding: 0; margin: 0; display: flex; flex-direction: column; gap: 6px; }}
    .svc-item {{
      display: flex;
      align-items: center;
      gap: 12px;
      padding: 11px 12px;
      border: 1px solid #EFE4D4;
      border-radius: 10px;
      background: var(--sb-white);
      cursor: pointer;
      transition: border-color 140ms ease, background-color 140ms ease;
    }}
    .svc-item:hover {{
      border-color: var(--sb-brass);
      background: var(--sb-cream-light);
    }}
    .svc-item.selected {{
      border-color: var(--sb-red);
      background: var(--sb-red-soft);
    }}
    .svc-item.hidden {{ display: none; }}
    .svc-main {{
      flex: 1;
      min-width: 0;
      display: flex;
      flex-direction: column;
      gap: 2px;
    }}
    .svc-name {{ font-weight: 600; color: var(--sb-dark); overflow-wrap: anywhere; }}
    .svc-cat-tag {{ font-size: 0.75rem; color: var(--sb-muted); text-transform: capitalize; }}
    .svc-meta {{
      font-size: 0.82rem;
      color: var(--sb-muted);
      white-space: nowrap;
      font-variant-numeric: tabular-nums;
    }}
    .svc-price {{
      font-weight: 700;
      font-size: 1rem;
      color: var(--sb-red-dark);
      white-space: nowrap;
      font-variant-numeric: tabular-nums;
    }}

    .selected-summary {{
      max-width: 100%;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      padding: 10px 12px;
      border-radius: 10px;
      background: var(--sb-white);
      border: 1px solid var(--sb-border);
      margin-bottom: 10px;
      font-size: 0.86rem;
    }}
    .selected-summary > span {{ min-width: 0; overflow-wrap: anywhere; }}
    .selected-summary strong {{ color: var(--sb-red-dark); font-variant-numeric: tabular-nums; flex-shrink: 0; }}

    label {{
      display: block;
      font-size: 0.88rem;
      font-weight: 600;
      margin: 12px 0 5px;
      color: var(--sb-dark);
    }}
    input, select, textarea {{
      display: block;
      width: 100%;
      max-width: 100%;
      min-width: 0;
      min-height: 44px;
      padding: 10px 12px;
      border: 1px solid var(--sb-border);
      border-radius: 10px;
      background: var(--sb-white);
      color: var(--sb-dark);
      font: inherit;
      font-size: 16px;
    }}
    select {{
      padding-right: 28px;
      text-overflow: ellipsis;
    }}
    textarea {{ min-height: 70px; resize: vertical; }}
    .preset-row {{
      display: flex;
      gap: 6px;
      flex-wrap: wrap;
      margin-bottom: 8px;
    }}
    .preset-btn {{
      width: auto;
      margin: 0;
      min-height: 36px;
      padding: 5px 10px;
      border-radius: 8px;
      border: 1px solid var(--sb-brass);
      background: var(--sb-white);
      color: var(--sb-red-dark);
      font-size: 0.8rem;
      font-weight: 600;
      cursor: pointer;
    }}
    .preset-btn:hover {{ background: var(--sb-brass-soft); }}

    .submit-btn {{
      margin-top: 16px;
      width: 100%;
      min-height: 48px;
      padding: 12px 16px;
      background: var(--sb-red);
      color: var(--sb-cream-light);
      border: 1px solid var(--sb-red-dark);
      border-radius: 10px;
      font-size: 1rem;
      font-weight: 700;
      cursor: pointer;
      touch-action: manipulation;
    }}
    .submit-btn:hover {{ background: var(--sb-red-dark); }}
    .reassure {{
      margin: 10px 0 0;
      font-size: 0.8rem;
      color: var(--sb-muted);
      text-align: center;
    }}

    .footer-card {{
      max-width: 100%;
      margin-top: 20px;
      background: var(--sb-cream-light);
      border: 1px solid var(--sb-border);
      border-radius: 14px;
      padding: 14px 16px;
      font-size: 0.84rem;
      color: var(--sb-muted);
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      flex-wrap: wrap;
    }}
    .footer-card > div {{
      min-width: 0;
      max-width: 100%;
      overflow-wrap: anywhere;
    }}
    .footer-card a {{ color: var(--sb-red-dark); font-weight: 600; }}
    .footer-card code {{
      font-family: var(--font-mono);
      background: #EFE3CE;
      color: var(--sb-dark);
      padding: 2px 6px;
      border-radius: 5px;
      overflow-wrap: anywhere;
    }}
    .copy-mcp-btn {{
      width: auto;
      margin: 0;
      min-height: 32px;
      padding: 4px 10px;
      border-radius: 6px;
      border: 1px solid var(--sb-brass);
      background: var(--sb-white);
      color: var(--sb-red-dark);
      font-size: 0.78rem;
      font-weight: 600;
      cursor: pointer;
    }}
    .copy-mcp-btn:hover {{ background: var(--sb-brass-soft); }}

    @media (max-width: 640px) {{
      .wrap {{ padding: 12px 12px 28px; }}
      header {{ padding: 18px 16px; border-radius: 14px; }}
      .card {{ padding: 14px; border-radius: 14px; }}
      .cat-pill {{ min-height: 40px; }}
      .preset-btn {{ min-height: 40px; }}
    }}
  </style>
</head>
<body>
  <div class="wrap">
    {demo_banner_html}
    <header>
      <div class="header-top">
        <div>
          <div class="shop-eyebrow">Signboard Verified Booking Page</div>
          <h1>{html.escape(spec.name)}</h1>
        </div>
        {badge_html}
      </div>
      <div class="meta-pills">
        <span class="meta-pill">{html.escape(loc)}</span>
        <span class="meta-pill">Open {html.escape(spec.hours.open)}–{html.escape(spec.hours.close)} IST</span>
        <span class="meta-pill">Closed: {html.escape(closed_str)}</span>
        <span class="meta-pill">{spec.chairs} chair{"s" if spec.chairs != 1 else ""}</span>
      </div>
    </header>

    {feedback_html}

    <main class="shop-layout">
      <section class="card" aria-labelledby="services-heading">
        <div class="card-head">
          <h2 id="services-heading">Services &amp; Rates</h2>
          <span class="hint-text">Tap a service to select</span>
        </div>
        <div class="cat-bar" role="group" aria-label="Filter services by category">
          {"".join(cat_pills)}
        </div>
        <ul class="svc-list" id="svc-list">
          {"".join(service_rows)}
        </ul>
      </section>

      <section class="card booking-card-sticky" aria-labelledby="booking-heading">
        <div class="card-head">
          <h2 id="booking-heading">Request a Booking</h2>
        </div>
        <div class="selected-summary" id="selected-summary">
          <span id="summary-name">Selected service</span>
          <strong id="summary-price">₹—</strong>
        </div>
        <form method="post" action="/s/{html.escape(spec.slug)}/book">
          <label for="service_choice">Service</label>
          <select id="service_choice" name="service_choice" required>
            {"".join(option_items)}
          </select>

          <label for="start">Preferred Date &amp; Time (IST)</label>
          <div class="preset-row" aria-label="Quick open time slots">
            <button type="button" class="preset-btn" data-hour="11">Next open 11:00 AM</button>
            <button type="button" class="preset-btn" data-hour="18">Next open 6:00 PM</button>
          </div>
          <input id="start" name="start" type="datetime-local" required />

          <label for="customer_name">Your Name</label>
          <input id="customer_name" name="customer_name" type="text" required placeholder="e.g. Rohan" />

          <label for="note">Notes (optional)</label>
          <textarea id="note" name="note" rows="2" placeholder="Any preference..."></textarea>

          <button type="submit" class="submit-btn">Request Booking</button>
          <p class="reassure">Requests create a temporary chair hold pending shop owner confirmation.</p>
        </form>
      </section>
    </main>

    <footer class="footer-card">
      <div>
        For AI assistants: <a href="/s/{html.escape(spec.slug)}/llms.txt">llms.txt</a> ·
        <a href="/s/{html.escape(spec.slug)}/.well-known/agent-card.json">agent-card.json</a> ·
        MCP endpoint: <code id="mcp-url-code">{html.escape(mcp_url)}</code>
      </div>
      <button type="button" class="copy-mcp-btn" id="copy-mcp-btn">Copy MCP URL</button>
    </footer>
  </div>

  <script>
    (function() {{
      const closedDays = {closed_days_json};
      const selectEl = document.getElementById('service_choice');
      const startInput = document.getElementById('start');
      const summaryName = document.getElementById('summary-name');
      const summaryPrice = document.getElementById('summary-price');
      const items = Array.from(document.querySelectorAll('.svc-item'));

      function syncSelectedUI() {{
        const val = selectEl.value;
        let matched = null;
        items.forEach(li => {{
          const isMatch = li.dataset.choice === val;
          li.classList.toggle('selected', isMatch);
          if (isMatch) matched = li;
        }});
        if (matched) {{
          summaryName.textContent = matched.querySelector('.svc-name').textContent;
          summaryPrice.textContent = '₹' + matched.dataset.price;
        }}
      }}

      items.forEach(li => {{
        const pick = () => {{
          selectEl.value = li.dataset.choice;
          syncSelectedUI();
          if (window.innerWidth <= 860) {{
            document.getElementById('booking-heading').scrollIntoView({{ behavior: 'smooth', block: 'start' }});
          }}
        }};
        li.addEventListener('click', pick);
        li.addEventListener('keydown', (e) => {{
          if (e.key === 'Enter' || e.key === ' ') {{
            e.preventDefault();
            pick();
          }}
        }});
      }});
      selectEl.addEventListener('change', syncSelectedUI);
      syncSelectedUI();

      document.querySelectorAll('.cat-pill').forEach(btn => {{
        btn.addEventListener('click', () => {{
          const cat = btn.dataset.cat;
          document.querySelectorAll('.cat-pill').forEach(b => b.classList.toggle('active', b === btn));
          items.forEach(li => {{
            li.classList.toggle('hidden', cat !== 'all' && li.dataset.category !== cat);
          }});
        }});
      }});

      function nextOpenDateTime(hour) {{
        const now = new Date();
        for (let offset = 1; offset <= 14; offset++) {{
          const d = new Date(now.getTime() + offset * 86400000);
          // Python weekday(): Mon=0..Sun=6; JS getDay(): Sun=0, Mon=1..Sat=6
          const pyDay = (d.getDay() + 6) % 7;
          if (!closedDays.includes(pyDay)) {{
            const yyyy = d.getFullYear();
            const mm = String(d.getMonth() + 1).padStart(2, '0');
            const dd = String(d.getDate()).padStart(2, '0');
            const hh = String(hour).padStart(2, '0');
            return `${{yyyy}}-${{mm}}-${{dd}}T${{hh}}:00`;
          }}
        }}
        return '';
      }}

      if (!startInput.value) {{
        startInput.value = nextOpenDateTime(18);
      }}
      document.querySelectorAll('.preset-btn').forEach(btn => {{
        btn.addEventListener('click', () => {{
          const h = parseInt(btn.dataset.hour || '18', 10);
          startInput.value = nextOpenDateTime(h);
        }});
      }});

      const copyBtn = document.getElementById('copy-mcp-btn');
      if (copyBtn) {{
        copyBtn.addEventListener('click', async () => {{
          const txt = document.getElementById('mcp-url-code').textContent;
          try {{
            await navigator.clipboard.writeText(txt);
            copyBtn.textContent = 'Copied ✓';
            setTimeout(() => {{ copyBtn.textContent = 'Copy MCP URL'; }}, 2000);
          }} catch (_) {{}}
        }});
      }}
    }})();
  </script>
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
