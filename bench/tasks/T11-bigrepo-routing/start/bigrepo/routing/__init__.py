"""Routing-Regeln, Persistenz und CLI.

Die öffentliche API des Pakets:

- ``Rule``: unveränderliche Routing-Regel
- ``RoutingEngine``: Regelverwaltung und Auflösung
- ``RuleStore``: JSON-Persistenz
- ``ValidationError``, ``DuplicateRuleError``, ``UnknownRuleError``,
  ``StoreError``: Fehlerklassen
"""

from .engine import RoutingEngine
from .errors import (
    DuplicateRuleError,
    RoutingError,
    StoreError,
    UnknownRuleError,
    ValidationError,
)
from .models import Rule
from .store import RuleStore

__all__ = [
    "DuplicateRuleError",
    "RoutingEngine",
    "RoutingError",
    "Rule",
    "RuleStore",
    "StoreError",
    "UnknownRuleError",
    "ValidationError",
]
