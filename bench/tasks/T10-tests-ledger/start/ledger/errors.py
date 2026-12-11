"""Fehlerklassen des Ledger-Pakets."""


class LedgerError(Exception):
    """Basisklasse für alle fachlichen Ledger-Fehler."""


class AccountExistsError(LedgerError, ValueError):
    """Ein Konto mit dieser Kontonummer existiert bereits."""


class UnknownAccountError(LedgerError, KeyError):
    """Die angefragte Kontonummer ist nicht bekannt."""


class InsufficientFundsError(LedgerError, ValueError):
    """Der Kontostand reicht für die angefragte Buchung nicht aus."""
