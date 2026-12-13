"""BoxLite Cloud REST API adapter.

Uses only endpoints documented in ``docs/vendor/boxlite/llms-full.txt``,
``docs/vendor/boxlite/cloud.txt``, and ``docs/vendor/boxlite/cloud2.txt``.
"""

from __future__ import annotations

import base64
import io
import os
import shlex
import shutil
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from dotenv import load_dotenv

from signboard.config import PROJECT_ROOT, get_settings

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
    env: dict[str, str] | None = None,
    secrets: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return an existing box by name, or create one with inbound enabled and auto_stop configured."""
    api_key = _require_api_key()
    for box in _list_boxes(api_key):
        if box.get("name") == name or box.get("id") == name or box.get("box_id") == name:
            return box

    # Doc: docs/vendor/boxlite/llms-full.txt (cloud/box-lifecycle, cloud/network-policy, cloud/rest-api, cloud/secrets):
    #   POST https://api.boxlite.ai/v1/boxes
    #   auto_stop=0 disables the 900s Cloud idle-stop default; auto_delete=0 keeps disk;
    #   network.inbound.mode="enabled" opens inbound access (required for tunnels/preview URLs).
    body: dict[str, Any] = {
        "name": name,
        "image": image,
        "auto_stop": max(0, int(auto_stop_minutes)) * 60,
        "auto_delete": 0,
        "auto_resume": True,
        "network": {"inbound": {"mode": "enabled"}},
    }
    if env:
        body["env"] = dict(env)
    if secrets:
        body["secrets"] = list(secrets)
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
    exec_id = started.get("execution_id") or started.get("id")
    if not wait or not isinstance(started, dict) or not exec_id:
        return started if isinstance(started, dict) else {"result": started}

    exec_id = str(exec_id)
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
    def _check_exec(res: dict[str, Any], step: str) -> dict[str, Any]:
        code = res.get("exit_code")
        if code not in (None, 0):
            raise BoxliteError(f"BoxLite upload_dir {step} failed with exit_code={code}: {res}")
        return res

    _check_exec(
        exec(box_id, f"rm -f {shlex.quote(tmp_b64)} && mkdir -p {shlex.quote(remote_dir)}"),
        "mkdir",
    )

    chunk_size = 32768
    for i in range(0, len(b64), chunk_size):
        chunk = b64[i : i + chunk_size]
        _check_exec(
            exec(box_id, f"printf '%s' {shlex.quote(chunk)} >> {shlex.quote(tmp_b64)}"),
            f"chunk {i // chunk_size + 1}",
        )

    res = _check_exec(
        exec(
            box_id,
            f"base64 -d {shlex.quote(tmp_b64)} | tar -xz -C {shlex.quote(remote_dir)} "
            f"&& rm -f {shlex.quote(tmp_b64)}",
        ),
        "unpack",
    )
    return {"box_id": box_id, "remote_dir": remote_dir, "bytes": len(buf.getvalue()), "exec": res}


def public_url(box_id: str, port: int) -> str:
    """Open a tunnel on the given port (inbound must be enabled at box creation) and return its public HTTPS URL."""
    api_key = _require_api_key()

    # Live BoxLite Cloud REST behavior:
    #   Inbound is set at box creation (`network.inbound.mode = "enabled"`).
    #   POST /v1/boxes/{box_id}/network/tunnel?port={port} opens the tunnel and
    #   returns {"uri": "https://...", "isPublic": true, "token": null}.
    data = _request(
        "POST",
        f"/v1/boxes/{box_id}/network/tunnel",
        api_key=api_key,
        params={"port": int(port)},
    )
    if not isinstance(data, dict) or not (data.get("uri") or data.get("url")):
        raise BoxliteError(f"BoxLite network/tunnel response missing 'uri': {data}")
    return str(data.get("uri") or data.get("url"))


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


def _is_local_url(url: str) -> bool:
    if not url:
        return True
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    return host in {"", "127.0.0.1", "localhost", "0.0.0.0", "::1"}


def _runtime_requirements_text() -> str:
    return "\n".join(
        [
            "fastapi>=0.115.0",
            "uvicorn>=0.32.0",
            "httpx>=0.27.0",
            "pydantic>=2.9.0",
            "python-dotenv>=1.0.1",
            "python-multipart>=0.0.12",
            "pynacl>=1.5.0",
        ]
    ) + "\n"


def _hub_requirements_text() -> str:
    return "\n".join(
        [
            "fastapi>=0.115.0",
            "uvicorn>=0.32.0",
            "httpx>=0.27.0",
            "pydantic>=2.9.0",
            "python-dotenv>=1.0.1",
            "python-multipart>=0.0.12",
            "pynacl>=1.5.0",
            "google-genai>=1.0.0",
            "pillow>=11.0.0",
            "twilio>=9.3.0",
            "jinja2>=3.1.4",
            "jsonschema>=4.23.0",
            "mcp>=1.2.0",
        ]
    ) + "\n"


def _build_hub_stage_dir(
    stage: Path,
    hub_url: str,
    runtime_url: str,
    hub_box_id: str | None = None,
) -> None:
    """Populate a staging directory with signboard code, demo seeds, and sanitized state.json."""
    from signboard.state import load_state

    shutil.copytree(
        PROJECT_ROOT / "signboard",
        stage / "signboard",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".pytest_cache"),
    )
    demo_src = PROJECT_ROOT / "demo"
    if demo_src.is_dir():
        shutil.copytree(
            demo_src,
            stage / "demo",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
    (stage / "requirements.txt").write_text(_hub_requirements_text(), encoding="utf-8")

    # Copy persisted shop rules & staging report for demo shop
    demo_shop_src = PROJECT_ROOT / "data" / "shops" / "shree-unisex-salon"
    if demo_shop_src.is_dir():
        shutil.copytree(demo_shop_src, stage / "data" / "shops" / "shree-unisex-salon")

    # Copy sanitized state.json (omit sandcovery trial key since hub runs STAGING=local by default)
    cur_state = load_state()
    hub_state: dict[str, Any] = {
        "RUNTIME_PUBLIC_URL": runtime_url,
        "HUB_PUBLIC_URL": hub_url,
        "boxlite": dict(cur_state.get("boxlite") or {}),
        "wellknown": dict(cur_state.get("wellknown") or {}),
    }
    hub_state["boxlite"]["hub_public_url"] = hub_url
    if hub_box_id:
        hub_state["boxlite"]["hub_box_id"] = hub_box_id
    (stage / "data").mkdir(parents=True, exist_ok=True)
    import json

    (stage / "data" / "state.json").write_text(
        json.dumps(hub_state, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def verify_box_gemini_secret(box_id: str, model: str = "gemini-3.5-flash-lite") -> tuple[bool, str]:
    """Run one live Gemini call inside box_id without printing keys; return (ok, detail)."""
    script = (
        "import os, traceback\n"
        "from google import genai\n"
        "k = os.environ.get('GEMINI_API_KEY', '')\n"
        "is_placeholder = k.startswith('<BOXLITE_SECRET:')\n"
        "try:\n"
        "    c = genai.Client(api_key=k)\n"
        f"    r = c.models.generate_content(model={model!r}, contents='Reply with exactly OK')\n"
        "    txt = (r.text or '').strip()\n"
        "    print('VERIFY_OK', 'placeholder=' + str(is_placeholder), 'reply=' + txt[:30])\n"
        "except Exception as e:\n"
        "    print('VERIFY_ERR', type(e).__name__, str(e)[:240])\n"
        "    raise SystemExit(1)\n"
    )
    res = exec(box_id, ["python3", "-c", script], timeout_s=45.0)
    ok = res.get("exit_code") == 0
    detail = f"exit_code={res.get('exit_code')} state={res.get('state') or res.get('status')}"
    return ok, detail


def verify_box_sandcovery_secret(box_id: str) -> tuple[bool, str]:
    """Run one live Sandcovery /api/v1/estimates call inside box_id without printing keys."""
    script = (
        "import os\n"
        "from signboard.staging import sandcovery\n"
        "k = os.environ.get('SANDCOVERY_API_KEY', '')\n"
        "is_placeholder = k.startswith('<BOXLITE_SECRET:')\n"
        "try:\n"
        "    est = sandcovery.estimate_cost(k, {'slug': 'sandcovery/1x2:cheapest', 'os': 'linux', 'ports': [8801], 'ttl_seconds': 120})\n"
        "    cnt = len(est.get('data') or [])\n"
        "    print('VERIFY_OK', 'placeholder=' + str(is_placeholder), 'candidates=' + str(cnt))\n"
        "except Exception as e:\n"
        "    print('VERIFY_ERR', type(e).__name__, str(e)[:240])\n"
        "    raise SystemExit(1)\n"
    )
    res = exec(box_id, ["python3", "-c", script], timeout_s=45.0)
    ok = res.get("exit_code") == 0
    detail = f"exit_code={res.get('exit_code')} state={res.get('state') or res.get('status')}"
    return ok, detail


def ensure_hub_box(
    *,
    create: bool | None = None,
    port: int = 8800,
    runtime_token: str | None = None,
    runtime_url: str | None = None,
    force_update: bool | None = None,
    use_placeholder_secret: bool = True,
    use_placeholder_secret_sandcovery: bool = True,
    recreate: bool = False,
) -> dict[str, Any]:
    """Ensure the `signboard-hub` box (auto_stop=0), deploy hub app + secrets, and store HUB_PUBLIC_URL."""
    from signboard.state import load_state, update_state

    should_create = (
        create if create is not None else os.environ.get("DEPLOY_HUB_BOX", "0").strip() == "1"
    )
    if not should_create:
        return {
            "skipped": True,
            "name": "signboard-hub",
            "auto_stop": 0,
            "reason": "Hub running locally (set DEPLOY_HUB_BOX=1 to provision signboard-hub box)",
        }

    if recreate:
        api_key = _require_api_key()
        for existing in _list_boxes(api_key):
            if existing.get("name") == "signboard-hub":
                remove_box(_box_id_from(existing), force=True)

    settings = get_settings()
    token = runtime_token or os.environ.get("RUNTIME_TOKEN") or settings.runtime_token
    admin_token = os.environ.get("ADMIN_TOKEN") or token
    cur_state = load_state()
    rt_url = (
        runtime_url
        or os.environ.get("RUNTIME_PUBLIC_URL")
        or cur_state.get("RUNTIME_PUBLIC_URL")
        or settings.runtime_url
    ).strip().rstrip("/")
    should_update = (
        force_update
        if force_update is not None
        else os.environ.get("BOXLITE_UPDATE_CODE", "0").strip() == "1"
    )

    real_gemini_key = (os.environ.get("GEMINI_API_KEY") or settings.gemini_api_key).strip()
    real_sandcovery_key = (
        os.environ.get("SANDCOVERY_API_KEY")
        or ((cur_state.get("sandcovery") or {}).get("api_key") or "")
    ).strip()
    box_env: dict[str, str] = {
        "PYTHONPATH": "/app",
        "SIGNBOARD_DATA_DIR": "/app/data",
        "SIGNBOARD_SEED_DEMO": "1",
        "DEPLOY": "boxlite",
        "STAGING": os.environ.get("HUB_STAGING", "sandcovery"),
        "RUNTIME_TOKEN": token,
        "ADMIN_TOKEN": admin_token,
        "RUNTIME_PUBLIC_URL": rt_url,
        "RUNTIME_URL": rt_url,
        "PUBLIC_BASE_URL": rt_url,
        "GEMINI_MODEL": settings.gemini_model,
        "GEMINI_MODEL_FAST": settings.gemini_model_fast,
        "SSL_CERT_FILE": "/etc/ssl/certs/ca-certificates.crt",
        "REQUESTS_CA_BUNDLE": "/etc/ssl/certs/ca-certificates.crt",
    }
    for k in ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_WHATSAPP_FROM", "OWNER_WHATSAPP_TO"):
        val = os.environ.get(k, "").strip()
        if val:
            box_env[k] = val

    secrets_cfg: list[dict[str, Any]] = []
    secret_mode = "plain_env"
    sandcovery_secret_mode = "none"
    if real_gemini_key:
        if use_placeholder_secret:
            box_env["GEMINI_API_KEY"] = "<BOXLITE_SECRET:gemini>"
            secrets_cfg.append(
                {
                    "name": "gemini",
                    "value": real_gemini_key,
                    "hosts": ["generativelanguage.googleapis.com"],
                    "headers": {"x-goog-api-key": "{value}"},
                }
            )
            secret_mode = "boxlite_placeholder"
        else:
            box_env["GEMINI_API_KEY"] = real_gemini_key

    if real_sandcovery_key:
        if use_placeholder_secret and use_placeholder_secret_sandcovery:
            box_env["SANDCOVERY_API_KEY"] = "<BOXLITE_SECRET:sandcovery>"
            secrets_cfg.append(
                {
                    "name": "sandcovery",
                    "value": real_sandcovery_key,
                    "hosts": ["www.sandcovery.com"],
                    "headers": {"Authorization": "Bearer {value}"},
                }
            )
            sandcovery_secret_mode = "boxlite_placeholder"
        else:
            box_env["SANDCOVERY_API_KEY"] = real_sandcovery_key
            sandcovery_secret_mode = "plain_env"

    info = ensure_box(
        "signboard-hub",
        image=DEFAULT_IMAGE,
        auto_stop_minutes=0,
        env=box_env,
        secrets=secrets_cfg or None,
    )
    box_id = _box_id_from(info)

    probe = exec(
        box_id,
        f"python3 -c \"import urllib.request; urllib.request.urlopen('http://127.0.0.1:{int(port)}/health', timeout=2)\"",
        timeout_s=30.0,
    )
    is_up = probe.get("exit_code") == 0
    url = public_url(box_id, port).rstrip("/")

    if not is_up or should_update:
        with tempfile.TemporaryDirectory(prefix="signboard_hub_box_") as tmpdir:
            stage = Path(tmpdir)
            _build_hub_stage_dir(stage, hub_url=url, runtime_url=rt_url, hub_box_id=box_id)
            upload_dir(box_id, stage, "/app")

        pip_res = exec(
            box_id,
            "python3 -m pip install -q -r /app/requirements.txt",
            timeout_s=360.0,
        )
        if pip_res.get("exit_code") not in (None, 0):
            raise BoxliteError(f"BoxLite hub pip install failed: {pip_res}")

        if is_up and should_update:
            stop_py = (
                "import os, signal, glob, time\n"
                "for p in glob.glob('/proc/[0-9]*/cmdline'):\n"
                "    try:\n"
                "        cmd = open(p, 'rb').read().replace(b'\\x00', b' ').decode(errors='ignore')\n"
                "        if 'uvicorn' in cmd and 'signboard.hub.app' in cmd:\n"
                "            os.kill(int(p.split('/')[2]), signal.SIGTERM)\n"
                "    except Exception:\n"
                "        pass\n"
                "time.sleep(1.5)\n"
            )
            exec(box_id, ["python3", "-c", stop_py], timeout_s=30.0)

        # Pass only non-secret public URLs on the launch command; secrets/tokens live in box env.
        start_cmd = (
            f"nohup env HUB_PUBLIC_URL={shlex.quote(url)} HUB_URL={shlex.quote(url)} "
            f"RUNTIME_PUBLIC_URL={shlex.quote(rt_url)} RUNTIME_URL={shlex.quote(rt_url)} "
            f"python3 -m uvicorn signboard.hub.app:app --host 0.0.0.0 --port {int(port)} "
            "--log-level warning > /tmp/hub.log 2>&1 &"
        )
        exec(box_id, start_cmd, wait=False)

        last_err: str | None = None
        for _ in range(35):
            try:
                resp = httpx.get(
                    f"{url}/health",
                    headers={"X-BoxLite-Skip-Preview-Warning": "true"},
                    timeout=5.0,
                    follow_redirects=True,
                )
                if resp.status_code == 200:
                    break
                last_err = f"HTTP {resp.status_code}"
            except httpx.HTTPError as exc:
                last_err = str(exc)
            time.sleep(1.0)
        else:
            raise BoxliteError(f"BoxLite hub at {url} did not pass /health: {last_err}")

    update_state(
        {
            "HUB_PUBLIC_URL": url,
            "boxlite": {
                "hub_box_id": box_id,
                "hub_public_url": url,
                "auto_stop": info.get("auto_stop", 0),
                "gemini_secret_mode": secret_mode,
                "sandcovery_secret_mode": sandcovery_secret_mode,
            },
        }
    )
    return {
        "skipped": False,
        "box_id": box_id,
        "name": info.get("name", "signboard-hub"),
        "auto_stop": info.get("auto_stop", 0),
        "public_url": url,
        "runtime_url": rt_url,
        "secret_mode": secret_mode,
        "sandcovery_secret_mode": sandcovery_secret_mode,
    }


def ensure_runtime_box(
    *,
    port: int = 8801,
    runtime_token: str | None = None,
    hub_url: str | None = None,
    force_update: bool | None = None,
) -> dict[str, Any]:
    """Create/reuse `signboard-runtime` (auto_stop=0), install runtime, start uvicorn, and store RUNTIME_PUBLIC_URL."""
    from signboard.state import update_state

    settings = get_settings()
    token = runtime_token or os.environ.get("RUNTIME_TOKEN") or settings.runtime_token
    configured_hub = (hub_url or os.environ.get("HUB_URL") or "").strip().rstrip("/")
    remote_hub = configured_hub if (configured_hub and not _is_local_url(configured_hub)) else ""
    should_update = (
        force_update
        if force_update is not None
        else os.environ.get("BOXLITE_UPDATE_CODE", "0").strip() == "1"
    )

    box = ensure_box("signboard-runtime", image=DEFAULT_IMAGE, auto_stop_minutes=0)
    box_id = _box_id_from(box)

    # Check if uvicorn runtime is already healthy inside this box.
    # Note: GET /v1/boxes/{id}/executions/{exec_id} returns status + exit_code (not stdout).
    probe = exec(
        box_id,
        f"python3 -c \"import urllib.request; urllib.request.urlopen('http://127.0.0.1:{int(port)}/health', timeout=2)\"",
        timeout_s=30.0,
    )
    is_up = probe.get("exit_code") == 0
    if not is_up or should_update:
        with tempfile.TemporaryDirectory(prefix="signboard_boxlite_") as tmpdir:
            stage = Path(tmpdir)
            shutil.copytree(
                PROJECT_ROOT / "signboard",
                stage / "signboard",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".pytest_cache"),
            )
            (stage / "requirements.txt").write_text(_runtime_requirements_text(), encoding="utf-8")
            upload_dir(box_id, stage, "/app")

        if not is_up:
            pip_res = exec(
                box_id,
                "python3 -m pip install -q -r /app/requirements.txt",
                timeout_s=300.0,
            )
            if pip_res.get("exit_code") not in (None, 0):
                raise BoxliteError(f"BoxLite pip install failed: {pip_res}")

    url = public_url(box_id, port).rstrip("/")

    if not is_up or should_update:
        if is_up and should_update:
            stop_py = (
                "import os, signal, glob, time\n"
                "for p in glob.glob('/proc/[0-9]*/cmdline'):\n"
                "    try:\n"
                "        cmd = open(p, 'rb').read().replace(b'\\x00', b' ').decode(errors='ignore')\n"
                "        if 'uvicorn' in cmd and 'signboard.runtime.app' in cmd:\n"
                "            os.kill(int(p.split('/')[2]), signal.SIGTERM)\n"
                "    except Exception:\n"
                "        pass\n"
                "time.sleep(1.5)\n"
            )
            exec(box_id, ["python3", "-c", stop_py], timeout_s=30.0)

        env_parts = [
            f"PYTHONPATH={shlex.quote('/app')}",
            f"SIGNBOARD_DATA_DIR={shlex.quote('/app/data')}",
            f"RUNTIME_TOKEN={shlex.quote(token)}",
            f"PUBLIC_BASE_URL={shlex.quote(url)}",
        ]
        if remote_hub:
            env_parts.append(f"HUB_URL={shlex.quote(remote_hub)}")
        start_cmd = (
            f"nohup env {' '.join(env_parts)} python3 -m uvicorn signboard.runtime.app:app "
            f"--host 0.0.0.0 --port {int(port)} --log-level warning > /tmp/runtime.log 2>&1 &"
        )
        exec(box_id, start_cmd, wait=False)

        # Wait until runtime is reachable via its public BoxLite URL
        last_err: str | None = None
        for _ in range(30):
            try:
                resp = httpx.get(
                    f"{url}/health",
                    headers={"X-BoxLite-Skip-Preview-Warning": "true"},
                    timeout=5.0,
                    follow_redirects=True,
                )
                if resp.status_code == 200:
                    break
                last_err = f"HTTP {resp.status_code}"
            except httpx.HTTPError as exc:
                last_err = str(exc)
            time.sleep(1.0)
        else:
            raise BoxliteError(f"BoxLite runtime at {url} did not pass /health: {last_err}")

    update_state(
        {
            "RUNTIME_PUBLIC_URL": url,
            "boxlite": {
                "runtime_box_id": box_id,
                "runtime_public_url": url,
                "auto_stop": box.get("auto_stop", 0),
                "hub_url_pushed": remote_hub or None,
            },
        }
    )
    return {
        "box_id": box_id,
        "name": box.get("name", "signboard-runtime"),
        "auto_stop": box.get("auto_stop", 0),
        "public_url": url,
        "hub_url": remote_hub or None,
    }


def promote(
    slug: str,
    bundle: dict[str, Any],
    *,
    runtime_url: str | None = None,
    runtime_token: str | None = None,
) -> dict[str, Any]:
    """Promote a shop bundle to the BoxLite runtime via PUT /internal/shops/{slug}."""
    from signboard.state import load_state

    settings = get_settings()
    token = runtime_token or os.environ.get("RUNTIME_TOKEN") or settings.runtime_token
    base = (
        runtime_url
        or load_state().get("RUNTIME_PUBLIC_URL")
        or ""
    ).strip().rstrip("/")
    if not base:
        rt_info = ensure_runtime_box(runtime_token=token)
        base = str(rt_info["public_url"]).rstrip("/")

    resp = httpx.put(
        f"{base}/internal/shops/{slug}",
        json=bundle,
        headers={
            "X-Runtime-Token": token,
            "X-BoxLite-Skip-Preview-Warning": "true",
        },
        timeout=20.0,
        follow_redirects=True,
    )
    resp.raise_for_status()
    return resp.json()
