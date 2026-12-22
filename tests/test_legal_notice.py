# SPDX-FileCopyrightText: 2026 DesignForFailure
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The in-app legal page and docs/NOTICE.md must list the same packages.

The transitive-package table on the legal page is generated from NOTICE.md
(scripts/gen_legal_packages.py); these tests fail if the generated include is
stale or if a package named in NOTICE.md is missing from the rendered page.
"""

import html
import importlib.util
import re
from pathlib import Path
from types import ModuleType

import pytest
from fastapi.testclient import TestClient

from main import app

ROOT = Path(__file__).resolve().parent.parent
NOTICE = (ROOT / "docs" / "NOTICE.md").read_text(encoding="utf-8")


def _generator() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "gen_legal_packages", ROOT / "scripts" / "gen_legal_packages.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def legal_text() -> str:
    resp = TestClient(app, base_url="http://localhost").get("/legal")
    assert resp.status_code == 200
    return html.unescape(resp.text)


def _toc_names() -> list[str]:
    """Package names from NOTICE.md's table of contents (sections 1-11)."""
    names: list[str] = []
    for match in re.finditer(r"^\d+\. \[[^—\]]+— ([^\]]+)\]", NOTICE, re.MULTILINE):
        names.extend(part.strip() for part in match.group(1).split("&"))
    return names


def test_generated_include_is_current() -> None:
    gen = _generator()
    expected = gen.render(gen.parse_transitive_packages(NOTICE))
    assert gen.TARGET.read_text(encoding="utf-8") == expected


def test_notice_has_the_resolved_packages() -> None:
    rows = _generator().parse_transitive_packages(NOTICE)
    names = {name for name, _, _ in rows}
    assert len(rows) == len(names) >= 15
    assert {"jeepney", "opentelemetry-api", "SecretStorage", "typing-inspection"} <= names


def test_legal_page_lists_every_transitive_package(legal_text: str) -> None:
    for name, licence, _ in _generator().parse_transitive_packages(NOTICE):
        row = re.search(
            rf"<td>{re.escape(name)}</td>\s*<td>{re.escape(licence)}</td>", legal_text
        )
        assert row, f"{name} ({licence}) missing from the legal page"


def test_legal_page_names_every_notice_component(legal_text: str) -> None:
    lowered = legal_text.lower()
    names = _toc_names()
    assert len(names) >= 10
    for name in names:
        assert name.lower() in lowered, f"{name} missing from the legal page"
