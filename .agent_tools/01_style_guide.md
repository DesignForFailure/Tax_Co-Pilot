<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# 01 Style Guide (Strict)

## Mandatory Header Pattern (Python)
For new Python modules, use this top-of-file order:
1. SPDX license identifier comment.
2. Module docstring.
3. Imports grouped as stdlib, third-party, local.

Example:
```python
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Module purpose and boundaries."""

from __future__ import annotations
```

## Licensing Rule (REUSE)
- Every new file carries the one-line SPDX license tag shown above, in the comment syntax of its file type (`{# ... #}` in Jinja templates, never an HTML comment there). Files that carry only that tag get their copyright from the catch-all annotation in `REUSE.toml`; do not repeat it per file. New files under `app/static/` also carry `SPDX-FileCopyrightText: 2026 Tax_Co-Pilot Contributors`, because the catch-all does not cover that folder.
- Files that cannot hold a comment or are read byte for byte (strict JSON such as `.claude/settings.json`, `LICENSE`, agent instruction files such as `CLAUDE.md`, and rule-pack YAML, whose bytes are checksummed) get a `REUSE.toml` annotation instead of an in-file edit.
- Do not quote the tag inside backticks in prose: the reuse parser reads it as the file's own license expression.
- Check with `uvx reuse lint`; it must end "compliant". CI and pre-commit run the same check.

## Import Rules
- Prefer abstract types from `collections.abc` over `typing` aliases when applicable.
- Keep imports explicit, minimal, and sorted.
- Never wrap imports in `try`/`except` blocks.

## Comment Rules
- Comments must explain **why** a choice exists, not restate **what** code already expresses.
- Remove or update stale comments in the same change where code behavior changes.
- Avoid placeholder comments (`TODO` without owner/date/context).
