"""Datenmodelle des Ledger-Pakets."""

from dataclasses import dataclass


@dataclass
class Account:
    """Ein Konto mit Saldo in Cent.

    Der Saldo ist bewusst als ganzzahlige Cent-Zahl modelliert, damit keine
    Rundungsfehler durch Gleitkommazahlen entstehen.
    """

    account_id: str
    owner: str
    balance_cents: int = 0


@dataclass(frozen=True)
class Transfer:
    """Unveränderlicher Eintrag in der Überweisungshistorie."""

    sequence: int
    source_id: str
    target_id: str
    amount_cents: int
    reference: str = ""
