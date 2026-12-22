# SPDX-FileCopyrightText: 2026 DesignForFailure
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Encryption enabled plus an existing plaintext database must fail closed.

Before the fix the app kept serving and writing the plaintext file when no
password was available; it must instead stay locked until /unlock migrates it.
"""

import hashlib
import html
import re
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import app.route_helpers.db_state as db_state_module
import app.routes.import_export as import_export_module
import app.services.database as db_module
from app.services.encryption import (
    SQLCIPHER_MISSING_MESSAGE,
    DatabaseState,
    detect_encryption_state,
)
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


# --- Real database file, no detect_encryption_state patching --------------

_MARKER = b"REVIEWER-MARKER-ROW"

_DB_BACKED_GETS = [
    "/dashboard",
    "/runs",
    "/runs/compare?a=x&b=y",
    "/runs/x",
    "/runs/x/audit",
    "/runs/x/forms",
    "/runs/x/export/json",
    "/runs/x/export/html",
    "/runs/x/export/forms",
    "/export-all",
    "/backup",
    "/audit/verify",
]


@pytest.fixture
def real_plaintext_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Path]:
    """A genuine plaintext SQLite file with encryption enabled and no password.

    Nothing about file-state detection is patched: the app must read the real
    file header to decide the database is plaintext.
    """
    import app.routes.encryption as encryption_routes

    db_path = tmp_path / "tax.db"
    for module in (
        db_module,
        db_state_module,
        import_export_module,
        encryption_routes,
    ):
        monkeypatch.setattr(module, "DB_PATH", db_path)
    monkeypatch.setattr(db_module.config, "enabled", False)
    db_module.init_db()
    with closing(sqlite3.connect(str(db_path))) as con:
        con.execute("CREATE TABLE reviewer_marker(x)")
        con.execute("INSERT INTO reviewer_marker VALUES (?)", (_MARKER.decode(),))
        con.commit()
    monkeypatch.setattr(db_module.config, "enabled", True)
    monkeypatch.setattr(db_state_module.encryption_config, "enabled", True)
    monkeypatch.setattr(import_export_module.encryption_config, "enabled", True)
    monkeypatch.setattr(encryption_routes.encryption_config, "enabled", True)
    monkeypatch.setattr(db_state_module, "get_password", lambda source="auto": None)
    db_module.clear_cached_password()
    assert detect_encryption_state(db_path) == DatabaseState.UNENCRYPTED
    yield db_path
    db_module.clear_cached_password()


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_real_plaintext_file_locks_every_db_route(real_plaintext_db: Path) -> None:
    before = _digest(real_plaintext_db)
    siblings = sorted(p.name for p in real_plaintext_db.parent.iterdir())
    client = TestClient(app, base_url="http://localhost")
    client.cookies.set("csrf", "tok")

    for path in _DB_BACKED_GETS:
        resp = client.get(path, follow_redirects=False)
        assert resp.status_code == 303, path
        assert resp.headers["location"] == "/unlock", path
        assert _MARKER not in resp.content, path
        assert not resp.content.startswith(b"SQLite format 3"), path

    home = client.get("/", follow_redirects=False)  # renders a lock prompt, no data
    assert _MARKER not in home.content

    posts: list[tuple[str, dict[str, Any]]] = [
        ("/calculate", {}),
        ("/runs/x/delete", {}),
        ("/runs/x/annotate", {"notes": "n"}),
        ("/import-returns", {}),
    ]
    for path, data in posts:
        resp = client.post(
            path, data={"csrf_token": "tok", **data}, follow_redirects=False
        )
        assert resp.status_code == 303, path
        assert resp.headers["location"] == "/unlock", path
    resp = client.post(
        "/restore",
        data={"csrf_token": "tok"},
        files={"file": ("x.db", b"SQLite format 3\x00" + b"\x00" * 100)},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/unlock"

    assert _digest(real_plaintext_db) == before
    assert sorted(p.name for p in real_plaintext_db.parent.iterdir()) == siblings


def test_real_plaintext_file_startup_leaves_file_untouched(
    real_plaintext_db: Path,
) -> None:
    before = _digest(real_plaintext_db)
    db_state_module.startup()
    assert _digest(real_plaintext_db) == before
    assert db_state_module.database_locked() is True


def test_unlock_without_sqlcipher_library_stays_locked_and_intact(
    real_plaintext_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Encryption on, plaintext DB, pysqlcipher3 missing: locked, data intact."""
    monkeypatch.setitem(sys.modules, "pysqlcipher3", None)  # import raises
    before = _digest(real_plaintext_db)
    client = TestClient(app, base_url="http://localhost")
    client.cookies.set("csrf", "tok")
    resp = client.post(
        "/unlock",
        data={
            "csrf_token": "tok",
            "password": "correct-horse-battery-1",
            "confirm_password": "correct-horse-battery-1",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/unlock?error=")
    assert _digest(real_plaintext_db) == before
    assert db_state_module.database_locked() is True
    # The user sees the whole instruction, not a 50-character stub.
    shown = client.get(resp.headers["location"], follow_redirects=False)
    assert " ".join(html.unescape(shown.text).split()).count(
        SQLCIPHER_MISSING_MESSAGE
    ) == 1
    assert "Unlock failed" not in shown.text
    dash = client.get("/dashboard", follow_redirects=False)
    assert dash.status_code == 303
    assert dash.headers["location"] == "/unlock"


def test_documented_no_sqlcipher_message_matches_displayed_message() -> None:
    """docs/ENCRYPTION.md quotes the exact text /unlock shows."""
    doc = (Path(__file__).resolve().parent.parent / "docs" / "ENCRYPTION.md").read_text(
        encoding="utf-8"
    )
    flat = " ".join(re.sub(r"[`\"]", "", doc).split())
    assert SQLCIPHER_MISSING_MESSAGE in flat
    assert len(SQLCIPHER_MISSING_MESSAGE) > 50  # would have been cut by the old limit
