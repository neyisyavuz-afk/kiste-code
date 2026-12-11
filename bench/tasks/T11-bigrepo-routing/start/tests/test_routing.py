"""Sichtbare Tests für das Routing-Subsystem."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from bigrepo.routing import (
    DuplicateRuleError,
    RoutingEngine,
    Rule,
    RuleStore,
    UnknownRuleError,
)


def rule(rule_id, prefix, handler, priority=0):
    return Rule(rule_id=rule_id, prefix=prefix, handler=handler, priority=priority)


def test_resolve_by_prefix():
    engine = RoutingEngine(
        [
            rule("users", "/api/users", "user_handler"),
            rule("orders", "/api/orders", "order_handler"),
        ]
    )

    assert engine.resolve("/api/users/42") == "user_handler"
    assert engine.resolve("/api/orders") == "order_handler"


def test_higher_priority_wins():
    engine = RoutingEngine(
        [
            rule("fallback", "/api", "fallback_handler", priority=1),
            rule("users", "/api/users", "user_handler", priority=10),
        ]
    )

    assert engine.resolve("/api/users/42") == "user_handler"
    assert engine.resolve("/api/other") == "fallback_handler"


def test_resolve_returns_default_when_nothing_matches():
    engine = RoutingEngine([rule("users", "/api/users", "user_handler")])

    assert engine.resolve("/health") is None
    assert engine.resolve("/health", default="not_found") == "not_found"


def test_add_get_and_remove_rule():
    engine = RoutingEngine()
    users = rule("users", "/api/users", "user_handler")
    engine.add_rule(users)

    assert engine.get_rule("users") == users
    assert engine.rules() == [users]
    assert engine.remove_rule("users") == users
    assert engine.rules() == []

    with pytest.raises(UnknownRuleError):
        engine.get_rule("users")


def test_duplicate_rule_id_is_rejected():
    engine = RoutingEngine([rule("users", "/api/users", "user_handler")])

    with pytest.raises(DuplicateRuleError):
        engine.add_rule(rule("users", "/api/people", "people_handler"))


def test_store_roundtrip(tmp_path):
    path = tmp_path / "rules.json"
    rules = [
        rule("users", "/api/users", "user_handler", priority=5),
        rule("health", "/health", "health_handler"),
    ]

    RuleStore(path).save(rules)

    assert RuleStore(path).load() == rules


def test_store_missing_file_returns_empty_list(tmp_path):
    assert RuleStore(tmp_path / "missing.json").load() == []


def test_cli_list_outputs_rule_ids(tmp_path):
    path = tmp_path / "rules.json"
    RuleStore(path).save(
        [
            rule("users", "/api/users", "user_handler", priority=5),
            rule("health", "/health", "health_handler"),
        ]
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "bigrepo.routing.cli",
            "--store",
            str(path),
            "list",
        ],
        capture_output=True,
        text=True,
        env=env,
    )

    assert result.returncode == 0
    assert "users" in result.stdout
    assert "health" in result.stdout
