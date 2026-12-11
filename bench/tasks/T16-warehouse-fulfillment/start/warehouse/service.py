"""Fachlogik der Lagerabwicklung.

Die aktuelle Version unterstützt vollständige Picks. Reservierungen haben ein
Ablaufdatum, werden aber noch nicht automatisch freigegeben. Aufträge werden
ohne Fencing vergeben.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

from .db import Database
from .errors import (
    ConflictError,
    InsufficientStock,
    LeaseConflict,
    NotFoundError,
    ValidationError,
)
from .timeutil import in_seconds, iso, now, parse, now_iso

SHIPMENT_STATUSES = (
    "open",
    "reserved",
    "picking",
    "fulfilled",
    "partially_fulfilled",
    "cancelled",
)
TASK_STATUSES = ("queued", "picking", "completed", "cancelled")
RESERVATION_STATUSES = ("active", "consumed", "released", "expired")


def _positive_int(value: Any, field: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{field} muss eine Ganzzahl sein") from exc
    if number <= 0:
        raise ValidationError(f"{field} muss größer als 0 sein")
    return number


def _non_negative_int(value: Any, field: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{field} muss eine Ganzzahl sein") from exc
    if number < 0:
        raise ValidationError(f"{field} darf nicht negativ sein")
    return number


def _lines_from_rows(rows: Iterable[Any]) -> dict[str, int]:
    return {row["sku"]: int(row["quantity"]) for row in rows}


class WarehouseService:
    def __init__(self, db_path: str | Path) -> None:
        self.db = Database(db_path)

    # ------------------------------------------------------------------
    # Bestand und Sendungen
    # ------------------------------------------------------------------
    def add_stock(self, sku: str, quantity: int, *, location: str = "A-01") -> dict:
        if not str(sku).strip():
            raise ValidationError("SKU fehlt")
        amount = _non_negative_int(quantity, "quantity")
        if not str(location).strip():
            raise ValidationError("Lagerort fehlt")
        timestamp = now_iso()
        with self.db.transaction() as connection:
            connection.execute(
                """
                INSERT INTO stock (sku, on_hand, location, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(sku) DO UPDATE SET
                    on_hand = stock.on_hand + excluded.on_hand,
                    location = excluded.location,
                    updated_at = excluded.updated_at
                """,
                (str(sku).strip(), amount, str(location).strip(), timestamp),
            )
            row = connection.execute(
                "SELECT * FROM stock WHERE sku = ?", (str(sku).strip(),)
            ).fetchone()
        return {
            "sku": row["sku"],
            "on_hand": int(row["on_hand"]),
            "location": row["location"],
        }

    def add_shipment(
        self,
        shipment_id: str,
        *,
        customer: str,
        priority: int,
        due_at: str,
        lines: list[dict[str, Any]],
    ) -> dict:
        return self._create_shipment(
            shipment_id,
            customer=customer,
            priority=priority,
            due_at=due_at,
            lines=lines,
            parent_id=None,
            status="open",
            idempotent=True,
        )

    def _create_shipment(
        self,
        shipment_id: str,
        *,
        customer: str,
        priority: int,
        due_at: str,
        lines: list[dict[str, Any]],
        parent_id: str | None,
        status: str,
        idempotent: bool,
    ) -> dict:
        identifier = str(shipment_id).strip()
        if not identifier:
            raise ValidationError("Sendungsnummer fehlt")
        customer_name = str(customer).strip()
        if not customer_name:
            raise ValidationError("Kunde fehlt")
        try:
            priority_value = int(priority)
        except (TypeError, ValueError) as exc:
            raise ValidationError("Priorität muss eine Ganzzahl sein") from exc
        if priority_value not in (1, 2, 3):
            raise ValidationError("Priorität muss 1, 2 oder 3 sein")
        try:
            due = iso(parse(due_at))
        except ValueError as exc:
            raise ValidationError(f"Ungültiges Fälligkeitsdatum: {due_at}") from exc

        normalized_lines: dict[str, int] = {}
        for line in lines:
            if not isinstance(line, dict):
                raise ValidationError("Linie muss ein Objekt mit sku und quantity sein")
            sku = str(line.get("sku", "")).strip()
            if not sku:
                raise ValidationError("Linie ohne SKU")
            if sku in normalized_lines:
                raise ValidationError(f"SKU {sku} kommt mehrfach vor")
            normalized_lines[sku] = _positive_int(line.get("quantity"), "quantity")
        if not normalized_lines:
            raise ValidationError("Sendung ohne Linien")

        timestamp = now_iso()
        with self.db.transaction() as connection:
            existing = connection.execute(
                "SELECT * FROM shipments WHERE shipment_id = ?", (identifier,)
            ).fetchone()
            if existing is not None:
                if not idempotent:
                    raise ConflictError(f"Sendung {identifier} existiert bereits")
                existing_lines = _lines_from_rows(
                    connection.execute(
                        "SELECT sku, quantity FROM shipment_lines WHERE shipment_id = ?",
                        (identifier,),
                    ).fetchall()
                )
                if (
                    existing["customer"] != customer_name
                    or int(existing["priority"]) != priority_value
                    or existing["due_at"] != due
                    or existing_lines != normalized_lines
                ):
                    raise ConflictError(
                        f"Sendung {identifier} existiert mit abweichenden Daten"
                    )
                return self._shipment_dict(connection, identifier)

            connection.execute(
                """
                INSERT INTO shipments (
                    shipment_id, customer, priority, due_at, status, parent_id,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    identifier,
                    customer_name,
                    priority_value,
                    due,
                    status,
                    parent_id,
                    timestamp,
                    timestamp,
                ),
            )
            for sku, quantity in normalized_lines.items():
                connection.execute(
                    "INSERT INTO shipment_lines (shipment_id, sku, quantity) VALUES (?, ?, ?)",
                    (identifier, sku, quantity),
                )
            connection.execute(
                """
                INSERT INTO tasks (shipment_id, status, created_at, updated_at)
                VALUES (?, 'queued', ?, ?)
                """,
                (identifier, timestamp, timestamp),
            )
            return self._shipment_dict(connection, identifier)

    # ------------------------------------------------------------------
    # Reservierungen
    # ------------------------------------------------------------------
    def reserve(self, shipment_id: str, *, ttl_seconds: float = 300) -> dict:
        try:
            ttl = float(ttl_seconds)
        except (TypeError, ValueError) as exc:
            raise ValidationError("ttl_seconds muss eine Zahl sein") from exc
        if ttl <= 0:
            raise ValidationError("ttl_seconds muss größer als 0 sein")

        with self.db.transaction() as connection:
            shipment = connection.execute(
                "SELECT * FROM shipments WHERE shipment_id = ?", (str(shipment_id),)
            ).fetchone()
            if shipment is None:
                raise NotFoundError(f"Sendung {shipment_id} nicht gefunden")
            if shipment["status"] not in {"open", "reserved"}:
                raise ConflictError(
                    f"Sendung {shipment_id} kann im Status {shipment['status']} nicht reserviert werden"
                )

            active = connection.execute(
                """
                SELECT * FROM reservations
                WHERE shipment_id = ? AND status = 'active'
                ORDER BY id DESC LIMIT 1
                """,
                (shipment_id,),
            ).fetchone()
            if active is not None:
                return self._reservation_dict(connection, int(active["id"]))

            lines = _lines_from_rows(
                connection.execute(
                    "SELECT sku, quantity FROM shipment_lines WHERE shipment_id = ?",
                    (shipment_id,),
                ).fetchall()
            )
            for sku, required in lines.items():
                stock = connection.execute(
                    "SELECT on_hand FROM stock WHERE sku = ?", (sku,)
                ).fetchone()
                on_hand = int(stock["on_hand"]) if stock else 0
                reserved_row = connection.execute(
                    """
                    SELECT COALESCE(SUM(rl.quantity), 0) AS reserved
                    FROM reservation_lines rl
                    JOIN reservations r ON r.id = rl.reservation_id
                    WHERE rl.sku = ? AND r.status = 'active'
                    """,
                    (sku,),
                ).fetchone()
                available = on_hand - int(reserved_row["reserved"])
                if available < required:
                    raise InsufficientStock(sku, required, available)

            timestamp = now_iso()
            expires_at = in_seconds(ttl)
            cursor = connection.execute(
                """
                INSERT INTO reservations (
                    shipment_id, status, expires_at, created_at, updated_at
                ) VALUES (?, 'active', ?, ?, ?)
                """,
                (shipment_id, expires_at, timestamp, timestamp),
            )
            reservation_id = int(cursor.lastrowid)
            for sku, quantity in lines.items():
                connection.execute(
                    "INSERT INTO reservation_lines (reservation_id, sku, quantity) VALUES (?, ?, ?)",
                    (reservation_id, sku, quantity),
                )
            connection.execute(
                "UPDATE shipments SET status = 'reserved', updated_at = ? WHERE shipment_id = ?",
                (timestamp, shipment_id),
            )
            return self._reservation_dict(connection, reservation_id)

    # ------------------------------------------------------------------
    # Kommissionieren
    # ------------------------------------------------------------------
    def claim(self, worker_id: str, *, lease_seconds: float = 60) -> dict | None:
        worker = str(worker_id).strip()
        if not worker:
            raise ValidationError("worker_id fehlt")
        try:
            lease = float(lease_seconds)
        except (TypeError, ValueError) as exc:
            raise ValidationError("lease_seconds muss eine Zahl sein") from exc
        if lease <= 0:
            raise ValidationError("lease_seconds muss größer als 0 sein")

        with self.db.transaction() as connection:
            row = connection.execute(
                """
                SELECT t.id
                FROM tasks t
                JOIN shipments s ON s.shipment_id = t.shipment_id
                JOIN reservations r ON r.shipment_id = s.shipment_id AND r.status = 'active'
                WHERE t.status = 'queued' AND s.status = 'reserved'
                ORDER BY s.priority ASC, s.due_at ASC, t.id ASC
                LIMIT 1
                """
            ).fetchone()
            if row is None:
                return None
            task_id = int(row["id"])
            timestamp = now_iso()
            connection.execute(
                """
                UPDATE tasks SET
                    status = 'picking',
                    worker_id = ?,
                    lease_token = lease_token + 1,
                    lease_expires_at = ?,
                    attempts = attempts + 1,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    worker,
                    in_seconds(lease),
                    timestamp,
                    task_id,
                ),
            )
            connection.execute(
                "UPDATE shipments SET status = 'picking', updated_at = ? WHERE shipment_id = "
                "(SELECT shipment_id FROM tasks WHERE id = ?)",
                (timestamp, task_id),
            )
            return self._task_dict(connection, task_id)

    def pick(
        self,
        task_id: int,
        *,
        worker_id: str,
        token: int,
        quantities: dict[str, int],
    ) -> dict:
        with self.db.transaction() as connection:
            task = self._require_task(connection, task_id)
            self._require_lease(task, worker_id, token)
            if task["status"] != "picking":
                raise ConflictError(f"Aufgabe {task_id} ist im Status {task['status']}")
            if not isinstance(quantities, dict) or not quantities:
                raise ValidationError("quantities muss mindestens eine SKU enthalten")

            ordered = _lines_from_rows(
                connection.execute(
                    "SELECT sku, quantity FROM shipment_lines WHERE shipment_id = ?",
                    (task["shipment_id"],),
                ).fetchall()
            )
            cleaned: dict[str, int] = {}
            for sku, quantity in quantities.items():
                sku_name = str(sku).strip()
                if sku_name not in ordered:
                    raise ValidationError(f"Unbekannte SKU {sku_name}")
                amount = _non_negative_int(quantity, f"quantity für {sku_name}")
                if amount > ordered[sku_name]:
                    raise ValidationError(
                        f"Menge für {sku_name} übersteigt die Bestellmenge"
                    )
                cleaned[sku_name] = amount
            for sku, required in ordered.items():
                if cleaned.get(sku, 0) != required:
                    raise ConflictError(
                        "Teillieferungen sind in dieser Version nicht möglich"
                    )

            timestamp = now_iso()
            connection.execute(
                "UPDATE tasks SET picked_json = ?, updated_at = ? WHERE id = ?",
                (
                    json.dumps(cleaned, sort_keys=True),
                    timestamp,
                    int(task_id),
                ),
            )
            result = self._task_dict(connection, int(task_id))
            result["picked"] = cleaned
            return result

    def pack(self, task_id: int, *, worker_id: str, token: int) -> dict:
        with self.db.transaction() as connection:
            task = self._require_task(connection, task_id)
            self._require_lease(task, worker_id, token)
            if task["status"] == "completed":
                if task["result_json"]:
                    return json.loads(task["result_json"])
                raise ConflictError(f"Aufgabe {task_id} ist bereits abgeschlossen")
            if task["status"] != "picking":
                raise ConflictError(f"Aufgabe {task_id} ist im Status {task['status']}")
            if not task["picked_json"]:
                raise ConflictError("Packen ohne vorherigen Pick ist nicht möglich")

            picked = json.loads(task["picked_json"])
            ordered = _lines_from_rows(
                connection.execute(
                    "SELECT sku, quantity FROM shipment_lines WHERE shipment_id = ?",
                    (task["shipment_id"],),
                ).fetchall()
            )
            if any(int(picked.get(sku, 0)) != quantity for sku, quantity in ordered.items()):
                raise ConflictError("Sendung ist nicht vollständig kommissioniert")

            for sku, quantity in ordered.items():
                stock = connection.execute(
                    "SELECT on_hand FROM stock WHERE sku = ?", (sku,)
                ).fetchone()
                if stock is None or int(stock["on_hand"]) < quantity:
                    raise ConflictError(f"Bestand für {sku} reicht nicht aus")
                connection.execute(
                    "UPDATE stock SET on_hand = on_hand - ?, updated_at = ? WHERE sku = ?",
                    (quantity, now_iso(), sku),
                )

            timestamp = now_iso()
            connection.execute(
                "UPDATE reservations SET status = 'consumed', updated_at = ? WHERE shipment_id = ? AND status = 'active'",
                (timestamp, task["shipment_id"]),
            )
            connection.execute(
                "UPDATE tasks SET status = 'completed', picked_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(picked, sort_keys=True), timestamp, int(task_id)),
            )
            connection.execute(
                "UPDATE shipments SET status = 'fulfilled', updated_at = ? WHERE shipment_id = ?",
                (timestamp, task["shipment_id"]),
            )
            result = {
                "task_id": int(task_id),
                "shipment_id": task["shipment_id"],
                "status": "completed",
                "shipment_status": "fulfilled",
                "fulfilled_lines": picked,
                "shortfall": {},
                "backorder_id": None,
            }
            connection.execute(
                "UPDATE tasks SET result_json = ? WHERE id = ?",
                (json.dumps(result, ensure_ascii=False, sort_keys=True), int(task_id)),
            )
            return result

    # ------------------------------------------------------------------
    # Storno und Auswertung
    # ------------------------------------------------------------------
    def cancel(self, shipment_id: str) -> dict:
        with self.db.transaction() as connection:
            shipment = connection.execute(
                "SELECT * FROM shipments WHERE shipment_id = ?", (str(shipment_id),)
            ).fetchone()
            if shipment is None:
                raise NotFoundError(f"Sendung {shipment_id} nicht gefunden")
            if shipment["status"] == "cancelled":
                return self._shipment_dict(connection, str(shipment_id))
            if shipment["status"] not in {"open", "reserved"}:
                raise ConflictError(
                    f"Sendung {shipment_id} kann im Status {shipment['status']} nicht storniert werden"
                )
            timestamp = now_iso()
            connection.execute(
                "UPDATE reservations SET status = 'released', updated_at = ? WHERE shipment_id = ? AND status = 'active'",
                (timestamp, shipment_id),
            )
            connection.execute(
                "UPDATE tasks SET status = 'cancelled', updated_at = ? WHERE shipment_id = ? AND status = 'queued'",
                (timestamp, shipment_id),
            )
            connection.execute(
                "UPDATE shipments SET status = 'cancelled', updated_at = ? WHERE shipment_id = ?",
                (timestamp, shipment_id),
            )
            return self._shipment_dict(connection, str(shipment_id))

    def recover_expired(self) -> dict:
        return {"leases_recovered": 0, "reservations_expired": 0}

    def stats(self) -> dict:
        with self.db.read() as connection:
            shipments = {status: 0 for status in SHIPMENT_STATUSES}
            for row in connection.execute(
                "SELECT status, COUNT(*) AS n FROM shipments GROUP BY status"
            ).fetchall():
                if row["status"] in shipments:
                    shipments[row["status"]] = int(row["n"])
            tasks = {status: 0 for status in TASK_STATUSES}
            for row in connection.execute(
                "SELECT status, COUNT(*) AS n FROM tasks GROUP BY status"
            ).fetchall():
                if row["status"] in tasks:
                    tasks[row["status"]] = int(row["n"])
            reservations = {status: 0 for status in RESERVATION_STATUSES}
            for row in connection.execute(
                "SELECT status, COUNT(*) AS n FROM reservations GROUP BY status"
            ).fetchall():
                if row["status"] in reservations:
                    reservations[row["status"]] = int(row["n"])
            backorders = connection.execute(
                "SELECT COUNT(*) AS n FROM shipments WHERE parent_id IS NOT NULL"
            ).fetchone()["n"]
            stock_units = connection.execute(
                "SELECT COALESCE(SUM(on_hand), 0) AS n FROM stock"
            ).fetchone()["n"]
            active_leases = connection.execute(
                "SELECT COUNT(*) AS n FROM tasks WHERE status = 'picking'"
            ).fetchone()["n"]
        return {
            "shipments": shipments,
            "tasks": tasks,
            "reservations": reservations,
            "backorders": int(backorders),
            "stock_units": int(stock_units),
            "active_leases": int(active_leases),
        }

    def get_shipment(self, shipment_id: str) -> dict:
        with self.db.read() as connection:
            row = connection.execute(
                "SELECT * FROM shipments WHERE shipment_id = ?", (str(shipment_id),)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"Sendung {shipment_id} nicht gefunden")
            return self._shipment_dict(connection, str(shipment_id))

    def get_task(self, task_id: int) -> dict:
        with self.db.read() as connection:
            task = connection.execute(
                "SELECT * FROM tasks WHERE id = ?", (int(task_id),)
            ).fetchone()
            if task is None:
                raise NotFoundError(f"Aufgabe {task_id} nicht gefunden")
            return self._task_dict(connection, int(task_id))

    # ------------------------------------------------------------------
    # Interna
    # ------------------------------------------------------------------
    def _require_task(self, connection: Any, task_id: int) -> Any:
        task = connection.execute(
            "SELECT * FROM tasks WHERE id = ?", (int(task_id),)
        ).fetchone()
        if task is None:
            raise NotFoundError(f"Aufgabe {task_id} nicht gefunden")
        return task

    def _require_lease(self, task: Any, worker_id: str, token: int) -> None:
        if (
            task["worker_id"] != str(worker_id)
            or int(task["lease_token"]) != int(token)
        ):
            raise LeaseConflict("Aufgabe gehört nicht zu diesem Worker/Token")

    def _shipment_dict(self, connection: Any, shipment_id: str) -> dict:
        row = connection.execute(
            "SELECT * FROM shipments WHERE shipment_id = ?", (shipment_id,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"Sendung {shipment_id} nicht gefunden")
        lines = _lines_from_rows(
            connection.execute(
                "SELECT sku, quantity FROM shipment_lines WHERE shipment_id = ? ORDER BY id",
                (shipment_id,),
            ).fetchall()
        )
        task = connection.execute(
            "SELECT id FROM tasks WHERE shipment_id = ?", (shipment_id,)
        ).fetchone()
        reservation = connection.execute(
            "SELECT * FROM reservations WHERE shipment_id = ? ORDER BY id DESC LIMIT 1",
            (shipment_id,),
        ).fetchone()
        return {
            "shipment_id": row["shipment_id"],
            "customer": row["customer"],
            "priority": int(row["priority"]),
            "due_at": row["due_at"],
            "status": row["status"],
            "parent_id": row["parent_id"],
            "lines": lines,
            "task_id": int(task["id"]) if task else None,
            "reservation_id": int(reservation["id"]) if reservation else None,
            "reservation_status": reservation["status"] if reservation else None,
            "reservation_expires_at": reservation["expires_at"] if reservation else None,
        }

    def _task_dict(self, connection: Any, task_id: int) -> dict:
        task = connection.execute(
            """
            SELECT t.*, s.customer, s.priority, s.due_at, s.status AS shipment_status
            FROM tasks t JOIN shipments s ON s.shipment_id = t.shipment_id
            WHERE t.id = ?
            """,
            (task_id,),
        ).fetchone()
        lines = _lines_from_rows(
            connection.execute(
                "SELECT sku, quantity FROM shipment_lines WHERE shipment_id = ? ORDER BY id",
                (task["shipment_id"],),
            ).fetchall()
        )
        picked = json.loads(task["picked_json"]) if task["picked_json"] else {}
        return {
            "task_id": int(task["id"]),
            "shipment_id": task["shipment_id"],
            "status": task["status"],
            "worker_id": task["worker_id"],
            "lease_token": int(task["lease_token"]),
            "lease_expires_at": task["lease_expires_at"],
            "attempts": int(task["attempts"]),
            "lines": lines,
            "picked": picked,
            "customer": task["customer"],
            "priority": int(task["priority"]),
            "due_at": task["due_at"],
            "shipment_status": task["shipment_status"],
        }

    def _reservation_dict(self, connection: Any, reservation_id: int) -> dict:
        row = connection.execute(
            "SELECT * FROM reservations WHERE id = ?", (reservation_id,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"Reservierung {reservation_id} nicht gefunden")
        lines = _lines_from_rows(
            connection.execute(
                "SELECT sku, quantity FROM reservation_lines WHERE reservation_id = ? ORDER BY id",
                (reservation_id,),
            ).fetchall()
        )
        return {
            "reservation_id": int(row["id"]),
            "shipment_id": row["shipment_id"],
            "status": row["status"],
            "expires_at": row["expires_at"],
            "lines": lines,
        }
