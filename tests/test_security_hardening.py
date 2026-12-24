# SPDX-FileCopyrightText: 2026 DesignForFailure
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Negative tests for the web surface and the formula validator."""

from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.engine.calculator import CalculationEngine
from app.engine.rule_loader import RulePackError, _validate_formula_rule
from main import app

CSRF = "test-csrf-token"


def _client() -> TestClient:
    client = TestClient(app, base_url="http://localhost:8000")
    client.cookies.set("csrf", CSRF)
    return client


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_interactive_api_docs_are_disabled(path: str) -> None:
    assert _client().get(path).status_code == 404


@pytest.mark.parametrize(
    "host", ["evil.test", "127.0.0.1.evil.test", "localhost.evil.test", "0.0.0.0"]
)
def test_unexpected_host_header_is_rejected(host: str) -> None:
    resp = TestClient(app).get("/", headers={"Host": host})
    assert resp.status_code == 400


@pytest.mark.parametrize(
    "origin",
    ["http://localhost:9999", "http://localhost", "http://evil.test:8000", "null"],
)
def test_cross_origin_post_is_rejected_despite_matching_cookie(origin: str) -> None:
    """Another local port can set the csrf cookie, so Origin must also match."""
    resp = _client().post(
        "/unlock",
        data={"csrf_token": CSRF, "password": "x"},
        headers={"Origin": origin},
        follow_redirects=False,
    )
    assert resp.status_code == 400
    assert "CSRF" in resp.text


def test_cross_origin_referer_is_rejected_when_origin_is_absent() -> None:
    resp = _client().post(
        "/unlock",
        data={"csrf_token": CSRF, "password": "x"},
        headers={"Referer": "http://localhost:9999/page"},
        follow_redirects=False,
    )
    assert resp.status_code == 400


def test_same_origin_post_passes_csrf() -> None:
    resp = _client().post(
        "/unlock",
        data={"csrf_token": CSRF, "password": ""},
        headers={"Origin": "http://localhost:8000"},
        follow_redirects=False,
    )
    assert resp.status_code == 303  # reaches the handler (password required)


def test_referrer_policy_lets_browsers_post_the_apps_own_forms() -> None:
    """Under "no-referrer" browsers send "Origin: null" on a form POST.

    The CSRF check rejects that, so every form failed in a real browser.
    "same-origin" sends the real Origin to this app and no referrer elsewhere.
    """
    resp = _client().get("/legal")
    assert resp.headers["Referrer-Policy"] == "same-origin"


def test_mismatched_csrf_token_is_rejected() -> None:
    resp = _client().post(
        "/unlock", data={"csrf_token": "other", "password": "x"}, follow_redirects=False
    )
    assert resp.status_code == 400


@pytest.mark.parametrize(
    "expr",
    [
        "__import__('os')",
        "a.__class__",
        "a; b",
        "a if b else a",
        "a $ b",
        "max()",
        "a + unknown",
        "a\nb",
        "`a`",
    ],
)
def test_formula_validator_rejects_hostile_expressions(expr: str) -> None:
    rule = {"id": "r", "expression": expr, "inputs": {"a": "x", "b": "y"}}
    with pytest.raises(RulePackError):
        _validate_formula_rule(rule)


@pytest.mark.parametrize("expr", ["a ** b", "a * * b", "a +", "(a", "a)", "a / (b - b)", "()"])
def test_formula_evaluator_fails_closed_on_malformed_input(expr: str) -> None:
    """Malformed syntax that passes the character allowlist raises, never guesses."""
    engine = CalculationEngine.__new__(CalculationEngine)
    with pytest.raises(RulePackError):
        engine._safe_eval(expr, {"a": Decimal(2), "b": Decimal(2)})


def test_python_provider_key_derivation_matches_pbkdf2_test_vector() -> None:
    """PBKDF2-HMAC-SHA256 known answer (password/salt, 4096 iterations, 32 bytes)."""
    from app.services.encryption import PythonEncryptionProvider

    provider = PythonEncryptionProvider()
    provider.kdf_iterations = 4096  # the constructor enforces a 100k floor
    assert provider._derive_key("password", b"salt").hex() == (
        "c5e478d59288c841aa530db6845c4c8d962893a001ce4e11a4963873aa98134a"
    )
