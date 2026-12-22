# SPDX-FileCopyrightText: 2026 DesignForFailure
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Key rotation is all-or-nothing and verified; lock/read-only errors are not "damaged".

Real SQLCipher and, for the lock cases, a real second process.
"""

import subprocess
import sys
import urllib.parse
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("pysqlcipher3.dbapi2")
from pysqlcipher3 import dbapi2 as sqlcipher  # noqa: E402

import app.routes.encryption as encryption_routes  # noqa: E402
import app.services.database as db_module  # noqa: E402
import app.services.encryption as enc  # noqa: E402
from app.services.encryption import (  # noqa: E402
    SQLCipherProvider,
    describe_database_error,
    rotate_key,
)
from tests.test_unlock_page import _client, _enable_encryption  # noqa: E402

OLD = "old-password-correct-horse-1"
NEW = "new-password-battery-staple-2"

BUSY_SENTENCE = (
    "The database is locked by another program. Close any other program that "
    "is using it and try again."
)
READONLY_SENTENCE = (
    "The database cannot be written because the file or its folder is "
    "read-only. Check the file and folder permissions."
)


def _open(path: Path, password: str, **kw: Any) -> Any:
    con = sqlcipher.connect(str(path), isolation_level=None, **kw)
    con.execute(f"PRAGMA key = \"x'{enc._hex_encode_key(password)}'\"")
    con.execute("PRAGMA cipher_page_size = 4096")
    con.execute("PRAGMA cipher_compatibility = 4")
    return con


def _rows(path: Path, password: str) -> list[int] | str:
    """Rows of t under this key, or 'rejected' when the key does not open the file."""
    con = _open(path, password)
    try:
        return [r[0] for r in con.execute("SELECT x FROM t ORDER BY x").fetchall()]
    except sqlcipher.DatabaseError:
        return "rejected"
    finally:
        con.close()


@pytest.fixture
def enc_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A real encrypted database in WAL mode (as the app creates it)."""
    db_path = tmp_path / "tax.db"
    con = SQLCipherProvider().create_connection(db_path, OLD)
    con.execute("CREATE TABLE t(x)")
    con.execute("INSERT INTO t VALUES (42)")
    con.close()
    _enable_encryption(monkeypatch, db_path)
    db_module.set_cached_password(OLD)
    monkeypatch.setattr(enc, "_ROTATE_LOCK_TIMEOUT_S", 1.0, raising=False)
    yield db_path
    db_module.clear_cached_password()


class _Holder:
    """A second process holding a write transaction on the database."""

    def __init__(self, db_path: Path) -> None:
        code = (
            "import sys\n"
            "from pysqlcipher3 import dbapi2 as sc\n"
            f"c = sc.connect({str(db_path)!r}, isolation_level=None, timeout=1)\n"
            f"c.execute(\"PRAGMA key = \\\"x'{OLD.encode().hex()}'\\\"\")\n"
            "c.execute('PRAGMA cipher_page_size = 4096')\n"
            "c.execute('PRAGMA cipher_compatibility = 4')\n"
            "c.execute('BEGIN IMMEDIATE')\n"
            "c.execute('INSERT INTO t VALUES (99)')\n"
            "print('ready', flush=True)\n"
            "sys.stdin.read()\n"
            "c.execute('ROLLBACK')\n"
        )
        self.proc = subprocess.Popen(
            [sys.executable, "-c", code],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        assert self.proc.stdout is not None
        assert self.proc.stdout.readline().strip() == "ready"

    def release(self) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.close()
        self.proc.wait(timeout=30)

    def __enter__(self) -> "_Holder":
        return self

    def __exit__(self, *exc: object) -> None:
        if self.proc.poll() is None:
            self.release()


def test_rotation_normal_path(enc_db: Path) -> None:
    rotate_key(OLD, NEW)
    assert _rows(enc_db, NEW) == [42]
    assert _rows(enc_db, OLD) == "rejected"


def test_rotation_fails_when_another_process_holds_a_write_lock(enc_db: Path) -> None:
    with _Holder(enc_db) as holder:
        with pytest.raises(Exception) as err:
            rotate_key(OLD, NEW)
        assert describe_database_error(err.value) == BUSY_SENTENCE
        holder.release()
    assert _rows(enc_db, OLD) == [42]
    assert _rows(enc_db, NEW) == "rejected"


def test_rotate_key_route_lock_reports_failure_and_leaves_keys_alone(
    enc_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored: list[str] = []
    monkeypatch.setattr(
        encryption_routes, "set_password_in_keyring", lambda pw, *a, **k: stored.append(pw)
    )
    client = _client()
    with _Holder(enc_db) as holder:
        resp = client.post(
            "/rotate-key",
            data={
                "csrf_token": "tok",
                "current_password": OLD,
                "new_password": NEW,
                "confirm_new_password": NEW,
            },
            follow_redirects=False,
        )
        holder.release()
    location = urllib.parse.unquote_plus(resp.headers["location"])
    assert "success" not in location
    assert BUSY_SENTENCE in location
    assert stored == []
    assert db_module.get_cached_password() == OLD
    assert _rows(enc_db, OLD) == [42]
    assert _rows(enc_db, NEW) == "rejected"


def test_failure_between_rekey_and_verification_restores_the_old_key(
    enc_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_connect = sqlcipher.connect
    calls: list[str] = []

    def connect(*args: Any, **kwargs: Any) -> Any:
        calls.append("connect")
        if len(calls) == 2:  # the first connection after the rekey
            raise RuntimeError("injected failure after rekey")
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(sqlcipher, "connect", connect)
    with pytest.raises(RuntimeError, match="injected failure"):
        rotate_key(OLD, NEW)
    monkeypatch.setattr(sqlcipher, "connect", real_connect)
    assert _rows(enc_db, OLD) == [42]
    assert _rows(enc_db, NEW) == "rejected"


# --- classification of real SQLCipher errors -------------------------------


def _lock_error(tmp_path: Path) -> Any:
    path = tmp_path / "lock.db"
    a = _open(path, OLD, timeout=0.1)
    a.execute("CREATE TABLE t(x)")
    a.execute("BEGIN EXCLUSIVE")
    b = _open(path, OLD, timeout=0.1)
    try:
        b.execute("SELECT count(*) FROM t")
    except sqlcipher.DatabaseError as exc:
        return exc
    finally:
        b.close()
        a.close()
    raise AssertionError("no lock error produced")


def _readonly_error(tmp_path: Path) -> Any:
    path = tmp_path / "ro.db"
    a = _open(path, OLD)
    a.execute("CREATE TABLE t(x)")
    a.close()
    con = sqlcipher.connect(f"file:{path}?mode=ro", uri=True, isolation_level=None)
    con.execute(f"PRAGMA key = \"x'{enc._hex_encode_key(OLD).lower()}'\"")
    try:
        con.execute("INSERT INTO t VALUES (1)")
    except sqlcipher.DatabaseError as exc:
        return exc
    finally:
        con.close()
    raise AssertionError("no read-only error produced")


def _cannot_open_error(tmp_path: Path) -> Any:
    try:
        _open(tmp_path / "missing-folder" / "x.db", OLD).execute("SELECT 1")
    except sqlcipher.DatabaseError as exc:
        return exc
    raise AssertionError("no open error produced")


def _not_a_database_error(tmp_path: Path) -> Any:
    path = tmp_path / "bad.db"
    path.write_bytes(b"\x01" * 8192)
    try:
        _open(path, OLD).execute("SELECT count(*) FROM sqlite_master")
    except sqlcipher.DatabaseError as exc:
        return exc
    raise AssertionError("no corruption error produced")


def test_real_lock_error_is_busy_not_damaged(tmp_path: Path) -> None:
    exc = _lock_error(tmp_path)
    assert "locked" in str(exc)
    assert describe_database_error(exc) == BUSY_SENTENCE


def test_real_readonly_error_says_check_permissions(tmp_path: Path) -> None:
    exc = _readonly_error(tmp_path)
    assert "readonly" in str(exc)
    assert describe_database_error(exc) == READONLY_SENTENCE


def test_real_cannot_open_error_is_not_damaged(tmp_path: Path) -> None:
    exc = _cannot_open_error(tmp_path)
    assert "unable to open" in str(exc)
    assert describe_database_error(exc) == enc._DB_UNREADABLE_MESSAGE


def test_real_not_a_database_error_says_both_and_tries_other_password_first(
    tmp_path: Path,
) -> None:
    """SQLCipher words a wrong key and a damaged file alike; say both, restore last."""
    exc = _not_a_database_error(tmp_path)
    text = describe_database_error(exc)
    assert text == enc._DB_KEY_OR_DAMAGED_MESSAGE
    assert "other password" in text and "damaged" in text
    assert text.index("other password") < text.lower().index("restore")


def test_malformed_database_still_says_restore() -> None:
    exc = sqlcipher.DatabaseError("database disk image is malformed")
    assert describe_database_error(exc) == enc._DB_DAMAGED_MESSAGE


def test_restore_advice_only_for_corruption(tmp_path: Path) -> None:
    for make in (_lock_error, _readonly_error, _cannot_open_error):
        assert "Restore" not in describe_database_error(make(tmp_path))
    other = sqlcipher.OperationalError("no such table: t")
    assert "Restore" not in describe_database_error(other)
