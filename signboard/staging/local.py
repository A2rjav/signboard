"""Local staging runner: starts an ephemeral shop runtime subprocess, runs the contract suite, and stops it."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

import httpx

from signboard.models import ShopSpec, StagingReport
from signboard.staging.suite import run_suite


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run_local_staging(
    spec: ShopSpec,
    rules_source: str,
    *,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> StagingReport:
    """Start runtime in an isolated subprocess on a free port, run contract suite, and clean up."""
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    token = "staging-local-token"

    with tempfile.TemporaryDirectory(prefix="signboard_staging_") as tmpdir:
        tmp_path = Path(tmpdir)
        env = os.environ.copy()
        env["SIGNBOARD_DATA_DIR"] = str(tmp_path)
        env["SIGNBOARD_SHOPS_DIR"] = str(tmp_path / "shops")
        env["SIGNBOARD_DB_PATH"] = str(tmp_path / "staging.db")
        env["RUNTIME_TOKEN"] = token
        env["PUBLIC_BASE_URL"] = base_url
        env.pop("HUB_URL", None)

        cmd = [
            sys.executable,
            "-m",
            "uvicorn",
            "signboard.runtime.app:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ]
        proc = subprocess.Popen(
            cmd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            ready = False
            for _ in range(80):
                if proc.poll() is not None:
                    break
                try:
                    r = httpx.get(f"{base_url}/health", timeout=0.5)
                    if r.status_code == 200:
                        ready = True
                        break
                except Exception:
                    time.sleep(0.1)

            if not ready:
                stderr = proc.stderr.read() if proc.stderr else ""
                raise RuntimeError(f"Staging runtime failed to start on {base_url}: {stderr[:500]}")

            put_resp = httpx.put(
                f"{base_url}/internal/shops/{spec.slug}",
                json={"spec": spec.model_dump(), "rules_source": rules_source},
                headers={"X-Runtime-Token": token},
                timeout=10.0,
            )
            put_resp.raise_for_status()
            rules_path = put_resp.json().get("rules_path")

            return run_suite(
                base_url=base_url,
                spec=spec,
                rules_path=rules_path,
                provider="local",
                route={"url": base_url, "port": port},
                estimate={"cost_usd": 0.0},
                progress_cb=progress_cb,
            )
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2.0)
