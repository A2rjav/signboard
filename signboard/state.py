"""Persistent non-env runtime state stored in data/state.json.

Stores sponsor trial/owner keys (never printed), deployed BoxLite URLs/IDs,
and Wellknown registered shop handles/IDs.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

from signboard.config import get_settings
from signboard.models import StagingReport

_LOCK = threading.RLock()


def state_path() -> Path:
    """Return the path to data/state.json under the configured data_dir."""
    return get_settings().data_dir / "state.json"


def load_state() -> dict[str, Any]:
    """Load data/state.json if present, returning an empty dict otherwise."""
    path = state_path()
    with _LOCK:
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}


def save_state(state: dict[str, Any]) -> dict[str, Any]:
    """Atomically write data/state.json."""
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(state, indent=2, ensure_ascii=False)
    with _LOCK:
        fd, tmp_name = tempfile.mkstemp(prefix=".state_", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    return state


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def update_state(patch: dict[str, Any]) -> dict[str, Any]:
    """Deep-merge patch into data/state.json and persist it."""
    with _LOCK:
        current = load_state()
        merged = _deep_merge(current, patch)
        return save_state(merged)


def clear_remote_deployment_state(path_override: Path | None = None) -> dict[str, Any]:
    """Remove stale remote BoxLite / Wellknown deployment entries from state.json."""
    target = path_override or state_path()
    with _LOCK:
        if not target.exists():
            return {}
        try:
            current = json.loads(target.read_text(encoding="utf-8"))
            if not isinstance(current, dict):
                return {}
        except (OSError, json.JSONDecodeError):
            return {}
        for key in ("RUNTIME_PUBLIC_URL", "HUB_PUBLIC_URL", "boxlite"):
            current.pop(key, None)
        wk = current.get("wellknown")
        if isinstance(wk, dict):
            for wk_key in ("shops", "handles", "agent_ids", "verify_tokens"):
                wk.pop(wk_key, None)
            if not wk:
                current.pop("wellknown", None)
        if path_override is None:
            return save_state(current)
        _atomic_write_text(
            target,
            json.dumps(current, indent=2, ensure_ascii=False),
            prefix=".state_",
        )
        return current


def record_wellknown_shop(slug: str, info: dict[str, Any]) -> dict[str, Any]:
    """Persist a Wellknown-registered shop record and its handle/id in data/state.json."""
    with _LOCK:
        state = load_state()
        wk = dict(state.get("wellknown") or {})
        shops = dict(wk.get("shops") or {})
        shops[slug] = info
        wk["shops"] = shops

        handles = list(wk.get("handles") or [])
        handle = info.get("handle")
        if handle and handle not in handles:
            handles.append(handle)
        wk["handles"] = handles

        agent_ids = list(wk.get("agent_ids") or [])
        agent_id = info.get("agent_id")
        if agent_id and agent_id not in agent_ids:
            agent_ids.append(agent_id)
        wk["agent_ids"] = agent_ids

        state["wellknown"] = wk
        return save_state(state)


def get_wellknown_filters() -> tuple[set[str], set[str], dict[str, dict[str, Any]]]:
    """Return (handles, agent_ids, shops_by_slug) from data/state.json."""
    state = load_state()
    wk = state.get("wellknown") or {}
    handles = {str(h) for h in (wk.get("handles") or []) if h}
    agent_ids = {str(a) for a in (wk.get("agent_ids") or []) if a}
    shops = wk.get("shops") or {}
    for info in shops.values():
        if isinstance(info, dict):
            if info.get("handle"):
                handles.add(str(info["handle"]))
            if info.get("agent_id"):
                agent_ids.add(str(info["agent_id"]))
    return handles, agent_ids, shops


def staging_report_path(slug: str) -> Path:
    """Return the path to data/shops/<slug>/staging_report.json."""
    return get_settings().shop_dir(slug) / "staging_report.json"


def staging_history_path(slug: str) -> Path:
    """Return the path to data/shops/<slug>/staging_history.json."""
    return get_settings().shop_dir(slug) / "staging_history.json"


def _atomic_write_text(path: Path, payload: str, prefix: str = ".tmp_") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        fd, tmp_name = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    return path


def load_staging_history(slug: str) -> list[dict[str, Any]]:
    """Load all persisted staging attempts for a shop."""
    path = staging_history_path(slug)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def append_staging_attempts(slug: str, new_attempts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Append staging attempts to data/shops/<slug>/staging_history.json with sequential attempt numbers."""
    with _LOCK:
        history = load_staging_history(slug)
        next_num = (max((int(a.get("attempt") or 0) for a in history), default=0)) + 1
        for raw in new_attempts:
            entry = dict(raw)
            entry["attempt"] = next_num
            next_num += 1
            history.append(entry)
        _atomic_write_text(
            staging_history_path(slug),
            json.dumps(history, indent=2, ensure_ascii=False),
            prefix=".history_",
        )
        return history


def save_staging_report(slug: str, report: StagingReport) -> Path:
    """Persist the latest StagingReport for a shop atomically."""
    return _atomic_write_text(
        staging_report_path(slug),
        report.model_dump_json(indent=2),
        prefix=".report_",
    )


def load_staging_report(slug: str) -> StagingReport | None:
    """Load the persisted StagingReport for a shop, merging full attempt history if present."""
    path = staging_report_path(slug)
    if not path.is_file():
        return None
    try:
        report = StagingReport.model_validate_json(path.read_text(encoding="utf-8"))
        history = load_staging_history(slug)
        if history:
            report = report.model_copy(update={"attempts": history})
        return report
    except Exception:
        return None


def load_all_staging_reports() -> dict[str, StagingReport]:
    """Load persisted staging reports for all shops under shops_dir."""
    shops_dir = get_settings().shops_dir
    reports: dict[str, StagingReport] = {}
    if not shops_dir.is_dir():
        return reports
    for shop_dir in sorted(shops_dir.iterdir()):
        if not shop_dir.is_dir():
            continue
        rep_file = shop_dir / "staging_report.json"
        if rep_file.is_file():
            try:
                reports[shop_dir.name] = StagingReport.model_validate_json(
                    rep_file.read_text(encoding="utf-8")
                )
            except Exception:
                continue
    return reports
