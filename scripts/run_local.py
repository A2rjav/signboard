"""Start both the Signboard Hub (port 8800) and Shop Runtime (port 8801) locally."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from signboard.config import configure_utf8_stdio, get_settings, safe_print


def main() -> None:
    configure_utf8_stdio()
    settings = get_settings()
    env = os.environ.copy()
    hub_host = env.get("HUB_HOST", settings.hub_host)
    hub_port = env.get("HUB_PORT", str(settings.hub_port))
    rt_host = env.get("RUNTIME_HOST", settings.runtime_host)
    rt_port = env.get("RUNTIME_PORT", str(settings.runtime_port))

    env.setdefault("HUB_URL", f"http://{hub_host}:{hub_port}")
    env.setdefault("RUNTIME_URL", f"http://{rt_host}:{rt_port}")
    env.setdefault("PUBLIC_BASE_URL", f"http://{rt_host}:{rt_port}")
    env.setdefault("RUNTIME_TOKEN", settings.runtime_token)
    env.setdefault("PYTHONIOENCODING", "utf-8:replace")
    env.setdefault("PYTHONUTF8", "1")

    rt_proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "signboard.runtime.app:app",
            "--host",
            rt_host,
            "--port",
            rt_port,
        ],
        cwd=str(ROOT),
        env=env,
    )
    hub_proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "signboard.hub.app:app",
            "--host",
            hub_host,
            "--port",
            hub_port,
        ],
        cwd=str(ROOT),
        env=env,
    )

    safe_print(f"Signboard Hub running at http://{hub_host}:{hub_port}")
    safe_print(f"Signboard Runtime running at http://{rt_host}:{rt_port}")
    safe_print("Press Ctrl+C to stop both servers.")

    def _shutdown(*_args) -> None:
        for p in (hub_proc, rt_proc):
            if p.poll() is None:
                p.terminate()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    try:
        while hub_proc.poll() is None and rt_proc.poll() is None:
            time.sleep(0.5)
    except KeyboardInterrupt:
        _shutdown()
    finally:
        for p in (hub_proc, rt_proc):
            try:
                p.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                p.kill()


if __name__ == "__main__":
    configure_utf8_stdio()
    main()
