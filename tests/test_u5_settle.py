"""Tests for Task U5-SETTLE."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from signboard import extract, readback, rules_gen
from signboard.demo_shops import build_rules_source
from signboard.hub import pipeline as pipe_mod
from signboard.hub.app import create_hub_app
from signboard.models import (
    CheckResult,
    Hours,
    ReadbackAnswer,
    ReadbackQuestion,
    Service,
    ShopSpec,
    StagingReport,
)
from signboard.runtime.app import create_runtime_app
from signboard.runtime.mcp_server import quote_service_booking
from tests.conftest import SAMPLE_RULES_SOURCE


def test_u5_item1_open_wins_when_hours_block_inclusive_latest_booking_and_symmetric_closed(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Shared quote path: booking at exactly latest_booking is allowed (inclusive),
    #    wins over duration running past closing, and 1 min after latest_booking is refused.
    spec_lb = sample_spec.model_copy(
        update={
            "hours": Hours(open="10:00", close="20:00", latest_booking="20:30", closed_days=[1]),
            "services": [
                *sample_spec.services,
                Service(id="beard-trim-styling", name="Beard Trim & Styling", price_inr=150, duration_min=20),
            ],
        }
    )
    rules_legacy = tmp_path / "rules_legacy.py"
    rules_legacy.write_text(
        SAMPLE_RULES_SOURCE.replace('"beard-trim":', '"beard-trim-styling":'),
        encoding="utf-8",
    )
    mon_830pm = readback._next_weekday_dt(0, 20, 30)
    mon_831pm = readback._next_weekday_dt(0, 20, 31)
    q_exact = quote_service_booking(spec_lb, rules_legacy, "beard-trim-styling", None, mon_830pm.isoformat(), [])
    assert q_exact["ok"] is True and q_exact["available"] is True
    assert q_exact["price_inr"] == 200  # 150 + 50 evening surcharge

    q_after = quote_service_booking(spec_lb, rules_legacy, "beard-trim-styling", None, mon_831pm.isoformat(), [])
    assert q_after["ok"] is False and q_after["available"] is False

    # Same with build_rules_source(spec_lb) directly
    rules_built = tmp_path / "rules_built.py"
    rules_built.write_text(
        build_rules_source(spec_lb, surcharge_start_hour=19, surcharge_inr=50, surcharge_label="After 7pm"),
        encoding="utf-8",
    )
    q_built_exact = quote_service_booking(spec_lb, rules_built, "beard-trim-styling", None, mon_830pm.isoformat(), [])
    assert q_built_exact["ok"] is True and q_built_exact["price_inr"] == 200
    q_built_after = quote_service_booking(spec_lb, rules_built, "beard-trim-styling", None, mon_831pm.isoformat(), [])
    assert q_built_after["ok"] is False

    # 2. End-to-end Hub settle: Mon 8:30 pm blocked by operating hours -> owner replies 1=open -> wins & goes live
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "u5-item1-tok")

    rt_app = create_runtime_app(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_client = TestClient(rt_app)
    monkeypatch.setattr(
        pipe_mod.httpx,
        "put",
        lambda url, **kw: rt_client.put(url.replace("http://127.0.0.1:8801", ""), **kw),
    )

    card_spec = sample_spec.model_copy(
        update={
            "hours": Hours(open="10:00", close="20:00", closed_days=[1]),
            "owner_rules_text": "",
        }
    )
    monkeypatch.setattr(extract, "extract_shop_spec", lambda _img: card_spec)
    monkeypatch.setattr(
        rules_gen,
        "generate_rules",
        lambda spec, owner_rules_text, **kw: build_rules_source(
            spec, surcharge_start_hour=19, surcharge_inr=50, surcharge_label="After 7 PM surcharge"
        ),
    )

    q_mon_830 = ReadbackQuestion(
        id="q1",
        question=readback.render_booking_question("Beard Trim & Styling", None, mon_830pm),
        service_id="beard-trim",
        when_iso=mon_830pm.isoformat(),
    )
    raw_open = [
        ReadbackAnswer(question_id="q1", available=True, total_price_inr=200, reason="Last booking 8:30 pm", source="raw")
    ]
    monkeypatch.setattr(readback, "generate_readback_questions", lambda *a, **kw: [q_mon_830])
    monkeypatch.setattr(readback, "answer_from_raw", lambda *a, **kw: raw_open)

    hub_app = create_hub_app(
        runtime_url="http://127.0.0.1:8801",
        runtime_token="u5-item1-tok",
        staging_fn=lambda _s, _r: StagingReport(
            provider="local",
            checks=[CheckResult(name="exact_service_quotes", passed=True, detail="ok")],
            failures=[],
        ),
    )
    client = TestClient(hub_app)

    client.post("/api/mirror/send", data={"owner_id": "own-open", "text": ""}, files={"file": ("c.png", b"png", "image/png")})
    client.post("/api/mirror/send", data={"owner_id": "own-open", "text": "1"})
    r_rb = client.post("/api/mirror/send", data={"owner_id": "own-open", "text": "Last booking raat 8:30 baje tak"})
    assert r_rb.json()["state"] == "answering_readback"
    assert "Published: closed" in r_rb.json()["replies"][0]

    r_settle = client.post("/api/mirror/send", data={"owner_id": "own-open", "text": "1=open"})
    assert r_settle.json()["state"] == "live"
    sess_open = hub_app.state.engine.get_session("own-open")
    assert sess_open.spec is not None
    assert sess_open.spec.hours.latest_booking == "20:30"

    # 3. Symmetric case: published says open at Mon 7:30 pm, owner settles 1=closed -> latest_booking set just before 19:30
    mon_730pm = readback._next_weekday_dt(0, 19, 30)
    q_mon_730 = ReadbackQuestion(
        id="q1",
        question=readback.render_booking_question("Beard Trim & Styling", None, mon_730pm),
        service_id="beard-trim",
        when_iso=mon_730pm.isoformat(),
    )
    raw_closed = [
        ReadbackAnswer(question_id="q1", available=False, total_price_inr=None, reason="Last booking 7:00 pm", source="raw")
    ]
    monkeypatch.setattr(readback, "generate_readback_questions", lambda *a, **kw: [q_mon_730])
    monkeypatch.setattr(readback, "answer_from_raw", lambda *a, **kw: raw_closed)

    client.post("/api/mirror/send", data={"owner_id": "own-close", "text": ""}, files={"file": ("c.png", b"png", "image/png")})
    client.post("/api/mirror/send", data={"owner_id": "own-close", "text": "1"})
    r_rb2 = client.post("/api/mirror/send", data={"owner_id": "own-close", "text": "Tuesday closed"})
    assert r_rb2.json()["state"] == "answering_readback"
    assert "Published: open" in r_rb2.json()["replies"][0]

    r_settle2 = client.post("/api/mirror/send", data={"owner_id": "own-close", "text": "1=closed"})
    assert r_settle2.json()["state"] == "live"
    sess_close = hub_app.state.engine.get_session("own-close")
    assert sess_close.spec is not None
    assert sess_close.spec.hours.latest_booking == "19:29"

    # 4. If it still cannot be made to agree, say so plainly and add "Reply N=closed to keep it as published."
    monkeypatch.setattr(readback, "generate_readback_questions", lambda *a, **kw: [q_mon_830])
    monkeypatch.setattr(readback, "answer_from_raw", lambda *a, **kw: raw_open)
    monkeypatch.setattr(
        readback,
        "answer_from_published",
        lambda qs, spec, **kw: [
            ReadbackAnswer(
                question_id=q.id,
                available=False,
                total_price_inr=None,
                reason="Requested time is outside operating hours",
                source="published",
            )
            for q in qs
        ],
    )
    client.post("/api/mirror/send", data={"owner_id": "own-still", "text": ""}, files={"file": ("c.png", b"png", "image/png")})
    client.post("/api/mirror/send", data={"owner_id": "own-still", "text": "1"})
    client.post("/api/mirror/send", data={"owner_id": "own-still", "text": "Last booking raat 8:30 baje tak"})
    r_still = client.post("/api/mirror/send", data={"owner_id": "own-still", "text": "1=open"})
    assert r_still.json()["state"] == "answering_readback"
    assert "Reply 1=closed to keep it as published." in r_still.json()["replies"][0]

    r_keep_pub = client.post("/api/mirror/send", data={"owner_id": "own-still", "text": "1=closed"})
    assert r_keep_pub.json()["state"] == "live"
