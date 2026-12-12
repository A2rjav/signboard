"""BoxLite Cloud REST API adapter.

Uses only endpoints documented in ``docs/vendor/boxlite/llms-full.txt``,
``docs/vendor/boxlite/cloud.txt``, and ``docs/vendor/boxlite/cloud2.txt``.
"""

from __future__ import annotations

import base64
import io
import os
import shlex
import tarfile
import time
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv

load_dotenv()

DEFAULT_REST_URL = "https://api.boxlite.ai"
DEFAULT_IMAGE = "python:3.12-slim"
DEFAULT_TIMEOUT = 60.0


class BoxliteError(RuntimeError):
    """Raised when BoxLite Cloud returns an error or BOXLITE_API_KEY is missing."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def _base_url() -> str:
    return (os.environ.get("BOXLITE_REST_URL") or DEFAULT_REST_URL).rstrip("/")


def _require_api_key() -> str:
    load_dotenv()
    key = (os.environ.get("BOXLITE_API_KEY") or "").strip()
    if not key:
        raise BoxliteError(
            "BOXLITE_API_KEY is not set. Create a key (blk_live_...) in the "
            "BoxLite Cloud console at https://app.boxlite.ai -> API Keys -> Create Key, "
            "then add BOXLITE_API_KEY=... to .env."
        )
    return key


def _request(
    method: str,
    path: str,
    *,
    api_key: str,
    json_body: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> Any:
    url = f"{_base_url()}{path}"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
    }
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.request(method, url, json=json_body, params=params, headers=headers)
    except httpx.HTTPError as exc:
        raise BoxliteError(f"BoxLite request {method} {path} failed: {exc}") from exc

    if resp.status_code >= 400:
        msg = resp.text.strip() or f"HTTP {resp.status_code}"
        try:
            payload = resp.json()
            if isinstance(payload, dict):
                msg = payload.get("message") or payload.get("detail") or msg
        except Exception:
            pass
        raise BoxliteError(
            f"BoxLite {method} {path} failed ({resp.status_code}): {msg}",
            status_code=resp.status_code,
        )

    if not resp.content:
        return {}
    try:
        return resp.json()
    except Exception:
        return {"raw": resp.text}


def _list_boxes(api_key: str) -> list[dict[str, Any]]:
    # Doc: docs/vendor/boxlite/llms-full.txt (cloud/rest-api, "Make a read-only Box API request"):
    #   GET https://api.boxlite.ai/v1/boxes
    data = _request("GET", "/v1/boxes", api_key=api_key)
    if isinstance(data, list):
        return [b for b in data if isinstance(b, dict)]
    if isinstance(data, dict):
        for key in ("boxes", "items", "data"):
            val = data.get(key)
            if isinstance(val, list):
                return [b for b in val if isinstance(b, dict)]
    return []


def _box_id_from(info: dict[str, Any]) -> str:
    box_id = info.get("id") or info.get("box_id")
    if not box_id:
        raise BoxliteError(f"BoxLite response missing box id: {info}")
    return str(box_id)


def ensure_box(
    name: str = "signboard-runtime",
    *,
    image: str = DEFAULT_IMAGE,
    auto_stop_minutes: int = 0,
) -> dict[str, Any]:
    """Return an existing box by name, or create one with inbound enabled and auto_stop configured."""
    api_key = _require_api_key()
    for box in _list_boxes(api_key):
        if box.get("name") == name or box.get("id") == name or box.get("box_id") == name:
            return box

    # Doc: docs/vendor/boxlite/llms-full.txt (cloud/box-lifecycle, cloud/network-policy, cloud/rest-api):
    #   POST https://api.boxlite.ai/v1/boxes
    #   auto_stop=0 disables the 900s Cloud idle-stop default; auto_delete=0 keeps disk;
    #   network.inbound.mode="enabled" opens inbound access (required for tunnels/preview URLs).
    # Assumption: POST /v1/boxes accepts `name` alongside BoxOptions fields (SDK passes name on rt.create).
    body: dict[str, Any] = {
        "name": name,
        "image": image,
        "auto_stop": max(0, int(auto_stop_minutes)) * 60,
        "auto_delete": 0,
        "auto_resume": True,
        "network": {"inbound": {"mode": "enabled"}},
    }
    created = _request("POST", "/v1/boxes", api_key=api_key, json_body=body, timeout=90.0)
    if not isinstance(created, dict):
        raise BoxliteError(f"Unexpected create box response: {created}")
    return created


def exec(
    box_id: str,
    cmd: list[str] | str,
    *,
    wait: bool = True,
    timeout_s: float = 120.0,
) -> dict[str, Any]:
    """Run a command in a BoxLite box via POST /v1/boxes/{id}/exec and optionally poll completion."""
    api_key = _require_api_key()
    if isinstance(cmd, str):
        command = "sh"
        args = ["-c", cmd]
    else:
        if not cmd:
            raise ValueError("cmd must not be empty")
        command = cmd[0]
        args = list(cmd[1:])

    # Doc: docs/vendor/boxlite/llms-full.txt (cloud/data-across-boxes REST example):
    #   POST ${BOXLITE_REST_URL}/v1/boxes/${ID}/exec {"command":"sh","args":["-c","..."]} -> {"id": exec_id}
    started = _request(
        "POST",
        f"/v1/boxes/{box_id}/exec",
        api_key=api_key,
        json_body={"command": command, "args": args},
    )
    if not wait or not isinstance(started, dict) or not started.get("id"):
        return started if isinstance(started, dict) else {"result": started}

    exec_id = str(started["id"])
    deadline = time.monotonic() + timeout_s
    # Doc: docs/vendor/boxlite/llms-full.txt (cloud/data-across-boxes REST example):
    #   GET ${BOXLITE_REST_URL}/v1/boxes/${ID}/executions/${EXEC_ID} -> {"state": "completed", ...}
    while time.monotonic() < deadline:
        status_obj = _request(
            "GET",
            f"/v1/boxes/{box_id}/executions/{exec_id}",
            api_key=api_key,
        )
        if isinstance(status_obj, dict):
            state = str(status_obj.get("state") or status_obj.get("status") or "").lower()
            if state in {"completed", "failed", "error", "cancelled", "exited"}:
                return status_obj
        time.sleep(1.0)
    raise BoxliteError(f"Timed out waiting for BoxLite execution {exec_id} on box {box_id}")


def upload_dir(box_id: str, local_dir: Path | str, remote_dir: str) -> dict[str, Any]:
    """Upload a local directory to remote_dir inside the box over documented REST exec.

    Note: ``docs/vendor/boxlite/llms-full.txt`` documents ``copy_in`` in the Python SDK
    and ``uploadFiles`` in MCP, but no REST ``/files`` path; therefore we tar+base64 the
    directory and unpack via ``POST /v1/boxes/{id}/exec`` (as in
    ``docs/vendor/boxlite/llms-full.txt`` ``use-cases/sandboxed-web-app``).
    """
    src = Path(local_dir).resolve()
    if not src.is_dir():
        raise BoxliteError(f"local_dir does not exist or is not a directory: {local_dir}")

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for path in sorted(src.rglob("*")):
            rel = path.relative_to(src)
            if any(part in {".git", ".venv", "__pycache__", ".pytest_cache"} for part in rel.parts):
                continue
            tf.add(path, arcname=rel.as_posix(), recursive=False)

    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    tmp_b64 = "/tmp/_signboard_upload.b64"
    exec(box_id, f"rm -f {shlex.quote(tmp_b64)} && mkdir -p {shlex.quote(remote_dir)}")

    chunk_size = 32768
    for i in range(0, len(b64), chunk_size):
        chunk = b64[i : i + chunk_size]
        exec(box_id, f"printf '%s' {shlex.quote(chunk)} >> {shlex.quote(tmp_b64)}")

    res = exec(
        box_id,
        f"base64 -d {shlex.quote(tmp_b64)} | tar -xz -C {shlex.quote(remote_dir)} "
        f"&& rm -f {shlex.quote(tmp_b64)}",
    )
    return {"box_id": box_id, "remote_dir": remote_dir, "bytes": len(buf.getvalue()), "exec": res}


def public_url(box_id: str, port: int) -> str:
    """Expose a running service port on a public BoxLite HTTPS preview URL."""
    api_key = _require_api_key()

    # Doc: docs/vendor/boxlite/cloud.txt ("Make a box public or private"):
    #   POST /api/box/{boxIdOrName}/public/{isPublic}
    _request("POST", f"/api/box/{box_id}/public/true", api_key=api_key)

    # Doc: docs/vendor/boxlite/llms-full.txt (cloud/tunnels):
    #   POST /v1/boxes/{id}/network/tunnel prepares the tunnel for a port.
    # Assumption: JSON body {"port": port}; ignore error only if preview-url already has tunnel.
    try:
        _request(
            "POST",
            f"/v1/boxes/{box_id}/network/tunnel",
            api_key=api_key,
            json_body={"port": int(port)},
        )
    except BoxliteError:
        pass

    # Doc: docs/vendor/boxlite/cloud.txt ("Get a preview URL for a port"):
    #   GET /api/box/{boxIdOrName}/ports/{port}/preview-url -> {boxId, url, token}
    data = _request("GET", f"/api/box/{box_id}/ports/{int(port)}/preview-url", api_key=api_key)
    if not isinstance(data, dict) or not data.get("url"):
        raise BoxliteError(f"BoxLite preview-url response missing 'url': {data}")
    return str(data["url"])


def set_auto_stop(box_id: str, minutes: int) -> dict[str, Any]:
    """Verify or enforce auto_stop on a box.

    ``docs/vendor/boxlite/*`` documents ``auto_stop`` (in seconds, ``0`` to disable)
    only as a creation parameter on ``POST /v1/boxes`` (``cloud/box-lifecycle``),
    with no documented REST endpoint to mutate it post-create.
    """
    api_key = _require_api_key()
    target_seconds = max(0, int(minutes)) * 60
    boxes = _list_boxes(api_key)
    matched = next(
        (b for b in boxes if b.get("id") == box_id or b.get("box_id") == box_id or b.get("name") == box_id),
        None,
    )
    current = matched.get("auto_stop") if isinstance(matched, dict) else None
    if current == target_seconds:
        return {"box_id": box_id, "auto_stop": current, "applied": "already_set"}
    raise BoxliteError(
        "BoxLite Cloud docs (docs/vendor/boxlite/cloud2.txt) only document setting "
        f"auto_stop at box creation (POST /v1/boxes); cannot change existing box {box_id} "
        f"from auto_stop={current!r} to {target_seconds} via REST."
    )


def checkpoint(box_id: str, label: str) -> dict[str, Any]:
    """Optional checkpoint hook.

    Per ``docs/vendor/boxlite/cloud2.txt`` (``cloud/checkpoints``), BoxLite Cloud
    checkpoints require the source box to be **stopped** (not running) and are
    documented only via SDK (``runtime.checkpoints.create``) and CLI, not REST.
    """
    return {
        "supported": False,
        "box_id": box_id,
        "label": label,
        "reason": (
            "BoxLite Cloud checkpoints require a stopped box and have no REST "
            "endpoint documented in docs/vendor/boxlite/*."
        ),
    }


def remove_box(box_id: str, *, force: bool = True) -> dict[str, Any]:
    """Delete a BoxLite box (used by smoke check cleanup)."""
    api_key = _require_api_key()
    # Doc: docs/vendor/boxlite/llms-full.txt (cloud/data-across-boxes REST example):
    #   DELETE ${BOXLITE_REST_URL}/v1/boxes/${ID}?force=true
    res = _request(
        "DELETE",
        f"/v1/boxes/{box_id}",
        api_key=api_key,
        params={"force": "true" if force else "false"},
    )
    return res if isinstance(res, dict) else {"deleted": box_id}
