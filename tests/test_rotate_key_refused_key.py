# SPDX-FileCopyrightText: 2026 DesignForFailure
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A refused saved key must not lead to "damaged" or restore advice.

After an unproven rotation the file can be on the NEW key while the app still
holds the OLD one. Real SQLCipher throughout. The restore route replaces the
file without keeping the newer one, so no page may send the user there while a
password they have used may still open the file.
"""

import urllib.parse
from pathlib import Path

import pytest

pytest.importorskip("pysqlcipher3.dbapi2")
from pysqlcipher3 import dbapi2 as sqlcipher  # noqa: E402

import app.services.database as db_module  # noqa: E402
import app.services.encryption as enc  # noqa: E402
from app.services.encryption import (  # noqa: E402
    PasswordAlreadyInUseError,
    RotationIndeterminateError,
    rotate_key,
)
from tests.test_rotate_key_atomic import (  # noqa: E402
    NEW,
    OLD,
    _open,
    _rows,
    enc_db,  # noqa: F401  (fixture)
)
from tests.test_rotate_key_indeterminate import (  # noqa: E402
    _break_rollback,
    _fail_probes,
    _fast_retry,  # noqa: F401  (autouse fixture)
    _post,
    stored,  # noqa: F401  (fixture)
)
from tests.test_unlock_page import _client  # noqa: E402

OTHER = "third-password-purple-lamp-3"


def _rekey_to(path: Path, old: str, new: str) -> None:
    con = _open(path, old)
    con.execute(f"PRAGMA rekey = \"x'{enc._hex_encode_key(new)}'\"")
    con.close()


def _no_restore_advice(text: str) -> None:
    assert "restore" not in text.lower()
    assert "backup" not in text.lower()


def test_new_key_already_on_file_points_to_unlock_and_changes_nothing(
    enc_db: Path, stored: list[str]  # noqa: F811
) -> None:
    _rekey_to(enc_db, OLD, NEW)
    with pytest.raises(PasswordAlreadyInUseError) as err:
        rotate_key(OLD, NEW)
    text = enc.describe_database_error(err.value)
    assert text == enc.PASSWORD_ALREADY_IN_USE_MESSAGE
    assert "/unlock" in text and "new password" in text
    _no_restore_advice(text)
    for secret in (OLD, NEW, str(enc_db), str(enc_db.parent)):
        assert secret not in text and secret not in str(err.value)
    assert _rows(enc_db, NEW) == [42]
    assert _rows(enc_db, OLD) == "rejected"


def test_route_second_rotation_with_file_on_new_key(
    enc_db: Path, stored: list[str]  # noqa: F811
) -> None:
    _rekey_to(enc_db, OLD, NEW)
    location = _post(stored)
    assert "success" not in location
    assert enc.PASSWORD_ALREADY_IN_USE_MESSAGE in location
    _no_restore_advice(location)
    assert stored == []
    assert db_module.get_cached_password() == OLD
    assert _rows(enc_db, NEW) == [42]


def test_neither_key_opens_says_so_without_restore_advice(
    enc_db: Path, stored: list[str]  # noqa: F811
) -> None:
    _rekey_to(enc_db, OLD, OTHER)
    location = _post(stored)
    assert enc.CURRENT_PASSWORD_REFUSED_MESSAGE in location
    assert "other passwords" in location
    _no_restore_advice(location)
    assert stored == [] and db_module.get_cached_password() == OLD
    assert _rows(enc_db, OTHER) == [42]


def test_damaged_file_on_rotate_does_not_advise_restore(
    enc_db: Path, stored: list[str]  # noqa: F811
) -> None:
    enc_db.write_bytes(b"\x01" * 8192)
    location = _post(stored)
    assert "success" not in location
    _no_restore_advice(location)
    assert stored == [] and db_module.get_cached_password() == OLD


def test_new_key_probe_failing_gives_the_unproven_sentence(
    enc_db: Path, monkeypatch: pytest.MonkeyPatch, stored: list[str]  # noqa: F811
) -> None:
    _rekey_to(enc_db, OLD, NEW)
    _fail_probes(monkeypatch, NEW, "lock", times=None)
    with pytest.raises(RotationIndeterminateError):
        rotate_key(OLD, NEW)
    location = _post(stored)
    assert enc.ROTATION_INDETERMINATE_MESSAGE in location
    _no_restore_advice(location)
    assert stored == [] and db_module.get_cached_password() == OLD


def test_unproven_rotation_then_second_rotation_then_unlock_loses_nothing(
    enc_db: Path, monkeypatch: pytest.MonkeyPatch, stored: list[str]  # noqa: F811
) -> None:
    """The reviewer's sequence end to end, with rows added after the backup."""
    backup = enc_db.read_bytes()
    con = _open(enc_db, OLD)
    con.executemany("INSERT INTO t VALUES (?)", [(n,) for n in range(100, 105)])
    con.close()
    rows_now = [42, 100, 101, 102, 103, 104]
    assert _rows(enc_db, OLD) == rows_now

    # 1. an unproven rotation that really leaves the file on the new key
    with monkeypatch.context() as m:
        _fail_probes(m, NEW, "io", times=None)
        _break_rollback(m)
        first = _post(stored)
    assert enc.ROTATION_INDETERMINATE_MESSAGE in first
    assert stored == [] and db_module.get_cached_password() == OLD
    assert _rows(enc_db, NEW) == rows_now and _rows(enc_db, OLD) == "rejected"

    # 2. the pages: a refused saved key, no advice to restore anywhere
    client = _client()
    page = client.get("/runs")
    assert page.status_code == 400
    _no_restore_advice(page.text)
    assert "other password" in page.text
    unlock_old = client.post(
        "/unlock", data={"csrf_token": "tok", "password": OLD}, follow_redirects=False
    )
    _no_restore_advice(urllib.parse.unquote_plus(unlock_old.headers["location"]))
    assert stored == [] and db_module.get_cached_password() == OLD

    # 3. the repeated rotation: told to unlock with the new password; nothing changes
    second = _post(stored)
    assert enc.PASSWORD_ALREADY_IN_USE_MESSAGE in second
    _no_restore_advice(second)
    assert stored == [] and db_module.get_cached_password() == OLD
    assert _rows(enc_db, NEW) == rows_now
    assert enc_db.read_bytes() != backup  # the newer file is untouched, no restore ran

    # 4. following the advice: unlock with the new password proves and stores it
    resp = client.post(
        "/unlock", data={"csrf_token": "tok", "password": NEW}, follow_redirects=False
    )
    assert resp.headers["location"] == "/dashboard"
    assert stored == [NEW] and db_module.get_cached_password() == NEW
    assert _rows(enc_db, NEW) == rows_now


def test_unlock_with_wrong_key_does_not_advise_restore(
    enc_db: Path, stored: list[str]  # noqa: F811
) -> None:
    _rekey_to(enc_db, OLD, NEW)
    resp = _client().post(
        "/unlock", data={"csrf_token": "tok", "password": OLD}, follow_redirects=False
    )
    location = urllib.parse.unquote_plus(resp.headers["location"])
    assert "Incorrect password or corrupted database" in location
    _no_restore_advice(location)
    assert stored == []


def test_backup_with_refused_key_gives_no_restore_advice(
    enc_db: Path, stored: list[str]  # noqa: F811
) -> None:
    _rekey_to(enc_db, OLD, NEW)
    resp = _client().get("/backup")
    assert resp.status_code in (200, 409)
    if resp.status_code == 409:
        _no_restore_advice(resp.text)
    assert _rows(enc_db, NEW) == [42]


def test_startup_with_refused_key_says_try_other_password(
    enc_db: Path,  # noqa: F811
) -> None:
    _rekey_to(enc_db, OLD, NEW)
    with pytest.raises(ValueError) as err:
        db_module.init_db()
    text = str(err.value)
    assert "other password" in text
    _no_restore_advice(text)
    assert _rows(enc_db, NEW) == [42]


def test_wrong_key_state_is_not_reached_by_a_plain_open(enc_db: Path) -> None:  # noqa: F811
    """Sanity: the refused key is a genuine SQLCipher 'not a database' error."""
    _rekey_to(enc_db, OLD, NEW)
    with pytest.raises(sqlcipher.DatabaseError, match="not a database"):
        _open(enc_db, OLD).execute("SELECT count(*) FROM sqlite_master")
