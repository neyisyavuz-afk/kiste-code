"""Visible correctness tests for the event report.

Run with:

    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from events import aggregate_file, aggregate_files


class ReportTests(unittest.TestCase):
    def _write(self, lines: list[str], name: str = "events.jsonl") -> Path:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / name
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def test_counts_and_tie_break(self) -> None:
        path = self._write(
            [
                json.dumps({"event_id": "e1", "user": "bob", "action": "login"}),
                json.dumps({"event_id": "e2", "user": "alice", "action": "login"}),
                json.dumps({"event_id": "e3", "user": "alice", "action": "view"}),
                json.dumps({"event_id": "e4", "user": "bob", "action": "view"}),
                json.dumps({"event_id": "e5", "user": "carol", "action": "view"}),
                json.dumps({"event_id": "e6", "user": "alice", "action": "login"}),
            ]
        )

        report = aggregate_file(path, top=10)

        self.assertEqual(report.total_events, 6)
        self.assertEqual(report.malformed, 0)
        self.assertEqual(report.duplicates, 0)
        self.assertEqual(report.top_users, [("alice", 3), ("bob", 2), ("carol", 1)])
        self.assertEqual(report.top_actions, [("login", 3), ("view", 3)])

    def test_malformed_duplicates_and_blank_lines(self) -> None:
        path = self._write(
            [
                '{"event_id":"e1","user":"alice","action":"login"}',
                "not json",
                "[1,2,3]",
                '{"event_id":"","user":"","action":"view"}',
                '{"event_id":"e2","user":"bob"}',
                '{"event_id":"e3","user":42,"action":"view"}',
                "",
                '{"event_id":"  e4  ","user":"  carol  ","action":"  view  "}',
                '{"event_id":"e1","user":"alice","action":"delete"}',
            ]
        )

        report = aggregate_file(path)

        self.assertEqual(report.total_events, 2)
        self.assertEqual(report.malformed, 5)
        self.assertEqual(report.duplicates, 1)
        self.assertEqual(report.top_users, [("alice", 1), ("carol", 1)])
        self.assertEqual(report.top_actions, [("login", 1), ("view", 1)])

    def test_cross_file_deduplication_and_order(self) -> None:
        first = self._write(
            [
                '{"event_id":"e1","user":"alice","action":"login"}',
                '{"event_id":"e2","user":"bob","action":"view"}',
            ],
            "a.jsonl",
        )
        second = self._write(
            [
                '{"event_id":"e2","user":"bob","action":"delete"}',
                '{"event_id":"e3","user":"alice","action":"view"}',
                '{"event_id":"e1","user":"alice","action":"logout"}',
            ],
            "b.jsonl",
        )

        report = aggregate_files([first, second], top=10)

        self.assertEqual(report.total_events, 3)
        self.assertEqual(report.duplicates, 2)
        self.assertEqual(report.top_users, [("alice", 2), ("bob", 1)])
        self.assertEqual(report.top_actions, [("view", 2), ("login", 1)])

    def test_top_limit_and_empty_file(self) -> None:
        path = self._write(
            [
                json.dumps({"event_id": f"e{index}", "user": f"user-{index}", "action": "a"})
                for index in range(3)
            ]
        )
        report = aggregate_file(path, top=2)
        self.assertEqual(len(report.top_users), 2)
        self.assertEqual(report.top_actions, [("a", 3)])

        empty = self._write([], "empty.jsonl")
        empty_report = aggregate_file(empty)
        self.assertEqual(empty_report.total_events, 0)
        self.assertEqual(empty_report.malformed, 0)
        self.assertEqual(empty_report.duplicates, 0)
        self.assertEqual(empty_report.top_users, [])

    def test_invalid_top_is_rejected(self) -> None:
        path = self._write([])
        with self.assertRaises(ValueError):
            aggregate_file(path, top=0)


if __name__ == "__main__":
    unittest.main()
