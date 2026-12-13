"""Wellknown Network REST API adapter (https://wellknown.network/api/v1).

Uses only endpoints documented in ``docs/vendor/wellknown/openapi.json``,
``docs/vendor/wellknown/llms-full.txt``, and ``docs/vendor/wellknown/receipts.md``.
"""

from __future__ import annotations

import hashlib
import json
import os
from typing import Any

import httpx
from dotenv import load_dotenv

load_dotenv()

DEFAULT_BASE_URL = "https://wellknown.network/api/v1"
DEFAULT_TIMEOUT = 20.0

_CLAIM_METHOD_ALIASES = {
    "well-known file": "well_known_file",
    "well_known": "well_known_file",
    "well-known": "well_known_file",
    "dns": "dns_txt",
    "repo": "repo_file",
}


class WellknownError(RuntimeError):
    """Raised when Wellknown returns an API error or required config is missing."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


def _base_url() -> str:
    return (os.environ.get("WELLKNOWN_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")


def _api_key() -> str | None:
    load_dotenv()
    key = (os.environ.get("WELLKNOWN_API_KEY") or "").strip()
    if key:
        return key
    from signboard.state import load_state

    stored = ((load_state().get("wellknown") or {}).get("api_key") or "").strip()
    return stored or None


def _headers(api_key: str | None = None, *, require_key: bool = False) -> dict[str, str]:
    headers = {"Accept": "application/json"}
    token = api_key if api_key is not None else _api_key()
    if token:
        if token.lower().startswith("bearer "):
            headers["Authorization"] = token
        else:
            headers["Authorization"] = f"Bearer {token}"
    elif require_key:
        raise WellknownError(
            "WELLKNOWN_API_KEY is not set. Create a key at "
            "https://wellknown.network/dashboard/keys (or claim a record via "
            "POST /api/v1/claims to obtain an owner key) and set WELLKNOWN_API_KEY in .env."
        )
    return headers


def _request(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    api_key: str | None = None,
    require_key: bool = False,
    base_url: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    url = f"{(base_url or _base_url()).rstrip('/')}{path}"
    headers = _headers(api_key, require_key=require_key)
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.request(method, url, params=params, json=json_body, headers=headers)
    except httpx.HTTPError as exc:
        raise WellknownError(f"Wellknown request {method} {path} failed: {exc}") from exc

    if resp.status_code >= 400:
        code = None
        msg = resp.text.strip() or f"HTTP {resp.status_code}"
        try:
            payload = resp.json()
            err = payload.get("error") if isinstance(payload, dict) else None
            if isinstance(err, dict):
                code = err.get("code")
                msg = err.get("message") or msg
        except Exception:
            pass
        raise WellknownError(
            f"Wellknown {method} {path} failed ({resp.status_code}"
            f"{f' {code}' if code else ''}): {msg}",
            status_code=resp.status_code,
            code=code,
        )

    try:
        data = resp.json()
    except Exception as exc:
        raise WellknownError(f"Wellknown {method} {path} returned non-JSON response") from exc
    if not isinstance(data, dict):
        raise WellknownError(f"Wellknown {method} {path} returned unexpected JSON type")
    return data


def search(q: str | None = None, **filters: Any) -> dict[str, Any]:
    """Search the Wellknown index by natural-language query and structured filters."""
    # Doc: docs/vendor/wellknown/openapi.json -> paths."/search".get (operationId: searchAgents)
    # Parameters: q, capability, protocol, status, kind, category, remote, claimed,
    #             language, limit (1-100), offset, sort (relevance|recent|name).
    params: dict[str, Any] = {}
    if q is not None:
        params["q"] = q
    for key, value in filters.items():
        if value is None:
            continue
        if isinstance(value, bool):
            params[key] = "true" if value else "false"
        else:
            params[key] = value
    return _request("GET", "/search", params=params)


def resolve(
    need: str,
    protocols: list[str] | None = None,
    require_live: bool = False,
    **extra: Any,
) -> dict[str, Any]:
    """Resolve the best available agent for a task under constraints."""
    # Doc: docs/vendor/wellknown/openapi.json -> paths."/resolve".post (operationId: resolveAgent)
    # ResolveRequest: {need, protocols?, capabilities?, requireLive?, remoteOnly?,
    #                  claimedOnly?, maxPriceUsd?, limit?}.
    body: dict[str, Any] = {"need": need, "requireLive": bool(require_live)}
    if protocols is not None:
        body["protocols"] = list(protocols)

    snake_to_camel = {
        "require_live": "requireLive",
        "remote_only": "remoteOnly",
        "claimed_only": "claimedOnly",
        "max_price_usd": "maxPriceUsd",
    }
    for key, value in extra.items():
        if value is None:
            continue
        body[snake_to_camel.get(key, key)] = value
    return _request("POST", "/resolve", json_body=body)


def get_agent(agent_id: str) -> dict[str, Any]:
    """Fetch canonical agent record by handle or ag_... id."""
    # Doc: docs/vendor/wellknown/openapi.json -> paths."/agents/{id}".get (operationId: getAgent)
    return _request("GET", f"/agents/{agent_id}")


def submit(
    card_url: str | None = None,
    manifest: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Announce an agent via cardUrl or inline manifest."""
    # Doc: docs/vendor/wellknown/openapi.json -> paths."/submit".post (operationId: submitAgent)
    # RequestBody oneOf: CardSubmission {cardUrl} | ManifestSubmission {manifest}.
    # Anonymous rate limit: 5 submissions/hour; WELLKNOWN_API_KEY raises limit.
    if bool(card_url) == bool(manifest):
        raise ValueError("Provide exactly one of card_url or manifest")
    body: dict[str, Any] = {"cardUrl": card_url} if card_url else {"manifest": manifest}
    return _request("POST", "/submit", json_body=body)


def start_claim(
    agent_id: str,
    method: str = "well_known_file",
    target: str | None = None,
) -> dict[str, Any]:
    """Start an ownership claim for a record; returns instructions and verify secret."""
    # Doc: docs/vendor/wellknown/openapi.json -> paths."/claims".post (operationId: startClaim)
    # ClaimStart: {agent, method: "dns_txt"|"well_known_file"|"repo_file"|"github_owner", target?}.
    # Doc: docs/vendor/wellknown/llms-full.txt (API quickstart) ->
    #   POST /api/v1/claims {"agent":"<handle>","method":"dns_txt|well_known_file|repo_file"}
    normalized = _CLAIM_METHOD_ALIASES.get(method.strip().lower(), method)
    body: dict[str, Any] = {"agent": agent_id, "method": normalized}
    if target:
        body["target"] = target
    return _request("POST", "/claims", json_body=body)


def get_claim(claim_id: str, verify_secret: str) -> dict[str, Any]:
    """Read claim status using the verifySecret from start_claim."""
    # Doc: docs/vendor/wellknown/openapi.json -> paths."/claims/{id}".get (operationId: getClaim)
    return _request("GET", f"/claims/{claim_id}", api_key=verify_secret)


def verify_claim(claim_id: str, verify_secret: str | None = None) -> dict[str, Any]:
    """Verify a pending claim once proof is published; may return owner apiKey once."""
    # Doc: docs/vendor/wellknown/openapi.json -> paths."/claims/{id}/verify".post (operationId: verifyClaim)
    # Doc: docs/vendor/wellknown/llms-full.txt (API quickstart) ->
    #   POST /api/v1/claims/<id>/verify (Authorization: Bearer <verifySecret>) -> verified + owner API key (once)
    return _request(
        "POST",
        f"/claims/{claim_id}/verify",
        api_key=verify_secret,
        require_key=(verify_secret is None),
    )


def status(agent_id: str, limit: int | None = None) -> dict[str, Any]:
    """Fetch observed status, 30d reliability window, receipt counts, and recent checks."""
    # Doc: docs/vendor/wellknown/openapi.json -> paths."/agents/{id}/status".get (operationId: getAgentStatus)
    params = {"limit": limit} if limit is not None else None
    return _request("GET", f"/agents/{agent_id}/status", params=params)


def tools(agent_id: str) -> dict[str, Any]:
    """Fetch observed tool definitions and tool surface history for an agent."""
    # Doc: docs/vendor/wellknown/openapi.json -> paths."/agents/{id}/tools".get (operationId: getAgentTools)
    return _request("GET", f"/agents/{agent_id}/tools")


def history(
    agent_id: str,
    kind: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Fetch append-only event ledger for an agent record."""
    # Doc: docs/vendor/wellknown/openapi.json -> paths."/agents/{id}/history".get (operationId: getAgentHistory)
    params: dict[str, Any] = {}
    if kind is not None:
        params["kind"] = kind
    if limit is not None:
        params["limit"] = limit
    return _request("GET", f"/agents/{agent_id}/history", params=params or None)


def canonical_receipt_hash(body: dict[str, Any]) -> str:
    """Compute hex(sha256(canonical_json(body))) per Wellknown signed task receipts v1."""
    # Doc: docs/vendor/wellknown/receipts.md ("Signing"):
    #   1. Canonicalise the body: JSON with object keys sorted recursively, no whitespace.
    #   2. Hash it: hash = hex(sha256(canonical)).
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def sign_receipt_hash(hash_hex: str, seed_hex: str | None = None) -> tuple[str, str]:
    """Sign a 64-char SHA-256 hex digest with Ed25519; return (sig_b64url, pub_b64url)."""
    import base64

    from nacl.signing import SigningKey

    sk = SigningKey(bytes.fromhex(seed_hex)) if seed_hex else SigningKey.generate()
    signed = sk.sign(hash_hex.encode("ascii"))
    sig_b64url = base64.urlsafe_b64encode(signed.signature).rstrip(b"=").decode("ascii")
    pub_b64url = base64.urlsafe_b64encode(bytes(sk.verify_key)).rstrip(b"=").decode("ascii")
    return sig_b64url, pub_b64url


def verify_receipt_signature_local(hash_hex: str, sig_b64url: str, pub_b64url: str) -> bool:
    """Verify a base64url Ed25519 signature over hash_hex using PyNaCl."""
    import base64

    from nacl.exceptions import BadSignatureError
    from nacl.signing import VerifyKey

    def _b64url_decode(val: str) -> bytes:
        pad = "=" * ((4 - len(val) % 4) % 4)
        return base64.urlsafe_b64decode(val + pad)

    try:
        vk = VerifyKey(_b64url_decode(pub_b64url))
        vk.verify(hash_hex.encode("ascii"), _b64url_decode(sig_b64url))
        return True
    except (BadSignatureError, ValueError):
        return False


def create_receipt(
    body: dict[str, Any],
    *,
    provider_signature: str | None = None,
    requester_signature: str | None = None,
) -> dict[str, Any]:
    """Record a signed task receipt (requires WELLKNOWN_API_KEY)."""
    # Doc: docs/vendor/wellknown/openapi.json -> paths."/receipts".post (operationId: createReceipt)
    # Requires Authorization: Bearer wk_live_...
    payload: dict[str, Any] = {"body": body}
    if provider_signature:
        payload["providerSignature"] = provider_signature
    if requester_signature:
        payload["requesterSignature"] = requester_signature
    return _request("POST", "/receipts", json_body=payload, require_key=True)


def verify_receipt(
    body: dict[str, Any],
    *,
    provider_signature: str | None = None,
    requester_signature: str | None = None,
) -> dict[str, Any]:
    """Stateless signature verification against published keys (no API key required)."""
    # Doc: docs/vendor/wellknown/openapi.json -> paths."/receipts/verify".post (operationId: verifyReceipt)
    payload: dict[str, Any] = {"body": body}
    if provider_signature:
        payload["providerSignature"] = provider_signature
    if requester_signature:
        payload["requesterSignature"] = requester_signature
    return _request("POST", "/receipts/verify", json_body=payload)
