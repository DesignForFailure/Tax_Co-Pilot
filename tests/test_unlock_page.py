# SPDX-FileCopyrightText: 2026 DesignForFailure
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The unlock page must say what it is doing and confirm a new password."""

import hashlib
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.route_helpers.db_state as db_state_module
import app.routes.encryption as encryption_routes
import app.routes.import_export as import_export_module
import app.services.database as db_module
from main import app

PASSWORD = "correct-horse-battery-1"


def _enable_encryption(monkeypatch: pytest.MonkeyPatch, db_path: Path) -> None:
    for module in (
        db_module,
        db_state_module,
        import_export_module,
        encryption_routes,
    ):
        monkeypatch.setattr(module, "DB_PATH", db_path)
    monkeypatch.setattr(db_module.config, "enabled", True)
    monkeypatch.setattr(db_state_module.encryption_config, "enabled", True)
    monkeypatch.setattr(import_export_module.encryption_config, "enabled", True)
    monkeypatch.setattr(encryption_routes.encryption_config, "enabled", True)
    monkeypatch.setattr(db_state_module, "get_password", lambda source="auto": None)
    db_module.clear_cached_password()


@pytest.fixture
def plaintext_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    db_path = tmp_path / "tax.db"
    with closing(sqlite3.connect(str(db_path))) as con:
        con.execute("CREATE TABLE t(x)")
        con.commit()
    _enable_encryption(monkeypatch, db_path)
    yield db_path
    db_module.clear_cached_password()


@pytest.fixture
def no_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    db_path = tmp_path / "tax.db"
    _enable_encryption(monkeypatch, db_path)
    yield db_path
    db_module.clear_cached_password()


def _client() -> TestClient:
    client = TestClient(app, base_url="http://localhost")
    client.cookies.set("csrf", "tok")
    return client


def test_plaintext_database_page_asks_for_a_new_password(plaintext_db: Path) -> None:
    text = _client().get("/unlock").text
    assert "new" in text.lower()
    assert "Choose a new password" in text
    assert "detected an encrypted SQLCipher database" not in text
    assert 'name="confirm_password"' in text
    assert ".unencrypted.backup" in text


def test_missing_database_page_asks_for_a_new_password(no_db: Path) -> None:
    text = _client().get("/unlock").text
    assert "no database exists yet" in text
    assert 'name="confirm_password"' in text


def test_encryption_disabled_page_has_no_confirm_field(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(encryption_routes.encryption_config, "enabled", False)
    monkeypatch.setattr(encryption_routes, "DB_PATH", tmp_path / "none.db")
    text = _client().get("/unlock").text
    assert 'name="confirm_password"' not in text
    assert "detected an encrypted SQLCipher database" in text


@pytest.mark.parametrize("confirm", ["", "correct-horse-battery-2"])
def test_mismatched_confirmation_does_not_encrypt(
    plaintext_db: Path, confirm: str
) -> None:
    before = hashlib.sha256(plaintext_db.read_bytes()).hexdigest()
    resp = _client().post(
        "/unlock",
        data={"csrf_token": "tok", "password": PASSWORD, "confirm_password": confirm},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "do+not+match" in resp.headers["location"]
    assert hashlib.sha256(plaintext_db.read_bytes()).hexdigest() == before
    assert db_module.get_cached_password() is None


def test_mismatched_confirmation_does_not_create_database(no_db: Path) -> None:
    resp = _client().post(
        "/unlock",
        data={"csrf_token": "tok", "password": PASSWORD, "confirm_password": "x" * 16},
        follow_redirects=False,
    )
    assert "do+not+match" in resp.headers["location"]
    assert not no_db.exists()
