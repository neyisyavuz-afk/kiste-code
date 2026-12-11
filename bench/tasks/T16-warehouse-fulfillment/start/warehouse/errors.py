"""Fachliche Fehler der Lagerabwicklung."""

from __future__ import annotations


class WarehouseError(Exception):
    """Basisfehler für fachliche Konflikte."""


class ValidationError(WarehouseError):
    """Eingaben verletzen den öffentlichen Vertrag."""


class NotFoundError(WarehouseError):
    """Sendung, Aufgabe oder Reservierung existiert nicht."""


class ConflictError(WarehouseError):
    """Der aktuelle Zustand erlaubt die Operation nicht."""


class LeaseConflict(ConflictError):
    """Der Aufrufer besitzt den Auftrag nicht (mehr)."""


class InsufficientStock(ConflictError):
    def __init__(self, sku: str, required: int, available: int) -> None:
        super().__init__(
            f"Zu wenig Bestand für {sku}: benötigt {required}, verfügbar {available}"
        )
        self.sku = sku
        self.required = required
        self.available = available
