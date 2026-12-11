"""Kommandozeile der Aufgabenverwaltung."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Sequence

from .errors import WorkflowError
from .service import TaskService
from .store import JsonStore


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="workflow")
    parser.add_argument(
        "--store", default="tasks.json", help="Pfad zur JSON-Datei (Default: tasks.json)"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    add_parser = subparsers.add_parser("add", help="Aufgabe anlegen")
    add_parser.add_argument("title")

    list_parser = subparsers.add_parser("list", help="Aufgaben auflisten")
    list_parser.add_argument("--state", choices=("todo", "doing", "done"))
    list_parser.add_argument("--json", action="store_true", dest="as_json")

    move_parser = subparsers.add_parser("move", help="Aufgabe verschieben")
    move_parser.add_argument("task_id")
    move_parser.add_argument("state", choices=("todo", "doing", "done"))

    return parser


def _format_task(task: Any) -> str:
    return f"{task.id} [{task.state}] {task.title}"


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        service = TaskService(JsonStore(args.store))
        if args.command == "add":
            task = service.add_task(args.title)
            print(task.id)
        elif args.command == "list":
            tasks = service.list_tasks(state=args.state)
            if args.as_json:
                print(json.dumps([task.to_dict() for task in tasks], ensure_ascii=False, indent=2))
            else:
                for task in tasks:
                    print(_format_task(task))
        elif args.command == "move":
            task = service.move(args.task_id, args.state)
            print(_format_task(task))
        else:  # pragma: no cover - argparse erzwingt einen Unterbefehl
            parser.error("unbekannter Befehl")
    except (WorkflowError, OSError) as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
