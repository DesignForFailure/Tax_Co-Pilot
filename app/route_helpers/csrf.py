# SPDX-License-Identifier: AGPL-3.0-or-later
"""CSRF helpers for double-submit-cookie validation."""

from __future__ import annotations

import secrets
from urllib.parse import urlsplit

from fastapi import Request

from app.log import get_logger

logger = get_logger(__name__)


def get_csrf_token(request: Request) -> str:
    """Return the current CSRF token or mint one."""
    token = request.cookies.get("csrf")
    if not token:
        token = secrets.token_urlsafe(32)
    return token


def _same_origin(request: Request) -> bool:
    """Return False when a browser-supplied Origin/Referer names another origin.

    Cookies are scoped by host, not port, so another local service on a
    different port can set the double-submit cookie. Browsers always send
    Origin on cross-origin POSTs (and Referer when Origin is absent); the
    origin's host:port must match the Host this request arrived on. Clients
    that send neither header (curl, tests) are not affected.
    """
    source = request.headers.get("origin") or request.headers.get("referer")
    if not source:
        return True
    host = request.headers.get("host", "")
    return urlsplit(source).netloc == host


def verify_csrf(request: Request, form_token: str) -> None:
    """Validate the submitted CSRF token."""
    if not _same_origin(request):
        logger.warning("CSRF validation failed: cross-origin request (path=%s)", request.url.path)
        raise ValueError("CSRF validation failed")
    cookie_token = request.cookies.get("csrf")
    # Compare bytes: compare_digest raises TypeError (a 500) on non-ASCII str.
    if not cookie_token or not secrets.compare_digest(
        cookie_token.encode("utf-8"), (form_token or "").encode("utf-8")
    ):
        logger.warning("CSRF validation failed (path=%s)", request.url.path)
        raise ValueError("CSRF validation failed")

