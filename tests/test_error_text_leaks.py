# SPDX-FileCopyrightText: 2026 DesignForFailure
# SPDX-License-Identifier: AGPL-3.0-or-later
"""No exception text (path, class name, key material) may reach a response.

Each failure class gets one fixed, helpful sentence; the detail goes to the log.
"""

import sqlite3
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import app.route_helpers.db_state as db_state_module
import app.routes.encryption as encryption_routes
import app.services.database as db_module
from app.services.encryption import (
    SQLCIPHER_LOAD_FAILED_MESSAGE,
    SQLCIPHER_MISSING_MESSAGE,
    DatabaseBusyError,
    DatabaseDamagedError,
    describe_database_error,
)
from main import app
from tests.test_unlock_page import PASSWORD, _client, plaintext_db  # noqa: F401

SECRET_PATH = "/home/someone/private-data/tax.db"
KEY_HEX = PASSWORD.encode("utf-8").hex()
LEAKY = f"{SECRET_PATH} KEY=x'{KEY_HEX}' secret-marker-7"
FORBIDDEN = (
    SECRET_PATH,
    "private-data",
    KEY_HEX,
    "secret-marker-7",
    "PermissionError",
    "RuntimeError",
    "ImportError",
    "ModuleNotFoundError",
    "DatabaseError",
    "Traceback",
    "Errno",
)


def _assert_clean(text: str) -> None:
    decoded = urllib.parse.unquote_plus(text)
    for needle in FORBIDDEN:
        assert needle not in text and needle not in decoded, needle
    assert PASSWORD not in decoded


def _raiser(exc: BaseException) -> Callable[..., Any]:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise exc

    return boom


def _module_not_found() -> ModuleNotFoundError:
    return ModuleNotFoundError(f"No module named 'pysqlcipher3' {LEAKY}", name="pysqlcipher3")


def _load_failed() -> ImportError:
    wrapped = ImportError(
        f"libsqlcipher.so.0: cannot open shared object file {LEAKY}",
        name="pysqlcipher3._sqlite3",
    )
    outer = ImportError("pysqlcipher3 is required for SQLCipher migration")
    outer.__cause__ = wrapped
    return outer


def _other_import() -> ImportError:
    return ImportError(f"cannot import name 'x' {LEAKY}", name="somethingelse")


def _sqlite_db_error() -> sqlite3.DatabaseError:
    return sqlite3.DatabaseError(f"file is not a database {LEAKY}")


CASES: list[tuple[str, BaseException, str]] = [
    ("wrong-password", ValueError(LEAKY), "Incorrect password or corrupted database"),
    ("missing-file", FileNotFoundError(2, LEAKY), "missing or cannot be read"),
    ("unreadable", PermissionError(13, LEAKY), "missing or cannot be read"),
    ("damaged", _sqlite_db_error(), "could not be opened with this password"),
    ("lib-missing", _module_not_found(), SQLCIPHER_MISSING_MESSAGE),
    ("lib-load-failed", _load_failed(), SQLCIPHER_LOAD_FAILED_MESSAGE),
    ("other-import", _other_import(), "A required component could not be loaded"),
    ("anything-else", RuntimeError(LEAKY), "Unlock failed. See the application log"),
]


@pytest.mark.parametrize(("name", "exc", "expected"), CASES, ids=[c[0] for c in CASES])
def test_unlock_failure_shows_fixed_message_only(
    plaintext_db: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    exc: BaseException,
    expected: str,
) -> None:
    monkeypatch.setattr(encryption_routes, "migrate_to_encrypted", _raiser(exc))
    client = _client()
    resp = client.post(
        "/unlock",
        data={"csrf_token": "tok", "password": PASSWORD, "confirm_password": PASSWORD},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    _assert_clean(resp.headers["location"])
    page = client.get(resp.headers["location"])
    _assert_clean(page.text)
    assert expected in page.text.replace("&#39;", "'")
    assert db_module.get_cached_password() is None


def test_not_installed_and_failed_to_load_are_worded_differently() -> None:
    assert describe_database_error(_module_not_found()) == SQLCIPHER_MISSING_MESSAGE
    assert describe_database_error(_load_failed()) == SQLCIPHER_LOAD_FAILED_MESSAGE
    assert "not installed" not in SQLCIPHER_LOAD_FAILED_MESSAGE
    assert "could not be loaded" in SQLCIPHER_LOAD_FAILED_MESSAGE


@pytest.mark.parametrize("exc", [DatabaseBusyError(LEAKY), DatabaseDamagedError(LEAKY)])
def test_unlock_state_detection_failure_is_fixed_text(
    plaintext_db: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    exc: RuntimeError,
) -> None:
    monkeypatch.setattr(encryption_routes, "detect_encryption_state", _raiser(exc))
    resp = _client().post(
        "/unlock",
        data={"csrf_token": "tok", "password": PASSWORD, "confirm_password": PASSWORD},
        follow_redirects=False,
    )
    _assert_clean(resp.headers["location"])
    assert urllib.parse.unquote_plus(resp.headers["location"]).count("database") >= 1


@pytest.mark.parametrize(
    "exc", [DatabaseBusyError(LEAKY), DatabaseDamagedError(LEAKY)], ids=["busy", "damaged"]
)
@pytest.mark.parametrize("path", ["/", "/export-all", "/backup"])
def test_locked_page_error_is_fixed_text(
    plaintext_db: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    exc: RuntimeError,
    path: str,
) -> None:
    monkeypatch.setattr(db_state_module, "detect_encryption_state", _raiser(exc))
    monkeypatch.setattr(db_module.config, "enabled", True)
    resp = _client().get(path, follow_redirects=False)
    assert resp.status_code == 500
    _assert_clean(resp.text)
    assert "database" in resp.text.lower()


def test_rotate_key_failure_shows_fixed_message_only(
    plaintext_db: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_module.set_cached_password(PASSWORD)
    monkeypatch.setattr(encryption_routes, "rotate_key", _raiser(RuntimeError(LEAKY)))
    client = _client()
    resp = client.post(
        "/rotate-key",
        data={
            "csrf_token": "tok",
            "current_password": PASSWORD,
            "new_password": "another-long-password-2",
            "confirm_new_password": "another-long-password-2",
        },
        follow_redirects=False,
    )
    _assert_clean(resp.headers["location"])
    page = client.get(resp.headers["location"])
    _assert_clean(page.text)
    assert "Unlock failed" in page.text


def test_bulk_import_entry_errors_do_not_echo_exception_text() -> None:
    import json

    entries = [{"id": "x", "tax_year": "not-a-year-SECRETVALUE"}, "not-a-mapping-SECRETVALUE"]
    client = TestClient(app, base_url="http://localhost")
    client.cookies.set("csrf", "tok")
    resp = client.post(
        "/import-returns",
        data={"csrf_token": "tok"},
        files={"file": ("r.json", json.dumps(entries).encode(), "application/json")},
    )
    assert resp.status_code == 200
    assert "SECRETVALUE" not in resp.text
    assert "validation error" not in resp.text
    assert "ValidationError" not in resp.text
    assert "pydantic" not in resp.text.lower()
    assert "Entry 0" in resp.text and "Entry 1" in resp.text


def test_csv_line_errors_do_not_echo_model_text() -> None:
    from app.services.csv_import import import_csv

    _, errors = import_csv("employer_name,wages,federal_withheld\n,100,10\nX,abc,1\n", "W2")
    joined = " ".join(errors)
    assert errors
    assert "validation error" not in joined
    assert "pydantic" not in joined.lower()


def test_rule_pack_validation_error_names_no_directory(tmp_path: Path) -> None:
    from app.services.rule_pack_editor import import_yaml

    manifest = b"jurisdiction: federal\ntax_year: 2099\nversion: '1.0.0'\n"
    rules = b"constants: [unclosed\nrules: {\n"
    with pytest.raises(ValueError) as info:
        import_yaml(manifest, rules, "leaktest", base_dir=tmp_path)
    text = str(info.value)
    assert str(tmp_path) not in text


def test_rule_pack_missing_file_message_names_no_directory(tmp_path: Path) -> None:
    from app.services.rule_pack_editor import export_yaml

    (tmp_path / "federal" / "2099" / "standard").mkdir(parents=True)
    with pytest.raises(ValueError) as info:
        export_yaml("federal", 2099, "standard", base_dir=tmp_path)
    assert str(tmp_path) not in str(info.value)


def test_global_value_error_handler_hides_pydantic_text() -> None:
    from pydantic import BaseModel

    class Model(BaseModel):
        n: int

    try:
        Model(n="SECRETVALUE")  # type: ignore[arg-type]
    except ValueError as exc:
        from app.services.error_text import public_value_error

        text = public_value_error(exc)
    assert text == "Invalid value for: n"
