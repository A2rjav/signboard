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
    if spec.approved_by_owner_on:
        data["dateModified"] = spec.approved_by_owner_on
    extra_props: list[dict[str, Any]] = []
    summary = spec.checked_summary()
    if summary:
        extra_props.append({"@type": "PropertyValue", "name": "signboardReadback", "value": summary})
    if spec.approved_by_owner_on:
        extra_props.append({"@type": "PropertyValue", "name": "approvedByOwnerOn", "value": spec.approved_by_owner_on})
    extra_props.append({"@type": "PropertyValue", "name": "ownerTrustLabel", "value": spec.display_trust_label()})
    if extra_props:
        data["additionalProperty"] = extra_props
    if spec.is_demo:
        data["description"] = f"{DEMO_NOTICE_PREFIX}{spec.name} is a fictional demo shop ({spec.display_trust_label()})."
    elif summary:
        data["description"] = f"{spec.name} — {summary}."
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

    summary_text = spec.checked_summary()
    trust_label = spec.display_trust_label()
    if wellknown_status:
        badge_html = (
            f'<span class="badge">{html.escape(trust_label)}</span>'
            f'<span class="badge badge-muted">Listed on Wellknown ({html.escape(wellknown_status)})</span>'
        )
    else:
        badge_html = f'<span class="badge">{html.escape(summary_text or trust_label)}</span>'
        if summary_text and trust_label not in summary_text:
            badge_html += f' <span class="badge badge-muted">{html.escape(trust_label)}</span>'

    categories: list[str] = []
    grouped_rows: dict[str, list[str]] = {}
    option_items: list[str] = []
    for svc in spec.services:
        cat = (svc.category or "Services").strip() or "Services"
        if cat not in categories:
            categories.append(cat)
            grouped_rows[cat] = []
        if svc.variants:
            for var in svc.variants:
                label = f"{svc.name} ({var.name})"
                val = f"{svc.id}::{var.name}"
                grouped_rows[cat].append(
                    f'<li class="svc-item" data-service-id="{html.escape(svc.id)}" '
                    f'data-variant="{html.escape(var.name)}" data-price="{var.price_inr}" '
                    f'data-category="{html.escape(cat)}" data-choice="{html.escape(val)}" '
                    f'tabindex="0" role="button" aria-label="Select {html.escape(label)} ₹{var.price_inr}">'
                    f'<span class="svc-main">'
                    f'<span class="svc-name">{html.escape(label)}</span>'
                    f'<span class="svc-meta">{svc.duration_min} min</span>'
                    f"</span>"
                    f'<span class="svc-leader" aria-hidden="true"></span>'
                    f'<span class="svc-price">₹{var.price_inr}</span>'
                    f"</li>"
                )
                option_items.append(
                    f'<option value="{html.escape(val)}">{html.escape(label)} — ₹{var.price_inr}</option>'
                )
        elif svc.price_inr is not None:
            grouped_rows[cat].append(
                f'<li class="svc-item" data-service-id="{html.escape(svc.id)}" '
                f'data-variant="" data-price="{svc.price_inr}" '
                f'data-category="{html.escape(cat)}" data-choice="{html.escape(svc.id)}" '
                f'tabindex="0" role="button" aria-label="Select {html.escape(svc.name)} ₹{svc.price_inr}">'
                f'<span class="svc-main">'
                f'<span class="svc-name">{html.escape(svc.name)}</span>'
                f'<span class="svc-meta">{svc.duration_min} min</span>'
                f"</span>"
                f'<span class="svc-leader" aria-hidden="true"></span>'
                f'<span class="svc-price">₹{svc.price_inr}</span>'
                f"</li>"
            )
            option_items.append(
                f'<option value="{html.escape(svc.id)}">{html.escape(svc.name)} — ₹{svc.price_inr}</option>'
            )

    category_sections: list[str] = []
    for idx, cat in enumerate(categories):
        rows_html = "".join(grouped_rows.get(cat) or [])
        if not rows_html:
            continue
        list_id_attr = ' id="svc-list"' if idx == 0 else ""
        category_sections.append(
            f'<div class="svc-category" data-category-group="{html.escape(cat)}">'
            f'<h3 class="cat-heading"><span class="cat-tick" aria-hidden="true"></span>{html.escape(cat)}</h3>'
            f'<ul class="svc-list"{list_id_attr}>{rows_html}</ul>'
            f"</div>"
        )

    cat_pills = ['<button type="button" class="cat-pill active" data-cat="all">All</button>']
    for cat in categories:
        cat_pills.append(
            f'<button type="button" class="cat-pill" data-cat="{html.escape(cat)}">{html.escape(cat)}</button>'
        )

    feedback_html = ""
    has_booking_success = False
    if booking_feedback:
        inferred_err = feedback_is_error if feedback_is_error is not None else (
            not booking_feedback.startswith("Booking request ")
        )
        has_booking_success = not inferred_err
        cls = "alert alert-error" if inferred_err else "alert alert-success"
        icon = (
            '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"></circle><line x1="12" y1="8" x2="12" y2="12"></line><line x1="12" y1="16" x2="12.01" y2="16"></line></svg>'
            if inferred_err
            else '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"></path><polyline points="22 4 12 14.01 9 11.01"></polyline></svg>'
        )
        feedback_html = f'<div class="{cls}" role="status">{icon}<span>{html.escape(booking_feedback)}</span></div>'

    demo_banner_html = ""
    if spec.is_demo:
        demo_banner_html = (
            '<div class="demo-banner" role="note">'
            '<div class="demo-inner">'
            '<span class="demo-pill">DEMO</span>'
            "<span>Fictional shop built with Signboard for the Agent Stack 48 "
            "hackathon. Not a real salon; bookings are demonstration holds only.</span>"
            "</div>"
            "</div>"
        )

    loc = ", ".join(p for p in [spec.area, spec.city] if p)
    llms_url = f"{base_url}/s/{spec.slug}/llms.txt"
    card_url = f"{base_url}/s/{spec.slug}/.well-known/agent-card.json"
    mcp_url = f"{base_url}/s/{spec.slug}/mcp"
    closed_days_json = json.dumps(spec.hours.closed_days)
    booking_card_cls = "booking-card-sticky has-success" if has_booking_success else "booking-card-sticky"

    facts_items = []
    if loc:
        facts_items.append(f'<span class="fact-item">{html.escape(loc)}</span>')
    facts_items.append(
        f'<span class="fact-item">Open {html.escape(spec.hours.open)}–{html.escape(spec.hours.close)} IST</span>'
    )
    facts_items.append(f'<span class="fact-item">Closed {html.escape(closed_str)}</span>')
    facts_items.append(
        f'<span class="fact-item">{spec.chairs} chair{"s" if spec.chairs != 1 else ""}</span>'
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{html.escape(spec.name)} — Book Online</title>
  <link rel="icon" type="image/svg+xml" href="/favicon.svg" />
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Hind:wght@400;500;600&family=Rozha+One&display=swap" rel="stylesheet" />
  <script type="application/ld+json">
{json_ld_str}
  </script>
  <style>
    :root {{
      --paper: #FFF8EE;
      --surface: #FFFFFF;
      --soft: #FCEBD2;
      --ink: #261711;
      --body: #4A3529;
      --muted: #6E5847;
      --line: #EED9BE;
      --line-strong: #D8B892;
      --fascia: #3A2318;
      --fascia-2: #2B1912;
      --fascia-ink: #F5B316;
      --fascia-facts: #FCEFE3;
      --vermilion: #C2410C;
      --vermilion-hover: #9A3412;
      --saffron: #F5A511;
      --success: #24663F;
      --success-bg: #E3F3E8;
      --danger: #B42318;
      --danger-bg: #FDE7E4;
      --footer: #2B1912;
      --footer-text: #FCEFE3;
      --footer-muted: #CDB3A1;
      --footer-link: #FFD27A;
      --font-display: "Rozha One", Georgia, serif;
      --font-sans: "Hind", system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
      --font-mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      --ease-out: cubic-bezier(.22,1,.36,1);
    }}
    *, *::before, *::after {{ box-sizing: border-box; }}
    html {{ scroll-behavior: smooth; }}
    body {{
      margin: 0;
      font-family: var(--font-sans);
      font-size: 16px;
      background: var(--paper);
      color: var(--body);
      line-height: 1.6;
      -webkit-font-smoothing: antialiased;
    }}
    :focus-visible {{
      outline: 2px solid var(--vermilion);
      outline-offset: 2px;
    }}
    .container {{
      width: 100%;
      max-width: 1160px;
      margin: 0 auto;
      padding: 0 24px;
    }}

    /* 1. Slim Demo Strip */
    .demo-banner {{
      background: var(--soft);
      border-bottom: 1px solid var(--line);
      color: var(--ink);
      font-size: 14px;
      line-height: 1.45;
    }}
    .demo-inner {{
      max-width: 1160px;
      margin: 0 auto;
      padding: 8px 24px;
      display: flex;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
    }}
    .demo-inner > span {{
      min-width: 0;
      overflow-wrap: anywhere;
    }}
    .demo-pill {{
      display: inline-block;
      background: var(--saffron);
      color: var(--ink);
      font-size: 12px;
      font-weight: 600;
      letter-spacing: 0.04em;
      padding: 2px 8px;
      border-radius: 4px;
      flex-shrink: 0;
    }}

    /* 2. Kattha-Brown Painted-Sign Fascia Hero with Saffron Lettering */
    .fascia-hero {{
      position: relative;
      background: linear-gradient(180deg, var(--fascia) 0%, var(--fascia-2) 100%);
      color: var(--fascia-ink);
      min-height: 296px;
      display: flex;
      align-items: center;
      padding: 40px 0;
      border-bottom: 2px solid var(--ink);
    }}
    .fascia-hero::before {{
      content: "";
      position: absolute;
      inset: 10px;
      border: 3px solid rgba(245, 179, 22, 0.45);
      border-radius: 4px;
      pointer-events: none;
    }}
    .fascia-screw {{
      position: absolute;
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: rgba(245, 179, 22, 0.45);
      pointer-events: none;
    }}
    .screw-tl {{ top: 20px; left: 20px; }}
    .screw-tr {{ top: 20px; right: 20px; }}
    .screw-bl {{ bottom: 20px; left: 20px; }}
    .screw-br {{ bottom: 20px; right: 20px; }}
    .fascia-inner {{
      position: relative;
      z-index: 1;
      width: 100%;
    }}
    .fascia-top {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      flex-wrap: wrap;
      margin-bottom: 16px;
    }}
    .badge {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 4px 10px;
      border-radius: 4px;
      font-size: 13px;
      font-weight: 600;
      background: #F5B316;
      color: #261711;
      border: 1px solid #F5B316;
    }}
    .badge::before {{
      content: "";
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: #261711;
      flex-shrink: 0;
    }}
    .badge-muted {{
      background: #F5B316;
      color: #261711;
    }}
    .fascia-title {{
      margin: 0;
      font-family: var(--font-display);
      font-size: 72px;
      font-weight: 400;
      line-height: 1.04;
      color: var(--fascia-ink);
      letter-spacing: -0.01em;
      overflow-wrap: anywhere;
    }}
    .fascia-rule {{
      display: block;
      width: 100%;
      max-width: 320px;
      height: 4px;
      margin: 14px 0 18px;
      background: #E0561B;
      transform-origin: left center;
    }}
    .fascia-facts {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px 0;
      font-size: 16px;
      font-weight: 600;
      color: var(--fascia-facts);
    }}
    .fact-item {{
      display: inline-flex;
      align-items: center;
      padding-right: 14px;
      margin-right: 14px;
      border-right: 1px solid rgba(252, 239, 227, 0.25);
    }}
    .fact-item:last-child {{
      padding-right: 0;
      margin-right: 0;
      border-right: none;
    }}

    @media (prefers-reduced-motion: no-preference) {{
      .fascia-title {{
        animation: fascia-reveal 700ms var(--ease-out) both;
      }}
      .fascia-rule {{
        animation: rule-grow 300ms var(--ease-out) 480ms both;
      }}
      .fascia-facts {{
        animation: facts-fade 280ms var(--ease-out) 660ms both;
      }}
      @keyframes fascia-reveal {{
        from {{ clip-path: inset(0 100% 0 0); }}
        to {{ clip-path: inset(0 0 0 0); }}
      }}
      @keyframes rule-grow {{
        from {{ transform: scaleX(0); }}
        to {{ transform: scaleX(1); }}
      }}
      @keyframes facts-fade {{
        from {{ opacity: 0; transform: translateY(4px); }}
        to {{ opacity: 1; transform: translateY(0); }}
      }}
    }}

    /* Mobile Jump Button */
    .mobile-jump-wrap {{
      display: none;
      margin: 16px 0 0;
    }}
    .mobile-jump-btn {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      width: 100%;
      min-height: 44px;
      padding: 10px 16px;
      border-radius: 8px;
      background: var(--vermilion);
      color: #FFFFFF;
      border: 2px solid var(--ink);
      font-size: 16px;
      font-weight: 600;
      text-decoration: none;
    }}

    /* Feedback Alert */
    .alert-wrap {{
      margin-top: 24px;
    }}
    .alert {{
      display: flex;
      align-items: flex-start;
      gap: 10px;
      padding: 14px 16px;
      border-radius: 12px;
      font-weight: 600;
      font-size: 15px;
      line-height: 1.45;
    }}
    .alert > span {{ min-width: 0; overflow-wrap: anywhere; }}
    .alert svg {{ flex-shrink: 0; margin-top: 2px; }}
    .alert-success {{
      background: var(--success-bg);
      border: 1px solid #8CC9A4;
      color: var(--success);
    }}
    .alert-error {{
      background: var(--danger-bg);
      border: 1px solid #F2B5AF;
      color: var(--danger);
    }}

    /* 3. Main 12-Col Layout (7 ledger / 5 booking card) */
    .shop-layout {{
      display: grid;
      grid-template-columns: repeat(12, minmax(0, 1fr));
      gap: 32px;
      align-items: start;
      padding: 40px 0 56px;
    }}
    .ledger-col {{
      grid-column: span 7;
      min-width: 0;
    }}
    .booking-col {{
      grid-column: span 5;
      min-width: 0;
    }}
    .ledger-head {{
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      gap: 12px;
      flex-wrap: wrap;
      padding-bottom: 12px;
      border-bottom: 1px solid var(--line);
      margin-bottom: 16px;
    }}
    .ledger-head h2 {{
      margin: 0;
      font-family: var(--font-display);
      font-size: 36px;
      font-weight: 400;
      line-height: 1.15;
      color: var(--ink);
    }}
    .hint-text {{
      font-size: 14px;
      color: var(--muted);
    }}

    .cat-bar {{
      display: flex;
      gap: 8px;
      flex-wrap: wrap;
      margin-bottom: 24px;
    }}
    .cat-pill {{
      min-height: 36px;
      padding: 6px 12px;
      border-radius: 8px;
      border: 1px solid var(--line-strong);
      background: var(--surface);
      color: var(--body);
      font-family: var(--font-sans);
      font-size: 14px;
      font-weight: 600;
      cursor: pointer;
      transition: background-color 150ms ease, color 150ms ease, border-color 150ms ease;
    }}
    .cat-pill:hover {{
      background: var(--soft);
      color: var(--ink);
      border-color: var(--ink);
    }}
    .cat-pill.active {{
      background: var(--vermilion);
      border-color: var(--vermilion);
      color: #FFFFFF;
    }}

    /* Rate-Card Ledger */
    .svc-category {{
      margin-bottom: 28px;
    }}
    .svc-category.hidden {{ display: none; }}
    .cat-heading {{
      margin: 0 0 8px;
      font-family: var(--font-display);
      font-size: 24px;
      font-weight: 400;
      line-height: 1.25;
      color: var(--ink);
      display: flex;
      align-items: center;
      gap: 10px;
    }}
    .cat-tick {{
      display: inline-block;
      width: 3px;
      height: 20px;
      background: var(--vermilion);
      border-radius: 2px;
      flex-shrink: 0;
    }}
    .svc-list {{
      list-style: none;
      padding: 0;
      margin: 0;
      border-top: 1px solid var(--line);
    }}
    .svc-item {{
      position: relative;
      display: flex;
      align-items: baseline;
      gap: 12px;
      min-height: 52px;
      padding: 12px 12px 12px 14px;
      border-bottom: 1px solid var(--line);
      cursor: pointer;
      transition: background-color 150ms ease;
    }}
    .svc-item::before {{
      content: "";
      position: absolute;
      left: 0;
      top: 6px;
      bottom: 6px;
      width: 3px;
      background: transparent;
      border-radius: 2px;
      transition: background-color 150ms ease;
    }}
    .svc-item:hover {{
      background: var(--soft);
    }}
    .svc-item:hover .svc-leader {{
      border-bottom-color: var(--saffron);
    }}
    .svc-item.selected {{
      background: var(--soft);
    }}
    .svc-item.selected::before {{
      background: var(--vermilion);
    }}
    .svc-item.hidden {{ display: none; }}
    .svc-main {{
      display: inline-flex;
      align-items: baseline;
      gap: 8px;
      flex-wrap: wrap;
      min-width: 0;
    }}
    .svc-name {{
      font-size: 16px;
      font-weight: 600;
      color: var(--ink);
      overflow-wrap: anywhere;
    }}
    .svc-meta {{
      font-size: 14px;
      color: var(--muted);
      white-space: nowrap;
      font-variant-numeric: tabular-nums;
    }}
    .svc-leader {{
      flex: 1;
      min-width: 24px;
      border-bottom: 2px dotted var(--line);
      align-self: baseline;
      transform: translateY(-3px);
      transition: border-color 150ms ease;
    }}
    .svc-price {{
      font-size: 18px;
      font-weight: 600;
      color: var(--ink);
      white-space: nowrap;
      font-variant-numeric: tabular-nums;
      text-align: right;
    }}

    /* Sticky Booking Card (painted-sign outline + soft-tan block-shadow) */
    .booking-card-sticky {{
      position: sticky;
      top: 24px;
      background: var(--surface);
      border: 2px solid var(--ink);
      border-radius: 12px;
      padding: 24px;
      box-shadow: 6px 6px 0 #E2C49F;
    }}
    .booking-card-sticky.has-success {{
      border-color: var(--success);
      box-shadow: 6px 6px 0 #E2C49F;
    }}
    .booking-card-sticky h2 {{
      margin: 0 0 16px;
      font-family: var(--font-display);
      font-size: 24px;
      font-weight: 400;
      line-height: 1.2;
      color: var(--ink);
    }}
    .selected-summary {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      padding: 12px 14px;
      border-radius: 8px;
      background: var(--soft);
      border: 1px solid var(--line-strong);
      margin-bottom: 14px;
      font-size: 14px;
      color: var(--ink);
    }}
    .selected-summary > span {{ min-width: 0; overflow-wrap: anywhere; font-weight: 500; }}
    .selected-summary strong {{
      color: var(--vermilion-hover);
      font-size: 16px;
      font-weight: 700;
      font-variant-numeric: tabular-nums;
      flex-shrink: 0;
    }}
    label {{
      display: block;
      font-size: 14px;
      font-weight: 600;
      margin: 14px 0 6px;
      color: var(--ink);
    }}
    input, select, textarea {{
      display: block;
      width: 100%;
      min-width: 0;
      min-height: 44px;
      padding: 10px 12px;
      border: 1px solid var(--line-strong);
      border-radius: 8px;
      background: var(--surface);
      color: var(--ink);
      font-family: var(--font-sans);
      font-size: 16px;
      line-height: 1.4;
      transition: border-color 150ms ease, box-shadow 150ms ease;
    }}
    input:focus, select:focus, textarea:focus {{
      outline: none;
      border-color: var(--vermilion);
      box-shadow: 0 0 0 3px rgba(194, 65, 12, 0.18);
    }}
    select {{
      padding-right: 28px;
      text-overflow: ellipsis;
    }}
    textarea {{ min-height: 76px; resize: vertical; }}
    .preset-row {{
      display: flex;
      gap: 8px;
      flex-wrap: wrap;
      margin-bottom: 8px;
    }}
    .preset-btn {{
      min-height: 40px;
      padding: 6px 12px;
      border-radius: 8px;
      border: 1px solid var(--line-strong);
      background: var(--soft);
      color: var(--ink);
      font-family: var(--font-sans);
      font-size: 14px;
      font-weight: 600;
      cursor: pointer;
      transition: background-color 150ms ease, border-color 150ms ease;
    }}
    .preset-btn:hover {{
      background: #F6DCBA;
      border-color: var(--ink);
    }}

    .submit-btn {{
      margin-top: 18px;
      width: 100%;
      min-height: 48px;
      padding: 12px 16px;
      background: var(--vermilion);
      color: #FFFFFF;
      border: 2px solid var(--ink);
      border-radius: 8px;
      font-family: var(--font-sans);
      font-size: 16px;
      font-weight: 600;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 8px;
      touch-action: manipulation;
      transition: background-color 150ms ease, transform 80ms ease;
    }}
    .submit-btn:hover {{ background: var(--vermilion-hover); }}
    .submit-btn:active {{ transform: translateY(1px); }}
    .submit-btn .btn-spinner {{
      display: none;
      width: 16px;
      height: 16px;
      border: 2px solid rgba(255, 255, 255, 0.35);
      border-top-color: #FFFFFF;
      border-radius: 50%;
    }}
    .submit-btn.is-submitting .btn-spinner {{
      display: inline-block;
      animation: spin 700ms linear infinite;
    }}
    @keyframes spin {{ to {{ transform: rotate(360deg); }} }}
    .reassure {{
      margin: 12px 0 0;
      font-size: 14px;
      color: var(--muted);
      line-height: 1.45;
    }}

    /* 4. Footer "For AI assistants" */
    .ai-footer {{
      background: var(--footer);
      color: var(--footer-text);
      padding: 40px 0 48px;
      border-top: 3px solid var(--vermilion);
    }}
    .ai-footer-inner {{
      display: flex;
      flex-direction: column;
      gap: 24px;
    }}
    .ai-footer-top {{
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 24px;
      flex-wrap: wrap;
    }}
    .ai-footer h2 {{
      margin: 0 0 4px;
      font-family: var(--font-sans);
      font-size: 18px;
      font-weight: 600;
      color: var(--footer-text);
    }}
    .ai-footer-sub {{
      margin: 0;
      font-size: 14px;
      color: var(--footer-muted);
    }}
    .ai-rows {{
      display: flex;
      flex-direction: column;
      border-top: 1px solid rgba(252, 239, 227, 0.16);
    }}
    .ai-row {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      padding: 12px 0;
      border-bottom: 1px solid rgba(252, 239, 227, 0.16);
      flex-wrap: wrap;
    }}
    .ai-row-info {{
      display: flex;
      align-items: baseline;
      gap: 12px;
      flex-wrap: wrap;
      min-width: 0;
      flex: 1;
    }}
    .ai-row-label {{
      font-size: 14px;
      font-weight: 600;
      color: var(--footer-text);
      min-width: 120px;
    }}
    .ai-row a {{
      color: var(--footer-link);
      text-decoration: none;
      font-family: var(--font-mono);
      font-size: 13px;
      overflow-wrap: anywhere;
    }}
    .ai-row a:hover {{ text-decoration: underline; }}
    .ai-row code {{
      font-family: var(--font-mono);
      font-size: 13px;
      color: var(--footer-text);
      overflow-wrap: anywhere;
    }}
    .copy-mcp-btn {{
      min-height: 36px;
      padding: 6px 12px;
      border-radius: 8px;
      border: 1px solid rgba(252, 239, 227, 0.28);
      background: rgba(252, 239, 227, 0.08);
      color: var(--footer-text);
      font-family: var(--font-sans);
      font-size: 14px;
      font-weight: 500;
      cursor: pointer;
      transition: background-color 150ms ease, border-color 150ms ease;
    }}
    .copy-mcp-btn:hover {{
      background: rgba(252, 239, 227, 0.16);
      border-color: var(--footer-link);
    }}
    .footer-brand {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      flex-wrap: wrap;
      font-size: 14px;
      color: var(--footer-muted);
    }}
    .listed-by {{
      display: inline-flex;
      align-items: center;
      gap: 8px;
      color: var(--footer-text);
    }}
    .signboard-wordmark {{
      font-family: var(--font-display);
      font-size: 20px;
      color: var(--fascia-ink);
      line-height: 1;
    }}

    @media (max-width: 860px) {{
      .shop-layout {{
        grid-template-columns: minmax(0, 1fr);
        gap: 28px;
        padding: 24px 0 40px;
      }}
      .ledger-col, .booking-col {{
        grid-column: span 1;
      }}
      .booking-card-sticky {{
        position: static;
      }}
      .mobile-jump-wrap {{
        display: block;
      }}
    }}
    @media (max-width: 640px) {{
      .container {{ padding: 0 16px; }}
      .demo-inner {{ padding: 8px 16px; }}
      .fascia-hero {{ min-height: 220px; padding: 32px 0; }}
      .fascia-title {{ font-size: 44px; }}
      .ledger-head h2 {{ font-size: 28px; }}
      .cat-pill {{ min-height: 44px; }}
      .preset-btn {{ min-height: 44px; }}
      .copy-mcp-btn {{ min-height: 44px; }}
      .ai-row a {{ min-height: 44px; display: inline-flex; align-items: center; }}
      .svc-item {{ padding: 12px 8px 12px 12px; }}
    }}

    @media (prefers-reduced-motion: reduce) {{
      *, *::before, *::after {{
        animation-duration: 0.01ms !important;
        animation-iteration-count: 1 !important;
        transition-duration: 0.01ms !important;
        scroll-behavior: auto !important;
      }}
    }}
  </style>
</head>
<body>
  {demo_banner_html}
  <header class="fascia-hero">
    <span class="fascia-screw screw-tl" aria-hidden="true"></span>
    <span class="fascia-screw screw-tr" aria-hidden="true"></span>
    <span class="fascia-screw screw-bl" aria-hidden="true"></span>
    <span class="fascia-screw screw-br" aria-hidden="true"></span>
    <div class="container fascia-inner">
      <div class="fascia-top">
        {badge_html}
      </div>
      <h1 class="fascia-title">{html.escape(spec.name)}</h1>
      <span class="fascia-rule" aria-hidden="true"></span>
      <div class="fascia-facts">
        {"".join(facts_items)}
      </div>
    </div>
  </header>

  <div class="container">
    <div class="mobile-jump-wrap">
      <a href="#booking-heading" class="mobile-jump-btn">Book a chair</a>
    </div>

    {f'<div class="alert-wrap">{feedback_html}</div>' if feedback_html else ""}

    <main class="shop-layout">
      <section class="ledger-col" aria-labelledby="services-heading">
        <div class="ledger-head">
          <h2 id="services-heading">Services &amp; Rates</h2>
          <span class="hint-text">Select a service to book</span>
        </div>
        <div class="cat-bar" role="group" aria-label="Filter services by category">
          {"".join(cat_pills)}
        </div>
        {"".join(category_sections)}
      </section>

      <aside class="booking-col">
        <section class="{booking_card_cls}" aria-labelledby="booking-heading">
          <h2 id="booking-heading">Request a booking</h2>
          <div class="selected-summary" id="selected-summary">
            <span id="summary-name">Selected service</span>
            <strong id="summary-price">₹—</strong>
          </div>
          <form id="booking-form" method="post" action="/s/{html.escape(spec.slug)}/book">
            <label for="service_choice">Service</label>
            <select id="service_choice" name="service_choice" required>
              {"".join(option_items)}
            </select>

            <label for="start">Preferred date &amp; time (IST)</label>
            <div class="preset-row" aria-label="Quick open time slots">
              <button type="button" class="preset-btn" data-hour="11">Next open 11:00 AM</button>
              <button type="button" class="preset-btn" data-hour="18">Next open 6:00 PM</button>
            </div>
            <input id="start" name="start" type="datetime-local" required />

            <label for="customer_name">Your name</label>
            <input id="customer_name" name="customer_name" type="text" required placeholder="e.g. Rohan" />

            <label for="customer_phone">WhatsApp number (optional — for confirmed/expired updates)</label>
            <input id="customer_phone" name="customer_phone" type="tel" placeholder="e.g. +91 98450 12345" />

            <label for="note">Notes (optional)</label>
            <textarea id="note" name="note" rows="2" placeholder="Any preference..."></textarea>

            <button type="submit" id="booking-submit-btn" class="submit-btn">
              <span class="btn-spinner" aria-hidden="true"></span>
              <span>Request booking</span>
            </button>
            <p class="reassure">Requests create a temporary chair hold pending shop owner confirmation.</p>
          </form>
        </section>
      </aside>
    </main>
  </div>

  <footer class="ai-footer">
    <div class="container ai-footer-inner">
      <div class="ai-footer-top">
        <div>
          <h2>For AI assistants</h2>
          <p class="ai-footer-sub">Machine-readable service catalogue, pricing rules, and live MCP booking endpoint.</p>
        </div>
      </div>
      <div class="ai-rows">
        <div class="ai-row">
          <div class="ai-row-info">
            <span class="ai-row-label">llms.txt</span>
            <a href="/s/{html.escape(spec.slug)}/llms.txt" id="llms-url-code">{html.escape(llms_url)}</a>
          </div>
          <button type="button" class="copy-mcp-btn" data-copy-target="llms-url-code" data-default-label="Copy">Copy</button>
        </div>
        <div class="ai-row">
          <div class="ai-row-info">
            <span class="ai-row-label">agent-card.json</span>
            <a href="/s/{html.escape(spec.slug)}/.well-known/agent-card.json" id="card-url-code">{html.escape(card_url)}</a>
          </div>
          <button type="button" class="copy-mcp-btn" data-copy-target="card-url-code" data-default-label="Copy">Copy</button>
        </div>
        <div class="ai-row">
          <div class="ai-row-info">
            <span class="ai-row-label">MCP endpoint</span>
            <code id="mcp-url-code">{html.escape(mcp_url)}</code>
          </div>
          <button type="button" class="copy-mcp-btn" id="copy-mcp-btn" data-copy-target="mcp-url-code" data-default-label="Copy MCP URL">Copy MCP URL</button>
        </div>
      </div>
      <div class="footer-brand">
        <span class="listed-by">Listed by <span class="signboard-wordmark">Signboard</span></span>
        <span>{html.escape(spec.name)}</span>
      </div>
    </div>
  </footer>

  <script>
    (function() {{
      const closedDays = {closed_days_json};
      const prefersReduced = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      const selectEl = document.getElementById('service_choice');
      const startInput = document.getElementById('start');
      const summaryName = document.getElementById('summary-name');
      const summaryPrice = document.getElementById('summary-price');
      const items = Array.from(document.querySelectorAll('.svc-item'));
      const catGroups = Array.from(document.querySelectorAll('.svc-category'));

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
            document.getElementById('booking-heading').scrollIntoView({{
              behavior: prefersReduced ? 'auto' : 'smooth',
              block: 'start'
            }});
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
          catGroups.forEach(grp => {{
            const gCat = grp.dataset.categoryGroup;
            grp.classList.toggle('hidden', cat !== 'all' && gCat !== cat);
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

      const bookingForm = document.getElementById('booking-form');
      const submitBtn = document.getElementById('booking-submit-btn');
      if (bookingForm && submitBtn) {{
        bookingForm.addEventListener('submit', () => {{
          submitBtn.classList.add('is-submitting');
        }});
      }}

      document.querySelectorAll('.copy-mcp-btn').forEach(btn => {{
        btn.addEventListener('click', async () => {{
          const targetId = btn.dataset.copyTarget || 'mcp-url-code';
          const defaultLabel = btn.dataset.defaultLabel || 'Copy';
          const targetEl = document.getElementById(targetId);
          if (!targetEl) return;
          const txt = targetEl.textContent.trim();
          try {{
            await navigator.clipboard.writeText(txt);
            btn.textContent = 'Copied';
            setTimeout(() => {{ btn.textContent = defaultLabel; }}, 2000);
          }} catch (_) {{}}
        }});
      }});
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
            f"Category: {spec.category_type}",
            f"Hours: {spec.hours.open} to {spec.hours.close} IST",
            f"Closed: {closed_str}",
            f"Chairs: {spec.chairs}",
            f"Currency: {spec.currency}",
            f"Owner status: {spec.display_trust_label()}",
        ]
    )
    summary_text = spec.checked_summary()
    if summary_text:
        lines.append(f"Checked: {summary_text}")
    lines.extend(["", "## Services"])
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
    summary_text = spec.checked_summary()
    base_desc = (
        f"Booking and live pricing agent for {spec.name}"
        + (f" in {loc}" if loc else "")
        + f". Open {spec.hours.open}-{spec.hours.close} IST."
        + (f" {summary_text}." if summary_text else "")
    )
    description = f"{DEMO_NOTICE_PREFIX}{base_desc}" if spec.is_demo else base_desc
    return {
        "name": spec.name,
        "description": description,
        "url": f"{base_url}/s/{spec.slug}",
        "version": f"0.1.{spec.spec_version}",
        "protocolVersion": "0.3.0",
        "documentationUrl": f"{base_url}/s/{spec.slug}/llms.txt",
        "signboardProvenance": {
            "approvedByOwnerOn": spec.approved_by_owner_on,
            "checkedCount": spec.checked_count,
            "checkedTotal": spec.checked_total,
            "checkedSummary": summary_text,
            "verificationLabel": spec.display_trust_label(),
            "isDemo": spec.is_demo,
        },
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
                "area": s.area,
                "city": s.city,
                "category_type": s.category_type,
                "is_demo": s.is_demo,
                "approved_by_owner_on": s.approved_by_owner_on,
                "checked_summary": s.checked_summary(),
                "verification_label": s.display_trust_label(),
                "url": f"{base_url}/s/{s.slug}",
                "mcp_url": f"{base_url}/s/{s.slug}/mcp",
                "agent_card_url": f"{base_url}/s/{s.slug}/.well-known/agent-card.json",
            }
            for s in specs
        ],
    }
