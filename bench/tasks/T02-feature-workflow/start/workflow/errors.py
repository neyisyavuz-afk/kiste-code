"""Fehlertypen der Aufgabenverwaltung."""

from __future__ import annotations


class WorkflowError(Exception):
    """Basisklasse für erwartbare Fehler."""


class ValidationError(WorkflowError, ValueError):
    """Eine Eingabe verletzt die Regeln der Anwendung."""


class InvalidTransitionError(ValidationError):
    """Ein Zustandswechsel ist nicht erlaubt."""


class NotFoundError(WorkflowError, KeyError):
    """Eine Aufgabe wurde nicht gefunden."""


class StoreError(WorkflowError):
    """Der JSON-Speicher ist beschädigt oder nicht lesbar."""
