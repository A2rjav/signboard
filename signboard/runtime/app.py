"""Multi-tenant shop runtime FastAPI application (port 8801)."""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Form, Header, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel

from signboard.config import FAVICON_SVG, configure_utf8_stdio, get_settings
from signboard.models import ShopSpec

configure_utf8_stdio()
from signboard.rules_gen import UnsafeRulesError, validate_rules_ast
from signboard.runtime import notify, rules_worker
from signboard.runtime.mcp_server import (
    _quote_with_latest_booking_fallback,
    check_booking_hours,
    handle_mcp_request,
    handle_root_mcp_request,
)
from signboard.runtime.pages import (
    build_directory_agent_card,
    build_shop_agent_card,
    render_booking_page,
    render_llms_txt,
)
from signboard.runtime.store import RuntimeStore, now_ist, parse_iso_ist


class ShopBundle(BaseModel):
    spec: ShopSpec
    rules_source: str
    wellknown_status: str | None = None
    wellknown_id: str | None = None


class BookingDecision(BaseModel):
    decision: str


class WellknownVerifyPayload(BaseModel):
    token: str | None = None
    snippet: str | None = None


class ShopWellknownUpdate(BaseModel):
    wellknown_status: str | None = None
    wellknown_id: str | None = None


class ReceiptSignRequest(BaseModel):
    shop_slug: str
    body: dict[str, Any]


def _base_url(request: Request) -> str:
    configured = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
    if configured:
        return configured
    return str(request.base_url).rstrip("/")


def _verify_token(token: str | None) -> None:
    expected = os.environ.get("RUNTIME_TOKEN", get_settings().runtime_token)
    if token != expected:
        raise HTTPException(
            status_code=401,
            detail="Invalid or missing runtime token (check RUNTIME_TOKEN)",
        )


def create_runtime_app(
    db_path: Path | None = None,
    shops_dir: Path | None = None,
) -> FastAPI:
    """Create a FastAPI shop runtime app backed by the given SQLite/shops paths."""
    store = RuntimeStore(db_path=db_path, shops_dir=shops_dir)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        stop_event = asyncio.Event()

        async def _expiry_loop() -> None:
            while not stop_event.is_set():
                try:
                    expired = await asyncio.to_thread(store.expire_stale_bookings)
                    for booking in expired:
                        await asyncio.to_thread(notify.notify_booking_expired, booking)
                except Exception:
                    pass
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=2.0)
                except asyncio.TimeoutError:
                    pass

        task = asyncio.create_task(_expiry_loop())
        try:
            yield
        finally:
            stop_event.set()
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    app = FastAPI(title="Signboard Shop Runtime", version="2.0.0", lifespan=lifespan)
    app.state.store = store

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/favicon.svg")
    @app.get("/favicon.ico")
    def favicon() -> Response:
        return Response(content=FAVICON_SVG, media_type="image/svg+xml")

    @app.get("/.well-known/agent-card.json")
    def directory_agent_card(request: Request) -> JSONResponse:
        shops = store.list_shops()
        specs = [s["spec"] for s in shops]
        return JSONResponse(build_directory_agent_card(specs, _base_url(request)))

    @app.get("/.well-known/wellknown-verify.txt", response_class=PlainTextResponse)
    def wellknown_verify_txt() -> PlainTextResponse:
        content = store.get_meta("wellknown_verify_txt")
        if not content:
            raise HTTPException(status_code=404, detail="No Wellknown verification token configured")
        return PlainTextResponse(content)

    @app.get("/s/{slug}", response_class=HTMLResponse)
    def shop_page(slug: str, request: Request) -> HTMLResponse:
        shop = store.get_shop(slug)
        if not shop:
            raise HTTPException(status_code=404, detail=f"Shop '{slug}' not found")
        html_str = render_booking_page(
            spec=shop["spec"],
            base_url=_base_url(request),
            wellknown_status=shop.get("wellknown_status"),
        )
        return HTMLResponse(html_str)

    @app.post("/s/{slug}/book", response_class=HTMLResponse)
    def shop_web_book(
        slug: str,
        request: Request,
        service_choice: str = Form(...),
        start: str = Form(...),
        customer_name: str = Form(...),
        customer_phone: str = Form(""),
        note: str = Form(""),
    ) -> HTMLResponse:
        shop = store.get_shop(slug)
        if not shop:
            raise HTTPException(status_code=404, detail=f"Shop '{slug}' not found")
        spec: ShopSpec = shop["spec"]
        rules_path = shop["rules_path"]

        if "::" in service_choice:
            service_id, variant = service_choice.split("::", 1)
        else:
            service_id, variant = service_choice, None

        svc = next((s for s in spec.services if s.id == service_id), None)
        if svc is None:
            return HTMLResponse(
                render_booking_page(
                    spec, _base_url(request), shop.get("wellknown_status"), "Unknown service selected."
                ),
                status_code=400,
            )

        try:
            start_dt = parse_iso_ist(start)
        except ValueError:
            return HTMLResponse(
                render_booking_page(
                    spec, _base_url(request), shop.get("wellknown_status"), "Invalid date/time format."
                ),
                status_code=400,
            )

        if start_dt <= now_ist():
            return HTMLResponse(
                render_booking_page(
                    spec, _base_url(request), shop.get("wellknown_status"), "Cannot book a time in the past."
                ),
                status_code=400,
            )

        open_res = check_booking_hours(spec, rules_path, start_dt, svc.duration_min)
        if not open_res.get("ok"):
            return HTMLResponse(
                render_booking_page(
                    spec,
                    _base_url(request),
                    shop.get("wellknown_status"),
                    open_res.get("reason") or "Shop is closed at that time.",
                ),
                status_code=400,
            )

        quote_res = _quote_with_latest_booking_fallback(
            spec,
            rules_path,
            svc,
            variant,
            start_dt,
            [],
            bypassed_rules_hours=bool(open_res.get("bypassed_rules_hours")),
        )
        if not quote_res.get("ok") or not quote_res.get("price_inr"):
            return HTMLResponse(
                render_booking_page(
                    spec,
                    _base_url(request),
                    shop.get("wellknown_status"),
                    quote_res.get("reason") or "Unable to quote price.",
                ),
                status_code=400,
            )

        clean_phone = customer_phone.strip()
        if not clean_phone:
            return HTMLResponse(
                render_booking_page(
                    spec,
                    _base_url(request),
                    shop.get("wellknown_status"),
                    "Customer phone number is required. Please enter your phone number.",
                    feedback_is_error=True,
                ),
                status_code=400,
            )

        cap = rules_worker.capacity(rules_path, start_dt.isoformat())
        booking, _ = store.create_booking_with_hold(
            shop_slug=slug,
            service_id=svc.id,
            variant=variant,
            start_iso=start_dt.isoformat(),
            duration_min=svc.duration_min,
            capacity_chairs=cap,
            customer_name=customer_name.strip() or "Guest",
            customer_phone=clean_phone,
            customer_note=note[:2000],
            channel="web",
            agent_name=None,
            quote_inr=int(quote_res["price_inr"]),
        )
        if booking is None:
            feedback = "Sorry, all chairs are already held for that slot. Please pick another time."
            is_err = True
        else:
            notify.notify_booking_requested(booking)
            code_label = booking.short_code or booking.id
            feedback = (
                f"Booking request {code_label} ({booking.id}) submitted (₹{booking.quote_inr}). "
                "Pending owner approval."
            )
            is_err = False
        return HTMLResponse(
            render_booking_page(
                spec,
                _base_url(request),
                shop.get("wellknown_status"),
                feedback,
                feedback_is_error=is_err,
            )
        )

    @app.get("/s/{slug}/llms.txt", response_class=PlainTextResponse)
    def shop_llms_txt(slug: str, request: Request) -> PlainTextResponse:
        shop = store.get_shop(slug)
        if not shop:
            raise HTTPException(status_code=404, detail=f"Shop '{slug}' not found")
        return PlainTextResponse(render_llms_txt(shop["spec"], _base_url(request)))

    @app.get("/s/{slug}/.well-known/agent-card.json")
    def shop_agent_card(slug: str, request: Request) -> JSONResponse:
        shop = store.get_shop(slug)
        if not shop:
            raise HTTPException(status_code=404, detail=f"Shop '{slug}' not found")
        return JSONResponse(build_shop_agent_card(shop["spec"], _base_url(request)))

    @app.get("/mcp")
    def root_mcp_get_not_allowed() -> Response:
        return Response(status_code=405, headers={"Allow": "POST"})

    @app.post("/mcp")
    async def root_mcp_post(request: Request) -> Response:
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "Parse error"},
                },
                status_code=400,
            )
        status_code, body = await asyncio.to_thread(handle_root_mcp_request, store, payload)
        if body is None:
            return Response(status_code=status_code)
        return JSONResponse(body, status_code=status_code)

    @app.get("/s/{slug}/mcp")
    def mcp_get_not_allowed(slug: str) -> Response:
        return Response(status_code=405, headers={"Allow": "POST"})

    @app.post("/s/{slug}/mcp")
    async def mcp_post(slug: str, request: Request) -> Response:
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "Parse error"},
                },
                status_code=400,
            )
        status_code, body = await asyncio.to_thread(handle_mcp_request, store, slug, payload)
        if body is None:
            return Response(status_code=status_code)
        return JSONResponse(body, status_code=status_code)

    @app.get("/internal/shops")
    def internal_list_shops(
        x_runtime_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_token(x_runtime_token)
        shops = store.list_shops()
        return {
            "ok": True,
            "shops": [{"slug": s["slug"], "name": s["spec"].name} for s in shops],
        }

    @app.put("/internal/shops/{slug}")
    def internal_upsert_shop(
        slug: str,
        bundle: ShopBundle,
        x_runtime_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_token(x_runtime_token)
        if bundle.spec.slug != slug:
            bundle = bundle.model_copy(
                update={"spec": bundle.spec.model_copy(update={"slug": slug})}
            )
        violations = validate_rules_ast(bundle.rules_source)
        if violations:
            raise HTTPException(
                status_code=400,
                detail=f"Unsafe rules rejected: {'; '.join(violations)}",
            )
        res = store.upsert_shop(
            spec=bundle.spec,
            rules_source=bundle.rules_source,
            wellknown_status=bundle.wellknown_status,
            wellknown_id=bundle.wellknown_id,
        )
        return {"ok": True, **res}

    @app.delete("/internal/shops/{slug}")
    def internal_delete_shop(
        slug: str,
        x_runtime_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_token(x_runtime_token)
        deleted = store.delete_shop(slug)
        return {"ok": True, "slug": slug, "deleted": deleted}

    @app.post("/internal/bookings/{booking_id}/decision")
    def internal_booking_decision(
        booking_id: str,
        body: BookingDecision,
        x_runtime_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_token(x_runtime_token)
        if body.decision not in ("confirm", "decline"):
            raise HTTPException(status_code=400, detail="decision must be 'confirm' or 'decline'")
        existing = store.get_booking(booking_id)
        if existing is None:
            raise HTTPException(status_code=404, detail=f"Booking '{booking_id}' not found")
        booking = store.decide_booking(booking_id, body.decision)
        if booking is None:
            raise HTTPException(status_code=404, detail=f"Booking '{booking_id}' not found")
        expected_status = "confirmed" if body.decision == "confirm" else "declined"
        if existing.status != "pending" or booking.status != expected_status:
            raise HTTPException(
                status_code=409,
                detail=f"{booking.short_code or booking.id} already {booking.status}",
            )
        return {"ok": True, "booking": booking.model_dump()}

    @app.get("/internal/bookings")
    def internal_list_bookings(
        shop_slug: str | None = None,
        status: str | None = None,
        x_runtime_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_token(x_runtime_token)
        bookings = store.list_bookings(shop_slug=shop_slug, status=status)
        return {"ok": True, "bookings": [b.model_dump() for b in bookings]}

    @app.post("/internal/shops/{slug}/reset-bookings")
    def internal_reset_shop_bookings(
        slug: str,
        x_runtime_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_token(x_runtime_token)
        if not store.get_shop(slug):
            raise HTTPException(status_code=404, detail=f"Shop '{slug}' not found")
        deleted = store.reset_shop_bookings(slug)
        return {"ok": True, "slug": slug, "deleted_bookings": deleted}

    @app.put("/internal/wellknown/verify")
    def internal_set_wellknown_verify(
        payload: WellknownVerifyPayload,
        x_runtime_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_token(x_runtime_token)
        raw = (payload.snippet or payload.token or "").strip()
        if not raw:
            raise HTTPException(status_code=400, detail="Provide 'token' or 'snippet'")
        content = raw if raw.startswith("wellknown-verify=") else f"wellknown-verify={raw}"
        store.set_meta("wellknown_verify_txt", content + "\n")
        return {"ok": True, "path": "/.well-known/wellknown-verify.txt"}

    @app.patch("/internal/shops/{slug}/wellknown")
    def internal_update_shop_wellknown(
        slug: str,
        payload: ShopWellknownUpdate,
        x_runtime_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_token(x_runtime_token)
        updated = store.update_shop_wellknown(
            slug=slug,
            wellknown_status=payload.wellknown_status,
            wellknown_id=payload.wellknown_id,
        )
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Shop '{slug}' not found")
        return {"ok": True, **updated}

    @app.post("/internal/receipts/sign")
    def internal_sign_receipt(
        payload: ReceiptSignRequest,
        x_runtime_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_token(x_runtime_token)
        if not store.get_shop(payload.shop_slug):
            raise HTTPException(status_code=404, detail=f"Shop '{payload.shop_slug}' not found")
        from signboard import wellknown

        seed_hex = store.get_or_create_shop_signing_key_hex(payload.shop_slug)
        hash_hex = wellknown.canonical_receipt_hash(payload.body)
        sig_b64url, pub_b64url = wellknown.sign_receipt_hash(hash_hex, seed_hex=seed_hex)
        return {
            "ok": True,
            "hash": hash_hex,
            "providerSignature": sig_b64url,
            "publicKey": pub_b64url,
        }

    return app


app = create_runtime_app()
