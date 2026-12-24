# SPDX-License-Identifier: AGPL-3.0-or-later
"""The table cross-check script only trusts private folders and irs.gov."""

import importlib.util
import os
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "crosscheck_tax_tables", Path("scripts/crosscheck_tax_tables.py")
)
assert _SPEC is not None and _SPEC.loader is not None
_SCRIPT = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_SCRIPT)
check_cached_file = _SCRIPT.check_cached_file
check_private_dir = _SCRIPT.check_private_dir
require_irs_url = _SCRIPT.require_irs_url

posix_only = pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX permissions")


@posix_only
def test_cache_folder_must_be_private(tmp_path: Path) -> None:
    own = tmp_path / "own"
    own.mkdir(mode=0o700)
    check_private_dir(own)

    link = tmp_path / "link"
    link.symlink_to(own)
    with pytest.raises(ValueError, match="symbolic link"):
        check_private_dir(link)

    own.chmod(0o777)
    with pytest.raises(ValueError, match="others can write"):
        check_private_dir(own)


@posix_only
def test_cached_file_must_not_be_a_link(tmp_path: Path) -> None:
    link = tmp_path / "i1040tt--2021.pdf"
    link.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(ValueError, match="regular file"):
        check_cached_file(link)


@pytest.mark.parametrize(
    "url",
    [
        "http://www.irs.gov/pub/irs-prior/a.pdf",
        "https://example.com/a.pdf",
        "https://www.irs.gov.example.com/a.pdf",
        "https://www.irs.gov@example.com/a.pdf",
    ],
)
def test_only_https_irs_urls_are_fetched(url: str) -> None:
    with pytest.raises(ValueError, match="Refusing"):
        require_irs_url(url)
    require_irs_url("https://www.irs.gov/pub/irs-prior/a.pdf")
