"""Gemini LLM wrapper with deterministic disk caching."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import time
from pathlib import Path
from typing import Any, TypeVar, overload

import httpx
from google import genai
from google.genai import types
from PIL import Image
from pydantic import BaseModel

from signboard.config import get_settings

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

_RETRY_BACKOFFS = (2.0, 5.0, 10.0)
_MAX_ATTEMPTS = 4
_PRIMARY_FALLBACK_ATTEMPTS = 2


def _is_transient_error(exc: Exception) -> bool:
    """Return True for transient Gemini errors (503/429/UNAVAILABLE/timeouts)."""
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return True
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code in (429, 503, 504):
        return True
    err_upper = str(exc).upper()
    return any(
        tok in err_upper
        for tok in (
            "503",
            "429",
            "504",
            "UNAVAILABLE",
            "RESOURCE_EXHAUSTED",
            "TIMEOUT",
            "TIMED OUT",
            "DEADLINE_EXCEEDED",
        )
    )


def _normalize_image(image: bytes | str | Path | Image.Image | None) -> tuple[bytes, str] | None:
    """Convert supported image inputs into (bytes, mime_type)."""
    if image is None:
        return None
    if isinstance(image, (str, Path)):
        raw = Path(image).read_bytes()
    elif isinstance(image, Image.Image):
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        raw = buf.getvalue()
    elif isinstance(image, (bytes, bytearray)):
        raw = bytes(image)
    else:
        raise TypeError(f"Unsupported image type: {type(image)!r}")

    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    elif raw.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    elif raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        mime = "image/webp"
    else:
        mime = "image/png"
    return raw, mime


def compute_cache_key(model: str, prompt: str, image_bytes: bytes = b"") -> str:
    """Compute sha256(model + prompt + image bytes) cache key."""
    digest = hashlib.sha256()
    digest.update(model.encode("utf-8"))
    digest.update(prompt.encode("utf-8"))
    digest.update(image_bytes)
    return digest.hexdigest()


def get_client() -> genai.Client:
    """Return an authenticated google-genai Client."""
    settings = get_settings()
    if not settings.gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is not set in environment or .env")
    return genai.Client(api_key=settings.gemini_api_key)


def _call_gemini(
    model: str,
    prompt: str,
    schema: type[BaseModel] | dict[str, Any],
    image_data: tuple[bytes, str] | None,
    extra_media: tuple[bytes, str] | None = None,
) -> Any:
    """Execute a real Gemini structured JSON request."""
    client = get_client()
    contents: list[Any] = [prompt]
    if image_data is not None:
        raw, mime = image_data
        contents.append(types.Part.from_bytes(data=raw, mime_type=mime))
    if extra_media is not None:
        raw, mime = extra_media
        contents.append(types.Part.from_bytes(data=raw, mime_type=mime))

    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=schema,
        http_options=types.HttpOptions(timeout=60_000),
        thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW),
    )
    settings = get_settings()
    candidates = [model]
    if settings.gemini_model_fast and settings.gemini_model_fast != model:
        candidates.append(settings.gemini_model_fast)

    last_exc: Exception | None = None
    response = None
    has_fallback = len(candidates) > 1
    for c_idx, candidate in enumerate(candidates):
        max_attempts = _PRIMARY_FALLBACK_ATTEMPTS if (c_idx == 0 and has_fallback) else _MAX_ATTEMPTS
        for attempt in range(max_attempts):
            try:
                response = client.models.generate_content(
                    model=candidate,
                    contents=contents,
                    config=config,
                )
                break
            except Exception as exc:
                last_exc = exc
                if _is_transient_error(exc):
                    logger.warning(
                        "Gemini transient error on %s (attempt %d/%d): %s",
                        candidate,
                        attempt + 1,
                        max_attempts,
                        str(exc)[:160],
                    )
                    if attempt < max_attempts - 1:
                        time.sleep(_RETRY_BACKOFFS[attempt])
                    continue
                raise
        if response is not None:
            break
    if response is None:
        assert last_exc is not None
        raise last_exc

    text = response.text
    if not text:
        raise RuntimeError(f"Gemini returned empty response for model {model}")
    return json.loads(text)


@overload
def json_call(
    prompt: str,
    schema: type[T],
    image: bytes | str | Path | Image.Image | None = None,
    fast: bool = False,
) -> T: ...


@overload
def json_call(
    prompt: str,
    schema: dict[str, Any],
    image: bytes | str | Path | Image.Image | None = None,
    fast: bool = False,
) -> dict[str, Any]: ...


def json_call(
    prompt: str,
    schema: type[BaseModel] | dict[str, Any],
    image: bytes | str | Path | Image.Image | None = None,
    fast: bool = False,
) -> BaseModel | dict[str, Any]:
    """Call Gemini with structured JSON output, caching responses on disk."""
    settings = get_settings()
    model = settings.gemini_model_fast if fast else settings.gemini_model
    image_data = _normalize_image(image)
    image_bytes = image_data[0] if image_data else b""
    key = compute_cache_key(model=model, prompt=prompt, image_bytes=image_bytes)
    cache_path = settings.cache_dir / f"{key}.json"

    if cache_path.exists():
        logger.info("LLM cache hit: %s (%s)", key[:12], model)
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        payload = cached["response"] if isinstance(cached, dict) and "response" in cached else cached
    else:
        logger.info("LLM cache miss: %s (%s)", key[:12], model)
        payload = _call_gemini(model=model, prompt=prompt, schema=schema, image_data=image_data)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps({"model": model, "key": key, "response": payload}, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    if isinstance(schema, type) and issubclass(schema, BaseModel):
        return schema.model_validate(payload)
    return payload


def json_call_media(
    prompt: str,
    schema: type[BaseModel] | dict[str, Any],
    media_bytes: bytes,
    mime_type: str,
    fast: bool = False,
) -> BaseModel | dict[str, Any]:
    """Call Gemini with structured JSON output and raw audio/image media bytes, cached on disk."""
    settings = get_settings()
    model = settings.gemini_model_fast if fast else settings.gemini_model
    key = compute_cache_key(model=model, prompt=f"{mime_type}:{prompt}", image_bytes=media_bytes)
    cache_path = settings.cache_dir / f"{key}.json"

    if cache_path.exists():
        logger.info("LLM media cache hit: %s (%s)", key[:12], model)
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        payload = cached["response"] if isinstance(cached, dict) and "response" in cached else cached
    else:
        logger.info("LLM media cache miss: %s (%s)", key[:12], model)
        payload = _call_gemini(
            model=model,
            prompt=prompt,
            schema=schema,
            image_data=None,
            extra_media=(media_bytes, mime_type),
        )
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps({"model": model, "key": key, "response": payload}, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    if isinstance(schema, type) and issubclass(schema, BaseModel):
        return schema.model_validate(payload)
    return payload
