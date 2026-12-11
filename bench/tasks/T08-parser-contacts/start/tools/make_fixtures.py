"""Create the synthetic contact fixtures.

All names, addresses and phone numbers are invented.  Run from the project
root:

    python tools/make_fixtures.py
"""

from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = PROJECT_ROOT / "fixtures"

DIRTY_UTF8 = (
    "\ufeffName;E-Mail;Telefon;Firma;Hinweis\r\n"
    '"Anna ; Beispiel";Anna.Beispiel@Example.TEST;+49 (0) 30 1234567;'
    'Beispiel GmbH;"Zeile 1\r\nZeile 2, mit Komma"\r\n'
    '"Ben, Müller";ben@example.test;030/7654321;Müller & Söhne;\r\n'
    ";leer@example.test;0301234567;Firma ohne Namen;\r\n"
    "Kaputte Mail;keine-mail;0301234567;Beispiel AG;\r\n"
    "Ohne Telefon;ohne.telefon@example.test;;Beispiel KG;\r\n"
    "Doppelt;ANNA.BEISPIEL@example.test;0301234567;Beispiel GmbH;\r\n"
)

CP1252 = (
    "Full Name,E-Mail,Company\n"
    "Jörg Schröder,joerg@example.test,Schröder & Co\n"
    "Mélanie Müller,melanie@example.test,Müller ’ Design\n"
)


def main() -> None:
    FIXTURE_DIR.mkdir(parents=True, exist_ok=True)
    (FIXTURE_DIR / "dirty_contacts.csv").write_bytes(DIRTY_UTF8.encode("utf-8"))
    (FIXTURE_DIR / "cp1252_contacts.csv").write_bytes(CP1252.encode("cp1252"))
    print(f"wrote fixtures to {FIXTURE_DIR}")


if __name__ == "__main__":
    main()
