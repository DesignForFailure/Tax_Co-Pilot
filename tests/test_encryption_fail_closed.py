# SPDX-FileCopyrightText: 2026 DesignForFailure
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Encryption enabled plus an existing plaintext database must fail closed.

Before the fix the app kept serving and writing the plaintext file when no
password was available; it must instead stay locked until /unlock migrates it.
"""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

import app.route_helpers.db_state as db_state_module
import app.routes.import_export as import_export_module
import app.services.database as db_module
from app.services.encryption import DatabaseState
from main import app


@pytest.fixture
def _plaintext_with_encryption_enabled(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    db_module.init_db()  # a plaintext database file exists, as for an upgrade
    monkeypatch.setattr(db_state_module.encryption_config, "enabled", True)
    monkeypatch.setattr(db_module.config, "enabled", True)
    monkeypatch.setattr(db_state_module, "get_password", lambda source="auto": None)
    monkeypatch.setattr(import_export_module.encryption_config, "enabled", True)
    for module in (db_state_module, db_module, import_export_module):
        monkeypatch.setattr(
            module, "detect_encryption_state", lambda _path: DatabaseState.UNENCRYPTED
        )
    db_module.clear_cached_password()
    yield
    db_module.clear_cached_password()


def test_startup_does_not_open_plaintext_database(
    _plaintext_with_encryption_enabled: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(db_state_module, "init_db", lambda: calls.append("init_db"))
    db_state_module.startup()
    assert calls == []


def test_plaintext_database_reports_locked_without_password(
    _plaintext_with_encryption_enabled: None,
) -> None:
    assert db_state_module.database_locked() is True


@pytest.mark.parametrize("path", ["/dashboard", "/runs", "/export-all", "/backup"])
def test_plaintext_database_routes_redirect_to_unlock(
    _plaintext_with_encryption_enabled: None, path: str
) -> None:
    client = TestClient(app, base_url="http://localhost")
    resp = client.get(path, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/unlock"
