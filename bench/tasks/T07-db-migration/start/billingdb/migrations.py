"""Ordered schema migrations for the billing database."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from .db import DatabaseError, read_version

LATEST_VERSION = 2


class MigrationError(RuntimeError):
    """Raised when a migration cannot be applied safely."""


def migrate_database(
    db_path: str | Path, target_version: int = LATEST_VERSION
) -> dict[str, Any]:
    """Apply all migrations required to reach *target_version*."""

    if target_version != LATEST_VERSION:
        raise MigrationError(f"unsupported target version: {target_version}")

    path = Path(db_path)
    if not path.is_file():
        raise MigrationError(f"database file not found: {path}")

    connection = sqlite3.connect(str(path), timeout=10.0)
    connection.row_factory = sqlite3.Row
    try:
        try:
            version = read_version(connection)
        except DatabaseError as exc:
            raise MigrationError(str(exc)) from exc

        if version > target_version:
            raise MigrationError(
                f"database version {version} is newer than supported version {target_version}"
            )
        if version == target_version:
            return {
                "from_version": version,
                "to_version": target_version,
                "applied": False,
            }

        try:
            _migrate_v1_to_v2(connection)
        except (sqlite3.Error, MigrationError) as exc:
            connection.rollback()
            raise MigrationError(f"migration failed: {exc}") from exc

        return {
            "from_version": version,
            "to_version": target_version,
            "applied": True,
        }
    finally:
        connection.close()


def _migrate_v1_to_v2(connection: sqlite3.Connection) -> None:
    """Bring a version 1 database to version 2."""

    # TODO(backend): statuses and dates from the old exports are still raw, and
    # tier, paid_at and note categories are not filled.  The production ticket
    # requires the full normalization; this scaffold only widens the tables.
    connection.execute(
        "ALTER TABLE customers ADD COLUMN tier TEXT NOT NULL DEFAULT 'standard'"
    )
    connection.execute("ALTER TABLE invoices ADD COLUMN paid_at TEXT")
    connection.execute(
        "ALTER TABLE notes ADD COLUMN category TEXT NOT NULL DEFAULT 'general'"
    )

    connection.execute("UPDATE schema_version SET version = 2")
    connection.commit()
