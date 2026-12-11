"""Kontenverwaltung und Überweisungen."""

from __future__ import annotations

from .errors import (
    AccountExistsError,
    InsufficientFundsError,
    UnknownAccountError,
)
from .models import Account, Transfer


def _require_positive_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} muss eine ganze Zahl sein")
    if value <= 0:
        raise ValueError(f"{name} muss positiv sein")
    return value


def _require_non_negative_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} muss eine ganze Zahl sein")
    if value < 0:
        raise ValueError(f"{name} darf nicht negativ sein")
    return value


class Ledger:
    """Verwaltet Konten und die Historie erfolgreicher Überweisungen."""

    def __init__(self, currency: str = "EUR") -> None:
        if not isinstance(currency, str) or not currency.strip():
            raise ValueError("currency muss ein nicht-leerer String sein")
        self.currency = currency.strip().upper()
        self._accounts: dict[str, Account] = {}
        self._transfers: list[Transfer] = []
        self._next_sequence = 1

    # -- Konten ---------------------------------------------------------

    def open_account(
        self,
        account_id: str,
        owner: str,
        initial_balance_cents: int = 0,
    ) -> Account:
        """Legt ein neues Konto an und gibt es zurück."""
        if not isinstance(account_id, str) or not account_id.strip():
            raise ValueError("account_id muss ein nicht-leerer String sein")
        if not isinstance(owner, str) or not owner.strip():
            raise ValueError("owner muss ein nicht-leerer String sein")
        _require_non_negative_int(initial_balance_cents, "initial_balance_cents")
        account_id = account_id.strip()
        if account_id in self._accounts:
            raise AccountExistsError(f"Konto existiert bereits: {account_id}")
        account = Account(
            account_id=account_id,
            owner=owner.strip(),
            balance_cents=initial_balance_cents,
        )
        self._accounts[account_id] = account
        return account

    def get_account(self, account_id: str) -> Account:
        """Liefert das Konto oder löst ``UnknownAccountError`` aus."""
        try:
            return self._accounts[account_id]
        except KeyError:
            raise UnknownAccountError(account_id) from None

    def accounts(self) -> list[Account]:
        """Alle Konten, deterministisch nach Kontonummer sortiert."""
        return [self._accounts[key] for key in sorted(self._accounts)]

    def balance(self, account_id: str) -> int:
        """Aktueller Saldo eines Kontos in Cent."""
        return self.get_account(account_id).balance_cents

    def total_balance_cents(self) -> int:
        """Summe aller Kontosalden in Cent."""
        return sum(account.balance_cents for account in self._accounts.values())

    # -- Buchungen ------------------------------------------------------

    def deposit(self, account_id: str, amount_cents: int) -> int:
        """Zahlt einen positiven Betrag ein und gibt den neuen Saldo zurück."""
        amount = _require_positive_int(amount_cents, "amount_cents")
        account = self.get_account(account_id)
        account.balance_cents += amount
        return account.balance_cents

    def withdraw(self, account_id: str, amount_cents: int) -> int:
        """Hebt einen positiven Betrag ab und gibt den neuen Saldo zurück."""
        amount = _require_positive_int(amount_cents, "amount_cents")
        account = self.get_account(account_id)
        if account.balance_cents < amount:
            raise InsufficientFundsError(
                f"Konto {account_id} hat nur {account.balance_cents} Cent"
            )
        account.balance_cents -= amount
        return account.balance_cents

    def transfer(
        self,
        source_id: str,
        target_id: str,
        amount_cents: int,
        reference: str = "",
    ) -> Transfer:
        """Bucht einen Betrag von einem Konto auf ein anderes."""
        amount = _require_positive_int(amount_cents, "amount_cents")
        if not isinstance(reference, str):
            raise TypeError("reference muss ein String sein")

        source = self.get_account(source_id)
        # BUG: Das Zielkonto wird erst nach der Belastung geprüft. Bei einem
        # unbekannten Ziel bleibt das Quellkonto dadurch belastet.
        source.balance_cents -= amount
        target = self.get_account(target_id)
        target.balance_cents += amount

        transfer = Transfer(
            sequence=self._next_sequence,
            source_id=source_id,
            target_id=target_id,
            amount_cents=amount,
            reference=reference,
        )
        self._next_sequence += 1
        self._transfers.append(transfer)
        return transfer

    @property
    def transfers(self) -> tuple[Transfer, ...]:
        """Historie erfolgreicher Überweisungen als unveränderliches Tupel."""
        return tuple(self._transfers)
