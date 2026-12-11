"""Baseline tests for the version 1 billing database.

Run with:

    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from billingdb import build_report, connect, current_version
from billingdb.schema import V1_SCHEMA


def make_database(path: Path) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.executescript(V1_SCHEMA)
        connection.execute(
            "INSERT INTO customers (id, name, email, created_at) VALUES (?, ?, ?, ?)",
            (1, "Testkunde", "test@example.test", "2023-01-01"),
        )
        connection.execute(
            "INSERT INTO invoices "
            "(id, customer_id, number, amount_cents, status, issued_on, due_on) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (1, 1, "RE-1", 12345, "paid", "2023-01-02", None),
        )
        connection.execute(
            "INSERT INTO notes (id, customer_id, body, created_at) VALUES (?, ?, ?, ?)",
            (1, 1, "[AUDIT] geprüft", "2023-01-03"),
        )
        connection.execute("INSERT INTO schema_version (version) VALUES (1)")
        connection.commit()
    finally:
        connection.close()


class BaselineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Path(self._tmp.name) / "billing.sqlite"
        make_database(self.db)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_detects_version_one(self) -> None:
        self.assertEqual(current_version(self.db), 1)

    def test_rows_are_readable(self) -> None:
        connection = connect(self.db)
        try:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM customers").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM invoices").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM notes").fetchone()[0], 1)
        finally:
            connection.close()

    def test_report_requires_migrated_schema(self) -> None:
        with self.assertRaises(Exception):
            build_report(self.db)

    def test_missing_database_is_reported(self) -> None:
        with self.assertRaises(Exception):
            current_version(Path(self._tmp.name) / "missing.sqlite")


if __name__ == "__main__":
    unittest.main()
