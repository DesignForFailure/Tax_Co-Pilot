# SPDX-FileCopyrightText: 2026 DesignForFailure
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A rekey whose outcome cannot be read ends in exactly one proven state.

Real SQLCipher; the probe (a fresh connection that tries one key) is made to
fail with a lock or an I/O error after a successful rekey.
"""

import urllib.parse
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("pysqlcipher3.dbapi2")
from pysqlcipher3 import dbapi2 as sqlcipher  # noqa: E402

import app.routes.encryption as encryption_routes  # noqa: E402
import app.services.database as db_module  # noqa: E402
import app.services.encryption as enc  # noqa: E402
from app.services.encryption import RotationIndeterminateError, rotate_key  # noqa: E402
from tests.test_rotate_key_atomic import (  # noqa: E402
    BUSY_SENTENCE,
    NEW,
    OLD,
    _rows,
    enc_db,  # noqa: F401  (fixture)
)
from tests.test_unlock_page import _client  # noqa: E402

ERRORS = {
    "lock": lambda: sqlcipher.OperationalError("database is locked"),
    "io": lambda: sqlcipher.OperationalError("disk I/O error"),
}


@pytest.fixture(autouse=True)
def _fast_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(enc, "_PROBE_RETRY_DELAY_S", 0.0)


def _fail_probes(
    monkeypatch: pytest.MonkeyPatch, key: str | None, kind: str, times: int | None
) -> list[int]:
    """Make _key_opens raise for ``key`` (None: both keys), the first ``times`` calls (None: always)."""
    real = enc._key_opens
    count = [0]

    def key_opens(path: Path, password: str) -> bool:
        if key is None or password == key:
            count[0] += 1
            if times is None or count[0] <= times:
                raise ERRORS[kind]()
        return real(path, password)

    monkeypatch.setattr(enc, "_key_opens", key_opens)
    return count


class _Proxy:
    """Wraps the rotation connection; the second PRAGMA rekey (the roll-back) fails."""

    def __init__(self, real: Any) -> None:
        self._real = real
        self._rekeys = 0

    def execute(self, sql: str, *a: Any) -> Any:
        if "rekey" in sql:
            self._rekeys += 1
            if self._rekeys > 1:
                raise sqlcipher.OperationalError("disk I/O error")
        return self._real.execute(sql, *a)

    def close(self) -> None:
        self._real.close()


def _break_rollback(monkeypatch: pytest.MonkeyPatch) -> None:
    real_open = enc._open_sqlcipher
    monkeypatch.setattr(enc, "_open_sqlcipher", lambda p, pw: _Proxy(real_open(p, pw)))


# --- service: the three states ---------------------------------------------


@pytest.mark.parametrize("kind", ["lock", "io"])
@pytest.mark.parametrize("key", ["new", "old"])
def test_probe_fails_once_rollback_proves_not_rotated(
    enc_db: Path, monkeypatch: pytest.MonkeyPatch, kind: str, key: str  # noqa: F811
) -> None:
    _fail_probes(monkeypatch, NEW if key == "new" else OLD, kind, times=1)
    with pytest.raises(sqlcipher.OperationalError):
        rotate_key(OLD, NEW)
    assert _rows(enc_db, OLD) == [42]
    assert _rows(enc_db, NEW) == "rejected"


@pytest.mark.parametrize("kind", ["lock", "io"])
@pytest.mark.parametrize("key", ["new", "old", None])
def test_probe_always_fails_is_indeterminate(
    enc_db: Path, monkeypatch: pytest.MonkeyPatch, kind: str, key: str | None  # noqa: F811
) -> None:
    count = _fail_probes(monkeypatch, {"new": NEW, "old": OLD}.get(key or "", None), kind, None)
    with pytest.raises(RotationIndeterminateError):
        rotate_key(OLD, NEW)
    assert count[0] >= 1 + enc._PROBE_RETRIES  # bounded retry happened, then stopped


@pytest.mark.parametrize("kind", ["lock", "io"])
def test_rollback_fails_but_later_probe_proves_rotated(
    enc_db: Path, monkeypatch: pytest.MonkeyPatch, kind: str  # noqa: F811
) -> None:
    _fail_probes(monkeypatch, None, kind, times=2)  # the whole first pass fails
    _break_rollback(monkeypatch)
    rotate_key(OLD, NEW)  # proven rotated: returns
    assert _rows(enc_db, NEW) == [42]
    assert _rows(enc_db, OLD) == "rejected"


def test_rollback_fails_and_probes_keep_failing_is_indeterminate(
    enc_db: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _fail_probes(monkeypatch, NEW, "lock", times=None)
    _break_rollback(monkeypatch)
    with pytest.raises(RotationIndeterminateError):
        rotate_key(OLD, NEW)
    # The file really is under the new key now: the state the page must warn about.
    assert _rows(enc_db, NEW) == [42]


@pytest.mark.parametrize("state", ["both_open", "neither_opens"])
def test_both_or_neither_key_opening_is_indeterminate(
    enc_db: Path, monkeypatch: pytest.MonkeyPatch, state: str  # noqa: F811
) -> None:
    monkeypatch.setattr(enc, "_key_opens", lambda p, pw: state == "both_open")
    with pytest.raises(RotationIndeterminateError):
        rotate_key(OLD, NEW)


def test_error_text_carries_no_secret_or_path(
    enc_db: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _fail_probes(monkeypatch, None, "io", times=None)
    with pytest.raises(RotationIndeterminateError) as err:
        rotate_key(OLD, NEW)
    text = enc.describe_database_error(err.value)
    assert text == enc.ROTATION_INDETERMINATE_MESSAGE
    for secret in (OLD, NEW, str(enc_db), str(enc_db.parent)):
        assert secret not in text
        assert secret not in str(err.value)
    assert "backup" not in text.lower() and "restore" not in text.lower()


# --- route: keyring, cached password and message in each state -------------


def _post(stored: list[str]) -> str:
    resp = _client().post(
        "/rotate-key",
        data={
            "csrf_token": "tok",
            "current_password": OLD,
            "new_password": NEW,
            "confirm_new_password": NEW,
        },
        follow_redirects=False,
    )
    return urllib.parse.unquote_plus(resp.headers["location"])


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    saved: list[str] = []
    monkeypatch.setattr(
        encryption_routes, "set_password_in_keyring", lambda pw, *a, **k: saved.append(pw)
    )
    return saved


def test_route_indeterminate_keeps_old_password_and_says_why(
    enc_db: Path, monkeypatch: pytest.MonkeyPatch, stored: list[str]  # noqa: F811
) -> None:
    _fail_probes(monkeypatch, None, "lock", times=None)
    location = _post(stored)
    assert "success" not in location
    assert enc.ROTATION_INDETERMINATE_MESSAGE in location
    assert "may or may not" in location and "old password" in location
    assert "backup" not in location.lower()
    assert stored == []
    assert db_module.get_cached_password() == OLD


def test_route_rollback_fails_file_under_new_key_still_keeps_old_password(
    enc_db: Path, monkeypatch: pytest.MonkeyPatch, stored: list[str]  # noqa: F811
) -> None:
    _fail_probes(monkeypatch, NEW, "io", times=None)
    _break_rollback(monkeypatch)
    location = _post(stored)
    assert enc.ROTATION_INDETERMINATE_MESSAGE in location
    assert stored == []
    assert db_module.get_cached_password() == OLD
    assert _rows(enc_db, NEW) == [42]


def test_route_not_rotated_after_rollback_is_an_ordinary_failure(
    enc_db: Path, monkeypatch: pytest.MonkeyPatch, stored: list[str]  # noqa: F811
) -> None:
    _fail_probes(monkeypatch, NEW, "lock", times=1)
    location = _post(stored)
    assert "success" not in location
    assert BUSY_SENTENCE in location
    assert enc.ROTATION_INDETERMINATE_MESSAGE not in location
    assert stored == []
    assert db_module.get_cached_password() == OLD
    assert _rows(enc_db, OLD) == [42]


def test_route_proven_rotated_after_failed_rollback_stores_new_key(
    enc_db: Path, monkeypatch: pytest.MonkeyPatch, stored: list[str]  # noqa: F811
) -> None:
    _fail_probes(monkeypatch, None, "lock", times=2)
    _break_rollback(monkeypatch)
    location = _post(stored)
    assert "success" in location
    assert stored == [NEW]
    assert db_module.get_cached_password() == NEW
    assert _rows(enc_db, NEW) == [42]
