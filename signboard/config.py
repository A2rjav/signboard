"""Configuration and path helpers for Signboard."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent

FAVICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
  <rect width="64" height="64" rx="14" fill="#58111c"/>
  <path d="M18 14h28M22 14v7M42 14v7" stroke="#d9b45f" stroke-width="3.5" stroke-linecap="round"/>
  <rect x="10" y="21" width="44" height="31" rx="6" fill="#fff7e6" stroke="#b88422" stroke-width="3"/>
  <rect x="16" y="27" width="32" height="5" rx="2.5" fill="#7a1c2a"/>
  <rect x="16" y="36" width="22" height="4" rx="2" fill="#b88422"/>
  <rect x="16" y="43" width="27" height="3.5" rx="1.75" fill="#6f6259"/>
</svg>
"""


def _load_env() -> None:
    # Tests set SIGNBOARD_SKIP_DOTENV=1 so a developer's local .env cannot change their outcome.
    if os.environ.get("SIGNBOARD_SKIP_DOTENV", "").strip() == "1":
        return
    env_path = PROJECT_ROOT / ".env"
    if env_path.exists():
        load_dotenv(env_path, override=False)


_load_env()


def configure_utf8_stdio() -> None:
    """Reconfigure stdout and stderr to UTF-8 with replacement on unencodable characters."""
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        reconfig = getattr(stream, "reconfigure", None)
        if callable(reconfig):
            try:
                reconfig(encoding="utf-8", errors="replace")
            except Exception:
                pass


def safe_print(
    *args: Any,
    sep: str = " ",
    end: str = "\n",
    file: Any = None,
    flush: bool = False,
) -> None:
    """Write text to stdout/file without crashing on non-UTF-8 (e.g. Windows cp1252) consoles."""
    target = sys.stdout if file is None else file
    if target is None:
        return
    text = sep.join(str(a) for a in args) + end
    try:
        target.write(text)
    except UnicodeEncodeError:
        enc = getattr(target, "encoding", None) or "ascii"
        safe_text = text.encode(enc, errors="replace").decode(enc, errors="replace")
        target.write(safe_text)
    if flush:
        try:
            target.flush()
        except Exception:
            pass


@dataclass(frozen=True)
class Settings:
    project_root: Path
    data_dir: Path
    cache_dir: Path
    shops_dir: Path
    db_path: Path
    gemini_api_key: str
    gemini_model: str
    gemini_model_fast: str
    hub_host: str
    hub_port: int
    hub_url: str
    runtime_host: str
    runtime_port: int
    runtime_url: str
    runtime_token: str
    public_base_url: str
    booking_hold_ttl_seconds: int = 900
    whatsapp_customer_allowlist: tuple[str, ...] = ()
    owner_whatsapp_to: str = ""
    readback_enabled: bool = True

    def shop_dir(self, slug: str) -> Path:
        path = self.shops_dir / slug
        path.mkdir(parents=True, exist_ok=True)
        return path


def parse_phone_allowlist(raw: str | None) -> tuple[str, ...]:
    """Normalize comma-separated phone numbers (with or without 'whatsapp:' prefix)."""
    if not raw:
        return ()
    out: list[str] = []
    for part in raw.split(","):
        cleaned = part.strip()
        if not cleaned:
            continue
        if cleaned.lower().startswith("whatsapp:"):
            cleaned = cleaned.split(":", 1)[1].strip()
        digits = "".join(ch for ch in cleaned if ch.isdigit() or ch == "+")
        if digits and digits not in out:
            out.append(digits)
    return tuple(out)


def get_settings() -> Settings:
    """Build settings dynamically from environment variables and defaults."""
    _load_env()
    data_dir = Path(os.environ.get("SIGNBOARD_DATA_DIR", str(PROJECT_ROOT / "data")))
    cache_dir = Path(os.environ.get("SIGNBOARD_CACHE_DIR", str(data_dir / "cache")))
    shops_dir = Path(os.environ.get("SIGNBOARD_SHOPS_DIR", str(data_dir / "shops")))
    db_path = Path(os.environ.get("SIGNBOARD_DB_PATH", str(data_dir / "signboard.db")))

    data_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    shops_dir.mkdir(parents=True, exist_ok=True)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    hub_host = os.environ.get("HUB_HOST", "127.0.0.1")
    hub_port = int(os.environ.get("HUB_PORT", "8800"))
    hub_url = os.environ.get("HUB_URL", f"http://{hub_host}:{hub_port}").rstrip("/")

    runtime_host = os.environ.get("RUNTIME_HOST", "127.0.0.1")
    runtime_port = int(os.environ.get("RUNTIME_PORT", "8801"))
    runtime_url = os.environ.get(
        "RUNTIME_URL", f"http://{runtime_host}:{runtime_port}"
    ).rstrip("/")

    hold_ttl_raw = os.environ.get("BOOKING_HOLD_TTL_SECONDS", "900").strip()
    try:
        hold_ttl = max(5, int(hold_ttl_raw))
    except ValueError:
        hold_ttl = 900

    allowlist = parse_phone_allowlist(os.environ.get("WHATSAPP_CUSTOMER_ALLOWLIST", ""))
    readback_raw = (os.environ.get("READBACK_ENABLED") or "1").strip().lower()
    readback_enabled = readback_raw not in ("0", "false", "no", "off")

    return Settings(
        project_root=PROJECT_ROOT,
        data_dir=data_dir,
        cache_dir=cache_dir,
        shops_dir=shops_dir,
        db_path=db_path,
        gemini_api_key=os.environ.get("GEMINI_API_KEY", ""),
        gemini_model=os.environ.get("GEMINI_MODEL", "gemini-3.5-flash"),
        gemini_model_fast=os.environ.get("GEMINI_MODEL_FAST", "gemini-3.5-flash-lite"),
        hub_host=hub_host,
        hub_port=hub_port,
        hub_url=hub_url,
        runtime_host=runtime_host,
        runtime_port=runtime_port,
        runtime_url=runtime_url,
        runtime_token=os.environ.get("RUNTIME_TOKEN", "signboard-dev-token"),
        public_base_url=os.environ.get("PUBLIC_BASE_URL", runtime_url).rstrip("/"),
        booking_hold_ttl_seconds=hold_ttl,
        whatsapp_customer_allowlist=allowlist,
        owner_whatsapp_to=os.environ.get("OWNER_WHATSAPP_TO", "").strip(),
        readback_enabled=readback_enabled,
    )
