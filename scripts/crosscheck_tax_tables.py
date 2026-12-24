#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Compare the federal packs with every row of the printed IRS tables.

Checks the whole Tax Table (all four columns) and the whole EIC Table,
including the partial rows given in its footnotes, for each tax year. The
IRS PDFs are downloaded on demand and are not committed, so this is not part
of the normal test run. Needs ``pdftotext`` (poppler-utils).

Usage:
    python scripts/crosscheck_tax_tables.py [--dir CACHE_DIR] [year ...]

Without ``--dir`` each run downloads into a fresh private folder and removes it.
A ``--dir`` folder is reused, and refused unless it is a real folder owned by
you that nobody else can write to.

Exit codes:
    0 — every parsed value matches
    1 — a value differs or a table could not be parsed
"""

import argparse
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from decimal import Decimal
from pathlib import Path

# Add project root to path so imports work
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.engine.calculator import CalculationEngine, eic_table_credit  # noqa: E402
from app.engine.rule_loader import EIC_TABLE_PARAMS, RulePack  # noqa: E402
from app.models.domain import (  # noqa: E402
    FilingStatus,
    Taxpayer,
    TaxpayerRole,
    TaxReturnInput,
)

YEARS = (2021, 2022, 2023, 2024, 2025)
# Printed column order of the Tax Table.
COLUMNS = ("single", "mfj", "mfs", "hoh")
NUMBER = re.compile(r"\d{1,3}(,\d{3})*")
FOOTNOTE = re.compile(
    r"at least \$([\d,]+) but less than \$([\d,]+), and you have (no|one|two|three) "
    r"qualifying child(?:ren)?[^.]*?your credit is \$([\d,]+)"
)
CHILD_WORDS = {"no": 0, "one": 1, "two": 2, "three": 3}
# Rows parsed per table. Fewer means the layout changed and rows were missed.
MIN_TAX_ROWS = 2062
MIN_EIC_ROWS = {2021: 1140, 2022: 1176, 2023: 1260, 2024: 1329, 2025: 1366}


ALLOWED_HOST = "www.irs.gov"


def require_irs_url(url: str) -> None:
    """Allow only https URLs on the IRS web host."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.netloc != ALLOWED_HOST:
        raise ValueError(f"Refusing to fetch from outside https://{ALLOWED_HOST}: {url}")


class SameHostRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse a redirect that leaves the IRS host or drops https."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        require_irs_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def check_private_dir(path: Path) -> None:
    """Refuse a cache folder that someone else could have planted files in."""
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode):
        raise ValueError(f"Refusing {path}: it is a symbolic link")
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError(f"Refusing {path}: it is not a folder")
    # Windows has no POSIX owner or permission bits to check.
    if hasattr(os, "getuid"):
        if info.st_uid != os.getuid():
            raise ValueError(f"Refusing {path}: it belongs to another user")
        if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise ValueError(f"Refusing {path}: others can write to it")


def check_cached_file(path: Path) -> None:
    """A file already in the cache must be a plain file, not a link."""
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f"Refusing {path}: it is not a regular file")


def fetch_text(year: int, cache: Path) -> str:
    """Download the year's publication holding both tables and return its text."""
    # 2021-2024 publish the tables separately; 2025 prints them in the instructions.
    name = f"i1040tt--{year}.pdf" if year < 2025 else f"i1040gi--{year}.pdf"
    pdf = cache / name
    text = pdf.with_suffix(".txt")
    check_cached_file(pdf)
    check_cached_file(text)
    if not pdf.exists():
        url = f"https://{ALLOWED_HOST}/pub/irs-prior/{name}"
        require_irs_url(url)
        print(f"downloading {url}")
        request = urllib.request.Request(url, headers={"User-Agent": "tax-table-crosscheck"})
        opener = urllib.request.build_opener(SameHostRedirect)
        with opener.open(request, timeout=120) as response:
            pdf.write_bytes(response.read())
    tool = shutil.which("pdftotext")
    if tool is None:
        raise SystemExit("pdftotext is required (poppler-utils)")
    subprocess.run([tool, "-layout", str(pdf), str(text)], check=True)
    return text.read_text(encoding="utf-8", errors="replace")


def _numbers(line: str) -> list[int | None]:
    return [int(t.replace(",", "")) if NUMBER.fullmatch(t) else None for t in line.split()]


def parse_tax_table(text: str) -> dict[tuple[int, int], list[int]]:
    rows: dict[tuple[int, int], list[int]] = {}
    for page in (p for p in text.split("\f") if "Your tax is" in p):
        for line in page.split("\n"):
            nums = _numbers(line.replace("*", ""))
            i = 0
            while i + 6 <= len(nums):
                g = nums[i : i + 6]
                if (
                    all(x is not None for x in g)
                    and g[1] - g[0] in (5, 10, 25, 50)  # type: ignore[operator]
                    and g[1] <= 100000  # type: ignore[operator]
                    and all(x <= g[1] * 0.4 for x in g[2:])  # type: ignore[operator]
                ):
                    rows[(g[0], g[1])] = g[2:]  # type: ignore[index,assignment]
                    i += 6
                else:
                    i += 1
    # These two rows are printed vertically and do not survive text extraction.
    rows.setdefault((5, 15), [1] * 4)
    rows.setdefault((15, 25), [2] * 4)
    return rows


def parse_eic_table(text: str) -> dict[tuple[int, int], list[int]]:
    """Rows of (single 0-3 children, joint 0-3 children)."""
    rows: dict[tuple[int, int], list[int]] = {}
    for page in (p for p in text.split("\f") if "Your credit is" in p):
        for line in page.split("\n"):
            # A starred cell is a partial row, checked from the footnotes.
            nums = _numbers(line.replace("**", "X").replace("*", "X"))
            i = 0
            while i + 10 <= len(nums):
                g = nums[i : i + 10]
                if (
                    all(x is not None for x in g)
                    and g[1] - g[0] in (49, 50)  # type: ignore[operator]
                    and g[0] % 50 in (0, 1)  # type: ignore[operator]
                ):
                    rows[(g[0], g[1])] = g[2:]  # type: ignore[index,assignment]
                    i += 10
                else:
                    i += 1
    return rows


def parse_eic_footnotes(text: str) -> list[tuple[int, int, int, int]]:
    """(low, high, children, credit) for each partial row described in a footnote."""
    found = []
    flat = re.sub(r"\s+", " ", text)
    for low, high, children, credit in FOOTNOTE.findall(flat):
        found.append(
            (int(low.replace(",", "")), int(high.replace(",", "")),
             CHILD_WORDS[children], int(credit.replace(",", "")))
        )
    return found


def check_tax(pack: RulePack, year: int, rows: dict[tuple[int, int], list[int]]) -> list[str]:
    errors = []
    for column, status in enumerate(COLUMNS):
        inputs = TaxReturnInput(tax_year=year, filing_status=FilingStatus(status))
        for suffix in ("brackets", "ordinary"):
            rule = pack.rules[f"fed.{year}.tax.{suffix}"]
            probe = {**rule, "input": {"ref": "probe"}}
            for (low, high), printed in rows.items():
                for income in (Decimal(low), Decimal(high) - Decimal("0.01")):
                    engine = CalculationEngine(pack, inputs)
                    engine.resolved["probe"] = income
                    engine._eval_bracket_table(probe)
                    got = engine.resolved[rule["id"]]
                    if got != printed[column]:
                        errors.append(
                            f"tax {year} {status} {suffix} {income}: "
                            f"engine {got}, IRS {printed[column]}"
                        )
    return errors


def eic_parameters(pack: RulePack, year: int, joint: bool, children: int) -> dict[str, Decimal]:
    """The pack's eic_table parameters for one column of the EIC Table."""
    rule = next(r for r in pack.rules.values() if r["type"] == "eic_table")
    status = FilingStatus.MFJ if joint else FilingStatus.SINGLE
    people = [Taxpayer(role=TaxpayerRole.PRIMARY)]
    if joint:
        people.append(Taxpayer(role=TaxpayerRole.SPOUSE))
    engine = CalculationEngine(
        pack,
        TaxReturnInput(
            tax_year=year,
            filing_status=status,
            qualifying_children=children,
            taxpayers=people,
        ),
    )
    engine.evaluate()
    return {name: engine.resolved[rule[name]["ref"]] for name in EIC_TABLE_PARAMS}


def credit_for(params: dict[str, Decimal], amount: Decimal) -> Decimal:
    return eic_table_credit(
        amount,
        rate_in=params["phase_in_rate"],
        earned_amount=params["earned_amount"],
        max_credit=params["max_credit"],
        start=params["phase_out_start"],
        rate_out=params["phase_out_rate"],
        base=params["phase_out_base"],
    )


def check_eic(
    pack: RulePack,
    year: int,
    rows: dict[tuple[int, int], list[int]],
    footnotes: list[tuple[int, int, int, int]],
) -> list[str]:
    errors = []
    params = {
        (joint, n): eic_parameters(pack, year, joint, n)
        for joint in (False, True)
        for n in range(4)
    }
    for (low, high), printed in rows.items():
        for column, value in enumerate(printed):
            key = (column >= 4, column % 4)
            got = credit_for(params[key], Decimal(low))
            if got != value:
                errors.append(f"eic {year} {key} {low}-{high}: engine {got}, IRS {value}")
    for low, high, children, value in footnotes:
        # The footnote does not name the column; find the one ending at *high*.
        matches = [
            p for (_, n), p in params.items()
            if n == children
            and abs(p["phase_out_start"] + p["phase_out_base"] / p["phase_out_rate"] - high) <= 1
        ]
        if not matches:
            errors.append(f"eic {year} footnote {low}-{high}: no column ends at {high}")
            continue
        got = credit_for(matches[0], Decimal(low))
        if got != value:
            errors.append(f"eic {year} footnote {low}-{high}: engine {got}, IRS {value}")
        if credit_for(matches[0], Decimal(high)) != 0:
            errors.append(f"eic {year} footnote {high}: engine should give 0")
    return errors


def run(years: list[int], cache: Path) -> int:
    failed = False
    for year in years:
        pack = RulePack.load(Path(f"rule_packs/federal/{year}"))
        text = fetch_text(year, cache)
        tax_rows = parse_tax_table(text)
        eic_rows = parse_eic_table(text)
        footnotes = parse_eic_footnotes(text)
        errors = check_tax(pack, year, tax_rows) + check_eic(pack, year, eic_rows, footnotes)
        if len(tax_rows) < MIN_TAX_ROWS or len(eic_rows) < MIN_EIC_ROWS.get(year, 1):
            errors.append(f"{year}: table only partly parsed")
        print(
            f"{year}: {len(tax_rows)} tax rows x 4, {len(eic_rows)} EIC rows x 8, "
            f"{len(footnotes)} EIC partial rows, {len(errors)} mismatches"
        )
        for error in errors[:20]:
            print(f"  {error}")
        failed = failed or bool(errors)
    return 1 if failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("years", nargs="*", type=int, default=list(YEARS))
    parser.add_argument("--dir", type=Path, default=None, help="where to keep downloads")
    args = parser.parse_args()
    if args.dir is None:
        # mkdtemp creates a new mode 0700 folder; it is removed afterwards.
        with tempfile.TemporaryDirectory(prefix="irs-tax-tables-") as fresh:
            return run(args.years, Path(fresh))
    args.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        check_private_dir(args.dir)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    return run(args.years, args.dir)


if __name__ == "__main__":
    sys.exit(main())
