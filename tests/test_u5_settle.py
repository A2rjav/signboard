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


def test_u5_item2_item_numbers_stay_stable_and_header_counts_stay_correct(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "u5-item2-tok")

    rt_app = create_runtime_app(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_client = TestClient(rt_app)
    monkeypatch.setattr(
        pipe_mod.httpx,
        "put",
        lambda url, **kw: rt_client.put(url.replace("http://127.0.0.1:8801", ""), **kw),
    )
    monkeypatch.setattr(extract, "extract_shop_spec", lambda _img: sample_spec)
    monkeypatch.setattr(
        rules_gen,
        "generate_rules",
        lambda spec, owner_rules_text, **kw: build_rules_source(spec),
    )

    # 10 questions: q1..q8 match, q9 (item 1) and q10 (item 2) disagree
    mon_830pm = readback._next_weekday_dt(0, 20, 30)
    sat_times = [(10 + i, 0) for i in range(9)]
    qs = [
        ReadbackQuestion(
            id=f"q{i}",
            question=readback.render_booking_question("Haircut", "Gents", readback._next_weekday_dt(5, h, m)),
            service_id="haircut",
            variant="Gents",
            when_iso=readback._next_weekday_dt(5, h, m).isoformat(),
        )
        for i, (h, m) in enumerate(sat_times, start=1)
    ] + [
        ReadbackQuestion(
            id="q10",
            question=readback.render_booking_question("Beard Trim & Styling", None, mon_830pm),
            service_id="beard-trim",
            when_iso=mon_830pm.isoformat(),
        )
    ]

    raw_ans = [
        ReadbackAnswer(question_id=f"q{i}", available=True, total_price_inr=300, reason="Rs 300", source="raw")
        for i in range(1, 9)
    ] + [
        ReadbackAnswer(question_id="q9", available=True, total_price_inr=350, reason="Rs 350", source="raw"),
        ReadbackAnswer(question_id="q10", available=True, total_price_inr=150, reason="Open till 8:30", source="raw"),
    ]
    pub_first = [
        ReadbackAnswer(question_id=f"q{i}", available=True, total_price_inr=300, reason="Rs 300", source="published")
        for i in range(1, 10)
    ] + [
        ReadbackAnswer(question_id="q10", available=False, total_price_inr=None, reason="Outside hours", source="published"),
    ]
    monkeypatch.setattr(readback, "generate_readback_questions", lambda *a, **kw: qs)
    monkeypatch.setattr(readback, "answer_from_raw", lambda *a, **kw: raw_ans)

    pub_calls = {"n": 0}
    orig_pub = readback.answer_from_published

    def controlled_pub(questions: list[ReadbackQuestion], spec: ShopSpec, **kw: Any) -> list[ReadbackAnswer]:
        pub_calls["n"] += 1
        if pub_calls["n"] == 1:
            return pub_first
        return orig_pub(questions, spec, **kw)

    monkeypatch.setattr(readback, "answer_from_published", controlled_pub)

    hub_app = create_hub_app(
        runtime_url="http://127.0.0.1:8801",
        runtime_token="u5-item2-tok",
        staging_fn=lambda _s, _r: StagingReport(
            provider="local",
            checks=[CheckResult(name="exact_service_quotes", passed=True, detail="ok")],
            failures=[],
        ),
    )
    client = TestClient(hub_app)

    # A. Partial settle: 1=300 settles item 1 -> item 2 stays numbered 2) and header shows "9 match, 1 to confirm."
    client.post("/api/mirror/send", data={"owner_id": "own-stable", "text": ""}, files={"file": ("c.png", b"png", "image/png")})
    client.post("/api/mirror/send", data={"owner_id": "own-stable", "text": "1"})
    r_rb = client.post("/api/mirror/send", data={"owner_id": "own-stable", "text": "Tuesday closed"})
    assert r_rb.json()["state"] == "answering_readback"
    assert "8 match, 2 to confirm." in r_rb.json()["replies"][0]
    assert "1) Haircut (Gents)" in r_rb.json()["replies"][0]
    assert "2) Beard Trim & Styling, Mon 8:30 pm" in r_rb.json()["replies"][0]

    r_part = client.post("/api/mirror/send", data={"owner_id": "own-stable", "text": "1=300"})
    assert r_part.json()["state"] == "answering_readback"
    part_msg = r_part.json()["replies"][0]
    assert "9 match, 1 to confirm." in part_msg
    assert "2) Beard Trim & Styling, Mon 8:30 pm" in part_msg
    assert "Reply 2=open or 2=closed" in part_msg
    assert "1)" not in part_msg

    # Replying with old/wrong number 1=open must NOT settle item 2
    r_wrong_num = client.post("/api/mirror/send", data={"owner_id": "own-stable", "text": "1=open"})
    assert r_wrong_num.json()["state"] == "answering_readback"
    assert "2) Beard Trim & Styling, Mon 8:30 pm" in r_wrong_num.json()["replies"][0]

    # Replying 2=open uses stable item number 2 -> accepted and goes live
    r_ok = client.post("/api/mirror/send", data={"owner_id": "own-stable", "text": "2=open"})
    assert r_ok.json()["state"] == "live"
    assert "10/10 checked, approved by owner on" in r_ok.json()["replies"][0]

    # B. After regen where item 1 settled and item 2 still disagreed -> item 2 keeps number 2 & header "9 match, 1 to confirm."
    pub_calls["n"] = 0
    monkeypatch.setattr(
        readback,
        "answer_from_published",
        lambda questions, spec, **kw: [
            ReadbackAnswer(
                question_id=q.id,
                available=False if q.id == "q10" else True,
                total_price_inr=None if q.id == "q10" else 300,
                reason="Outside operating hours" if q.id == "q10" else "Rs 300",
                source="published",
            )
            for q in questions
        ],
    )
    client.post("/api/mirror/send", data={"owner_id": "own-stable2", "text": ""}, files={"file": ("c.png", b"png", "image/png")})
    client.post("/api/mirror/send", data={"owner_id": "own-stable2", "text": "1"})
    client.post("/api/mirror/send", data={"owner_id": "own-stable2", "text": "Tuesday closed"})
    r_still2 = client.post("/api/mirror/send", data={"owner_id": "own-stable2", "text": "1=300, 2=open"})
    assert r_still2.json()["state"] == "answering_readback"
    still2_msg = r_still2.json()["replies"][0]
    assert "9 match, 1 to confirm." in still2_msg
    assert "Reply 2=closed to keep it as published." in still2_msg
    assert "2) Beard Trim & Styling, Mon 8:30 pm" in still2_msg
    assert "1)" not in still2_msg

    r_close2 = client.post("/api/mirror/send", data={"owner_id": "own-stable2", "text": "2=closed"})
    assert r_close2.json()["state"] == "live"


def test_u5_item3_checking_notice_sent_before_model_call_and_staging(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from signboard.hub import whatsapp

    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "u5-item3-tok")

    rt_app = create_runtime_app(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_client = TestClient(rt_app)
    monkeypatch.setattr(
        pipe_mod.httpx,
        "put",
        lambda url, **kw: rt_client.put(url.replace("http://127.0.0.1:8801", ""), **kw),
    )
    monkeypatch.setattr(extract, "extract_shop_spec", lambda _img: sample_spec)

    events: list[str] = []
    orig_send = whatsapp.send

    def spy_send(to: str, text: str, media_url: str | None = None, bus: Any = None) -> dict[str, Any]:
        if "Checking your prices and rules" in text:
            events.append("checking_notice_sent")
        return orig_send(to, text, media_url=media_url, bus=bus)

    monkeypatch.setattr(whatsapp, "send", spy_send)

    def spy_rules_gen(spec: ShopSpec, owner_rules_text: str, **kw: Any) -> str:
        events.append("rules_gen_called")
        return build_rules_source(spec)

    monkeypatch.setattr(rules_gen, "generate_rules", spy_rules_gen)

    def spy_staging(_s: ShopSpec, _r: str) -> StagingReport:
        events.append("staging_called")
        return StagingReport(
            provider="local",
            checks=[CheckResult(name="exact_service_quotes", passed=True, detail="ok")],
            failures=[],
        )

    def spy_rb(spec: ShopSpec, **kw: Any) -> Any:
        events.append("readback_called")
        q = ReadbackQuestion(id="q1", question="Can I book Haircut (Gents) on Saturday at 6:00 pm, and what is the total price?")
        ans = ReadbackAnswer(question_id="q1", available=True, total_price_inr=300, reason="Rs 300")
        return readback.compare_readback_answers([q], [ans], [ans])

    hub_app = create_hub_app(
        runtime_url="http://127.0.0.1:8801",
        runtime_token="u5-item3-tok",
        staging_fn=spy_staging,
        readback_fn=spy_rb,
    )
    client = TestClient(hub_app)

    client.post("/api/mirror/send", data={"owner_id": "own-notice", "text": ""}, files={"file": ("c.png", b"png", "image/png")})
    client.post("/api/mirror/send", data={"owner_id": "own-notice", "text": "1"})
    events.clear()
    r = client.post("/api/mirror/send", data={"owner_id": "own-notice", "text": "Tuesday closed"})
    assert r.json()["state"] == "live"
    assert events == [
        "checking_notice_sent",
        "rules_gen_called",
        "staging_called",
        "readback_called",
    ]

    # Voice note in awaiting_rules also sends the checking notice BEFORE extract_voice_rules
    monkeypatch.setattr(
        extract,
        "extract_voice_rules",
        lambda *a, **kw: (
            events.append("voice_model_called"),
            extract.VoiceNoteRules(transcript="Tuesday band", rules_text="Tuesday closed"),
        )[1],
    )
    client.post("/api/mirror/send", data={"owner_id": "own-notice-vn", "text": ""}, files={"file": ("c.png", b"png", "image/png")})
    client.post("/api/mirror/send", data={"owner_id": "own-notice-vn", "text": "1"})
    events.clear()
    r_vn = client.post(
        "/api/mirror/send",
        data={"owner_id": "own-notice-vn", "text": ""},
        files={"file": ("vn.ogg", b"OggS\x00\x02", "audio/ogg")},
    )
    assert r_vn.json()["state"] == "live"
    assert events == [
        "checking_notice_sent",
        "voice_model_called",
        "rules_gen_called",
        "staging_called",
        "readback_called",
    ]


def test_u5_item4_saved_rules_prompt_owner_words_only_and_word_boundary_160(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "u5-item4-tok")

    card_with_rules = sample_spec.model_copy(
        update={
            "owner_rules_text": "Walk-in welcome; card-derived promotional terms should never appear here",
        }
    )
    monkeypatch.setattr(extract, "extract_shop_spec", lambda _img: card_with_rules)

    long_voice = (
        "Shaam 6 baje ke baad har service pe 50 rupaye extra lagega, "
        "Tuesday ko poori dukan band rehti hai aur last booking raat 8:30 baje tak "
        "acceptance hoti hai bhaiya ji zaroor yaad rakhna"
    )
    assert len(long_voice) > 160
    monkeypatch.setattr(
        extract,
        "extract_voice_rules",
        lambda *a, **kw: extract.VoiceNoteRules(
            transcript=long_voice,
            rules_text="After 6pm Rs 50 extra; Tuesday closed; last booking 8:30pm",
        ),
    )

    hub_app = create_hub_app(
        runtime_url="http://127.0.0.1:8801",
        runtime_token="u5-item4-tok",
        staging_fn=lambda _s, _r: StagingReport(
            provider="local",
            checks=[CheckResult(name="exact_service_quotes", passed=True, detail="ok")],
            failures=[],
        ),
    )
    client = TestClient(hub_app)

    # Voice note first, then card photo with card-derived owner_rules_text, then approve reading ("1")
    client.post(
        "/api/mirror/send",
        data={"owner_id": "own-words", "text": ""},
        files={"file": ("vn.ogg", b"OggS\x00\x02", "audio/ogg")},
    )
    client.post(
        "/api/mirror/send",
        data={"owner_id": "own-words", "text": ""},
        files={"file": ("c.png", b"png", "image/png")},
    )
    r_app = client.post("/api/mirror/send", data={"owner_id": "own-words", "text": "1"})
    reply = r_app.json()["replies"][0]
    assert reply.startswith("I have your rules: ")
    assert "Walk-in" not in reply
    assert "card-derived" not in reply

    prefix = "I have your rules: "
    suffix = " Reply 1 to keep them, or send more."
    assert reply.endswith(suffix)
    preview = reply[len(prefix) : -len(suffix)]
    assert len(preview) <= 160
    assert preview.endswith("...")
    # Word-boundary cut: prefix before "..." matches a whole-word prefix of long_voice
    body = preview[:-3]
    assert long_voice.startswith(body)
    assert long_voice[len(body)].isspace()



