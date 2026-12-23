"""Extract a structured ShopSpec from a rate-card photo and handle owner corrections."""

from __future__ import annotations

import re
from pathlib import Path

from pydantic import BaseModel, Field

from signboard import llm
from signboard.config import PROJECT_ROOT
from signboard.models import Hours, Service, ShopSpec, Variant, slugify


class VoiceNoteRules(BaseModel):
    """Structured output extracted from a Hinglish/English owner voice note."""

    transcript: str = ""
    rules_text: str = ""
    open_questions: list[str] = Field(default_factory=list)


VOICE_RULES_PROMPT = """You are listening to a WhatsApp voice note from an Indian small-shop owner (may be Hinglish, Hindi, or English).
In ONE pass, return structured JSON with:
1. `transcript`: faithful transcript of what the owner said (keep prices/times/days exact).
2. `rules_text`: concise plain-English booking rules extracted from the note (e.g. "Tuesday closed, after 7pm ₹50 extra, 2 chairs, bridal by appointment only").
3. `open_questions`: short clarifying questions for anything ambiguous, contradictory, or missing (e.g. whether evening surcharge applies to combos or all services). Return [] if everything is crystal clear.
"""


def guess_audio_mime(audio_bytes: bytes, content_type: str | None = None) -> str:
    """Infer MIME type for WhatsApp voice notes (ogg/opus, mp3, m4a, wav)."""
    if content_type and content_type.split(";", 1)[0].strip().lower().startswith("audio/"):
        return content_type.split(";", 1)[0].strip().lower()
    if audio_bytes.startswith(b"OggS"):
        return "audio/ogg"
    if audio_bytes.startswith(b"ID3") or audio_bytes[:2] in (b"\xff\xfb", b"\xff\xf3"):
        return "audio/mpeg"
    if audio_bytes.startswith(b"RIFF") and audio_bytes[8:12] == b"WAVE":
        return "audio/wav"
    if len(audio_bytes) >= 12 and audio_bytes[4:8] == b"ftyp":
        return "audio/mp4"
    return "audio/ogg"


def extract_voice_rules(
    audio_bytes: bytes,
    mime_type: str | None = None,
    fast: bool = False,
) -> VoiceNoteRules:
    """Turn a Hinglish owner voice note into transcript, rules_text, and open_questions in one AI call."""
    mime = guess_audio_mime(audio_bytes, mime_type)
    result = llm.json_call_media(
        prompt=VOICE_RULES_PROMPT,
        schema=VoiceNoteRules,
        media_bytes=audio_bytes,
        mime_type=mime,
        fast=fast,
    )
    return VoiceNoteRules.model_validate(result)

EXTRACT_PROMPT = """You are reading a photo of a salon or small-shop rate card / price list.
Extract every service, its variants (e.g. Gents / Ladies or Short / Long hair) if listed, prices in INR as integers, reasonable duration_min (default 30 if not shown, 45-60 for treatments/facials, 15-20 for beard/threading), opening hours in 24h HH:MM format, and closed_days as weekday integers (0=Monday, 1=Tuesday, ..., 6=Sunday).

Rules:
- Preserve exact shop name, area, city, and phone_display if visible.
- Create URL-safe lowercase slug for shop slug (e.g. 'shree-salon' or 'shree-unisex-salon') and each service id.
- If a service has multiple variants with different prices, set price_inr to null and put each variant in variants[{name, price_inr}].
- If a service has a single price, set price_inr to that integer and variants to [].
- Set confidence between 0.0 and 1.0 based on legibility (1.0 when crystal clear).
- Set chairs to 2 unless a chair count is explicitly printed on the rate card.
- Set currency to 'INR' and spec_version to 1.
"""

_WEEKDAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _is_demo_image(image: bytes | str | Path) -> bool:
    """Return True if the provided image matches the bundled demo rate-card PNG."""
    demo_png = PROJECT_ROOT / "demo" / "shree_salon.png"
    if not demo_png.exists():
        return False
    try:
        raw = Path(image).read_bytes() if isinstance(image, (str, Path)) else bytes(image)
        return raw == demo_png.read_bytes()
    except OSError:
        return False


def extract_shop_spec(
    image: bytes | str | Path,
    fast: bool = False,
    is_demo: bool | None = None,
) -> ShopSpec:
    """Call Gemini vision with structured output to extract a ShopSpec from an image."""
    spec = llm.json_call(
        prompt=EXTRACT_PROMPT,
        schema=ShopSpec,
        image=image,
        fast=fast,
    )
    demo_flag = _is_demo_image(image) if is_demo is None else bool(is_demo)
    # Normalize IDs and ensure slug is clean
    normalized_services: list[Service] = []
    seen_ids: set[str] = set()
    for svc in spec.services:
        base_id = slugify(svc.id or svc.name)
        svc_id = base_id
        counter = 2
        while svc_id in seen_ids:
            svc_id = f"{base_id}-{counter}"
            counter += 1
        seen_ids.add(svc_id)
        normalized_services.append(svc.model_copy(update={"id": svc_id}))

    return spec.model_copy(
        update={
            "slug": slugify(spec.slug or spec.name),
            "services": normalized_services,
            "currency": "INR",
            "is_demo": demo_flag,
        }
    )


def _iter_line_items(spec: ShopSpec) -> list[tuple[int, Service, Variant | None]]:
    """Flatten services and their variants into 1-based numbered items."""
    items: list[tuple[int, Service, Variant | None]] = []
    idx = 1
    for svc in spec.services:
        if svc.variants:
            for var in svc.variants:
                items.append((idx, svc, var))
                idx += 1
        else:
            items.append((idx, svc, None))
            idx += 1
    return items


def reading_message(spec: ShopSpec) -> str:
    """Format the extracted ShopSpec into a concise WhatsApp readback message."""
    closed = (
        ", ".join(_WEEKDAY_NAMES[d] for d in spec.hours.closed_days if 0 <= d < 7)
        or "None"
    )
    loc = ", ".join(part for part in [spec.area, spec.city] if part)
    header = f"I read {spec.name}"
    if loc:
        header += f" ({loc})"
    header += f" · {spec.hours.open}-{spec.hours.close} · Closed: {closed}:"

    lines = [header]
    for idx, svc, var in _iter_line_items(spec):
        if var is not None:
            lines.append(f"{idx}) {svc.name} ({var.name}) ₹{var.price_inr}")
        else:
            price_str = f"₹{svc.price_inr}" if svc.price_inr is not None else "₹?"
            lines.append(f"{idx}) {svc.name} {price_str}")

    lines.append("Reply 1 to approve, or e.g. 2=200 to fix.")
    return "\n".join(lines)


def apply_corrections(spec: ShopSpec, text: str) -> ShopSpec:
    """Apply `n=price` corrections (e.g. '2=200, 5=450') to a ShopSpec."""
    pairs = re.findall(r"(\d+)\s*=\s*(\d+)", text)
    if not pairs:
        return spec

    updates = {int(idx): int(price) for idx, price in pairs}
    items = _iter_line_items(spec)
    idx_map = {idx: (svc.id, var.name if var else None) for idx, svc, var in items}

    new_services: list[Service] = []
    changed = False
    for svc in spec.services:
        if svc.variants:
            new_variants: list[Variant] = []
            for var in svc.variants:
                matched_price = None
                for idx, (sid, vname) in idx_map.items():
                    if sid == svc.id and vname == var.name and idx in updates:
                        matched_price = updates[idx]
                        break
                if matched_price is not None:
                    new_variants.append(var.model_copy(update={"price_inr": matched_price}))
                    changed = True
                else:
                    new_variants.append(var)
            new_services.append(svc.model_copy(update={"variants": new_variants}))
        else:
            matched_price = None
            for idx, (sid, vname) in idx_map.items():
                if sid == svc.id and vname is None and idx in updates:
                    matched_price = updates[idx]
                    break
            if matched_price is not None:
                new_services.append(svc.model_copy(update={"price_inr": matched_price}))
                changed = True
            else:
                new_services.append(svc)

    if not changed:
        return spec

    return spec.model_copy(
        update={
            "services": new_services,
            "spec_version": spec.spec_version + 1,
        }
    )


def update_service_price(spec: ShopSpec, query: str, amount: int) -> tuple[ShopSpec, str | None]:
    """Update a service or variant price by name/id substring match (for live `price <service> <amount>`)."""
    q = query.strip().lower()
    new_services: list[Service] = []
    updated_label: str | None = None

    for svc in spec.services:
        if svc.variants:
            new_variants: list[Variant] = []
            for var in svc.variants:
                combined = f"{svc.name} {var.name}".lower()
                if updated_label is None and (q in combined or q == f"{svc.id} {var.name.lower()}"):
                    new_variants.append(var.model_copy(update={"price_inr": amount}))
                    updated_label = f"{svc.name} ({var.name})"
                else:
                    new_variants.append(var)
            new_services.append(svc.model_copy(update={"variants": new_variants}))
        else:
            if updated_label is None and (q in svc.name.lower() or q == svc.id):
                new_services.append(svc.model_copy(update={"price_inr": amount}))
                updated_label = svc.name
            else:
                new_services.append(svc)

    if updated_label is None:
        return spec, None

    return (
        spec.model_copy(update={"services": new_services, "spec_version": spec.spec_version + 1}),
        updated_label,
    )


def set_service_price(
    spec: ShopSpec,
    service_id: str,
    variant: str | None,
    amount: int,
) -> tuple[ShopSpec, str | None]:
    """Set exact price_inr on a service (and optional variant) identified by service_id."""
    sid = slugify(service_id)
    v_target = (variant or "").strip().lower()
    new_services: list[Service] = []
    updated_label: str | None = None

    for svc in spec.services:
        if svc.id.lower() != sid:
            new_services.append(svc)
            continue
        if svc.variants:
            new_variants: list[Variant] = []
            for var in svc.variants:
                if updated_label is None and (
                    (v_target and (var.name.lower() == v_target or v_target in var.name.lower()))
                    or (not v_target and len(svc.variants) == 1)
                ):
                    new_variants.append(var.model_copy(update={"price_inr": amount}))
                    updated_label = f"{svc.name} ({var.name})"
                else:
                    new_variants.append(var)
            new_services.append(svc.model_copy(update={"variants": new_variants}))
        else:
            new_services.append(svc.model_copy(update={"price_inr": amount}))
            updated_label = svc.name

    if updated_label is None:
        return spec, None

    return (
        spec.model_copy(update={"services": new_services, "spec_version": spec.spec_version + 1}),
        updated_label,
    )


def update_service_price_from_question(
    spec: ShopSpec,
    question_text: str,
    amount: int,
) -> tuple[ShopSpec, str | None]:
    """Infer target service/variant from a read-back question text and update its price."""
    q_low = (question_text or "").lower()
    best: tuple[int, Service, Variant | None] | None = None
    for svc in spec.services:
        svc_name = svc.name.lower()
        base_score = 10 if svc_name in q_low else (8 if svc.id.replace("-", " ") in q_low else 0)
        if base_score == 0:
            words = [w for w in re.findall(r"[a-z]+", svc_name) if len(w) > 2]
            hits = sum(1 for w in words if w in q_low)
            if hits == 0:
                continue
            base_score = hits
        if svc.variants:
            for var in svc.variants:
                v_score = base_score + (5 if var.name.lower() in q_low else 0)
                if best is None or v_score > best[0]:
                    best = (v_score, svc, var)
        else:
            if best is None or base_score > best[0]:
                best = (base_score, svc, None)

    if best is None:
        return spec, None
    return set_service_price(spec, best[1].id, best[2].name if best[2] else None, amount)
