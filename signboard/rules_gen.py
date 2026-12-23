"""Generate and AST-validate shop pricing rules modules."""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

from pydantic import BaseModel

from signboard.config import get_settings
from signboard.models import ShopSpec

ALLOWED_IMPORTS = {"datetime", "math"}
FORBIDDEN_NAMES = {
    "open",
    "exec",
    "eval",
    "compile",
    "__import__",
    "globals",
    "locals",
    "getattr",
    "setattr",
    "delattr",
    "input",
    "breakpoint",
}
REQUIRED_FUNCTIONS = {"quote", "is_open", "capacity", "unknown_policies"}


class GeneratedRules(BaseModel):
    code: str


class UnsafeRulesError(ValueError):
    """Raised when generated rules.py fails static AST or contract checks."""


def validate_rules_ast(source: str) -> list[str]:
    """Validate rules.py source statically with AST. Returns list of violations (empty = safe)."""
    violations: list[str] = []
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [f"SyntaxError at line {exc.lineno}: {exc.msg}"]

    defined_funcs: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root not in ALLOWED_IMPORTS:
                    violations.append(f"Forbidden import: {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if root not in ALLOWED_IMPORTS:
                violations.append(f"Forbidden import from: {node.module}")
        elif isinstance(node, ast.Name):
            if node.id in FORBIDDEN_NAMES:
                violations.append(f"Forbidden name: {node.id}")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__"):
                violations.append(f"Forbidden dunder attribute access: {node.attr}")

    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            defined_funcs.add(node.name)

    missing = sorted(REQUIRED_FUNCTIONS - defined_funcs)
    if missing:
        violations.append(f"Missing required functions: {', '.join(missing)}")

    return violations


def _strip_code_fences(code: str) -> str:
    text = code.strip()
    match = re.match(r"^```(?:python)?\s*\n(.*?)\n```$", text, flags=re.DOTALL)
    if match:
        return match.group(1).strip() + "\n"
    return text + ("\n" if not text.endswith("\n") else "")


def _build_rules_prompt(
    spec: ShopSpec,
    owner_rules_text: str,
    failures: list[str] | None = None,
) -> str:
    spec_json = json.dumps(spec.model_dump(exclude={"is_demo"}), indent=2, ensure_ascii=False)
    failure_block = ""
    if failures:
        joined = "\n".join(f"- {f}" for f in failures)
        failure_block = f"""
PREVIOUS STAGING FAILURES TO FIX:
{joined}
Fix every one of these failures in the new code.
"""

    return f"""Write a self-contained Python module for this shop's pricing and scheduling rules.

SHOP SPEC (JSON):
{spec_json}

OWNER FREE-TEXT RULES:
{owner_rules_text or "No extra rules specified."}
{failure_block}

STRICT REQUIREMENTS:
1. Allowed imports ONLY: `datetime` and `math` (e.g., `import datetime`, `import math`, `from datetime import datetime, timedelta, timezone`). NO other imports (no typing, re, json, os, sys, etc.).
2. Forbidden names: open, exec, eval, compile, __import__, globals, locals, getattr, setattr, input. Never access any attribute starting with `__`.
3. Define these exact 4 top-level functions (keep any small helpers nested inside them or avoid extra top-level functions if unnecessary, though internal `_` helpers are okay):

   def quote(service_id: str, variant: str | None, start_iso: str, extras: list[str]) -> dict:
       # Validate service_id exists in the shop spec (case-insensitive / slug match).
       # If service has variants, require a matching variant (case-insensitive substring or exact match);
       # if variant is None when variants exist, return ok=False with reason listing valid variants.
       # If variant is provided for a service with no variants (and doesn't match), return ok=False with clear reason.
       # Validate start_iso parses as an ISO-8601 datetime (support both naive and offset-aware strings, treating naive or converting offset to IST +05:30).
       # Reject past dates? Note: quote() should work for checking prices on valid future/current dates, and if start_iso is invalid ISO format return ok=False.
       # Check is_open(start_iso, duration_min) OR apply time-based surcharges from owner_rules_text (e.g. after 7pm ₹50 extra -> add +50 when hour >= 19).
       # IMPORTANT: Every service/variant MUST quote its exact listed price during normal open hours! Never return price 0 or None when ok=True.
       # Return dict: {{"ok": bool, "price_inr": int | None, "breakdown": list[str], "reason": str | None}}

   def is_open(start_iso: str, duration_min: int) -> dict:
       # Parse start_iso (assume IST +05:30 if naive, or convert to +05:30).
       # Check closed_days (weekday(): 0=Mon..6=Sun) from spec AND owner_rules_text (e.g., Tuesday closed -> weekday 1).
       # Check opening/closing hours from spec:
       # - Reject if start time < open or overlapping any break.
       # - If spec.hours.latest_booking is set (not null, e.g. "20:30"), a booking starting at or before latest_booking (start_time <= latest_booking, inclusive!) is OPEN even if start + duration_min extends past spec.hours.close (latest_booking wins over the closing/duration check); bookings starting strictly after latest_booking (start_time > latest_booking) are CLOSED.
       # - If spec.hours.latest_booking is null, check start + duration_min <= close (and any latest-booking time in owner_rules_text inclusively: start_time <= latest_booking).
       # Reject duration_min <= 0.
       # Return dict: {{"ok": bool, "reason": str | None}}

   def capacity(start_iso: str) -> int:
       # Return integer number of chairs from owner_rules_text if mentioned, else spec.chairs.

   def unknown_policies() -> list[str]:
       # Return a list of 0 to 3 short clarifying questions for the owner about ambiguities not explicitly stated in the spec or owner_rules_text (e.g. "Is bridal makeup available by appointment?"). If everything is clear, return [].

4. Embed the shop's service catalog, hours, and chair count directly as Python dicts/constants inside the module so it runs with zero external files or environment variables.
5. Handle `extras` safely (ignore unknown/empty extras unless a specific rule applies, never crash on non-ASCII or long strings).
6. Return ONLY valid Python source code in the `code` field.
"""


MAX_GENERATION_ATTEMPTS = 3


def generate_rules(
    spec: ShopSpec,
    owner_rules_text: str,
    failures: list[str] | None = None,
    fast: bool = False,
) -> str:
    """Generate rules.py source using Gemini and validate it via AST."""
    from signboard import llm

    # A generated module that fails the AST check is fed back to the model as a failure.
    # The changed prompt also changes the cache key, so a bad cached reply cannot be replayed.
    feedback = list(failures or [])
    violations: list[str] = []
    for _attempt in range(MAX_GENERATION_ATTEMPTS):
        prompt = _build_rules_prompt(
            spec=spec, owner_rules_text=owner_rules_text, failures=feedback or None
        )
        result = llm.json_call(prompt=prompt, schema=GeneratedRules, fast=fast)
        code = _strip_code_fences(result.code)
        violations = validate_rules_ast(code)
        if not violations:
            return code
        feedback = feedback + [f"Previous attempt was rejected: {v}" for v in violations]
    raise UnsafeRulesError("; ".join(violations))


def save_rules_version(slug: str, rules_source: str, version: int | None = None) -> Path:
    """Persist rules_v<n>.py under data/shops/<slug>/ and return its path."""
    settings = get_settings()
    shop_dir = settings.shop_dir(slug)
    if version is None:
        existing = sorted(shop_dir.glob("rules_v*.py"))
        nums = []
        for path in existing:
            m = re.match(r"rules_v(\d+)\.py$", path.name)
            if m:
                nums.append(int(m.group(1)))
        version = (max(nums) + 1) if nums else 1
    out_path = shop_dir / f"rules_v{version}.py"
    out_path.write_text(rules_source, encoding="utf-8")
    return out_path
