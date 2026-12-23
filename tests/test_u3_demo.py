"""Tests for Task U3-DEMO fixes."""

from __future__ import annotations

import types as pytypes
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from signboard import extract, llm, readback, rules_gen
from signboard.hub import pipeline as pipe_mod
from signboard.hub.app import create_hub_app
from signboard.models import (
    CheckResult,
    ReadbackAnswer,
    ReadbackQuestion,
    ShopSpec,
    StagingReport,
)
from signboard.runtime.app import create_runtime_app
from tests.conftest import SAMPLE_RULES_SOURCE


def test_llm_retry_backoff_and_fast_fallback(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("GEMINI_MODEL", "gemini-primary")
    monkeypatch.setenv("GEMINI_MODEL_FAST", "gemini-fast")

    sleeps: list[float] = []
    monkeypatch.setattr(llm.time, "sleep", lambda s: sleeps.append(float(s)))

    # 1. Image / json_call path: 4x 503 on primary -> fallback to gemini-fast succeeds
    calls: list[str] = []

    class _FakeModels:
        def generate_content(self, *, model: str, contents: Any, config: Any) -> Any:
            calls.append(model)
            if model == "gemini-primary":
                raise RuntimeError("503 UNAVAILABLE: high demand")
            return pytypes.SimpleNamespace(text=sample_spec.model_dump_json())

    monkeypatch.setattr(llm, "get_client", lambda: pytypes.SimpleNamespace(models=_FakeModels()))

    spec_out = extract.extract_shop_spec(b"\x89PNG\r\n\x1a\nfake")
    assert spec_out.name == sample_spec.name
    assert calls == [
        "gemini-primary",
        "gemini-primary",
        "gemini-primary",
        "gemini-primary",
        "gemini-fast",
    ]
    assert sleeps == [2.0, 5.0, 10.0]

    # 2. Audio / json_call_media path: TimeoutError + 429 on primary -> fallback to gemini-fast succeeds
    sleeps.clear()
    calls.clear()
    vn_json = extract.VoiceNoteRules(
        transcript="Tuesday closed",
        rules_text="Tuesday closed",
        open_questions=[],
    ).model_dump_json()

    class _FakeMediaModels:
        def generate_content(self, *, model: str, contents: Any, config: Any) -> Any:
            calls.append(model)
            if model == "gemini-primary":
                if len(calls) <= 2:
                    raise TimeoutError("Request timed out")
                raise RuntimeError("429 RESOURCE_EXHAUSTED")
            return pytypes.SimpleNamespace(text=vn_json)

    monkeypatch.setattr(llm, "get_client", lambda: pytypes.SimpleNamespace(models=_FakeMediaModels()))

    vn_out = extract.extract_voice_rules(b"OggS-audio", mime_type="audio/ogg")
    assert vn_out.transcript == "Tuesday closed"
    assert calls == [
        "gemini-primary",
        "gemini-primary",
        "gemini-primary",
        "gemini-primary",
        "gemini-fast",
    ]
    assert sleeps == [2.0, 5.0, 10.0]


def test_readback_outage_no_500_keeps_not_live_and_retry_recovers(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "u3-tok")

    rt_app = create_runtime_app(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_client = TestClient(rt_app)
    monkeypatch.setattr(
        pipe_mod.httpx,
        "put",
        lambda url, **kw: rt_client.put(url.replace("http://127.0.0.1:8801", ""), **kw),
    )
    monkeypatch.setattr(extract, "extract_shop_spec", lambda _img: sample_spec)
    monkeypatch.setattr(rules_gen, "generate_rules", lambda *a, **kw: SAMPLE_RULES_SOURCE)

    rb_state = {"fail": True, "calls": 0}

    def flaky_readback(spec: ShopSpec, **kw: Any) -> Any:
        rb_state["calls"] += 1
        if rb_state["fail"]:
            raise RuntimeError("503 UNAVAILABLE: model overloaded")
        q = ReadbackQuestion(id="q1", question="Haircut Gents?", service_id="haircut", variant="Gents", category="pricing")
        ans = ReadbackAnswer(question_id="q1", answer="₹300", price_inr=300, available=True)
        return readback.compare_readback_answers([q], [ans], [ans])

    hub_app = create_hub_app(
        runtime_url="http://127.0.0.1:8801",
        runtime_token="u3-tok",
        staging_fn=lambda _s, _r: StagingReport(
            provider="local",
            checks=[CheckResult(name="exact_service_quotes", passed=True, detail="ok")],
            failures=[],
        ),
        readback_fn=flaky_readback,
    )
    hub_client = TestClient(hub_app)

    hub_client.post(
        "/api/mirror/send",
        data={"owner_id": "owner-outage", "text": ""},
        files={"file": ("card.png", b"png", "image/png")},
    )
    hub_client.post("/api/mirror/send", data={"owner_id": "owner-outage", "text": "1"})

    # Trigger read-back during outage -> NO 500, state unchanged ('awaiting_rules'), shop NOT live!
    r_fail = hub_client.post(
        "/api/mirror/send",
        data={"owner_id": "owner-outage", "text": "Tuesday closed, after 7pm ₹50 extra"},
    )
    assert r_fail.status_code == 200
    body_fail = r_fail.json()
    assert body_fail["state"] == "awaiting_rules"
    assert body_fail["replies"] == ["The check could not finish just now. Reply RETRY in a minute."]
    assert rt_app.state.store.get_shop("shree-salon") is None

    # Model recovers -> RETRY reruns read-back from saved inputs and goes live!
    rb_state["fail"] = False
    r_retry = hub_client.post("/api/mirror/send", data={"owner_id": "owner-outage", "text": "RETRY"})
    assert r_retry.status_code == 200
    body_retry = r_retry.json()
    assert body_retry["state"] == "live"
    assert "You're live ✅" in body_retry["replies"][0]
    assert rt_app.state.store.get_shop("shree-salon") is not None

    # /api/demo/send-photo and /twilio/whatsapp also never 500 even if extract crashes
    monkeypatch.setattr(extract, "extract_shop_spec", lambda _img: (_ for _ in ()).throw(RuntimeError("503 UNAVAILABLE")))
    r_demo = hub_client.post("/api/demo/send-photo?owner_id=owner-demo-err")
    assert r_demo.status_code == 200
    assert r_demo.json()["state"] == "new"

    r_tw = hub_client.post(
        "/twilio/whatsapp",
        data={"From": "whatsapp:+919876543210", "Body": "hi", "NumMedia": "0"},
    )
    assert r_tw.status_code == 200


def test_readback_incremental_recheck_only_touched_questions(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "inc-tok")

    rt_app = create_runtime_app(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_client = TestClient(rt_app)
    monkeypatch.setattr(
        pipe_mod.httpx,
        "put",
        lambda url, **kw: rt_client.put(url.replace("http://127.0.0.1:8801", ""), **kw),
    )
    monkeypatch.setattr(extract, "extract_shop_spec", lambda _img: sample_spec)
    monkeypatch.setattr(rules_gen, "generate_rules", lambda *a, **kw: SAMPLE_RULES_SOURCE)

    qs = [
        ReadbackQuestion(id="q1", question="What is Haircut (Gents)?", service_id="haircut", variant="Gents", category="pricing"),
        ReadbackQuestion(id="q2", question="What is Beard Trim?", service_id="beard-trim", category="pricing"),
        ReadbackQuestion(id="q3", question="How many chairs?", category="capacity"),
    ]
    gen_calls = {"n": 0}
    raw_calls: list[list[str]] = []
    pub_calls: list[list[str]] = []

    def fake_gen_qs(*a: Any, **kw: Any) -> list[ReadbackQuestion]:
        gen_calls["n"] += 1
        return qs

    def fake_raw(questions: list[ReadbackQuestion], **kw: Any) -> list[ReadbackAnswer]:
        raw_calls.append([q.id for q in questions])
        return [
            ReadbackAnswer(question_id="q1", answer="₹300", price_inr=300, available=True, source="raw"),
            ReadbackAnswer(question_id="q2", answer="₹150", price_inr=150, available=True, source="raw"),
            ReadbackAnswer(question_id="q3", answer="2 chairs", available=True, source="raw"),
        ][: len(questions)] if [q.id for q in questions] == ["q1", "q2", "q3"] else [
            ReadbackAnswer(question_id=q.id, answer="₹300", price_inr=300, available=True, source="raw")
            for q in questions
        ]

    def fake_pub(questions: list[ReadbackQuestion], spec: ShopSpec, **kw: Any) -> list[ReadbackAnswer]:
        pub_calls.append([q.id for q in questions])
        if len(pub_calls) == 1:
            return [
                ReadbackAnswer(question_id="q1", answer="₹800", price_inr=800, available=True, source="published"),
                ReadbackAnswer(question_id="q2", answer="₹150", price_inr=150, available=True, source="published"),
                ReadbackAnswer(question_id="q3", answer="2 chairs", available=True, source="published"),
            ]
        return [
            ReadbackAnswer(question_id=q.id, answer="₹300", price_inr=300, available=True, source="published")
            for q in questions
        ]

    monkeypatch.setattr(readback, "generate_readback_questions", fake_gen_qs)
    monkeypatch.setattr(readback, "answer_from_raw", fake_raw)
    monkeypatch.setattr(readback, "answer_from_published", fake_pub)

    hub_app = create_hub_app(
        runtime_url="http://127.0.0.1:8801",
        runtime_token="inc-tok",
        staging_fn=lambda _s, _r: StagingReport(
            provider="local",
            checks=[CheckResult(name="exact_service_quotes", passed=True, detail="ok")],
            failures=[],
        ),
    )
    hub_client = TestClient(hub_app)

    hub_client.post(
        "/api/mirror/send",
        data={"owner_id": "owner-inc", "text": ""},
        files={"file": ("card.png", b"png", "image/png")},
    )
    hub_client.post("/api/mirror/send", data={"owner_id": "owner-inc", "text": "1"})
    r1 = hub_client.post("/api/mirror/send", data={"owner_id": "owner-inc", "text": "Tuesday closed"})
    assert r1.json()["state"] == "answering_readback"
    assert gen_calls["n"] == 1
    assert raw_calls == [["q1", "q2", "q3"]]
    assert pub_calls == [["q1", "q2", "q3"]]

    # Owner answers only q1 -> only q1 is re-checked (q2 and q3 are NOT rerun, questions NOT regenerated)
    r2 = hub_client.post("/api/mirror/send", data={"owner_id": "owner-inc", "text": "1=300"})
    assert r2.json()["state"] == "live"
    assert "3/3 checked, approved by owner on" in r2.json()["replies"][0]
    assert gen_calls["n"] == 1
    assert raw_calls == [["q1", "q2", "q3"], ["q1"]]
    assert pub_calls == [["q1", "q2", "q3"], ["q1"]]
