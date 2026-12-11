"""SQLite persistence for hubs, routes and shipments.

The dispatch database is a single file.  The desktop client and the nightly
planning job both open it directly; there is no service in between.  Keep the
schema additive and create it on demand so that a fresh checkout works without
a migration step.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any, Iterator, Sequence

from .models import (
    Hub,
    Route,
    Shipment,
    ValidationError,
    ensure_unique,
)
from .timeutil import format_datetime, parse_date, parse_datetime, parse_time

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hubs (
    code TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    cutoff TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS routes (
    route_id TEXT PRIMARY KEY,
    origin TEXT NOT NULL,
    destination TEXT NOT NULL,
    depart_at TEXT NOT NULL,
    duration_min INTEGER NOT NULL,
    capacity_kg INTEGER NOT NULL,
    capacity_m3 REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS shipments (
    id TEXT PRIMARY KEY,
    customer TEXT NOT NULL,
    origin TEXT NOT NULL,
    destination TEXT NOT NULL,
    weight_kg INTEGER NOT NULL,
    volume_m3 REAL NOT NULL,
    ready_at TEXT NOT NULL,
    due_at TEXT NOT NULL,
    priority INTEGER NOT NULL,
    status TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_shipments_ready_at ON shipments(ready_at);
CREATE INDEX IF NOT EXISTS idx_shipments_lane ON shipments(origin, destination);
CREATE INDEX IF NOT EXISTS idx_routes_lane ON routes(origin, destination);
"""


class StorageError(RuntimeError):
    """Raised when the database cannot fulfil a store operation."""


class DispatchStore:
    """Thin, explicit SQLite facade used by the CLI and the planner."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.execute("PRAGMA journal_mode = WAL")

    def __enter__(self) -> "DispatchStore":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        self.connection.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Run several writes atomically."""
        try:
            yield self.connection
        except Exception:
            self.connection.rollback()
            raise
        else:
            self.connection.commit()

    def initialize(self) -> None:
        with self.connection:
            self.connection.executescript(_SCHEMA)
            self.connection.execute(
                "INSERT OR REPLACE INTO schema_meta(key, value) VALUES('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )

    # ------------------------------------------------------------------
    # Hubs
    # ------------------------------------------------------------------
    def add_hub(self, hub: Hub) -> None:
        try:
            with self.connection:
                self.connection.execute(
                    "INSERT INTO hubs(code, name, cutoff) VALUES(?, ?, ?)",
                    (hub.code, hub.name, hub.cutoff.strftime("%H:%M")),
                )
        except sqlite3.IntegrityError as exc:
            raise ValidationError(f"hub already exists: {hub.code}") from exc

    def upsert_hub(self, hub: Hub) -> None:
        with self.connection:
            self.connection.execute(
                "INSERT INTO hubs(code, name, cutoff) VALUES(?, ?, ?) "
                "ON CONFLICT(code) DO UPDATE SET name=excluded.name, cutoff=excluded.cutoff",
                (hub.code, hub.name, hub.cutoff.strftime("%H:%M")),
            )

    def get_hub(self, code: str) -> Hub | None:
        row = self.connection.execute(
            "SELECT code, name, cutoff FROM hubs WHERE code = ?", (code.upper(),)
        ).fetchone()
        return self._hub_from_row(row) if row else None

    def list_hubs(self) -> list[Hub]:
        rows = self.connection.execute("SELECT code, name, cutoff FROM hubs ORDER BY code").fetchall()
        return [self._hub_from_row(row) for row in rows]

    @staticmethod
    def _hub_from_row(row: sqlite3.Row) -> Hub:
        return Hub(code=row["code"], name=row["name"], cutoff=parse_time(row["cutoff"]))

    # ------------------------------------------------------------------
    # Routes
    # ------------------------------------------------------------------
    def add_route(self, route: Route) -> None:
        try:
            with self.connection:
                self.connection.execute(
                    "INSERT INTO routes(route_id, origin, destination, depart_at, duration_min, "
                    "capacity_kg, capacity_m3) VALUES(?, ?, ?, ?, ?, ?, ?)",
                    (
                        route.route_id,
                        route.origin,
                        route.destination,
                        route.depart_at.strftime("%H:%M"),
                        route.duration_min,
                        route.capacity_kg,
                        route.capacity_m3,
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise ValidationError(f"route already exists: {route.route_id}") from exc

    def upsert_route(self, route: Route) -> None:
        with self.connection:
            self.connection.execute(
                "INSERT INTO routes(route_id, origin, destination, depart_at, duration_min, "
                "capacity_kg, capacity_m3) VALUES(?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(route_id) DO UPDATE SET origin=excluded.origin, "
                "destination=excluded.destination, depart_at=excluded.depart_at, "
                "duration_min=excluded.duration_min, capacity_kg=excluded.capacity_kg, "
                "capacity_m3=excluded.capacity_m3",
                (
                    route.route_id,
                    route.origin,
                    route.destination,
                    route.depart_at.strftime("%H:%M"),
                    route.duration_min,
                    route.capacity_kg,
                    route.capacity_m3,
                ),
            )

    def get_route(self, route_id: str) -> Route | None:
        row = self.connection.execute(
            "SELECT * FROM routes WHERE route_id = ?", (route_id,)
        ).fetchone()
        return self._route_from_row(row) if row else None

    def list_routes(
        self, origin: str | None = None, destination: str | None = None
    ) -> list[Route]:
        clauses: list[str] = []
        params: list[Any] = []
        if origin:
            clauses.append("origin = ?")
            params.append(origin.upper())
        if destination:
            clauses.append("destination = ?")
            params.append(destination.upper())
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.connection.execute(
            f"SELECT * FROM routes{where} ORDER BY origin, destination, depart_at, route_id",
            params,
        ).fetchall()
        return [self._route_from_row(row) for row in rows]

    @staticmethod
    def _route_from_row(row: sqlite3.Row) -> Route:
        return Route(
            route_id=row["route_id"],
            origin=row["origin"],
            destination=row["destination"],
            depart_at=parse_time(row["depart_at"]),
            duration_min=row["duration_min"],
            capacity_kg=row["capacity_kg"],
            capacity_m3=row["capacity_m3"],
        )

    # ------------------------------------------------------------------
    # Shipments
    # ------------------------------------------------------------------
    def add_shipment(self, shipment: Shipment) -> None:
        try:
            with self.connection:
                self.connection.execute(
                    "INSERT INTO shipments(id, customer, origin, destination, weight_kg, "
                    "volume_m3, ready_at, due_at, priority, status) "
                    "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        shipment.id,
                        shipment.customer,
                        shipment.origin,
                        shipment.destination,
                        shipment.weight_kg,
                        shipment.volume_m3,
                        format_datetime(shipment.ready_at),
                        format_datetime(shipment.due_at),
                        shipment.priority,
                        shipment.status,
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise ValidationError(f"shipment already exists: {shipment.id}") from exc

    def upsert_shipment(self, shipment: Shipment) -> None:
        with self.connection:
            self.connection.execute(
                "INSERT INTO shipments(id, customer, origin, destination, weight_kg, "
                "volume_m3, ready_at, due_at, priority, status) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET customer=excluded.customer, "
                "origin=excluded.origin, destination=excluded.destination, "
                "weight_kg=excluded.weight_kg, volume_m3=excluded.volume_m3, "
                "ready_at=excluded.ready_at, due_at=excluded.due_at, "
                "priority=excluded.priority, status=excluded.status",
                (
                    shipment.id,
                    shipment.customer,
                    shipment.origin,
                    shipment.destination,
                    shipment.weight_kg,
                    shipment.volume_m3,
                    format_datetime(shipment.ready_at),
                    format_datetime(shipment.due_at),
                    shipment.priority,
                    shipment.status,
                ),
            )

    def get_shipment(self, shipment_id: str) -> Shipment | None:
        row = self.connection.execute(
            "SELECT * FROM shipments WHERE id = ?", (shipment_id,)
        ).fetchone()
        return self._shipment_from_row(row) if row else None

    def list_shipments(
        self,
        on_date: str | date | None = None,
        status: str | None = None,
    ) -> list[Shipment]:
        clauses: list[str] = []
        params: list[Any] = []
        if on_date is not None:
            clauses.append("substr(ready_at, 1, 10) = ?")
            params.append(parse_date(on_date).isoformat())
        if status:
            clauses.append("status = ?")
            params.append(status.lower())
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.connection.execute(
            f"SELECT * FROM shipments{where} ORDER BY priority, due_at, id", params
        ).fetchall()
        return [self._shipment_from_row(row) for row in rows]

    def shipment_snapshot(self) -> list[dict[str, Any]]:
        """Return raw shipment rows; useful for integrity checks and reports."""
        rows = self.connection.execute("SELECT * FROM shipments ORDER BY id").fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _shipment_from_row(row: sqlite3.Row) -> Shipment:
        return Shipment(
            id=row["id"],
            customer=row["customer"],
            origin=row["origin"],
            destination=row["destination"],
            weight_kg=row["weight_kg"],
            volume_m3=row["volume_m3"],
            ready_at=parse_datetime(row["ready_at"]),
            due_at=parse_datetime(row["due_at"]),
            priority=row["priority"],
            status=row["status"],
        )

    # ------------------------------------------------------------------
    # Bulk helpers
    # ------------------------------------------------------------------
    def add_hubs(self, hubs: Sequence[Hub]) -> None:
        ensure_unique(hubs, "code", "hub code")
        with self.transaction() as connection:
            for hub in hubs:
                connection.execute(
                    "INSERT INTO hubs(code, name, cutoff) VALUES(?, ?, ?)",
                    (hub.code, hub.name, hub.cutoff.strftime("%H:%M")),
                )

    def add_routes(self, routes: Sequence[Route]) -> None:
        ensure_unique(routes, "route_id", "route id")
        with self.transaction() as connection:
            for route in routes:
                connection.execute(
                    "INSERT INTO routes(route_id, origin, destination, depart_at, duration_min, "
                    "capacity_kg, capacity_m3) VALUES(?, ?, ?, ?, ?, ?, ?)",
                    (
                        route.route_id,
                        route.origin,
                        route.destination,
                        route.depart_at.strftime("%H:%M"),
                        route.duration_min,
                        route.capacity_kg,
                        route.capacity_m3,
                    ),
                )

    def add_shipments(self, shipments: Sequence[Shipment]) -> None:
        ensure_unique(shipments, "id", "shipment id")
        with self.transaction() as connection:
            for shipment in shipments:
                connection.execute(
                    "INSERT INTO shipments(id, customer, origin, destination, weight_kg, "
                    "volume_m3, ready_at, due_at, priority, status) "
                    "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        shipment.id,
                        shipment.customer,
                        shipment.origin,
                        shipment.destination,
                        shipment.weight_kg,
                        shipment.volume_m3,
                        format_datetime(shipment.ready_at),
                        format_datetime(shipment.due_at),
                        shipment.priority,
                        shipment.status,
                    ),
                )

    def counts(self) -> dict[str, int]:
        return {
            table: self.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("hubs", "routes", "shipments")
        }

    def schema_version(self) -> int:
        row = self.connection.execute(
            "SELECT value FROM schema_meta WHERE key = 'schema_version'"
        ).fetchone()
        return int(row["value"]) if row else 0
