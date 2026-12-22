# SPDX-FileCopyrightText: 2026 DesignForFailure
# SPDX-License-Identifier: AGPL-3.0-or-later
"""User-safe text for validation failures.

``str()`` of a pydantic ``ValidationError`` names the model class, a docs URL
and the submitted values. Pages show only which fields were rejected.
"""

from __future__ import annotations

from pydantic import ValidationError


def validation_fields(exc: ValidationError) -> str:
    """Return the rejected field names, e.g. ``"wages, filing_status"``."""
    names: list[str] = []
    for err in exc.errors():
        name = ".".join(str(part) for part in err.get("loc", ())) or "(record)"
        if name not in names:
            names.append(name)
    return ", ".join(names[:5])


def public_value_error(exc: ValueError) -> str:
    """Message for a rejected submission.

    Our own validators raise ``ValueError`` with a message written for the
    user; a pydantic ``ValidationError`` (also a ``ValueError``) is reduced to
    its field names.
    """
    if isinstance(exc, ValidationError):
        return f"Invalid value for: {validation_fields(exc)}"
    return str(exc)
