"""Execute a shop's generated rules.py in a sandboxed subprocess."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from signboard.rules_gen import UnsafeRulesError, validate_rules_ast

_RUNNER_SCRIPT = r"""
import importlib.util
import json
import sys
import types

def main():
    rules_path = sys.argv[1]
    req = json.loads(sys.stdin.read())
    fn_name = req["fn"]
    kwargs = req.get("kwargs", {})
    if sys.version_info < (3, 10):
        with open(rules_path, "r", encoding="utf-8") as f:
            src = f.read()
        if "from __future__ import annotations" not in src:
            src = "from __future__ import annotations\n" + src
        mod = types.ModuleType("shop_rules")
        exec(compile(src, rules_path, "exec"), mod.__dict__)
    else:
        spec = importlib.util.spec_from_file_location("shop_rules", rules_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    fn = getattr(mod, fn_name)
    result = fn(**kwargs)
    sys.stdout.write(json.dumps({"ok": True, "result": result}))

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        sys.stdout.write(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
        sys.exit(0)
"""


class RulesWorkerError(RuntimeError):
    """Raised when rules execution fails or times out."""


def _minimal_env() -> dict[str, str]:
    """Return an empty environment, preserving only minimal Windows startup vars."""
    if os.name == "nt":
        env: dict[str, str] = {}
        for key in ("SYSTEMROOT", "PATH"):
            val = os.environ.get(key)
            if val:
                env[key] = val
        return env
    return {}


def call_rules(
    rules_path: str | Path,
    fn_name: str,
    timeout_s: float = 3.0,
    **kwargs: Any,
) -> Any:
    """Invoke a function in rules.py in an isolated subprocess with a 3s timeout."""
    path = Path(rules_path)
    if not path.exists():
        raise RulesWorkerError(f"Rules file not found: {path}")

    source = path.read_text(encoding="utf-8")
    violations = validate_rules_ast(source)
    if violations:
        raise UnsafeRulesError(f"Unsafe rules rejected: {'; '.join(violations)}")

    payload = json.dumps({"fn": fn_name, "kwargs": kwargs})
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-c", _RUNNER_SCRIPT, str(path)],
            input=payload,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=timeout_s,
            env=_minimal_env(),
        )
    except subprocess.TimeoutExpired as exc:
        raise RulesWorkerError(f"Rules function '{fn_name}' timed out after {timeout_s}s") from exc

    if proc.returncode != 0 and not proc.stdout.strip():
        err = proc.stderr.strip() or f"Exit code {proc.returncode}"
        raise RulesWorkerError(f"Rules subprocess failed: {err}")

    try:
        data = json.loads(proc.stdout.strip())
    except json.JSONDecodeError as exc:
        raise RulesWorkerError(
            f"Invalid JSON from rules worker: {proc.stdout[:200]!r} stderr={proc.stderr[:200]!r}"
        ) from exc

    if not data.get("ok"):
        raise RulesWorkerError(data.get("error", "Unknown rules execution error"))
    return data["result"]


def quote(
    rules_path: str | Path,
    service_id: str,
    variant: str | None,
    start_iso: str,
    extras: list[str] | None = None,
) -> dict[str, Any]:
    return call_rules(
        rules_path,
        "quote",
        service_id=service_id,
        variant=variant,
        start_iso=start_iso,
        extras=extras or [],
    )


def is_open(
    rules_path: str | Path,
    start_iso: str,
    duration_min: int,
) -> dict[str, Any]:
    return call_rules(
        rules_path,
        "is_open",
        start_iso=start_iso,
        duration_min=duration_min,
    )


def capacity(rules_path: str | Path, start_iso: str) -> int:
    return int(call_rules(rules_path, "capacity", start_iso=start_iso))


def unknown_policies(rules_path: str | Path) -> list[str]:
    res = call_rules(rules_path, "unknown_policies")
    return [str(q) for q in (res or [])]
