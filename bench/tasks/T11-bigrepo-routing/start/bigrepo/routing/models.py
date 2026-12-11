"""Datenmodell einer Routing-Regel."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Rule:
    """Ordnet einen Pfad-Präfix einem Handler zu.

    Regeln werden vom ``RoutingEngine`` nach Priorität ausgewertet. Eine
    höhere Priorität gewinnt. Bei gleicher Priorität entscheidet die
    Regel-ID, damit die Auswertung unabhängig von der Einfügereihenfolge ist.
    """

    rule_id: str
    prefix: str
    handler: str
    priority: int = 0

    def matches(self, path: str) -> bool:
        """True, wenn ``path`` mit dem Präfix dieser Regel beginnt."""
        return path.startswith(self.prefix)
