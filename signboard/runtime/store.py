"""SQLite persistence for shops, services, bookings, and atomic slot holds."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from signboard.config import get_settings
from signboard.models import Booking, ShopSpec

IST = timezone(timedelta(hours=5, minutes=30))


def now_ist() -> datetime:
    return datetime.now(IST)


def parse_iso_ist(value: str) -> datetime:
    """Parse an ISO-8601 string and normalize it to Asia/Kolkata (+05:30)."""
    dt = datetime.fromisoformat(value.strip())
    if dt.tzinfo is None:
        return dt.replace(tzinfo=IST)
    return dt.astimezone(IST)


class RuntimeStore:
    """Thread-safe SQLite store with BEGIN IMMEDIATE slot-hold locking."""

    def __init__(self, db_path: Path | None = None, shops_dir: Path | None = None) -> None:
        settings = get_settings()
        self.db_path = Path(db_path) if db_path else settings.db_path
        self.shops_dir = Path(shops_dir) if shops_dir else settings.shops_dir
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.shops_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=30.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=15000")
        return conn

    def _init_db(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS shops (
                        slug TEXT PRIMARY KEY,
                        spec_json TEXT NOT NULL,
                        rules_source TEXT NOT NULL,
                        rules_path TEXT NOT NULL,
                        owner_whatsapp TEXT,
                        wellknown_status TEXT,
                        wellknown_id TEXT,
                        updated_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS services (
                        shop_slug TEXT NOT NULL,
                        id TEXT NOT NULL,
                        name TEXT NOT NULL,
                        category TEXT NOT NULL,
                        price_inr INTEGER,
                        variants_json TEXT NOT NULL,
                        duration_min INTEGER NOT NULL,
                        notes TEXT,
                        confidence REAL NOT NULL,
                        PRIMARY KEY (shop_slug, id)
                    );
                    CREATE TABLE IF NOT EXISTS bookings (
                        id TEXT PRIMARY KEY,
                        shop_slug TEXT NOT NULL,
                        service_id TEXT NOT NULL,
                        variant TEXT,
                        start TEXT NOT NULL,
                        end_iso TEXT NOT NULL,
                        customer_name TEXT NOT NULL,
                        customer_phone TEXT,
                        customer_note TEXT NOT NULL,
                        short_code TEXT,
                        expires_at TEXT,
                        channel TEXT NOT NULL,
                        agent_name TEXT,
                        status TEXT NOT NULL,
                        quote_inr INTEGER NOT NULL,
                        created_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS slot_holds (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        booking_id TEXT NOT NULL UNIQUE,
                        shop_slug TEXT NOT NULL,
                        start_iso TEXT NOT NULL,
                        end_iso TEXT NOT NULL,
                        chair_idx INTEGER NOT NULL,
                        status TEXT NOT NULL,
                        expires_at TEXT,
                        created_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_holds_shop_time
                        ON slot_holds (shop_slug, status, start_iso, end_iso);
                    CREATE TABLE IF NOT EXISTS runtime_meta (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    );
                    """
                )
                # Idempotent column migrations for existing SQLite DBs
                self._ensure_column(conn, "shops", "owner_whatsapp", "TEXT")
                self._ensure_column(conn, "bookings", "customer_phone", "TEXT")
                self._ensure_column(conn, "bookings", "short_code", "TEXT")
                self._ensure_column(conn, "bookings", "expires_at", "TEXT")
                self._ensure_column(conn, "slot_holds", "expires_at", "TEXT")
            finally:
                conn.close()

    @staticmethod
    def _ensure_column(conn: sqlite3.Connection, table: str, column: str, col_type: str) -> None:
        cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_type}")

    @staticmethod
    def _row_to_booking(row: sqlite3.Row) -> Booking:
        keys = set(row.keys())
        return Booking(
            id=row["id"],
            shop_slug=row["shop_slug"],
            service_id=row["service_id"],
            variant=row["variant"],
            start=row["start"],
            customer_name=row["customer_name"],
            customer_phone=row["customer_phone"] if "customer_phone" in keys else None,
            customer_note=row["customer_note"],
            short_code=row["short_code"] if "short_code" in keys else None,
            expires_at=row["expires_at"] if "expires_at" in keys else None,
            channel=row["channel"],
            agent_name=row["agent_name"],
            status=row["status"],
            quote_inr=row["quote_inr"],
            created_at=row["created_at"],
        )

    @staticmethod
    def _next_short_code(conn: sqlite3.Connection) -> str:
        row = conn.execute("SELECT value FROM runtime_meta WHERE key = 'short_code_seq'").fetchone()
        seq = int(row["value"]) + 1 if row else 1
        conn.execute(
            """
            INSERT INTO runtime_meta (key, value) VALUES ('short_code_seq', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (str(seq),),
        )
        # Human-friendly codes: A1..A99, B1..B99, ...
        letter_idx = (seq - 1) // 99
        num = ((seq - 1) % 99) + 1
        letter = chr(ord("A") + (letter_idx % 26))
        return f"{letter}{num}"

    def set_meta(self, key: str, value: str) -> None:
        """Persist a key/value pair in runtime_meta."""
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    """
                    INSERT INTO runtime_meta (key, value) VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (key, value),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def get_meta(self, key: str) -> str | None:
        """Fetch a value from runtime_meta."""
        conn = self._connect()
        try:
            row = conn.execute("SELECT value FROM runtime_meta WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else None
        finally:
            conn.close()

    def update_shop_wellknown(
        self,
        slug: str,
        wellknown_status: str | None = None,
        wellknown_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Update Wellknown status/id on an existing shop."""
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT wellknown_status, wellknown_id FROM shops WHERE slug = ?",
                    (slug,),
                ).fetchone()
                if not row:
                    conn.execute("ROLLBACK")
                    return None
                new_status = wellknown_status if wellknown_status is not None else row["wellknown_status"]
                new_id = wellknown_id if wellknown_id is not None else row["wellknown_id"]
                conn.execute(
                    "UPDATE shops SET wellknown_status = ?, wellknown_id = ?, updated_at = ? WHERE slug = ?",
                    (new_status, new_id, now_ist().isoformat(), slug),
                )
                conn.execute("COMMIT")
                return {
                    "slug": slug,
                    "wellknown_status": new_status,
                    "wellknown_id": new_id,
                }
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def get_or_create_shop_signing_key_hex(self, slug: str) -> str:
        """Return the 32-byte Ed25519 seed hex for a shop, generating and persisting it if absent."""
        shop_dir = self.shops_dir / slug
        shop_dir.mkdir(parents=True, exist_ok=True)
        key_path = shop_dir / "receipt_key.json"
        with self._lock:
            if key_path.exists():
                try:
                    data = json.loads(key_path.read_text(encoding="utf-8"))
                    if isinstance(data, dict) and data.get("seed_hex"):
                        return str(data["seed_hex"])
                except (OSError, json.JSONDecodeError):
                    pass
            from nacl.signing import SigningKey

            sk = SigningKey.generate()
            seed_hex = bytes(sk).hex()
            key_path.write_text(
                json.dumps({"seed_hex": seed_hex}, indent=2),
                encoding="utf-8",
            )
            return seed_hex

    def upsert_shop(
        self,
        spec: ShopSpec,
        rules_source: str,
        wellknown_status: str | None = None,
        wellknown_id: str | None = None,
    ) -> dict[str, Any]:
        """Store/update a shop bundle, sync its services table, and write rules.py to disk."""
        shop_dir = self.shops_dir / spec.slug
        shop_dir.mkdir(parents=True, exist_ok=True)
        rules_path = shop_dir / f"rules_v{spec.spec_version}.py"
        rules_path.write_text(rules_source, encoding="utf-8")
        # Also keep a stable active symlink/copy at rules.py
        active_path = shop_dir / "rules.py"
        active_path.write_text(rules_source, encoding="utf-8")

        now_iso = now_ist().isoformat()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                existing = conn.execute(
                    "SELECT wellknown_status, wellknown_id FROM shops WHERE slug = ?",
                    (spec.slug,),
                ).fetchone()
                wk_status = wellknown_status if wellknown_status is not None else (
                    existing["wellknown_status"] if existing else None
                )
                wk_id = wellknown_id if wellknown_id is not None else (
                    existing["wellknown_id"] if existing else None
                )
                conn.execute(
                    """
                    INSERT INTO shops (slug, spec_json, rules_source, rules_path, owner_whatsapp, wellknown_status, wellknown_id, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(slug) DO UPDATE SET
                        spec_json = excluded.spec_json,
                        rules_source = excluded.rules_source,
                        rules_path = excluded.rules_path,
                        owner_whatsapp = excluded.owner_whatsapp,
                        wellknown_status = excluded.wellknown_status,
                        wellknown_id = excluded.wellknown_id,
                        updated_at = excluded.updated_at
                    """,
                    (
                        spec.slug,
                        spec.model_dump_json(),
                        rules_source,
                        str(active_path),
                        spec.owner_whatsapp,
                        wk_status,
                        wk_id,
                        now_iso,
                    ),
                )
                conn.execute("DELETE FROM services WHERE shop_slug = ?", (spec.slug,))
                for svc in spec.services:
                    conn.execute(
                        """
                        INSERT INTO services (
                            shop_slug, id, name, category, price_inr, variants_json,
                            duration_min, notes, confidence
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            spec.slug,
                            svc.id,
                            svc.name,
                            svc.category,
                            svc.price_inr,
                            json.dumps([v.model_dump() for v in svc.variants]),
                            svc.duration_min,
                            svc.notes,
                            svc.confidence,
                        ),
                    )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

        return {
            "slug": spec.slug,
            "rules_path": str(active_path),
            "wellknown_status": wk_status,
            "wellknown_id": wk_id,
        }

    def get_shop(self, slug: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM shops WHERE slug = ?", (slug,)).fetchone()
            if not row:
                return None
            keys = set(row.keys())
            return {
                "slug": row["slug"],
                "spec": ShopSpec.model_validate_json(row["spec_json"]),
                "rules_source": row["rules_source"],
                "rules_path": row["rules_path"],
                "owner_whatsapp": row["owner_whatsapp"] if "owner_whatsapp" in keys else None,
                "wellknown_status": row["wellknown_status"],
                "wellknown_id": row["wellknown_id"],
                "updated_at": row["updated_at"],
            }
        finally:
            conn.close()

    def list_shops(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM shops ORDER BY slug").fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                keys = set(r.keys())
                out.append(
                    {
                        "slug": r["slug"],
                        "spec": ShopSpec.model_validate_json(r["spec_json"]),
                        "rules_path": r["rules_path"],
                        "owner_whatsapp": r["owner_whatsapp"] if "owner_whatsapp" in keys else None,
                        "wellknown_status": r["wellknown_status"],
                        "wellknown_id": r["wellknown_id"],
                        "updated_at": r["updated_at"],
                    }
                )
            return out
        finally:
            conn.close()

    def count_active_holds(self, shop_slug: str, start_iso: str, end_iso: str) -> int:
        start_norm = parse_iso_ist(start_iso).isoformat()
        end_norm = parse_iso_ist(end_iso).isoformat()
        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM slot_holds
                WHERE shop_slug = ?
                  AND status IN ('pending', 'confirmed')
                  AND start_iso < ?
                  AND end_iso > ?
                """,
                (shop_slug, end_norm, start_norm),
            ).fetchone()
            return int(row["cnt"]) if row else 0
        finally:
            conn.close()

    def create_booking_with_hold(
        self,
        shop_slug: str,
        service_id: str,
        variant: str | None,
        start_iso: str,
        duration_min: int,
        capacity_chairs: int,
        customer_name: str,
        customer_note: str,
        channel: str,
        agent_name: str | None,
        quote_inr: int,
        customer_phone: str | None = None,
        hold_ttl_seconds: int | None = None,
    ) -> tuple[Booking | None, str]:
        """Atomically acquire a chair hold via SQLite BEGIN IMMEDIATE and create a pending booking."""
        start_dt = parse_iso_ist(start_iso)
        end_dt = start_dt + timedelta(minutes=duration_min)
        start_norm = start_dt.isoformat()
        end_norm = end_dt.isoformat()
        now_dt = now_ist()
        created_at = now_dt.isoformat()
        ttl_s = hold_ttl_seconds if hold_ttl_seconds is not None else get_settings().booking_hold_ttl_seconds
        expires_at = (now_dt + timedelta(seconds=max(5, int(ttl_s)))).isoformat()
        booking_id = f"bk_{uuid.uuid4().hex[:10]}"
        clean_phone = (customer_phone or "").strip() or None

        for attempt in range(5):
            with self._lock:
                conn = self._connect()
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    rows = conn.execute(
                        """
                        SELECT chair_idx FROM slot_holds
                        WHERE shop_slug = ?
                          AND status IN ('pending', 'confirmed')
                          AND start_iso < ?
                          AND end_iso > ?
                        """,
                        (shop_slug, end_norm, start_norm),
                    ).fetchall()
                    used_chairs = {int(r["chair_idx"]) for r in rows}
                    if len(rows) >= capacity_chairs:
                        conn.execute("ROLLBACK")
                        return None, "slot_full"

                    chair_idx = 0
                    while chair_idx in used_chairs:
                        chair_idx += 1

                    short_code = self._next_short_code(conn)
                    conn.execute(
                        """
                        INSERT INTO bookings (
                            id, shop_slug, service_id, variant, start, end_iso,
                            customer_name, customer_phone, customer_note, short_code, expires_at,
                            channel, agent_name, status, quote_inr, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                        """,
                        (
                            booking_id,
                            shop_slug,
                            service_id,
                            variant,
                            start_norm,
                            end_norm,
                            customer_name,
                            clean_phone,
                            customer_note,
                            short_code,
                            expires_at,
                            channel,
                            agent_name,
                            quote_inr,
                            created_at,
                        ),
                    )
                    conn.execute(
                        """
                        INSERT INTO slot_holds (
                            booking_id, shop_slug, start_iso, end_iso, chair_idx, status, expires_at, created_at
                        ) VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)
                        """,
                        (
                            booking_id,
                            shop_slug,
                            start_norm,
                            end_norm,
                            chair_idx,
                            expires_at,
                            created_at,
                        ),
                    )
                    conn.execute("COMMIT")
                    booking = Booking(
                        id=booking_id,
                        shop_slug=shop_slug,
                        service_id=service_id,
                        variant=variant,
                        start=start_norm,
                        customer_name=customer_name,
                        customer_phone=clean_phone,
                        customer_note=customer_note,
                        short_code=short_code,
                        expires_at=expires_at,
                        channel="web" if channel == "web" else "agent",
                        agent_name=agent_name,
                        status="pending",
                        quote_inr=quote_inr,
                        created_at=created_at,
                    )
                    return booking, "pending_owner_approval"
                except sqlite3.OperationalError as exc:
                    try:
                        conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                    if "locked" in str(exc).lower() and attempt < 4:
                        time.sleep(0.05 * (attempt + 1))
                        continue
                    raise
                except Exception:
                    try:
                        conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                    raise
                finally:
                    conn.close()

        return None, "slot_full"

    def get_booking(self, booking_id: str) -> Booking | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM bookings WHERE id = ? OR UPPER(short_code) = UPPER(?)",
                (booking_id, booking_id),
            ).fetchone()
            return self._row_to_booking(row) if row else None
        finally:
            conn.close()

    def get_booking_by_short_code(self, short_code: str, shop_slug: str | None = None) -> Booking | None:
        conn = self._connect()
        try:
            if shop_slug:
                row = conn.execute(
                    "SELECT * FROM bookings WHERE UPPER(short_code) = UPPER(?) AND shop_slug = ?",
                    (short_code.strip(), shop_slug),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM bookings WHERE UPPER(short_code) = UPPER(?) ORDER BY created_at DESC LIMIT 1",
                    (short_code.strip(),),
                ).fetchone()
            return self._row_to_booking(row) if row else None
        finally:
            conn.close()

    def expire_stale_bookings(self, now_iso: str | None = None) -> list[Booking]:
        """Mark expired pending bookings as 'expired' and release their chair holds."""
        cutoff = parse_iso_ist(now_iso) if now_iso else now_ist()
        expired: list[Booking] = []
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                rows = conn.execute(
                    "SELECT * FROM bookings WHERE status = 'pending' AND expires_at IS NOT NULL",
                ).fetchall()
                to_expire: list[str] = []
                for row in rows:
                    try:
                        if parse_iso_ist(row["expires_at"]) <= cutoff:
                            to_expire.append(str(row["id"]))
                    except ValueError:
                        continue
                for bid in to_expire:
                    conn.execute("UPDATE bookings SET status = 'expired' WHERE id = ?", (bid,))
                    conn.execute("UPDATE slot_holds SET status = 'released' WHERE booking_id = ?", (bid,))
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

        for bid in to_expire:
            b = self.get_booking(bid)
            if b is not None:
                expired.append(b)
        return expired

    def decide_booking(
        self,
        booking_id: str,
        decision: str,
        *,
        now_iso: str | None = None,
    ) -> Booking | None:
        """Confirm or decline a pending, non-expired booking (by id or short code)."""
        if decision not in ("confirm", "decline"):
            raise ValueError(f"Invalid decision: {decision}")
        new_status = "confirmed" if decision == "confirm" else "declined"
        hold_status = "confirmed" if decision == "confirm" else "released"
        resolved_id: str | None = None
        cutoff = parse_iso_ist(now_iso) if now_iso else now_ist()

        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT * FROM bookings WHERE id = ? OR UPPER(short_code) = UPPER(?) ORDER BY created_at DESC LIMIT 1",
                    (booking_id, booking_id),
                ).fetchone()
                if not row:
                    conn.execute("ROLLBACK")
                    return None
                resolved_id = str(row["id"])
                cur_status = str(row["status"])
                if cur_status == "pending" and row["expires_at"]:
                    try:
                        if parse_iso_ist(str(row["expires_at"])) <= cutoff:
                            conn.execute(
                                "UPDATE bookings SET status = 'expired' WHERE id = ?",
                                (resolved_id,),
                            )
                            conn.execute(
                                "UPDATE slot_holds SET status = 'released' WHERE booking_id = ?",
                                (resolved_id,),
                            )
                            conn.execute("COMMIT")
                            return self.get_booking(resolved_id)
                    except ValueError:
                        pass
                if cur_status != "pending":
                    conn.execute("ROLLBACK")
                    return self._row_to_booking(row)
                conn.execute(
                    "UPDATE bookings SET status = ? WHERE id = ?",
                    (new_status, resolved_id),
                )
                conn.execute(
                    "UPDATE slot_holds SET status = ? WHERE booking_id = ?",
                    (hold_status, resolved_id),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

        return self.get_booking(resolved_id) if resolved_id else None

    def list_bookings(self, shop_slug: str | None = None, status: str | None = None) -> list[Booking]:
        conn = self._connect()
        try:
            clauses: list[str] = []
            params: list[Any] = []
            if shop_slug:
                clauses.append("shop_slug = ?")
                params.append(shop_slug)
            if status:
                clauses.append("status = ?")
                params.append(status)
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            rows = conn.execute(
                f"SELECT * FROM bookings {where} ORDER BY created_at DESC",
                tuple(params),
            ).fetchall()
            return [self._row_to_booking(r) for r in rows]
        finally:
            conn.close()

    def reset_all_bookings(self) -> int:
        """Delete all bookings, slot holds, and reset short_code_seq (used by reset_demo)."""
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute("DELETE FROM bookings")
                conn.execute("DELETE FROM slot_holds")
                conn.execute("DELETE FROM runtime_meta WHERE key = 'short_code_seq'")
                conn.execute("COMMIT")
                return int(cur.rowcount or 0)
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def reset_shop_bookings(self, slug: str) -> int:
        """Delete all bookings and slot holds for a shop (used by demo reset)."""
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute("DELETE FROM bookings WHERE shop_slug = ?", (slug,))
                conn.execute("DELETE FROM slot_holds WHERE shop_slug = ?", (slug,))
                conn.execute("COMMIT")
                return int(cur.rowcount or 0)
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def delete_shop(self, slug: str) -> bool:
        """Delete a shop, its services, bookings, slot holds, and local directory."""
        import shutil

        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute("DELETE FROM shops WHERE slug = ?", (slug,))
                conn.execute("DELETE FROM services WHERE shop_slug = ?", (slug,))
                conn.execute("DELETE FROM bookings WHERE shop_slug = ?", (slug,))
                conn.execute("DELETE FROM slot_holds WHERE shop_slug = ?", (slug,))
                conn.execute("COMMIT")
                deleted = int(cur.rowcount or 0) > 0
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()
        shop_dir = self.shops_dir / slug
        if shop_dir.is_dir():
            shutil.rmtree(shop_dir, ignore_errors=True)
            deleted = True
        return deleted
