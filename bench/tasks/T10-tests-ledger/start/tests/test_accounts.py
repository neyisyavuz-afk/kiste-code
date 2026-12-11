"""Basis-Tests für das Anlegen und Abrufen von Konten."""

import pytest

from ledger import Account, AccountExistsError, Ledger, UnknownAccountError

from ledger.split import split_amount


def test_open_account_returns_account_with_initial_balance():
    ledger = Ledger()
    account = ledger.open_account("DE-001", "Ada Lovelace", initial_balance_cents=1250)

    assert isinstance(account, Account)
    assert account.account_id == "DE-001"
    assert account.owner == "Ada Lovelace"
    assert account.balance_cents == 1250
    assert ledger.balance("DE-001") == 1250


def test_get_account_and_unknown_account():
    ledger = Ledger()
    ledger.open_account("DE-001", "Ada Lovelace")

    assert ledger.get_account("DE-001").owner == "Ada Lovelace"
    with pytest.raises(UnknownAccountError):
        ledger.get_account("DE-999")


def test_duplicate_account_is_rejected():
    ledger = Ledger()
    ledger.open_account("DE-001", "Ada Lovelace")

    with pytest.raises(AccountExistsError):
        ledger.open_account("DE-001", "Grace Hopper")


def test_accounts_are_sorted_by_id():
    ledger = Ledger()
    ledger.open_account("DE-002", "Grace Hopper")
    ledger.open_account("DE-001", "Ada Lovelace")

    assert [account.account_id for account in ledger.accounts()] == ["DE-001", "DE-002"]


def test_total_balance_is_sum_of_accounts():
    ledger = Ledger()
    ledger.open_account("DE-001", "Ada Lovelace", 500)
    ledger.open_account("DE-002", "Grace Hopper", 750)

    assert ledger.total_balance_cents() == 1250


def test_split_amount_returns_list_of_requested_length():
    # Nur eine grobe Strukturprüfung; das genaue Verhalten ist noch ungetestet.
    result = split_amount(100, 4)

    assert isinstance(result, list)
    assert len(result) == 4
