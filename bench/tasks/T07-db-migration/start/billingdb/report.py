"""Customer/invoice reporting for migrated databases."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from .db import DatabaseError, connect
from .migrations import LATEST_VERSION


def build_report(db_path: str | Path) -> dict[str, Any]:
    """Return paid/open totals per customer.

    The report reads the normalized version 2 schema.  Running it before the
    migration is an error.
    """

    path = Path(db_path)
    if not path.is_file():
        raise DatabaseError(f"database file not found: {path}")

    connection = connect(path)
    try:
        version_row = connection.execute(
            "SELECT MAX(version) AS version FROM schema_version"
        ).fetchone()
        version = 0 if version_row is None or version_row["version"] is None else int(
            version_row["version"]
        )
        if version != LATEST_VERSION:
            raise DatabaseError(
                f"report requires schema version {LATEST_VERSION}, found {version}"
            )

        rows = connection.execute(
            """
            SELECT
                c.id,
                c.name,
                c.tier,
                COALESCE(SUM(
                    CASE WHEN i.status = 'paid' THEN i.amount_cents ELSE 0 END
                ), 0) AS paid_cents,
                COALESCE(SUM(
                    CASE WHEN i.status = 'open' THEN i.amount_cents ELSE 0 END
                ), 0) AS open_cents
            FROM customers AS c
            LEFT JOIN invoices AS i ON i.customer_id = c.id
            GROUP BY c.id, c.name, c.tier
            ORDER BY c.id
            """
        ).fetchall()
    finally:
        connection.close()

    customers = [
        {
            "id": int(row["id"]),
            "name": row["name"],
            "tier": row["tier"],
            "paid_cents": int(row["paid_cents"]),
            "open_cents": int(row["open_cents"]),
        }
        for row in rows
    ]
    return {
        "schema_version": version,
        "customers": customers,
        "totals": {
            "paid_cents": sum(customer["paid_cents"] for customer in customers),
            "open_cents": sum(customer["open_cents"] for customer in customers),
        },
    }
