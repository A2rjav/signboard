"""generate_rules retries when the model returns a module that fails the AST check."""

from __future__ import annotations

import pytest

from signboard import llm, rules_gen
from signboard.demo_shops import get_demo_shop_bundles

GOOD = "CHAIRS = 1\n\n\ndef capacity(start_iso):\n    return CHAIRS\n"
BROKEN = 'def quote(x):\n    return f"unterminated\n'


class _Reply:
    def __init__(self, code: str) -> None:
        self.code = code


def _spec():
    return get_demo_shop_bundles()[0][0]


def test_retry_feeds_the_rejection_back_and_changes_the_prompt(monkeypatch):
    prompts: list[str] = []
    replies = [BROKEN, GOOD]

    def fake_json_call(prompt, schema, fast=False, **kwargs):
        prompts.append(prompt)
        return _Reply(replies[len(prompts) - 1])

    monkeypatch.setattr(llm, "json_call", fake_json_call)
    monkeypatch.setattr(rules_gen, "validate_rules_ast", lambda src: [] if src == GOOD else ["SyntaxError at line 2"])

    assert rules_gen.generate_rules(_spec(), "after 6pm Rs 50 extra") == GOOD
    assert len(prompts) == 2
    assert prompts[0] != prompts[1], "a retry with the same prompt would replay the cached bad reply"
    assert "SyntaxError at line 2" in prompts[1]


def test_gives_up_after_max_attempts(monkeypatch):
    calls: list[str] = []

    def fake_json_call(prompt, schema, fast=False, **kwargs):
        calls.append(prompt)
        return _Reply(BROKEN)

    monkeypatch.setattr(llm, "json_call", fake_json_call)
    with pytest.raises(rules_gen.UnsafeRulesError):
        rules_gen.generate_rules(_spec(), "after 6pm Rs 50 extra")
    assert len(calls) == rules_gen.MAX_GENERATION_ATTEMPTS
