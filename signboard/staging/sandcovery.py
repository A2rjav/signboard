"""Sandcovery Ephemeral Box staging runner.

Uses only endpoints documented in ``docs/vendor/sandcovery/openapi.json`` and
``docs/vendor/sandcovery/llms-full.txt``.

Note on egress: Sandcovery has no endpoint to mutate egress after sandbox
creation (``GET /api/v1/sandboxes/{sandbox_id}/egress`` only reads free-pool
egress accounting). Therefore, sandboxes are created with an egress allowlist
limited to PyPI (``pypi.org``, ``files.pythonhosted.org``) when installing
dependencies, rather than switching to ``deny_all`` post-install.
"""

from __future__ import annotations

import inspect
import io
import os
import shlex
import shutil
import tarfile
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import httpx
from dotenv import load_dotenv

from signboard.config import PROJECT_ROOT
from signboard.models import ShopSpec, StagingReport
from signboard.staging.suite import run_suite

load_dotenv()

DEFAULT_BASE_URL = "https://www.sandcovery.com"
DEFAULT_TIMEOUT = 60.0
DEFAULT_SLUGS = [
    "sandcovery/2x4:fastest",
    "sandcovery/2x4:cheapest",
    "sandcovery/1x2:cheapest",
]
PYPI_ALLOWLIST = ["pypi.org", "files.pythonhosted.org"]


class SandcoveryError(RuntimeError):
    """Raised when Sandcovery returns an API error or SANDCOVERY_API_KEY is missing."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str | None = None,
        attempts: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.attempts = attempts or []


def _base_url() -> str:
    return (os.environ.get("SANDCOVERY_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")


def _require_api_key() -> str:
    load_dotenv()
    key = (os.environ.get("SANDCOVERY_API_KEY") or "").strip()
    if key:
        return key
    from signboard.state import load_state

    stored = ((load_state().get("sandcovery") or {}).get("api_key") or "").strip()
    if stored:
        return stored
    raise SandcoveryError(
        "SANDCOVERY_API_KEY is not set. Create an API key (ak_...) in the "
        "Sandcovery dashboard at https://www.sandcovery.com/app (API Keys) "
        "or run `python -m signboard.check_sandcovery --accountless`, "
        "then add SANDCOVERY_API_KEY=... to .env."
    )


def provision_accountless(source: str = "signboard") -> dict[str, Any]:
    """Provision an accountless trial key via POST /api/v1/accountless and store in data/state.json."""
    # Doc: docs/vendor/sandcovery/openapi.json -> paths."/api/v1/accountless".post
    # (operationId: accountless.provisionAccountless, security: []).
    data = _request(
        "POST",
        "/api/v1/accountless",
        json_body={"source": source[:100]},
        timeout=30.0,
    )
    if not data.get("api_key"):
        raise SandcoveryError(f"Accountless response missing api_key: {sorted(data.keys())}")
    from signboard.state import update_state

    trial_record = {
        "api_key": data["api_key"],
        "organization_id": data.get("organization_id"),
        "expires_at": data.get("expires_at"),
        "claim_url": data.get("claim_url"),
        "accountless": True,
    }
    update_state({"sandcovery": trial_record})
    return trial_record


def get_or_provision_accountless_key(*, force_new: bool = False) -> tuple[str, dict[str, Any], bool]:
    """Return (api_key, info_dict, newly_created) from data/state.json or POST /api/v1/accountless."""
    from signboard.state import load_state

    if not force_new:
        existing = (load_state().get("sandcovery") or {})
        key = (existing.get("api_key") or "").strip()
        exp = existing.get("expires_at")
        if key:
            expired = False
            if isinstance(exp, str) and exp:
                try:
                    exp_dt = datetime.fromisoformat(exp.replace("Z", "+00:00"))
                    expired = exp_dt <= datetime.now(timezone.utc)
                except ValueError:
                    expired = False
            if not expired:
                return key, existing, False

    trial = provision_accountless()
    return str(trial["api_key"]), trial, True


def _request(
    method: str,
    path: str,
    *,
    api_key: str | None = None,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    content: bytes | None = None,
    extra_headers: dict[str, str] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    url = f"{_base_url()}{path}"
    headers: dict[str, str] = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if extra_headers:
        headers.update(extra_headers)
    if content is not None:
        headers["Content-Type"] = "application/octet-stream"
        headers["Content-Length"] = str(len(content))

    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.request(
                method,
                url,
                params=params,
                json=json_body,
                content=content,
                headers=headers,
            )
    except httpx.HTTPError as exc:
        raise SandcoveryError(f"Sandcovery request {method} {path} failed: {exc}") from exc

    if resp.status_code >= 400:
        code = None
        msg = resp.text.strip() or f"HTTP {resp.status_code}"
        attempts: list[dict[str, Any]] = []
        try:
            payload = resp.json()
            if isinstance(payload, dict):
                code = payload.get("error")
                msg = payload.get("message") or msg
                if isinstance(payload.get("attempts"), list):
                    attempts = payload["attempts"]
        except Exception:
            pass
        raise SandcoveryError(
            f"Sandcovery {method} {path} failed ({resp.status_code}"
            f"{f' {code}' if code else ''}): {msg}",
            status_code=resp.status_code,
            code=code,
            attempts=attempts,
        )

    if not resp.content:
        return {}
    try:
        data = resp.json()
    except Exception as exc:
        raise SandcoveryError(f"Sandcovery {method} {path} returned non-JSON response") from exc
    if not isinstance(data, dict):
        raise SandcoveryError(f"Sandcovery {method} {path} returned unexpected JSON type")
    return data


def preview_route(
    *,
    os_name: str = "linux",
    route: str = "fastest",
    size: str = "2x4",
) -> dict[str, Any]:
    """Preview provider routing across the public provider board (no key required)."""
    # Doc: docs/vendor/sandcovery/openapi.json -> paths."/api/v1/route-preview".get
    # (operationId: providers.previewRoute, security: []).
    # Parameters: os (linux|windows|macos), route (cheapest|fastest|most-reliable), size (1x2|2x4|4x8|8x16).
    return _request(
        "GET",
        "/api/v1/route-preview",
        params={"os": os_name, "route": route, "size": size},
        timeout=20.0,
    )


def estimate_cost(api_key: str, spec: dict[str, Any]) -> dict[str, Any]:
    """Price a sandbox spec across candidate providers without creating anything."""
    # Doc: docs/vendor/sandcovery/openapi.json -> paths."/api/v1/estimates".post
    # (operationId: sandboxes.estimateCost). Body: EstimateRequest.
    estimate_keys = {
        "api_key_id",
        "arch",
        "disk_mib",
        "docker",
        "egress",
        "env",
        "gpu",
        "idle_timeout_seconds",
        "image",
        "os",
        "ports",
        "provider",
        "region",
        "slug",
        "slugs",
        "template_id",
        "ttl_seconds",
    }
    body = {k: v for k, v in spec.items() if k in estimate_keys and v is not None}
    return _request("POST", "/api/v1/estimates", api_key=api_key, json_body=body)


def create_sandbox(
    api_key: str,
    spec: dict[str, Any],
    *,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Create an Ephemeral Box and return the Sandbox object."""
    # Doc: docs/vendor/sandcovery/openapi.json -> paths."/api/v1/sandboxes".post
    # (operationId: sandboxes.createSandbox). Header: Idempotency-Key. Body: CreateSandboxRequest.
    idem = idempotency_key or str(uuid.uuid4())
    return _request(
        "POST",
        "/api/v1/sandboxes",
        api_key=api_key,
        json_body=spec,
        extra_headers={"Idempotency-Key": idem},
        timeout=90.0,
    )


def get_sandbox(api_key: str, sandbox_id: str) -> dict[str, Any]:
    """Read current sandbox state."""
    # Doc: docs/vendor/sandcovery/openapi.json -> paths."/api/v1/sandboxes/{sandbox_id}".get
    # (operationId: sandboxes.getSandbox).
    return _request("GET", f"/api/v1/sandboxes/{sandbox_id}", api_key=api_key)


def wait_until_running(api_key: str, sandbox: dict[str, Any], timeout_s: float = 90.0) -> dict[str, Any]:
    """Poll GET /api/v1/sandboxes/{sandbox_id} if initial status is 'creating'."""
    deadline = time.monotonic() + timeout_s
    current = sandbox
    while current.get("status") == "creating":
        if time.monotonic() >= deadline:
            raise SandcoveryError(
                f"Timed out waiting for sandbox {current.get('id')} to leave 'creating' status"
            )
        time.sleep(1.5)
        current = get_sandbox(api_key, str(current["id"]))
    if current.get("status") != "running":
        raise SandcoveryError(
            f"Sandbox {current.get('id')} entered status={current.get('status')} "
            f"(end_reason={current.get('end_reason')})"
        )
    return current


def exec_command(
    api_key: str,
    sandbox_id: str,
    command: str,
    *,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    timeout_seconds: int | None = 300,
) -> dict[str, Any]:
    """Run a command inside a sandbox and return {exit_code, stdout, stderr, duration_ms}."""
    # Doc: docs/vendor/sandcovery/openapi.json -> paths."/api/v1/sandboxes/{sandbox_id}/exec".post
    # (operationId: sandboxes.execSandbox). Body: ExecRequest {command, cwd?, env?, timeout_seconds?}.
    body: dict[str, Any] = {"command": command}
    if cwd is not None:
        body["cwd"] = cwd
    if env is not None:
        body["env"] = env
    if timeout_seconds is not None:
        body["timeout_seconds"] = timeout_seconds
    return _request(
        "POST",
        f"/api/v1/sandboxes/{sandbox_id}/exec",
        api_key=api_key,
        json_body=body,
        timeout=max(float(timeout_seconds or 300) + 15.0, 60.0),
    )


def exec_detached(
    api_key: str,
    sandbox_id: str,
    command: str,
    *,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Start a detached background command inside a sandbox (202 with started_at)."""
    # Doc: docs/vendor/sandcovery/openapi.json -> paths."/api/v1/sandboxes/{sandbox_id}/exec/detached".post
    # (operationId: sandboxes.detachExecSandbox). Body: DetachedExecRequest {command, cwd?, env?}.
    # Note: docs/vendor/sandcovery/llms-full.txt ("Detached Commands") states detached output is
    # not kept, so callers should redirect stdout/stderr to a log file.
    body: dict[str, Any] = {"command": command}
    if cwd is not None:
        body["cwd"] = cwd
    if env is not None:
        body["env"] = env
    return _request(
        "POST",
        f"/api/v1/sandboxes/{sandbox_id}/exec/detached",
        api_key=api_key,
        json_body=body,
    )


def upload_bytes(api_key: str, sandbox_id: str, remote_path: str, data: bytes) -> dict[str, Any]:
    """Upload raw bytes (<= 100 MiB) to a path inside the sandbox."""
    # Doc: docs/vendor/sandcovery/openapi.json -> paths."/api/v1/sandboxes/{sandbox_id}/files/content".put
    # (operationId: sandboxes.uploadFile). Query: path. Body: application/octet-stream.
    # Doc: docs/vendor/sandcovery/llms-full.txt ("Operations") requires Content-Length for >32 MiB (up to 100 MiB).
    return _request(
        "PUT",
        f"/api/v1/sandboxes/{sandbox_id}/files/content",
        api_key=api_key,
        params={"path": remote_path},
        content=data,
        timeout=120.0,
    )


def get_port_preview(api_key: str, sandbox_id: str, port: int) -> dict[str, Any]:
    """Get a signed sandcovery-preview.com URL for a port inside the sandbox."""
    # Doc: docs/vendor/sandcovery/openapi.json -> paths."/api/v1/sandboxes/{sandbox_id}/ports/{port}".get
    # (operationId: sandboxes.getPortPreview). Returns PortPreview {url, machine_token, headers, port, expires_at}.
    return _request(
        "GET",
        f"/api/v1/sandboxes/{sandbox_id}/ports/{port}",
        api_key=api_key,
    )


def destroy_sandbox(api_key: str, sandbox_id: str) -> dict[str, Any]:
    """Destroy an Ephemeral Box."""
    # Doc: docs/vendor/sandcovery/openapi.json -> paths."/api/v1/sandboxes/{sandbox_id}".delete
    # (operationId: sandboxes.destroySandbox).
    return _request("DELETE", f"/api/v1/sandboxes/{sandbox_id}", api_key=api_key)


def _pack_directory_tgz(bundle_dir: Path) -> bytes:
    buf = io.BytesIO()
    root = Path(bundle_dir).resolve()
    if not root.is_dir():
        raise SandcoveryError(f"bundle_dir does not exist or is not a directory: {bundle_dir}")
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for path in sorted(root.rglob("*")):
            rel = path.relative_to(root)
            if any(part in {".git", ".venv", "__pycache__", ".pytest_cache"} for part in rel.parts):
                continue
            tf.add(path, arcname=rel.as_posix(), recursive=False)
    return buf.getvalue()


def _wait_preview_ready(preview_url: str, headers: dict[str, str] | None = None, timeout_s: float = 25.0) -> None:
    deadline = time.monotonic() + timeout_s
    last_err: str | None = None
    with httpx.Client(timeout=5.0, follow_redirects=True) as client:
        while time.monotonic() < deadline:
            try:
                resp = client.get(preview_url, headers=headers or {})
                if resp.status_code < 500:
                    return
                last_err = f"HTTP {resp.status_code}"
            except httpx.HTTPError as exc:
                last_err = str(exc)
            time.sleep(1.0)
    raise SandcoveryError(f"Preview URL {preview_url} did not become reachable: {last_err}")


def run_in_sandbox(
    bundle_dir: Path,
    start_cmd: list[str],
    port: int,
    suite: Callable[..., Any],
    *,
    start_env: dict[str, str] | None = None,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Stage bundle_dir in a Sandcovery sandbox, run suite(preview_url), and always destroy.

    Returns:
        dict with keys: ``provider``, ``route``, ``estimate``, ``attempts``,
        ``preview_url``, ``suite_result``, ``timings``.
    """
    def _emit(payload: dict[str, Any]) -> None:
        if progress_cb is not None:
            try:
                progress_cb(payload)
            except Exception:
                pass

    api_key = _require_api_key()
    timings: dict[str, float] = {}
    t_total = time.monotonic()

    _emit({"step": "creating_sandbox", "message": "Creating Sandcovery sandbox..."})
    t0 = time.monotonic()
    route_full = preview_route(os_name="linux", route="fastest", size="2x4")
    timings["route_preview_s"] = round(time.monotonic() - t0, 3)
    route_summary: dict[str, Any] = {
        "strategy": "fastest",
        "slug": route_full.get("slug"),
        "proof": route_full.get("proof"),
        "refusal": route_full.get("refusal"),
        "candidates": route_full.get("candidates", [])[:5],
    }

    # Sandcovery OpenAPI has no post-create egress mutation endpoint, so we create
    # with an allowlist restricted to PyPI for dependency installation.
    spec: dict[str, Any] = {
        "slug": DEFAULT_SLUGS[0],
        "slugs": DEFAULT_SLUGS,
        "os": "linux",
        "ports": [port],
        "ttl_seconds": 240,
        "egress": {"mode": "allowlist", "destinations": PYPI_ALLOWLIST},
    }

    def _step_down_for_budget(exc: SandcoveryError) -> bool:
        if exc.status_code != 402 and exc.code != "spend_limit_reached":
            return False
        if spec.get("slug") != "sandcovery/1x2:cheapest":
            spec["slug"] = "sandcovery/1x2:cheapest"
            spec["slugs"] = ["sandcovery/1x2:cheapest"]
            spec["ttl_seconds"] = 180
            route_summary["slug"] = "sandcovery/1x2:cheapest"
            route_summary["budget_fallback"] = "1x2:cheapest_180s"
            return True
        if int(spec.get("ttl_seconds") or 180) > 120:
            spec["ttl_seconds"] = 120
            route_summary["budget_fallback"] = "1x2:cheapest_120s"
            return True
        return False

    t0 = time.monotonic()
    while True:
        try:
            estimate = estimate_cost(api_key, spec)
            route_summary.setdefault("egress_mode", "allowlist" if "egress" in spec else "provider_default")
            break
        except SandcoveryError as exc:
            if "egress" in spec and ("egress" in str(exc).lower() or exc.status_code in (400, 422)):
                spec.pop("egress", None)
                route_summary["egress_mode"] = "provider_default"
            elif _step_down_for_budget(exc):
                continue
            else:
                raise
    timings["estimate_s"] = round(time.monotonic() - t0, 3)

    sandbox_id: str | None = None
    attempts: list[dict[str, Any]] = []
    provider: str | None = None
    preview_url: str | None = None

    try:
        t0 = time.monotonic()
        while True:
            try:
                sbx = create_sandbox(api_key, spec)
                break
            except SandcoveryError as exc:
                if "egress" in spec and ("egress" in str(exc).lower() or exc.status_code in (400, 403, 409, 422)):
                    spec.pop("egress", None)
                    route_summary["egress_mode"] = "provider_default"
                elif _step_down_for_budget(exc):
                    estimate = estimate_cost(api_key, spec)
                else:
                    raise
        sandbox_id = str(sbx["id"])
        sbx = wait_until_running(api_key, sbx)
        timings["create_s"] = round(time.monotonic() - t0, 3)
        provider = sbx.get("provider")
        attempts = sbx.get("attempts") or []
        _emit(
            {
                "step": "provider",
                "provider": f"sandcovery ({provider})" if provider and not str(provider).startswith("sandcovery") else (provider or "sandcovery"),
                "sandbox_id": sandbox_id,
                "route_slug": route_summary.get("slug"),
                "message": f"Sandbox ready on provider: {provider or 'sandcovery'} ({route_summary.get('slug') or 'default'})",
            }
        )

        _emit({"step": "installing", "message": "Uploading runtime bundle and installing dependencies..."})
        t0 = time.monotonic()
        archive = _pack_directory_tgz(Path(bundle_dir))
        upload_bytes(api_key, sandbox_id, "/tmp/bundle.tar.gz", archive)
        extract_res = exec_command(
            api_key,
            sandbox_id,
            "mkdir -p /workspace && tar -xzf /tmp/bundle.tar.gz -C /workspace",
        )
        if extract_res.get("exit_code") != 0:
            raise SandcoveryError(
                f"Failed to extract bundle: {extract_res.get('stderr') or extract_res.get('stdout')}"
            )
        timings["upload_s"] = round(time.monotonic() - t0, 3)

        req_file = Path(bundle_dir) / "requirements.txt"
        if req_file.is_file():
            t0 = time.monotonic()
            pip_cmd = (
                "PY=$(command -v python3 || command -v python); "
                "if ! $PY -m pip --version >/dev/null 2>&1; then "
                "  $PY -m ensurepip >/dev/null 2>&1 || "
                "  ($PY -c \"import urllib.request; open('/tmp/get-pip.py','wb').write(urllib.request.urlopen('https://bootstrap.pypa.io/get-pip.py', timeout=20).read())\" && "
                "  ($PY /tmp/get-pip.py --break-system-packages -q 2>/dev/null || $PY /tmp/get-pip.py -q)) || "
                "  (apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3-pip); "
                "fi; "
                "if $PY -m pip install --help 2>&1 | grep -q break-system-packages; then "
                "  $PY -m pip install --break-system-packages -q -r requirements.txt; "
                "else "
                "  $PY -m pip install -q -r requirements.txt; "
                "fi; "
                "$PY -m uvicorn --version"
            )
            pip_res = exec_command(api_key, sandbox_id, pip_cmd, cwd="/workspace", timeout_seconds=300)
            timings["install_s"] = round(time.monotonic() - t0, 3)
            if pip_res.get("exit_code") != 0:
                raise SandcoveryError(
                    f"Dependency install failed (exit {pip_res.get('exit_code')}): "
                    f"{pip_res.get('stderr') or pip_res.get('stdout')}"
                )

        _emit({"step": "starting_runtime", "message": "Starting shop runtime & waiting for preview URL..."})
        t0 = time.monotonic()
        cmd_str = f"{shlex.join(start_cmd)} > /tmp/server.log 2>&1"
        exec_detached(api_key, sandbox_id, cmd_str, cwd="/workspace", env=start_env)
        local_probe = exec_command(
            api_key,
            sandbox_id,
            f"PY=$(command -v python3 || command -v python); "
            f"for i in $(seq 1 20); do "
            f"  if $PY -c \"import urllib.request; urllib.request.urlopen('http://127.0.0.1:{int(port)}/health', timeout=2)\" >/dev/null 2>&1; then "
            f"    echo LOCAL_UP; exit 0; "
            f"  fi; "
            f"  sleep 1; "
            f"done; "
            f"echo LOCAL_DOWN; tail -n 60 /tmp/server.log 2>/dev/null || true",
            timeout_seconds=35,
        )
        probe_out = str(local_probe.get("stdout") or "")
        if "LOCAL_UP" not in probe_out:
            raise SandcoveryError(
                f"Runtime failed to bind 127.0.0.1:{port} inside sandbox. Log:\n{probe_out.strip()}"
            )

        preview = get_port_preview(api_key, sandbox_id, port)
        preview_url = str(preview["url"])
        parsed_preview = urlparse(preview_url)
        preview_origin = (
            f"{parsed_preview.scheme}://{parsed_preview.netloc}"
            if parsed_preview.scheme and parsed_preview.netloc
            else preview_url.rstrip("/")
        )
        preview_headers: dict[str, str] = dict(preview.get("headers") or {})
        machine_token = (preview.get("machine_token") or "").strip()
        if machine_token:
            preview_headers["Authorization"] = f"Bearer {machine_token}"
            ready_url = f"{preview_origin}/health"
        else:
            ready_url = preview_url

        try:
            _wait_preview_ready(ready_url, headers=preview_headers, timeout_s=35.0)
        except SandcoveryError as exc:
            log_res = exec_command(
                api_key,
                sandbox_id,
                "ps aux | head -n 30; echo '---SERVER LOG---'; tail -n 60 /tmp/server.log 2>/dev/null || true",
                timeout_seconds=15,
            )
            raise SandcoveryError(f"{exc}\nSandbox diagnostics:\n{log_res.get('stdout', '').strip()}") from exc
        timings["start_s"] = round(time.monotonic() - t0, 3)

        t0 = time.monotonic()
        sig = inspect.signature(suite)
        if len(sig.parameters) >= 2:
            suite_result = suite(preview_origin, preview_headers)  # type: ignore[call-arg]
        else:
            suite_result = suite(preview_url)
        timings["suite_s"] = round(time.monotonic() - t0, 3)

        return {
            "provider": provider,
            "route": route_summary,
            "estimate": estimate,
            "attempts": attempts,
            "preview_url": preview_url,
            "suite_result": suite_result,
            "timings": timings,
        }
    finally:
        if sandbox_id:
            t0 = time.monotonic()
            try:
                destroy_sandbox(api_key, sandbox_id)
            except SandcoveryError:
                pass
            timings["destroy_s"] = round(time.monotonic() - t0, 3)
        timings["total_s"] = round(time.monotonic() - t_total, 3)


def _runtime_requirements_text() -> str:
    return "\n".join(
        [
            "fastapi>=0.115.0",
            "uvicorn>=0.32.0",
            "httpx>=0.27.0",
            "pydantic>=2.9.0",
            "eval_type_backport>=0.2.0",
            "python-dotenv>=1.0.1",
            "python-multipart>=0.0.12",
            "pynacl>=1.5.0",
        ]
    ) + "\n"


def _build_staging_bundle(dest_dir: Path, spec: ShopSpec, rules_source: str) -> Path:
    """Populate dest_dir with the signboard package, minimal requirements.txt, and shop bundle."""
    shutil.copytree(
        PROJECT_ROOT / "signboard",
        dest_dir / "signboard",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".pytest_cache"),
    )
    (dest_dir / "requirements.txt").write_text(_runtime_requirements_text(), encoding="utf-8")
    bundle_dir = dest_dir / "bundle"
    bundle_dir.mkdir(parents=True, exist_ok=True)
    (bundle_dir / "spec.json").write_text(spec.model_dump_json(indent=2), encoding="utf-8")
    rules_file = bundle_dir / "rules.py"
    rules_file.write_text(rules_source, encoding="utf-8")
    return rules_file


def run_sandcovery_staging(
    spec: ShopSpec,
    rules_source: str,
    port: int = 8801,
    *,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> StagingReport:
    """Stage the runtime + shop bundle in a Sandcovery sandbox, run suite.py, and always destroy."""
    token = f"sc-stage-{uuid.uuid4().hex[:12]}"
    t0 = time.perf_counter()

    with tempfile.TemporaryDirectory(prefix="signboard_sc_bundle_") as tmpdir:
        bundle_root = Path(tmpdir)
        local_rules_path = _build_staging_bundle(bundle_root, spec, rules_source)

        def _remote_suite(preview_origin: str, headers: dict[str, str]) -> StagingReport:
            base = preview_origin.rstrip("/")
            deadline = time.monotonic() + 30.0
            last_err: str | None = None
            while time.monotonic() < deadline:
                try:
                    r = httpx.get(
                        f"{base}/health",
                        headers=headers,
                        timeout=5.0,
                        follow_redirects=True,
                    )
                    if r.status_code == 200:
                        break
                    last_err = f"HTTP {r.status_code}"
                except httpx.HTTPError as exc:
                    last_err = str(exc)
                time.sleep(1.0)
            else:
                raise SandcoveryError(f"Runtime inside Sandcovery did not pass /health: {last_err}")

            put_headers = {**headers, "X-Runtime-Token": token}
            put_resp = httpx.put(
                f"{base}/internal/shops/{spec.slug}",
                json={"spec": spec.model_dump(), "rules_source": rules_source},
                headers=put_headers,
                timeout=15.0,
                follow_redirects=True,
            )
            put_resp.raise_for_status()

            return run_suite(
                base_url=base,
                spec=spec,
                rules_path=local_rules_path,
                provider="sandcovery",
                headers=headers,
                progress_cb=progress_cb,
            )

        start_cmd = [
            "sh",
            "-c",
            f"exec $(command -v python3 || command -v python) -m uvicorn "
            f"signboard.runtime.app:app --host 0.0.0.0 --port {int(port)} --log-level warning",
        ]
        res = run_in_sandbox(
            bundle_dir=bundle_root,
            start_cmd=start_cmd,
            port=port,
            suite=_remote_suite,
            start_env={
                "PYTHONPATH": "/workspace",
                "SIGNBOARD_DATA_DIR": "/tmp/signboard_data",
                "RUNTIME_TOKEN": token,
            },
            progress_cb=progress_cb,
        )

    report: StagingReport = res["suite_result"]
    provider_name = str(res.get("provider") or "sandcovery")
    if not provider_name.startswith("sandcovery"):
        provider_label = f"sandcovery ({provider_name})"
    else:
        provider_label = provider_name
    duration_s = round(time.perf_counter() - t0, 2)
    return report.model_copy(
        update={
            "provider": provider_label,
            "route": res.get("route"),
            "estimate": res.get("estimate"),
            "attempts": res.get("attempts") or [],
            "duration_s": duration_s,
        }
    )
