"""Create the synthetic version 1 database shipped in ``fixtures/``.

The fixture contains only invented companies and people.  It deliberately uses
the status and date spellings found in old exports.  Run from the project root:

    python tools/make_legacy_fixture.py
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from billingdb.schema import V1_SCHEMA  # noqa: E402

DEFAULT_PATH = PROJECT_ROOT / "fixtures" / "legacy_v1.sqlite"

CUSTOMERS = [
    (1, "Nordlicht Druck GmbH", "buchhaltung@nordlicht.example", "2022-03-14"),
    (2, "Mira Feldmann", "mira.feldmann@example.test", "2022-07-02"),
    (3, "Atelier Sonnenkringel", "kontakt@sonnenkringel.example", "2023-01-19"),
    (4, "Kai Petersen", None, "2023-05-08"),
]

INVOICES = [
    (101, 1, "RE-2023-001", 20000, "PAID", "2023-01-10", None),
    (102, 1, "RE-2023-002", 30000, " bezahlt ", "11.01.2023", "2023-02-15"),
    (103, 2, "RE-2023-003", 19999, "Paid", "2023/02/01", "15.02.2023"),
    (104, 2, "RE-2023-004", 1, "paid", "2023-02-02", ""),
    (105, 3, "RE-2023-005", 19999, "offen", "2023-02-03", None),
    (106, 3, "RE-2023-006", 5000, "OPEN", "03.02.2023", "2023-03-01"),
    (107, 4, "RE-2023-007", 1000, "Storniert", "2023-02-05", None),
    (108, 1, "RE-2023-008", 0, "ENTWURF", "2023-02-06", None),
    (109, 2, "RE-2023-009", 0, "paid", "2023-02-07", None),
    (110, 4, "RE-2023-010", 0, "paid", "08.02.2023", "2023-03-01"),
]

NOTES = [
    (1, 1, "[AUDIT] Umsatzsteuer-ID geprüft", "2023-01-12"),
    (2, 1, "Ansprechpartnerin ist Frau Ahrens.", "2023-02-01"),
    (3, 2, "[BILLING] Zahlungserinnerung für RE-2023-003", "2023-02-20"),
    (4, 3, "[AUDIT] Neue Bankverbindung hinterlegt", "2023-03-19"),
    (5, 3, "Atelier schickt Rechnungen per Post.", "2023-03-20"),
    (6, 4, "Telefonisch erreichbar nur vormittags.", "2023-04-03"),
]


def create_fixture(path: Path = DEFAULT_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()

    connection = sqlite3.connect(path)
    try:
        connection.executescript(V1_SCHEMA)
        connection.executemany(
            "INSERT INTO customers (id, name, email, created_at) VALUES (?, ?, ?, ?)",
            CUSTOMERS,
        )
        connection.executemany(
            "INSERT INTO invoices "
            "(id, customer_id, number, amount_cents, status, issued_on, due_on) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            INVOICES,
        )
        connection.executemany(
            "INSERT INTO notes (id, customer_id, body, created_at) VALUES (?, ?, ?, ?)",
            NOTES,
        )
        connection.execute("INSERT INTO schema_version (version) VALUES (1)")
        connection.commit()
    finally:
        connection.close()


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_PATH
    create_fixture(target)
    print(f"wrote {target}")
