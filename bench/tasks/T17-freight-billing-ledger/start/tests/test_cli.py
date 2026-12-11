from __future__ import annotations

import json

import pytest

from freightbill.cli import main


def run(tmp_path, *args):
    db = tmp_path / "billing.db"
    return main(["--db", str(db), *args])


def test_cli_init_and_invoice_roundtrip(tmp_path, capsys):
    assert run(tmp_path, "init", "--json") == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["initialized"] is True

    assert (
        run(
            tmp_path,
            "legacy-invoice",
            "create",
            "--invoice-no",
            "RE-10",
            "--customer",
            "Hafenkante",
            "--amount-cents",
            "12345",
            "--issued-at",
            "2026-01-01",
            "--json",
        )
        == 0
    )
    invoice = json.loads(capsys.readouterr().out)
    assert invoice["invoice_no"] == "RE-10"
    assert invoice["balance_cents"] == 12345

    assert run(tmp_path, "legacy-invoice", "show", "RE-10", "--json") == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["customer"] == "Hafenkante"


def test_cli_payment_updates_report(tmp_path, capsys):
    run(tmp_path, "init")
    run(
        tmp_path,
        "legacy-invoice",
        "create",
        "--invoice-no",
        "RE-11",
        "--customer",
        "Elbe",
        "--amount-cents",
        "5000",
    )
    capsys.readouterr()
    assert (
        run(
            tmp_path,
            "legacy-payment",
            "add",
            "--invoice-no",
            "RE-11",
            "--amount-cents",
            "2000",
            "--json",
        )
        == 0
    )
    capsys.readouterr()
    assert run(tmp_path, "legacy-report", "outstanding", "--customer", "Elbe", "--json") == 0
    report = json.loads(capsys.readouterr().out)
    assert report["paid_cents"] == 2000
    assert report["balance_cents"] == 3000


def test_cli_unknown_invoice_returns_three(tmp_path, capsys):
    run(tmp_path, "init")
    capsys.readouterr()
    assert run(tmp_path, "legacy-invoice", "show", "RE-404") == 3
    assert "error:" in capsys.readouterr().err


def test_cli_quote_is_machine_readable(tmp_path, capsys):
    assert (
        run(
            tmp_path,
            "quote",
            "--weight-kg",
            "100",
            "--distance-km",
            "200",
            "--tariff",
            "standard",
            "--json",
        )
        == 0
    )
    quote = json.loads(capsys.readouterr().out)
    assert quote["total_cents"] > 0
    assert quote["tariff"] == "standard"
