#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Generate the in-app legal page's transitive-package table from docs/NOTICE.md.

docs/NOTICE.md (section 12) is the single source of truth for the resolved
runtime packages that are not direct dependencies. This script renders that
table into ``app/templates/pages/_legal_transitive.html``, which
``legal.html`` includes, so the two cannot drift apart.

Usage:
    python scripts/gen_legal_packages.py          # rewrite the include
    python scripts/gen_legal_packages.py --check  # exit 1 if it is stale
"""

from __future__ import annotations

import argparse
import html
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NOTICE = ROOT / "docs" / "NOTICE.md"
TARGET = ROOT / "app" / "templates" / "pages" / "_legal_transitive.html"

# Built in two pieces so REUSE does not read this string as this file's own tag.
_SPDX_TAG = "SPDX-License-" + "Identifier: AGPL-3.0-or-later"
_HEADING = "## 12. Transitive Dependencies"


def parse_transitive_packages(notice_text: str) -> list[tuple[str, str, str]]:
    """Return (package, license, copyright/source) rows from NOTICE section 12."""
    _, found, rest = notice_text.partition(_HEADING)
    if not found:
        raise ValueError("docs/NOTICE.md has no 'Transitive Dependencies' section")
    section = rest.split("\n## ", 1)[0]
    rows: list[tuple[str, str, str]] = []
    for line in section.splitlines():
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) != 3 or cells[0] == "Package" or set(cells[0]) <= {"-"}:
            continue
        rows.append((cells[0], cells[1], cells[2]))
    if not rows:
        raise ValueError("docs/NOTICE.md section 12 has no package table")
    return rows


def render(rows: list[tuple[str, str, str]]) -> str:
    """Render the rows as the table-body fragment included by legal.html."""
    out = [
        "{# " + _SPDX_TAG + " #}",
        "{# Generated from docs/NOTICE.md by scripts/gen_legal_packages.py; do not edit. #}",
    ]
    for name, licence, notice in rows:
        out.append("<tr>")
        out.append(f"    <td>{html.escape(name)}</td>")
        out.append(f"    <td>{html.escape(licence)}</td>")
        out.append(f"    <td>{html.escape(notice)}</td>")
        out.append("</tr>")
    return "\n".join(out) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if the include is stale")
    args = parser.parse_args()
    expected = render(parse_transitive_packages(NOTICE.read_text(encoding="utf-8")))
    if args.check:
        current = TARGET.read_text(encoding="utf-8") if TARGET.exists() else ""
        if current != expected:
            print(f"{TARGET.relative_to(ROOT)} is stale; run scripts/gen_legal_packages.py")
            return 1
        return 0
    TARGET.write_text(expected, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
