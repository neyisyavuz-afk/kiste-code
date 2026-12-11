"""SQLite persistence for the legacy invoice application.

The schema mirrors the production database that the accounting team has used
since 2019.  Tables are intentionally named ``invoices`` and ``payments``;
the new ledger is expected to live beside them and to import these rows.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator, Sequence

from .errors import ConflictError, NotFoundError, ValidationError

SCHEMA = """
CREATE TABLE IF NOT EXISTS customers (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL UNIQUE,
    contact_email TEXT,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS invoices (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_no   TEXT NOT NULL UNIQUE,
    customer     TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
    paid_cents   INTEGER NOT NULL DEFAULT 0 CHECK (paid_cents >= 0),
    status       TEXT NOT NULL DEFAULT 'open',
    issued_at    TEXT NOT NULL,
    notes        TEXT,
    CHECK (status IN ('open', 'partial', 'paid', 'void'))
);

CREATE TABLE IF NOT EXISTS invoice_lines (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_no   TEXT NOT NULL,
    description  TEXT NOT NULL,
    quantity     REAL NOT NULL DEFAULT 1,
    unit_cents   INTEGER NOT NULL,
    amount_cents INTEGER NOT NULL,
    FOREIGN KEY (invoice_no) REFERENCES invoices(invoice_no)
);

CREATE TABLE IF NOT EXISTS payments (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_no   TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    paid_at      TEXT NOT NULL,
    reference    TEXT,
    FOREIGN KEY (invoice_no) REFERENCES invoices(invoice_no)
);

CREATE INDEX IF NOT EXISTS idx_invoices_customer ON invoices(customer);
CREATE INDEX IF NOT EXISTS idx_invoices_status ON invoices(status);
CREATE INDEX IF NOT EXISTS idx_payments_invoice ON payments(invoice_no);

CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

LEGACY_SCHEMA_VERSION = "8"


def utc_now() -> str:
    """Return an ISO-8601 UTC timestamp with a trailing ``Z``."""

    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class Store:
    """Thin, explicit wrapper around the legacy SQLite database."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = os.fspath(path)
        self._conn: sqlite3.Connection | None = None

    # -- connection handling -------------------------------------------------
    def connect(self) -> sqlite3.Connection:
        if self._conn is None:
            directory = os.path.dirname(os.path.abspath(self.path))
            if directory and not os.path.isdir(directory):
                raise ValidationError(f"database directory does not exist: {directory}")
            self._conn = sqlite3.connect(self.path, timeout=15)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.execute("PRAGMA busy_timeout = 15000")
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def __enter__(self) -> "Store":
        self.connect()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            # Already inside a transaction (for example when called by a test).
            yield conn
            return
        try:
            yield conn
        except Exception:
            conn.rollback()
            raise
        else:
            conn.commit()

    # -- schema --------------------------------------------------------------
    def initialize(self) -> None:
        conn = self.connect()
        conn.executescript(SCHEMA)
        now = utc_now()
        conn.execute(
            "INSERT INTO schema_meta(key, value) VALUES('legacy_schema_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (LEGACY_SCHEMA_VERSION,),
        )
        conn.execute(
            "INSERT INTO schema_meta(key, value) VALUES('initialized_at', ?) "
            "ON CONFLICT(key) DO NOTHING",
            (now,),
        )
        conn.commit()

    def is_initialized(self) -> bool:
        conn = self.connect()
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'invoices'"
        ).fetchone()
        return row is not None

    def require_initialized(self) -> None:
        if not self.is_initialized():
            raise ValidationError("database is not initialized; run 'init' first")

    # -- customers -----------------------------------------------------------
    def add_customer(self, name: str, contact_email: str | None = None) -> dict[str, Any]:
        name = (name or "").strip()
        if not name:
            raise ValidationError("customer name must not be empty")
        conn = self.connect()
        try:
            cur = conn.execute(
                "INSERT INTO customers(name, contact_email, created_at) VALUES(?, ?, ?)",
                (name, (contact_email or "").strip() or None, utc_now()),
            )
            conn.commit()
        except sqlite3.IntegrityError as exc:
            raise ConflictError(f"customer already exists: {name}") from exc
        return self.get_customer(int(cur.lastrowid))

    def get_customer(self, customer_id: int) -> dict[str, Any]:
        row = self.connect().execute(
            "SELECT id, name, contact_email, created_at FROM customers WHERE id = ?",
            (customer_id,),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"customer not found: {customer_id}")
        return dict(row)

    def find_customer(self, name: str) -> dict[str, Any] | None:
        row = self.connect().execute(
            "SELECT id, name, contact_email, created_at FROM customers WHERE name = ?",
            (name,),
        ).fetchone()
        return dict(row) if row else None

    def list_customers(self) -> list[dict[str, Any]]:
        rows = self.connect().execute(
            "SELECT id, name, contact_email, created_at FROM customers ORDER BY name"
        ).fetchall()
        return [dict(row) for row in rows]

    # -- invoices ------------------------------------------------------------
    def create_invoice(
        self,
        invoice_no: str,
        customer: str,
        amount_cents: int,
        *,
        issued_at: str | None = None,
        status: str = "open",
        notes: str | None = None,
        lines: Sequence[dict[str, Any]] | None = None,
        paid_cents: int = 0,
    ) -> dict[str, Any]:
        invoice_no = (invoice_no or "").strip()
        customer = (customer or "").strip()
        if not invoice_no:
            raise ValidationError("invoice number must not be empty")
        if not customer:
            raise ValidationError("customer must not be empty")
        if amount_cents < 0:
            raise ValidationError("invoice amount must not be negative")
        if status not in {"open", "partial", "paid", "void"}:
            raise ValidationError(f"invalid invoice status: {status}")
        if paid_cents < 0 or paid_cents > amount_cents:
            raise ValidationError("paid amount must be between zero and the invoice amount")
        if status == "open" and paid_cents:
            raise ValidationError("open invoice cannot have payments")
        if status == "paid" and paid_cents != amount_cents:
            raise ValidationError("paid invoice must be fully paid")
        if status == "partial" and not (0 < paid_cents < amount_cents):
            raise ValidationError("partial invoice needs a payment below the total")
        if status == "void" and paid_cents:
            raise ValidationError("void invoice cannot have payments")
        if not issued_at:
            issued_at = utc_now()
        issued_at = _normalize_timestamp(issued_at)

        conn = self.connect()
        try:
            with self.transaction() as tx:
                cur = tx.execute(
                    "INSERT INTO invoices(invoice_no, customer, amount_cents, paid_cents, "
                    "status, issued_at, notes) VALUES(?, ?, ?, ?, ?, ?, ?)",
                    (invoice_no, customer, amount_cents, paid_cents, status, issued_at, notes),
                )
                for line in lines or []:
                    description = (line.get("description") or "").strip()
                    if not description:
                        raise ValidationError("invoice line needs a description")
                    quantity = float(line.get("quantity", 1))
                    unit_cents = int(line.get("unit_cents", 0))
                    if quantity <= 0 or unit_cents < 0:
                        raise ValidationError("invalid invoice line quantity or price")
                    amount = int(round(quantity * unit_cents))
                    tx.execute(
                        "INSERT INTO invoice_lines(invoice_no, description, quantity, "
                        "unit_cents, amount_cents) VALUES(?, ?, ?, ?, ?)",
                        (invoice_no, description, quantity, unit_cents, amount),
                    )
        except sqlite3.IntegrityError as exc:
            raise ConflictError(f"invoice already exists: {invoice_no}") from exc
        return self.get_invoice(invoice_no)

    def get_invoice(self, invoice_no: str) -> dict[str, Any]:
        conn = self.connect()
        row = conn.execute(
            "SELECT id, invoice_no, customer, amount_cents, paid_cents, status, "
            "issued_at, notes FROM invoices WHERE invoice_no = ?",
            ((invoice_no or "").strip(),),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"invoice not found: {invoice_no}")
        invoice = dict(row)
        invoice["balance_cents"] = (
            0 if invoice["status"] == "void" else invoice["amount_cents"] - invoice["paid_cents"]
        )
        invoice["lines"] = [
            dict(line)
            for line in conn.execute(
                "SELECT id, description, quantity, unit_cents, amount_cents "
                "FROM invoice_lines WHERE invoice_no = ? ORDER BY id",
                (invoice_no,),
            )
        ]
        invoice["payments"] = [
            dict(payment)
            for payment in conn.execute(
                "SELECT id, invoice_no, amount_cents, paid_at, reference "
                "FROM payments WHERE invoice_no = ? ORDER BY id",
                (invoice_no,),
            )
        ]
        return invoice

    def list_invoices(
        self,
        *,
        customer: str | None = None,
        status: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        clauses = []
        params: list[Any] = []
        if customer:
            clauses.append("customer = ?")
            params.append(customer)
        if status:
            if status not in {"open", "partial", "paid", "void"}:
                raise ValidationError(f"invalid invoice status: {status}")
            clauses.append("status = ?")
            params.append(status)
        sql = (
            "SELECT id, invoice_no, customer, amount_cents, paid_cents, status, "
            "issued_at, notes FROM invoices"
        )
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY invoice_no"
        if limit is not None:
            if limit < 0:
                raise ValidationError("limit must not be negative")
            sql += " LIMIT ?"
            params.append(limit)
        rows = self.connect().execute(sql, params).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["balance_cents"] = (
                0 if item["status"] == "void" else item["amount_cents"] - item["paid_cents"]
            )
            result.append(item)
        return result

    def add_payment(
        self,
        invoice_no: str,
        amount_cents: int,
        *,
        paid_at: str | None = None,
        reference: str | None = None,
    ) -> dict[str, Any]:
        if amount_cents <= 0:
            raise ValidationError("payment amount must be positive")
        if not paid_at:
            paid_at = utc_now()
        paid_at = _normalize_timestamp(paid_at)
        conn = self.connect()
        invoice = self.get_invoice(invoice_no)
        if invoice["status"] == "void":
            raise ConflictError("cannot pay a void invoice")
        balance = invoice["amount_cents"] - invoice["paid_cents"]
        if amount_cents > balance:
            raise ConflictError("payment exceeds the open invoice balance")
        try:
            with self.transaction() as tx:
                cur = tx.execute(
                    "INSERT INTO payments(invoice_no, amount_cents, paid_at, reference) "
                    "VALUES(?, ?, ?, ?)",
                    (invoice_no, amount_cents, paid_at, reference),
                )
                new_paid = invoice["paid_cents"] + amount_cents
                new_status = "paid" if new_paid == invoice["amount_cents"] else "partial"
                tx.execute(
                    "UPDATE invoices SET paid_cents = ?, status = ? WHERE invoice_no = ?",
                    (new_paid, new_status, invoice_no),
                )
        except sqlite3.IntegrityError as exc:
            raise NotFoundError(f"invoice not found: {invoice_no}") from exc
        updated = self.get_invoice(invoice_no)
        updated["payment_id"] = int(cur.lastrowid)
        return updated

    def outstanding(self, customer: str | None = None) -> dict[str, Any]:
        sql = (
            "SELECT invoice_no, customer, amount_cents, paid_cents, status, issued_at "
            "FROM invoices WHERE status != 'void'"
        )
        params: list[Any] = []
        if customer:
            sql += " AND customer = ?"
            params.append(customer)
        sql += " ORDER BY customer, invoice_no"
        rows = [dict(row) for row in self.connect().execute(sql, params).fetchall()]
        total = sum(row["amount_cents"] for row in rows)
        paid = sum(row["paid_cents"] for row in rows)
        for row in rows:
            row["balance_cents"] = row["amount_cents"] - row["paid_cents"]
        return {
            "customer": customer,
            "invoice_count": len(rows),
            "total_cents": total,
            "paid_cents": paid,
            "balance_cents": total - paid,
            "invoices": rows,
        }


def _normalize_timestamp(value: str) -> str:
    text = (value or "").strip()
    if not text:
        raise ValidationError("timestamp must not be empty")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValidationError(f"invalid ISO-8601 timestamp: {value!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
