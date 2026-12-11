"""Ein kleines In-Memory-Ledger mit Konten und Überweisungen.

Alle Beträge werden als ganzzahlige Cents geführt.
"""

from .errors import (
    AccountExistsError,
    InsufficientFundsError,
    LedgerError,
    UnknownAccountError,
)
from .ledger import Ledger
from .models import Account, Transfer
from .split import split_amount

__all__ = [
    "Account",
    "AccountExistsError",
    "InsufficientFundsError",
    "Ledger",
    "LedgerError",
    "Transfer",
    "UnknownAccountError",
    "split_amount",
]

__version__ = "0.3.0"
