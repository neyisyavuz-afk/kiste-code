"""JSON-Persistenz für Routing-Regeln."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable

from .errors import StoreError
from .models import Rule


class RuleStore:
    """Liest und schreibt Regeln als JSON-Liste."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def save(self, rules: Iterable[Rule]) -> None:
        """Schreibt alle Regeln in die Store-Datei."""
        payload = [self._to_dict(rule) for rule in rules]
        try:
            self.path.write_text(
                json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
        except OSError as exc:
            raise StoreError(f"Store konnte nicht geschrieben werden: {self.path}") from exc

    def load(self) -> list[Rule]:
        """Lädt Regeln aus der Store-Datei; eine fehlende Datei ergibt ``[]``."""
        if not self.path.exists():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise StoreError(f"Store konnte nicht gelesen werden: {self.path}") from exc
        if not isinstance(raw, list):
            raise StoreError("Store muss eine JSON-Liste enthalten")

        rules: list[Rule] = []
        for item in raw:
            if not isinstance(item, dict):
                raise StoreError("Jeder Store-Eintrag muss ein JSON-Objekt sein")
            try:
                rule = Rule(
                    rule_id=item["rule_id"],
                    prefix=item["prefix"],
                    handler=item["handler"],
                    priority=item.get("priority", 0),
                )
            except KeyError as exc:
                raise StoreError(f"Store-Eintrag unvollständig: {exc}") from exc
            rules.append(rule)
        return rules

    @staticmethod
    def _to_dict(rule: Rule) -> dict[str, object]:
        return {
            "rule_id": rule.rule_id,
            "prefix": rule.prefix,
            "handler": rule.handler,
            "priority": rule.priority,
        }
