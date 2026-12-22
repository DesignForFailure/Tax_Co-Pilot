# SPDX-License-Identifier: AGPL-3.0-or-later
"""Database unlock, key rotation, and audit verification routes."""

from __future__ import annotations

import json
import secrets
import urllib.parse
from typing import cast

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from app.config import config as encryption_config
from app.log import get_logger
from app.route_helpers.csrf import get_csrf_token, verify_csrf
from app.route_helpers.db_state import locked_database_response
from app.services.database import (
    DB_PATH,
    get_cached_password,
    get_connection,
    init_db,
    set_cached_password,
    verify_chain,
)
from app.services.encryption import (
    CurrentPasswordRefusedError,
    DatabaseState,
    PasswordAlreadyInUseError,
    PasswordValidationError,
    RotationIndeterminateError,
    describe_database_error,
    detect_encryption_state,
    migrate_to_encrypted,
    rotate_key,
    set_password_in_keyring,
    validate_password,
)

router = APIRouter(tags=["encryption"])

logger = get_logger(__name__)


def _templates(request: Request) -> Jinja2Templates:
    return cast(Jinja2Templates, request.app.state.templates)


def _is_setting_password(db_state: DatabaseState) -> bool:
    """True when /unlock chooses a NEW password instead of opening an encrypted file.

    That is the case when encryption is enabled and the database is either
    missing (bootstrap) or still plaintext (migration).
    """
    return encryption_config.enabled and db_state in (
        DatabaseState.NONE,
        DatabaseState.UNENCRYPTED,
    )


@router.get("/unlock", response_class=HTMLResponse)
def unlock_form(request: Request, error: str | None = None) -> HTMLResponse:
    """Show the password form: unlock an encrypted database or set a new password."""
    csrf = get_csrf_token(request)
    try:
        setting = _is_setting_password(detect_encryption_state(DB_PATH))
    except RuntimeError:
        setting = False  # busy database: show the plain unlock form
    plaintext_db = setting and DB_PATH.exists()
    response = _templates(request).TemplateResponse(
        request,
        "pages/unlock.html",
        {"csrf": csrf, "error": error, "setting": setting, "plaintext_db": plaintext_db},
    )
    response.set_cookie("csrf", csrf, httponly=True, samesite="strict")
    return response


@router.post("/unlock")
def unlock_submit(
    request: Request,
    password: str = Form(""),
    confirm_password: str = Form(""),
    csrf_token: str = Form(""),
) -> RedirectResponse:
    """Handle password unlock submission (or choosing a new password)."""
    verify_csrf(request, csrf_token)

    if not password:
        return RedirectResponse(
            url=f"/unlock?error={urllib.parse.quote_plus('Password is required')}",
            status_code=303,
        )

    try:
        validate_password(password)

        db_state = detect_encryption_state(DB_PATH)
        if db_state == DatabaseState.ENCRYPTED_PYTHON:
            return RedirectResponse(
                url="/unlock?error=Python-layer+encryption+is+unsupported;+use+SQLCipher",
                status_code=303,
            )
        if _is_setting_password(db_state) and not secrets.compare_digest(
            password.encode("utf-8"), confirm_password.encode("utf-8")
        ):
            # A typo here would encrypt the data under a password nobody knows.
            return RedirectResponse(
                url=f"/unlock?error={urllib.parse.quote_plus('Passwords do not match')}",
                status_code=303,
            )
        if db_state == DatabaseState.NONE and encryption_config.enabled:
            # Bootstrap: no database exists yet; this password becomes the
            # encryption password and the database is created encrypted.
            set_cached_password(password)
            set_password_in_keyring(password)
            init_db()
            logger.info("Encrypted database created via unlock bootstrap")
            response = RedirectResponse(url="/dashboard", status_code=303)
            response.set_cookie(
                "csrf", secrets.token_urlsafe(32), httponly=True, samesite="strict"
            )
            return response
        if db_state == DatabaseState.UNENCRYPTED and encryption_config.enabled:
            # Existing plaintext database: migrate it to encrypted in place.
            migrate_to_encrypted(
                DB_PATH,
                password,
                provider_type=encryption_config.provider,
                kdf_iterations=encryption_config.key_derivation_iterations,
            )
            set_cached_password(password)
            set_password_in_keyring(password)
            init_db()
            logger.info("Plaintext database migrated to encrypted via unlock")
            response = RedirectResponse(url="/dashboard", status_code=303)
            response.set_cookie(
                "csrf", secrets.token_urlsafe(32), httponly=True, samesite="strict"
            )
            return response
        if db_state != DatabaseState.ENCRYPTED_SQLCIPHER:
            return RedirectResponse(
                url="/unlock?error=Database+is+not+encrypted",
                status_code=303,
            )

        conn = get_connection(password=password)
        conn.execute("SELECT count(*) FROM sqlite_master")
        conn.close()

        set_cached_password(password)
        set_password_in_keyring(password)
        init_db()

        logger.info("Database unlock succeeded")
        response = RedirectResponse(url="/dashboard", status_code=303)
        response.set_cookie("csrf", secrets.token_urlsafe(32), httponly=True, samesite="strict")
        return response
    except PasswordValidationError as exc:
        logger.warning("Database unlock rejected: %s", exc)
        return RedirectResponse(
            url=f"/unlock?error={urllib.parse.quote_plus(str(exc)[:100])}",
            status_code=303,
        )
    except Exception as exc:
        # The page gets a fixed sentence for the failure class; the detail
        # (which may name the database path) goes to the log only.
        if isinstance(exc, ValueError):
            logger.warning("Database unlock failed: incorrect password or corrupted database")
        else:
            logger.exception("Database unlock failed (%s)", type(exc).__name__)
        return RedirectResponse(
            url=f"/unlock?error={urllib.parse.quote_plus(describe_database_error(exc))}",
            status_code=303,
        )


@router.get("/rotate-key", response_class=HTMLResponse)
def rotate_key_form(
    request: Request,
    error: str | None = None,
    success: str | None = None,
) -> Response:
    """Show the key-rotation form."""
    csrf = get_csrf_token(request)
    response = _templates(request).TemplateResponse(
        request,
        "pages/rotate_key.html",
        {"csrf": csrf, "error": error, "success": success},
    )
    response.set_cookie("csrf", csrf, httponly=True, samesite="strict")
    return response


@router.post("/rotate-key")
async def rotate_key_submit(request: Request) -> RedirectResponse:
    """Handle key rotation."""
    fd = await request.form()
    verify_csrf(request, str(fd.get("csrf_token", "")))

    current_password = str(fd.get("current_password", ""))
    new_password = str(fd.get("new_password", ""))
    confirm = str(fd.get("confirm_new_password", ""))

    if not current_password or not new_password:
        return RedirectResponse(
            url=f"/rotate-key?error={urllib.parse.quote_plus('All fields are required')}",
            status_code=303,
        )
    if new_password != confirm:
        return RedirectResponse(
            url=f"/rotate-key?error={urllib.parse.quote_plus('New passwords do not match')}",
            status_code=303,
        )
    # Compare bytes: compare_digest raises TypeError on non-ASCII str, which
    # would turn a legitimately non-ASCII password into a 500.
    if not secrets.compare_digest(
        current_password.encode("utf-8"), (get_cached_password() or "").encode("utf-8")
    ):
        return RedirectResponse(
            url=f"/rotate-key?error={urllib.parse.quote_plus('Current password is incorrect')}",
            status_code=303,
        )
    if secrets.compare_digest(current_password.encode("utf-8"), new_password.encode("utf-8")):
        return RedirectResponse(
            url=f"/rotate-key?error={urllib.parse.quote_plus('New password must differ from current password')}",
            status_code=303,
        )

    try:
        validate_password(new_password)
        rotate_key(current_password, new_password)
        set_cached_password(new_password)
        set_password_in_keyring(new_password)
        return RedirectResponse(
            url=f"/rotate-key?success={urllib.parse.quote_plus('Key rotated successfully')}",
            status_code=303,
        )
    except PasswordValidationError as exc:
        logger.warning("Key rotation rejected: %s", exc)
        return RedirectResponse(
            url=f"/rotate-key?error={urllib.parse.quote_plus(str(exc))}",
            status_code=303,
        )
    except (PasswordAlreadyInUseError, CurrentPasswordRefusedError) as exc:
        # The saved key is refused before any rekey: nothing changed and nothing
        # is stored; only an unlock with a password that opens the file stores it.
        logger.warning("Key rotation refused: the current password does not open the database")
        return RedirectResponse(
            url=f"/rotate-key?error={urllib.parse.quote_plus(describe_database_error(exc))}",
            status_code=303,
        )
    except RotationIndeterminateError as exc:
        # Neither key was proven: keep the cached and saved password as they are.
        logger.critical("Key rotation outcome unproven; stored password left unchanged")
        return RedirectResponse(
            url=f"/rotate-key?error={urllib.parse.quote_plus(describe_database_error(exc))}",
            status_code=303,
        )
    except Exception as exc:
        logger.exception("Key rotation request failed")
        return RedirectResponse(
            url=f"/rotate-key?error={urllib.parse.quote_plus(describe_database_error(exc))}",
            status_code=303,
        )


@router.get("/audit/verify")
def audit_verify() -> Response:
    """Walk the hash chain and report integrity status."""
    locked_response = locked_database_response()
    if locked_response is not None:
        return locked_response

    errors = verify_chain()
    return Response(
        content=json.dumps({"status": "ok" if not errors else "integrity_errors", "errors": errors}, indent=2),
        media_type="application/json",
    )

