"""Visible baseline tests for the contact importer.

Run with:

    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from contacts import parse_file, parse_files, parse_text


class CleanInputTests(unittest.TestCase):
    def test_parse_text_with_header(self) -> None:
        result = parse_text(
            "name,email,phone,company\n"
            "Ada Lovelace,ada@example.test,0301234567,Analytical Engines\n"
        )

        self.assertEqual(len(result.contacts), 1)
        contact = result.contacts[0]
        self.assertEqual(contact.name, "Ada Lovelace")
        self.assertEqual(contact.email, "ada@example.test")
        self.assertEqual(contact.phone, "0301234567")
        self.assertEqual(contact.company, "Analytical Engines")
        self.assertEqual(contact.source, "<text>")

    def test_header_only_file(self) -> None:
        result = parse_text("name,email,phone\n")
        self.assertEqual(result.contacts, [])
        self.assertEqual(result.skipped, [])

    def test_parse_file_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "contacts.csv"
            path.write_text(
                "name,email,phone\nGrace Hopper,grace@example.test,5551234\n",
                encoding="utf-8",
            )
            result = parse_file(path)

        self.assertEqual([contact.email for contact in result.contacts], ["grace@example.test"])
        self.assertEqual(result.contacts[0].source, str(path))

    def test_merge_clean_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            first = Path(tmp) / "a.csv"
            second = Path(tmp) / "b.csv"
            first.write_text("name,email\nAda,ada@example.test\n", encoding="utf-8")
            second.write_text("name,email\nGrace,grace@example.test\n", encoding="utf-8")

            merged = parse_files([first, second])

        self.assertEqual([contact.email for contact in merged.contacts], [
            "ada@example.test",
            "grace@example.test",
        ])
        self.assertEqual([summary.source for summary in merged.files], [str(first), str(second)])
        self.assertEqual([summary.contacts for summary in merged.files], [1, 1])


if __name__ == "__main__":
    unittest.main()
