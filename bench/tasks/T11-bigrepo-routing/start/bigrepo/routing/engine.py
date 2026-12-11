"""Auswertung von Routing-Regeln."""

from __future__ import annotations

from collections.abc import Iterable

from .errors import DuplicateRuleError, UnknownRuleError
from .models import Rule


class RoutingEngine:
    """Hält Regeln und wählt für einen Pfad den passenden Handler."""

    def __init__(self, rules: Iterable[Rule] | None = None) -> None:
        self._rules: dict[str, Rule] = {}
        for rule in rules or ():
            self.add_rule(rule)

    def add_rule(self, rule: Rule) -> Rule:
        """Fügt eine Regel hinzu. IDs müssen eindeutig sein."""
        if not isinstance(rule, Rule):
            raise TypeError("rule muss eine Rule-Instanz sein")
        if rule.rule_id in self._rules:
            raise DuplicateRuleError(f"Regel existiert bereits: {rule.rule_id}")
        self._rules[rule.rule_id] = rule
        return rule

    def remove_rule(self, rule_id: str) -> Rule:
        """Entfernt eine Regel und gibt sie zurück."""
        try:
            return self._rules.pop(rule_id)
        except KeyError:
            raise UnknownRuleError(rule_id) from None

    def get_rule(self, rule_id: str) -> Rule:
        """Liefert eine Regel anhand ihrer ID."""
        try:
            return self._rules[rule_id]
        except KeyError:
            raise UnknownRuleError(rule_id) from None

    def rules(self) -> list[Rule]:
        """Alle bekannten Regeln in Einfügereihenfolge."""
        return list(self._rules.values())

    def resolve(self, path: str, default: str | None = None) -> str | None:
        """Liefert den Handler der besten passenden Regel.

        Wenn keine Regel passt, wird ``default`` zurückgegeben.
        """
        if not isinstance(path, str) or not path:
            raise ValueError("path muss ein nicht-leerer String sein")

        matches = [rule for rule in self._rules.values() if rule.matches(path)]
        if not matches:
            return default

        best = max(matches, key=lambda rule: rule.priority)
        return best.handler
