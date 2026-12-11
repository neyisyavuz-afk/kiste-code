"""Connection helpers for the billing SQLite database."""

from __future__ import annotations

import sqlite3
from pathlib import Path


class DatabaseError(RuntimeError):
    """Raised when a database cannot be opened or is not a billing database."""


def connect(db_path: str | Path, *, foreign_keys: bool = True) -> sqlite3.Connection:
    """Open *db_path* and return a configured SQLite connection."""

    connection = sqlite3.connect(str(db_path), timeout=10.0)
    connection.row_factory = sqlite3.Row
    if foreign_keys:
        connection.execute("PRAGMA foreign_keys = ON")
    return connection


def read_version(connection: sqlite3.Connection) -> int:
    """Read the schema version from an open connection."""

    try:
        row = connection.execute(
            "SELECT MAX(version) AS version FROM schema_version"
        ).fetchone()
    except sqlite3.OperationalError as exc:
        raise DatabaseError("database has no schema_version table") from exc
    if row is None or row["version"] is None:
        raise DatabaseError("database has no schema version entry")
    return int(row["version"])


def current_version(db_path: str | Path) -> int:
    """Return the schema version stored in *db_path*."""

    path = Path(db_path)
    if not path.is_file():
        raise DatabaseError(f"database file not found: {path}")

    connection = connect(path, foreign_keys=False)
    try:
        return read_version(connection)
    finally:
        connection.close()
