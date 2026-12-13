import json
from datetime import datetime
from pathlib import Path

from signboard import caller_agent as c

SERVICES = json.loads(Path("demo/seeded_spec.json").read_text(encoding="utf-8"))["services"]


def test_pick_service_prefers_variant_and_avoids_extra_qualifiers():
    svc, variant = c._pick_service("Men's haircut tomorrow 6pm", SERVICES)
    assert svc["id"] == "haircut-gents-ladies" and variant == "Gents"


def test_parse_when_tomorrow_pm():
    now = datetime(2026, 12, 13, 12, 0, tzinfo=c.IST)
    assert c._parse_when("haircut tomorrow 6pm", now) == ("2026-12-14", "18:00")


def test_planner_sequence_ends_in_request_booking():
    now = datetime(2026, 12, 13, 12, 0, tzinfo=c.IST)
    need = "Men's haircut tomorrow 6pm"
    hist = [{"name": "list_services", "args": {}, "out": {"services": SERVICES}}]
    assert c._planned_call(need, hist, now)["name"] == "get_price"
    hist.append({"name": "get_price", "args": {}, "out": {"ok": True}})
    assert c._planned_call(need, hist, now)["name"] == "check_slots"
    hist.append({"name": "check_slots", "args": {}, "out": {"slots": [{"start": "2026-12-14T18:00:00+05:30"}]}})
    call = c._planned_call(need, hist, now)
    assert call["name"] == "request_booking" and call["args"]["start"] == "2026-12-14T18:00:00+05:30"
