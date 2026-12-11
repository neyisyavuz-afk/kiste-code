"""Fehlerklassen des Routing-Subsystems."""


class RoutingError(Exception):
    """Basisklasse aller Routing-Fehler."""


class ValidationError(RoutingError, ValueError):
    """Eine Regel oder ein Aufruf ist fachlich ungültig."""


class DuplicateRuleError(ValidationError):
    """Eine Regel mit derselben ID existiert bereits."""


class UnknownRuleError(RoutingError, KeyError):
    """Die angefragte Regel-ID ist nicht bekannt."""


class StoreError(RoutingError):
    """Der Regel-Store konnte nicht gelesen oder geschrieben werden."""
