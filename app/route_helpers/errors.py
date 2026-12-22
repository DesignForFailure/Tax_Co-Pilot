# SPDX-FileCopyrightText: 2026 DesignForFailure
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Response for a rejected request; keeps pydantic text off the page."""

from __future__ import annotations

from fastapi import Request
from fastapi.responses import PlainTextResponse

from app.log import get_logger
from app.services.error_text import public_value_error

logger = get_logger(__name__)


def value_error_response(request: Request, exc: ValueError) -> PlainTextResponse:
    """400 with the validator's own message; the full text goes to the log."""
    logger.warning("Request rejected (%s %s): %s", request.method, request.url.path, exc)
    return PlainTextResponse(public_value_error(exc), status_code=400)
