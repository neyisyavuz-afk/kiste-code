"""SQLite-Persistenz für Importe, Ereignisse und Quarantäne.

Die Datenbank ist die einzige dauerhafte Wahrheit. Ereignisse werden nur einmal
je ``(partner, control_number, message_number)`` gespeichert; die Importzeile
enthält die Zusammenfassung eines Interchanges.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .timeutil import now_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS imports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    partner TEXT NOT NULL,
    control_number TEXT NOT NULL,
    format_version TEXT NOT NULL,
    status TEXT NOT NULL,
    source_file TEXT NOT NULL DEFAULT '',
    sender TEXT NOT NULL DEFAULT '',
    receiver TEXT NOT NULL DEFAULT '',
    received_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    message_count INTEGER NOT NULL DEFAULT 0,
    imported_count INTEGER NOT NULL DEFAULT 0,
    duplicate_count INTEGER NOT NULL DEFAULT 0,
    quarantine_count INTEGER NOT NULL DEFAULT 0,
    UNIQUE (partner, control_number)
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    import_id INTEGER NOT NULL REFERENCES imports(id) ON DELETE CASCADE,
    message_number TEXT NOT NULL,
    shipment_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    event_id INTEGER,
    updated_at TEXT NOT NULL,
    UNIQUE (import_id, message_number)
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    import_id INTEGER NOT NULL REFERENCES imports(id) ON DELETE CASCADE,
    partner TEXT NOT NULL,
    control_number TEXT NOT NULL,
    message_number TEXT NOT NULL,
    event_type TEXT NOT NULL,
    shipment_id TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (partner, control_number, message_number)
);

CREATE TABLE IF NOT EXISTS quarantine (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    partner TEXT NOT NULL,
    control_number TEXT NOT NULL,
    message_number TEXT NOT NULL DEFAULT '',
    source_file TEXT NOT NULL DEFAULT '',
    reason_code TEXT NOT NULL,
    diagnostic TEXT NOT NULL,
    raw_record TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    UNIQUE (partner, control_number, message_number)
);

CREATE INDEX IF NOT EXISTS idx_events_shipment ON events(shipment_id);
CREATE INDEX IF NOT EXISTS idx_quarantine_status ON quarantine(status);
"""


class EdiStore:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)
        parent = Path(self.db_path).expanduser().resolve().parent
        if self.db_path != ":memory:":
            parent.mkdir(parents=True, exist_ok=True)
        self._memory_connection: sqlite3.Connection | None = None
        self.initialize()

    def _connect(self) -> sqlite3.Connection:
        if self.db_path == ":memory:":
            if self._memory_connection is None:
                self._memory_connection = sqlite3.connect(
                    ":memory:", timeout=30, isolation_level=None
                )
                self._memory_connection.row_factory = sqlite3.Row
            return self._memory_connection
        connection = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = NORMAL")
        return connection

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            yield connection
        finally:
            if connection is not self._memory_connection:
                connection.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.execute("COMMIT")
        except Exception:
            connection.execute("ROLLBACK")
            raise
        finally:
            if connection is not self._memory_connection:
                connection.close()

    def initialize(self) -> None:
        with self._connection() as connection:
            connection.executescript(SCHEMA)

    # ------------------------------------------------------------------
    # Importe
    # ------------------------------------------------------------------
    def create_import(
        self,
        *,
        partner: str,
        control_number: str,
        format_version: str,
        status: str,
        source_file: str = "",
        sender: str = "",
        receiver: str = "",
        message_count: int = 0,
    ) -> int:
        timestamp = now_iso()
        with self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO imports (
                    partner, control_number, format_version, status, source_file,
                    sender, receiver, received_at, created_at, message_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    partner,
                    control_number,
                    format_version,
                    status,
                    source_file,
                    sender,
                    receiver,
                    timestamp,
                    timestamp,
                    message_count,
                ),
            )
            return int(cursor.lastrowid)

    def get_import(self, import_id: int) -> dict[str, Any] | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM imports WHERE id = ?", (import_id,)
            ).fetchone()
        return dict(row) if row else None

    def find_import(self, partner: str, control_number: str) -> dict[str, Any] | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM imports WHERE partner = ? AND control_number = ?",
                (partner, control_number),
            ).fetchone()
        return dict(row) if row else None

    def update_import(
        self,
        import_id: int,
        *,
        status: str | None = None,
        imported_count: int | None = None,
        duplicate_count: int | None = None,
        quarantine_count: int | None = None,
        message_count: int | None = None,
    ) -> None:
        assignments: list[str] = []
        values: list[Any] = []
        for column, value in (
            ("status", status),
            ("imported_count", imported_count),
            ("duplicate_count", duplicate_count),
            ("quarantine_count", quarantine_count),
            ("message_count", message_count),
        ):
            if value is not None:
                assignments.append(f"{column} = ?")
                values.append(value)
        if not assignments:
            return
        values.append(import_id)
        with self._connection() as connection:
            connection.execute(
                f"UPDATE imports SET {', '.join(assignments)} WHERE id = ?", values
            )

    def record_message(
        self,
        *,
        import_id: int,
        message_number: str,
        shipment_id: str,
        status: str,
        event_id: int | None = None,
    ) -> None:
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO messages (
                    import_id, message_number, shipment_id, status, event_id, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(import_id, message_number) DO UPDATE SET
                    shipment_id = excluded.shipment_id,
                    status = excluded.status,
                    event_id = excluded.event_id,
                    updated_at = excluded.updated_at
                """,
                (
                    import_id,
                    message_number,
                    shipment_id,
                    status,
                    event_id,
                    now_iso(),
                ),
            )

    # ------------------------------------------------------------------
    # Ereignisse
    # ------------------------------------------------------------------
    def add_event(
        self,
        *,
        import_id: int,
        partner: str,
        control_number: str,
        message_number: str,
        event_type: str,
        shipment_id: str,
        occurred_at: str,
        payload: dict[str, Any],
    ) -> int:
        with self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO events (
                    import_id, partner, control_number, message_number,
                    event_type, shipment_id, occurred_at, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    import_id,
                    partner,
                    control_number,
                    message_number,
                    event_type,
                    shipment_id,
                    occurred_at,
                    json.dumps(payload, ensure_ascii=False, sort_keys=True),
                    now_iso(),
                ),
            )
            return int(cursor.lastrowid)

    def events_for_import(self, import_id: int) -> list[dict[str, Any]]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM events WHERE import_id = ? ORDER BY id", (import_id,)
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["payload"] = json.loads(item.pop("payload_json"))
            result.append(item)
        return result

    def get_event(self, event_id: int) -> dict[str, Any] | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM events WHERE id = ?", (event_id,)
            ).fetchone()
        if not row:
            return None
        item = dict(row)
        item["payload"] = json.loads(item.pop("payload_json"))
        return item

    def message_imported(
        self, partner: str, control_number: str, message_number: str
    ) -> bool:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT 1 FROM events
                WHERE partner = ? AND control_number = ? AND message_number = ?
                """,
                (partner, control_number, message_number),
            ).fetchone()
        return row is not None

    # ------------------------------------------------------------------
    # Quarantäne
    # ------------------------------------------------------------------
    def upsert_quarantine(
        self,
        *,
        partner: str,
        control_number: str,
        message_number: str,
        source_file: str,
        reason_code: str,
        diagnostic: str,
        raw_record: str,
    ) -> int:
        timestamp = now_iso()
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO quarantine (
                    partner, control_number, message_number, source_file,
                    reason_code, diagnostic, raw_record, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?)
                ON CONFLICT(partner, control_number, message_number) DO UPDATE SET
                    source_file = excluded.source_file,
                    reason_code = excluded.reason_code,
                    diagnostic = excluded.diagnostic,
                    raw_record = excluded.raw_record,
                    status = 'open',
                    resolved_at = NULL
                """,
                (
                    partner,
                    control_number,
                    message_number,
                    source_file,
                    reason_code,
                    diagnostic,
                    raw_record,
                    timestamp,
                ),
            )
            row = connection.execute(
                """
                SELECT id FROM quarantine
                WHERE partner = ? AND control_number = ? AND message_number = ?
                """,
                (partner, control_number, message_number),
            ).fetchone()
        return int(row["id"])

    def resolve_quarantine(self, quarantine_id: int) -> bool:
        with self._connection() as connection:
            cursor = connection.execute(
                """
                UPDATE quarantine SET status = 'resolved', resolved_at = ?
                WHERE id = ? AND status = 'open'
                """,
                (now_iso(), quarantine_id),
            )
            return cursor.rowcount > 0

    def get_quarantine(self, quarantine_id: int) -> dict[str, Any] | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM quarantine WHERE id = ?", (quarantine_id,)
            ).fetchone()
        return dict(row) if row else None

    def list_quarantine(self, status: str | None = "open") -> list[dict[str, Any]]:
        with self._connection() as connection:
            if status is None:
                rows = connection.execute(
                    "SELECT * FROM quarantine ORDER BY id"
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM quarantine WHERE status = ? ORDER BY id", (status,)
                ).fetchall()
        return [dict(row) for row in rows]

    def open_quarantines_for_control(
        self, partner: str, control_number: str
    ) -> list[dict[str, Any]]:
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM quarantine
                WHERE partner = ? AND control_number = ? AND status = 'open'
                ORDER BY id
                """,
                (partner, control_number),
            ).fetchall()
        return [dict(row) for row in rows]

    # ------------------------------------------------------------------
    # Auswertung
    # ------------------------------------------------------------------
    def reconciliation(self) -> dict[str, Any]:
        with self._connection() as connection:
            import_rows = connection.execute(
                "SELECT status, COUNT(*) AS n FROM imports GROUP BY status"
            ).fetchall()
            event_count = connection.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"]
            quarantine_rows = connection.execute(
                "SELECT status, COUNT(*) AS n FROM quarantine GROUP BY status"
            ).fetchall()
        imports = {
            "total": 0,
            "imported": 0,
            "partial": 0,
            "duplicate": 0,
            "failed": 0,
        }
        for row in import_rows:
            if row["status"] in imports:
                imports[row["status"]] = int(row["n"])
            imports["total"] += int(row["n"])
        quarantine = {"open": 0, "resolved": 0}
        for row in quarantine_rows:
            if row["status"] in quarantine:
                quarantine[row["status"]] = int(row["n"])
        return {
            "imports": imports,
            "events": int(event_count),
            "quarantine": quarantine,
        }
