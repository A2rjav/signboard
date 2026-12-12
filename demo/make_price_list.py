"""Generate a realistic laminated Indian unisex salon rate card PNG."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUTPUT_PATH = Path(__file__).resolve().parent / "shree_salon.png"


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        [
            r"C:\Windows\Fonts\segoeuib.ttf",
            r"C:\Windows\Fonts\arialbd.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ]
        if bold
        else [
            r"C:\Windows\Fonts\segoeui.ttf",
            r"C:\Windows\Fonts\arial.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
    )
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default()


def generate_price_list(output_path: Path = OUTPUT_PATH) -> Path:
    width, height = 1000, 1360
    # Outer dark wooden counter background
    img = Image.new("RGB", (width, height), (54, 38, 28))
    draw = ImageDraw.Draw(img)

    # Subtle wood grain horizontal lines
    for y in range(0, height, 6):
        shade = 48 + (y * 13) % 14
        draw.line([(0, y), (width, y)], fill=(shade, int(shade * 0.72), int(shade * 0.54)), width=2)

    # Clear plastic lamination pouch edge
    lam_margin = 34
    draw.rounded_rectangle(
        [lam_margin, lam_margin, width - lam_margin, height - lam_margin],
        radius=26,
        fill=(228, 232, 236),
        outline=(245, 248, 250),
        width=3,
    )

    # Card paper inside lamination
    card_margin = 54
    draw.rounded_rectangle(
        [card_margin, card_margin, width - card_margin, height - card_margin],
        radius=14,
        fill=(252, 248, 238),
        outline=(168, 128, 52),
        width=4,
    )

    # Inner decorative border
    inner = card_margin + 14
    draw.rounded_rectangle(
        [inner, inner, width - inner, height - inner],
        radius=8,
        outline=(118, 28, 42),
        width=2,
    )

    # Header banner
    draw.rectangle([inner + 10, inner + 10, width - inner - 10, inner + 150], fill=(118, 28, 42))
    font_title = _load_font(44, bold=True)
    font_sub = _load_font(22, bold=False)
    font_badge = _load_font(20, bold=True)
    font_cat = _load_font(24, bold=True)
    font_item = _load_font(22, bold=False)
    font_price = _load_font(22, bold=True)
    font_small = _load_font(18, bold=False)

    draw.text((width // 2, inner + 55), "SHREE UNISEX SALON", fill=(255, 232, 168), font=font_title, anchor="mm")
    draw.text(
        (width // 2, inner + 105),
        "100 Feet Road, Indiranagar, Bengaluru  •  Ph: +91 98450 12345",
        fill=(255, 245, 232),
        font=font_sub,
        anchor="mm",
    )

    # Info strip
    strip_y = inner + 162
    draw.rectangle([inner + 10, strip_y, width - inner - 10, strip_y + 48], fill=(242, 224, 178))
    draw.text(
        (width // 2, strip_y + 24),
        "TIMINGS: 10 AM - 8 PM   |   TUESDAY CLOSED   |   RATE CARD (INR)",
        fill=(92, 20, 30),
        font=font_badge,
        anchor="mm",
    )

    sections: list[tuple[str, list[tuple[str, str]]]] = [
        (
            "HAIR & GROOMING",
            [
                ("Haircut (Gents / Ladies)", "Gents ₹300  |  Ladies ₹500"),
                ("Kids Haircut (Under 12 yrs)", "₹200"),
                ("Beard Trim & Styling", "₹150"),
                ("Classic Shave", "₹120"),
                ("Haircut + Beard Combo", "₹400"),
                ("Hair Wash & Blow Dry (Short / Long)", "Short ₹250  |  Long ₹400"),
            ],
        ),
        (
            "HAIR TREATMENT & COLOUR",
            [
                ("Hair Spa (Short / Long)", "Short ₹800  |  Long ₹1,200"),
                ("Global Hair Colour (Short / Long)", "Short ₹1,500  |  Long ₹2,400"),
                ("Root Touch-Up", "₹900"),
                ("Keratin Treatment (Short / Long)", "Short ₹2,500  |  Long ₹4,000"),
                ("Head Oil Massage (30 min)", "₹350"),
            ],
        ),
        (
            "SKIN & BEAUTY",
            [
                ("Clean-Up Facial", "₹700"),
                ("Gold Glow Facial", "₹1,400"),
                ("Eyebrow & Upper Lip Threading", "₹100"),
            ],
        ),
    ]

    left_x = inner + 38
    right_x = width - inner - 38
    y = strip_y + 72

    for cat_title, items in sections:
        draw.rectangle([left_x - 8, y, right_x + 8, y + 36], fill=(118, 28, 42))
        draw.text((left_x + 6, y + 18), cat_title, fill=(255, 236, 185), font=font_cat, anchor="lm")
        y += 52
        for idx, (name, price) in enumerate(items):
            if idx % 2 == 1:
                draw.rectangle([left_x - 8, y - 6, right_x + 8, y + 34], fill=(246, 239, 222))
            draw.text((left_x, y + 14), name, fill=(38, 28, 24), font=font_item, anchor="lm")
            draw.text((right_x, y + 14), price, fill=(118, 28, 42), font=font_price, anchor="rm")
            draw.line([(left_x, y + 36), (right_x, y + 36)], fill=(224, 212, 186), width=1)
            y += 42
        y += 16

    # Footer
    footer_y = height - inner - 54
    draw.line([(left_x, footer_y - 16), (right_x, footer_y - 16)], fill=(168, 128, 52), width=2)
    draw.text(
        (width // 2, footer_y + 6),
        "Timings: 10 AM - 8 PM  •  Tuesday Closed  •  All prices in ₹ (INR)",
        fill=(78, 52, 40),
        font=font_small,
        anchor="mm",
    )
    draw.text(
        (width // 2, footer_y + 32),
        "Walk-ins Welcome  •  Book via WhatsApp or AI Assistant",
        fill=(118, 28, 42),
        font=font_small,
        anchor="mm",
    )

    # Subtle diagonal laminated sheen overlay
    sheen = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    sheen_draw = ImageDraw.Draw(sheen)
    sheen_draw.polygon(
        [(180, lam_margin), (390, lam_margin), (120, height - lam_margin), (lam_margin, height - lam_margin)],
        fill=(255, 255, 255, 18),
    )
    sheen_draw.polygon(
        [(640, lam_margin), (720, lam_margin), (450, height - lam_margin), (370, height - lam_margin)],
        fill=(255, 255, 255, 12),
    )
    final_img = Image.alpha_composite(img.convert("RGBA"), sheen).convert("RGB")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    final_img.save(output_path, format="PNG")
    return output_path


if __name__ == "__main__":
    import sys as _sys
    _sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    out = generate_price_list()
    print(f"Generated {out}")
