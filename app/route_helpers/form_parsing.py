# SPDX-License-Identifier: AGPL-3.0-or-later
"""Form parsing helpers shared by route and rule-editor handlers."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

from starlette.datastructures import FormData

from app.models.domain import (
    AdjustmentsData,
    EducationExpenseData,
    FilingStatus,
    Form1099BData,
    Form1099DIVData,
    Form1099INTData,
    Form1099NECData,
    ItemizedDeductionData,
    ResidencyStatus,
    StudentStatus,
    Taxpayer,
    TaxpayerRole,
    TaxReturnInput,
    TinType,
    W2Data,
)

MAX_TEXT = 200
# Rule descriptions and formula expressions in the shipped packs run past
# MAX_TEXT (up to 451 and 235 characters). The rule editor must be able to
# save back what it loaded, with room left to add to it.
MAX_RULE_TEXT = 1000
MAX_FIELD_NAME = 128
MAX_INDEXED_ENTRIES = 50
MAX_IMPORT_BYTES = 10 * 1024 * 1024
MAX_RESTORE_BYTES = 100 * 1024 * 1024
MAX_IMPORT_ENTRIES = 1000
MAX_NOTES = 2000
IDX_RE = re.compile(r"^(\w+?)_(\d+)_(\w+)$")


def parse_money(
    raw: str,
    *,
    default: str = "0",
    allow_negative: bool = False,
    max_abs: Decimal = Decimal("1000000000"),
    max_decimals: int = 2,
) -> Decimal:
    """Parse a user-entered currency value to Decimal."""
    value = (raw or "").strip()
    if not value:
        value = default

    value = value.lstrip("$").strip()
    value = value.replace(",", "")
    value = value.replace("\u2212", "-").replace("\u2013", "-").replace("\u2014", "-")

    if "e" in value.lower() or value.startswith("+"):
        raise ValueError(f"Invalid money value: {raw!r}")

    try:
        amount = Decimal(value)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid money value: {raw!r}") from exc

    if not amount.is_finite():
        raise ValueError("Money value must be finite")

    if not allow_negative and amount < 0:
        raise ValueError("Money value must be non-negative")

    if abs(amount) > max_abs:
        raise ValueError("Money value is too large")

    exponent = amount.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -max_decimals:
        raise ValueError(f"Money value has more than {max_decimals} decimal places")

    quant = Decimal("1") if max_decimals == 0 else (Decimal(10) ** (-max_decimals))
    return amount.quantize(quant)


def sanitize_filename(raw: str) -> str:
    """Strip non-alphanumeric characters for safe Content-Disposition usage."""
    return re.sub(r"[^a-zA-Z0-9_-]", "", raw)


def form_str(
    fd: Mapping[str, object], key: str, default: str = "", *, max_len: int = MAX_TEXT
) -> str:
    """Extract a trimmed string from form data bounded to ``max_len``."""
    raw = str(fd.get(key, default) or default).strip()
    if len(raw) > max_len:
        raise ValueError(f"{key} exceeds {max_len} characters")
    return raw


def posted_form_values(fd: FormData) -> dict[str, str]:
    """Return the posted text fields so a re-rendered form can show them again.

    The CSRF token is left out: the page gets a fresh one and the old one
    must not be readable from the markup. A value longer than MAX_TEXT is
    left out too: it was refused for its length and no field takes more, so
    echoing it would only let one request inflate the page.
    """
    posted: dict[str, str] = {}
    for key, value in fd.multi_items():
        if key == "csrf_token" or not isinstance(value, str):
            continue
        if len(key) <= MAX_FIELD_NAME and len(value) <= MAX_TEXT:
            posted[key] = value
    return posted


def form_money(fd: Mapping[str, object], key: str, default: str = "0") -> Decimal:
    """Extract and parse a money field from a form mapping."""
    return parse_money(str(fd.get(key, default) or default), allow_negative=False)


def parse_rule_form(fd: FormData) -> dict[str, Any]:
    """Parse the rule editor form into a rule dictionary."""
    rule_id = form_str(fd, "rule_id")
    rule_type = form_str(fd, "rule_type")
    description = form_str(fd, "description", max_len=MAX_RULE_TEXT)
    form_line = form_str(fd, "form_line")

    rule: dict[str, Any] = {
        "id": rule_id,
        "type": rule_type,
        "description": description,
    }
    if form_line:
        rule["form_line"] = form_line

    if rule_type == "sum":
        item_re = re.compile(r"^sum_item_(\d+)$")
        item_indices: set[int] = set()
        for key in fd:
            item_match = item_re.fullmatch(key)
            if item_match:
                if int(item_match.group(1)) >= MAX_INDEXED_ENTRIES:
                    # Raising beats silently dropping rows: a dropped item
                    # would save a sum that quietly omits income.
                    raise ValueError(f"Too many sum items (max {MAX_INDEXED_ENTRIES})")
                item_indices.add(int(item_match.group(1)))
        item_refs: list[str] = []
        for idx in sorted(item_indices):
            item_value = str(fd.get(f"sum_item_{idx}", "") or "").strip()
            if item_value:
                item_refs.append(item_value)
        if item_refs:
            # One item keeps the single-ref shape shipped packs use for
            # collections; several become the list-of-refs shape.
            items: Any = (
                {"ref": item_refs[0]}
                if len(item_refs) == 1
                else [{"ref": ref} for ref in item_refs]
            )
        else:
            # Single-field fallback for older forms and clients.
            items = {"ref": form_str(fd, "sum_items_ref")}
        rule["inputs"] = {"items": items}

    elif rule_type == "formula":
        rule["expression"] = form_str(fd, "expression", max_len=MAX_RULE_TEXT)
        inputs: dict[str, Any] = {}
        idx = 0
        while True:
            name = str(fd.get(f"input_name_{idx}", "") or "").strip()
            if not name:
                break
            input_type = str(fd.get(f"input_type_{idx}", "ref") or "ref").strip()
            input_value = str(fd.get(f"input_value_{idx}", "") or "").strip()
            if input_type == "literal":
                inputs[name] = {"literal": input_value}
            else:
                inputs[name] = {"ref": input_value}
            idx += 1
        rule["inputs"] = inputs

    elif rule_type == "lookup":
        rule["table"] = form_str(fd, "lookup_table")
        rule["key"] = {"ref": form_str(fd, "lookup_key_ref")}

    elif rule_type == "bracket_table":
        rule["input"] = {"ref": form_str(fd, "bracket_input_ref")}
        rule["key"] = {"ref": form_str(fd, "bracket_key_ref")}
        tables: dict[str, list[dict[str, str | None]]] = {}
        for status in ("single", "mfj", "mfs", "hoh", "qss"):
            # Removing a middle row in the editor leaves a gap in the row
            # indices; scanning submitted keys (instead of counting up and
            # stopping at the first gap) keeps the brackets after the gap.
            row_indices: set[int] = set()
            key_re = re.compile(rf"^bracket_{status}_(\d+)_lower$")
            for key in fd:
                match = key_re.fullmatch(key)
                if match and int(match.group(1)) < MAX_INDEXED_ENTRIES:
                    row_indices.add(int(match.group(1)))
            brackets: list[dict[str, str | None]] = []
            for row in sorted(row_indices):
                lower = str(fd.get(f"bracket_{status}_{row}_lower", "") or "").strip()
                if not lower:
                    continue
                upper = str(fd.get(f"bracket_{status}_{row}_upper", "") or "").strip() or None
                rate = str(fd.get(f"bracket_{status}_{row}_rate", "") or "").strip()
                brackets.append({"lower": lower, "upper": upper, "rate": rate})
            if brackets:
                tables[status] = brackets
        if tables:
            rule["tables"] = tables

    elif rule_type == "matrix_lookup":
        rule["keys"] = [
            {"ref": form_str(fd, "matrix_key_0")},
            {"ref": form_str(fd, "matrix_key_1")},
        ]
        # Like the bracket rows: scan submitted indices rather than counting
        # up, so deleting a middle row/column in the editor keeps the rest.
        # Out-of-range indices raise instead of being dropped — a silently
        # truncated table would save a corrupted matrix.
        col_re = re.compile(r"^matrix_col_(\d+)$")
        col_indices: set[int] = set()
        for key in fd:
            col_match = col_re.fullmatch(key)
            if col_match:
                if int(col_match.group(1)) >= MAX_INDEXED_ENTRIES:
                    raise ValueError(f"Too many matrix columns (max {MAX_INDEXED_ENTRIES})")
                col_indices.add(int(col_match.group(1)))
        columns: list[tuple[int, str]] = []
        for col in sorted(col_indices):
            col_name = str(fd.get(f"matrix_col_{col}", "") or "").strip()
            if col_name:
                columns.append((col, col_name))

        row_re = re.compile(r"^matrix_row_(\d+)_key$")
        matrix_row_indices: set[int] = set()
        for key in fd:
            row_match = row_re.fullmatch(key)
            if row_match:
                if int(row_match.group(1)) >= MAX_INDEXED_ENTRIES:
                    raise ValueError(f"Too many matrix rows (max {MAX_INDEXED_ENTRIES})")
                matrix_row_indices.add(int(row_match.group(1)))

        table: dict[str, dict[str, str]] = {}
        for row in sorted(matrix_row_indices):
            row_key = str(fd.get(f"matrix_row_{row}_key", "") or "").strip()
            if not row_key:
                continue
            cells: dict[str, str] = {}
            for col, col_name in columns:
                cell = str(fd.get(f"matrix_cell_{row}_{col}", "") or "").strip()
                if cell:
                    cells[col_name] = cell
            if cells:
                table[row_key] = cells
        rule["table"] = table

    return rule


def _ref_string(spec: Any) -> str | None:
    """The ref path of a bare-string or {ref: ...} value spec, else None.

    An empty {ref: ""} is kept (it is what an unfilled editor field
    submits, and error re-renders must echo it back); a blank bare
    string is not a ref.
    """
    if isinstance(spec, str) and spec.strip():
        return spec.strip()
    if isinstance(spec, dict) and isinstance(spec.get("ref"), str):
        return str(spec["ref"])
    return None


def sum_items_from_rule(rule: Mapping[str, Any]) -> list[str] | None:
    """Item refs of a sum rule as the editor's row list.

    Returns None when the items cannot round-trip through ref-only rows
    (literal or numeric items) so the template falls back to a
    "use YAML export/import" notice instead of mangling them on save.
    """
    inputs = rule.get("inputs")
    items = inputs.get("items") if isinstance(inputs, dict) else None
    if items is None:
        return None
    specs = items if isinstance(items, list) else [items]
    if len(specs) > MAX_INDEXED_ENTRIES:
        return None
    refs: list[str] = []
    for spec in specs:
        ref = _ref_string(spec)
        if ref is None:
            return None
        refs.append(ref)
    return refs


def matrix_view_from_rule(rule: Mapping[str, Any]) -> dict[str, Any] | None:
    """Project a two-key matrix_lookup rule into the grid the editor renders.

    Returns None when the rule cannot round-trip through the grid (more
    than two keys, a non-mapping table, or more rows/columns than the
    form parser accepts) so the template can fall back to a "use YAML
    export/import" notice instead of mangling it on save.
    """
    keys = rule.get("keys")
    if not isinstance(keys, list) or len(keys) != 2:
        return None
    key_refs: list[str] = []
    for spec in keys:
        ref = _ref_string(spec)
        if ref is None:
            return None
        key_refs.append(ref)
    raw_table = rule.get("table")
    if not isinstance(raw_table, dict) or len(raw_table) > MAX_INDEXED_ENTRIES:
        return None
    columns: list[str] = []
    for row_value in raw_table.values():
        if not isinstance(row_value, dict):
            return None
        for col in row_value:
            if str(col) not in columns:
                columns.append(str(col))
    if len(columns) > MAX_INDEXED_ENTRIES:
        return None
    rows = [
        {
            "key": str(row_key),
            "cells": [str(row_value.get(col, "")) for col in columns],
        }
        for row_key, row_value in raw_table.items()
    ]
    return {"key_refs": key_refs, "columns": columns, "rows": rows}


CONSTANT_STATUSES = ("single", "mfj", "mfs", "hoh", "qss")


def parse_constant_form(fd: FormData) -> tuple[str, dict[str, Any]]:
    """Parse the constants editor form into a (name, value) pair.

    One unnamed row saves the flat filing-status shape
    (``name: {single: ..., ...}``); named rows save the two-level shape
    (``name: {group: {single: ..., ...}, ...}``) — the only two constant
    shapes the shipped packs use.
    """
    name = form_str(fd, "constant_name")

    row_re = re.compile(r"^const_group_(\d+)_name$")
    row_indices: set[int] = set()
    for key in fd:
        match = row_re.fullmatch(key)
        if match:
            if int(match.group(1)) >= MAX_INDEXED_ENTRIES:
                raise ValueError(f"Too many rows (max {MAX_INDEXED_ENTRIES})")
            row_indices.add(int(match.group(1)))

    groups: list[tuple[str, dict[str, str]]] = []
    for idx in sorted(row_indices):
        group_name = str(fd.get(f"const_group_{idx}_name", "") or "").strip()
        cells: dict[str, str] = {}
        for status in CONSTANT_STATUSES:
            cell_value = str(fd.get(f"const_group_{idx}_{status}", "") or "").strip()
            if cell_value:
                cells[status] = cell_value
        if not cells and not group_name:
            continue
        # A partially filled row would silently break returns filed under
        # the missing status at calculation time; demand all five up front.
        if len(cells) != len(CONSTANT_STATUSES):
            raise ValueError(
                "Fill in all five filing-status values for each row "
                "(repeat a value when it does not vary by status)"
            )
        groups.append((group_name, cells))

    if not groups:
        raise ValueError("Enter at least one row of values")
    if len(groups) == 1 and not groups[0][0]:
        return name, dict(groups[0][1])
    if any(not group_name for group_name, _ in groups):
        raise ValueError("Every row needs a group name when saving multiple rows")
    value: dict[str, Any] = {}
    for group_name, cells in groups:
        if group_name in value:
            raise ValueError(f"Duplicate group name: {group_name!r}")
        value[group_name] = cells
    return name, value


def _constant_cells_view(cells: Mapping[Any, Any]) -> dict[str, str] | None:
    """Filing-status cells for one editor row; None if not representable."""
    view: dict[str, str] = {}
    for key, cell in cells.items():
        if not isinstance(key, str) or key not in CONSTANT_STATUSES or isinstance(cell, dict):
            return None
        view[key] = str(cell)
    return view


def constant_view_groups(value: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    """Rows for the constants editor form (the inverse of parse_constant_form).

    A flat constant renders as one unnamed row; a grouped constant as one
    named row per sub-table. Returns None when the constant cannot
    round-trip through the filing-status grid (keys outside the five
    statuses, mixed flat/nested values, or too many groups) — saving such
    a shape through the form would silently destroy it.
    """
    if not value:
        return []
    if len(value) > MAX_INDEXED_ENTRIES:
        return None
    children_are_mappings = [isinstance(child, dict) for child in value.values()]
    if all(children_are_mappings):
        groups: list[dict[str, Any]] = []
        for group, cells in value.items():
            cells_view = _constant_cells_view(cells)
            if cells_view is None:
                return None
            groups.append({"name": str(group), "cells": cells_view})
        return groups
    if any(children_are_mappings):
        return None
    cells_view = _constant_cells_view(value)
    if cells_view is None:
        return None
    return [{"name": "", "cells": cells_view}]


def constant_groups_from_form(fd: FormData) -> list[dict[str, Any]]:
    """Lenient echo of submitted constant rows for error re-renders.

    No validation — a rejected save must hand the user back exactly what
    they typed instead of a blanked or disk-reverted grid.
    """
    row_re = re.compile(r"^const_group_(\d+)_name$")
    row_indices: set[int] = set()
    for key in fd:
        match = row_re.fullmatch(key)
        if match and int(match.group(1)) < MAX_INDEXED_ENTRIES:
            row_indices.add(int(match.group(1)))
    groups: list[dict[str, Any]] = []
    for idx in sorted(row_indices):
        name = str(fd.get(f"const_group_{idx}_name", "") or "").strip()
        cells = {
            status: str(fd.get(f"const_group_{idx}_{status}", "") or "").strip()
            for status in CONSTANT_STATUSES
        }
        if name or any(cells.values()):
            groups.append({"name": name, "cells": cells})
    return groups


def collect_indices(fd: FormData, prefix: str) -> list[int]:
    """Find integer indices for keys matching ``{prefix}_{N}_*``."""
    indices: set[int] = set()
    prefix_under = prefix + "_"
    for key in fd:
        # Bound the length before the regex runs: IDX_RE's lazy prefix group
        # can backtrack superlinearly, and form-field *names* are attacker-
        # controlled and otherwise unbounded (MAX_TEXT only caps values).
        if key.startswith(prefix_under) and len(key) <= MAX_FIELD_NAME:
            match = IDX_RE.fullmatch(key)
            if match and match.group(1) == prefix:
                idx = int(match.group(2))
                if idx < MAX_INDEXED_ENTRIES:
                    indices.add(idx)
    return sorted(indices)


def parse_w2s(fd: FormData, prefix: str) -> list[W2Data]:
    """Parse W-2 rows from indexed form fields."""
    w2s: list[W2Data] = []
    for idx in collect_indices(fd, prefix):
        base = f"{prefix}_{idx}"
        wages = form_money(fd, f"{base}_wages")
        withheld = form_money(fd, f"{base}_federal_withheld")
        employer = form_str(fd, f"{base}_employer")
        state = form_str(fd, f"{base}_state").upper()
        state_wages = form_money(fd, f"{base}_state_wages")
        state_withheld = form_money(fd, f"{base}_state_withheld")
        medicare_wages = form_money(fd, f"{base}_medicare_wages")
        medicare_withheld = form_money(fd, f"{base}_medicare_withheld")
        ss_wages = _optional_money(fd, f"{base}_ss_wages")
        ss_tips = _optional_money(fd, f"{base}_ss_tips")
        ss_withheld = _optional_money(fd, f"{base}_ss_withheld")
        if (
            wages == 0
            and withheld == 0
            and state_wages == 0
            and state_withheld == 0
            and medicare_wages == 0
            and medicare_withheld == 0
            and not ss_wages
            and not ss_tips
            and not ss_withheld
            and not employer
            and not state
        ):
            continue
        w2s.append(
            W2Data(
                employer_name=employer,
                wages=wages,
                federal_withheld=withheld,
                medicare_wages=medicare_wages,
                medicare_tax=medicare_withheld,
                social_security_wages=ss_wages,
                tips=ss_tips,
                social_security_tax=ss_withheld,
                state=state,
                state_wages=state_wages,
                state_withheld=state_withheld,
            )
        )
    return w2s


def parse_1099ints(fd: FormData, prefix: str) -> list[Form1099INTData]:
    """Parse 1099-INT rows from indexed form fields."""
    items: list[Form1099INTData] = []
    for idx in collect_indices(fd, prefix):
        base = f"{prefix}_{idx}"
        interest = form_money(fd, f"{base}_interest")
        payer = form_str(fd, f"{base}_payer")
        federal_withheld = form_money(fd, f"{base}_federal_withheld")
        if interest == 0 and federal_withheld == 0 and not payer:
            continue
        items.append(
            Form1099INTData(
                payer_name=payer,
                interest_income=interest,
                federal_withheld=federal_withheld,
            )
        )
    return items


def parse_1099divs(fd: FormData, prefix: str) -> list[Form1099DIVData]:
    """Parse 1099-DIV rows from indexed form fields."""
    items: list[Form1099DIVData] = []
    for idx in collect_indices(fd, prefix):
        base = f"{prefix}_{idx}"
        ordinary = form_money(fd, f"{base}_ordinary")
        qualified = form_money(fd, f"{base}_qualified")
        federal_withheld = form_money(fd, f"{base}_federal_withheld")
        payer = form_str(fd, f"{base}_payer")
        if ordinary == 0 and qualified == 0 and federal_withheld == 0 and not payer:
            continue
        items.append(
            Form1099DIVData(
                payer_name=payer,
                ordinary_dividends=ordinary,
                qualified_dividends=qualified,
                federal_withheld=federal_withheld,
            )
        )
    return items


def parse_1099bs(fd: FormData, prefix: str) -> list[Form1099BData]:
    """Parse 1099-B rows from indexed form fields."""
    items: list[Form1099BData] = []
    for idx in collect_indices(fd, prefix):
        base = f"{prefix}_{idx}"
        proceeds = form_money(fd, f"{base}_proceeds")
        cost_basis = form_money(fd, f"{base}_basis")
        federal_withheld = form_money(fd, f"{base}_federal_withheld")
        description = form_str(fd, f"{base}_desc")
        if proceeds == 0 and cost_basis == 0 and federal_withheld == 0 and not description:
            continue
        items.append(
            Form1099BData(
                description=description or "Capital gain",
                proceeds=proceeds,
                cost_basis=cost_basis,
                is_long_term=str(fd.get(f"{base}_long_term", "")) == "1",
                federal_withheld=federal_withheld,
            )
        )
    return items


def parse_1099necs(fd: FormData, prefix: str) -> list[Form1099NECData]:
    """Parse 1099-NEC rows from indexed form fields."""
    items: list[Form1099NECData] = []
    for idx in collect_indices(fd, prefix):
        base = f"{prefix}_{idx}"
        compensation = form_money(fd, f"{base}_compensation")
        payer = form_str(fd, f"{base}_payer")
        federal_withheld = form_money(fd, f"{base}_federal_withheld")
        if compensation == 0 and federal_withheld == 0 and not payer:
            continue
        items.append(
            Form1099NECData(
                payer_name=payer,
                nonemployee_compensation=compensation,
                federal_withheld=federal_withheld,
            )
        )
    return items


def parse_education_students(fd: FormData) -> list[EducationExpenseData]:
    """Parse per-student AOTC expense rows from indexed form fields."""
    items: list[EducationExpenseData] = []
    for idx in collect_indices(fd, "edu"):
        base = f"edu_{idx}"
        expenses = form_money(fd, f"{base}_expenses")
        student = form_str(fd, f"{base}_student")
        if expenses == 0 and not student:
            continue
        items.append(
            EducationExpenseData(student_name=student, qualified_expenses=expenses)
        )
    return items


def _form_count(fd: FormData, key: str, label: str) -> int:
    """A whole number of 0 or more (capped at 20); blank means 0."""
    raw = str(fd.get(key, "") or "").strip()
    if not raw:
        return 0
    if not raw.isdigit():
        raise ValueError(f"{label} must be a whole number of 0 or more")
    return min(int(raw), 20)


def _optional_money(fd: FormData, key: str) -> Decimal | None:
    """None when left blank, so "not stated" stays distinct from zero."""
    return form_money(fd, key) if str(fd.get(key, "") or "").strip() else None


def _yes_no(fd: FormData, key: str) -> bool | None:
    """None when the select is left on 'Not answered'."""
    return {"yes": True, "no": False}.get(str(fd.get(key, "") or ""))


def _situation_fields(fd: FormData, prefix: str) -> dict[str, Any]:
    """Per-person fields that change which federal limits apply."""
    age = str(fd.get(f"{prefix}_age", "") or "").strip()
    if age and not (age.isdigit() and int(age) <= 130):
        raise ValueError("Age at year end must be a whole number from 0 to 130")
    plan = str(fd.get(f"{prefix}_plan", "") or "")
    student = str(fd.get(f"{prefix}_student", "") or "")
    return {
        "age_at_year_end": int(age) if age else None,
        "student_status": StudentStatus(student) if student else None,
        "is_active_duty_military": str(fd.get(f"{prefix}_active", "")) == "1",
        "covered_by_retirement_plan": {"yes": True, "no": False}.get(plan),
        "retirement_savings_contributions": form_money(fd, f"{prefix}_savings"),
        "qualified_tips": form_money(fd, f"{prefix}_tips"),
        "qualified_overtime": form_money(fd, f"{prefix}_overtime"),
        "tin_type": TinType(str(fd.get(f"{prefix}_tin", "") or "ssn")),
        "domicile_state": form_str(fd, f"{prefix}_domicile").upper(),
        "residency_status": ResidencyStatus(
            str(fd.get(f"{prefix}_residency", "") or "citizen_or_resident")
        ),
    }


def parse_taxpayer(fd: FormData, prefix: str, role: TaxpayerRole) -> Taxpayer:
    """Build a taxpayer from indexed form fields under the given prefix."""
    first_name = form_str(fd, f"{prefix}_first")
    last_name = form_str(fd, f"{prefix}_last")

    if role == TaxpayerRole.PRIMARY:
        if not first_name:
            raise ValueError("first name is required")
        if not last_name:
            raise ValueError("last name is required")

    raw_months = str(fd.get(f"{prefix}_combat_months", "0") or "0").strip()
    if not raw_months:
        combat_months = 0
    elif raw_months.isdigit() and int(raw_months) <= 12:
        combat_months = int(raw_months)
    else:
        # Part-months count as full months (IRC 112), so only 0-12 make sense.
        raise ValueError("Combat zone months must be a whole number from 0 to 12")

    return Taxpayer(
        role=role,
        first_name=first_name,
        last_name=last_name,
        w2s=parse_w2s(fd, f"{prefix}_w2"),
        form_1099_ints=parse_1099ints(fd, f"{prefix}_1099int"),
        form_1099_divs=parse_1099divs(fd, f"{prefix}_1099div"),
        form_1099_bs=parse_1099bs(fd, f"{prefix}_1099b"),
        form_1099_necs=parse_1099necs(fd, f"{prefix}_1099nec"),
        is_65_or_older=str(fd.get(f"{prefix}_65", "")) == "1",
        is_blind=str(fd.get(f"{prefix}_blind", "")) == "1",
        nontaxable_combat_pay=form_money(fd, f"{prefix}_combat_pay"),
        is_commissioned_officer=str(fd.get(f"{prefix}_officer", "")) == "1",
        combat_zone_months=combat_months,
        active_duty_moving_expenses=form_money(fd, f"{prefix}_moving_expenses"),
        reservist_travel_expenses=form_money(fd, f"{prefix}_reservist_travel"),
        **_situation_fields(fd, prefix),
    )


def taxpayer_has_form_data(taxpayer: Taxpayer) -> bool:
    """Return True when a taxpayer contains names or parsed income records."""
    return bool(
        taxpayer.first_name
        or taxpayer.last_name
        or taxpayer.w2s
        or taxpayer.form_1099_ints
        or taxpayer.form_1099_divs
        or taxpayer.form_1099_bs
        or taxpayer.form_1099_necs
        or taxpayer.nontaxable_combat_pay != 0
        or taxpayer.active_duty_moving_expenses != 0
        or taxpayer.reservist_travel_expenses != 0
        or taxpayer.is_65_or_older
        or taxpayer.is_blind
        or taxpayer.age_at_year_end is not None
        or taxpayer.student_status is not None
        or taxpayer.is_active_duty_military
        or taxpayer.covered_by_retirement_plan is not None
        or taxpayer.retirement_savings_contributions != 0
        or taxpayer.qualified_tips != 0
        or taxpayer.qualified_overtime != 0
        or taxpayer.tin_type != TinType.SSN
        or taxpayer.domicile_state != ""
        or taxpayer.residency_status != ResidencyStatus.CITIZEN_OR_RESIDENT
    )


def parse_tax_input_from_form(fd: FormData, available_years: Sequence[int]) -> TaxReturnInput:
    """Convert raw multi-part form data into a validated TaxReturnInput."""
    raw_year = str(fd.get("tax_year", "2024") or "2024").strip()
    if not raw_year.isdigit():
        raise ValueError(f"Unsupported tax year: {raw_year!r}")
    tax_year = int(raw_year)
    if tax_year not in available_years:
        raise ValueError(f"Unsupported tax year: {tax_year}")
    filing_status = FilingStatus(str(fd.get("filing_status", "mfj") or "mfj"))

    primary = parse_taxpayer(fd, "p", TaxpayerRole.PRIMARY)
    taxpayers: list[Taxpayer] = [primary]

    spouse = parse_taxpayer(fd, "s", TaxpayerRole.SPOUSE)
    has_spouse_data = taxpayer_has_form_data(spouse)

    if filing_status == FilingStatus.MFJ:
        # A joint return always has two people, even if one has no income.
        taxpayers.append(spouse)
    elif has_spouse_data:
        # The spouse section stays in the DOM when the status dropdown
        # changes; silently dropping its income/withholding would save a
        # confidently wrong run.
        if filing_status == FilingStatus.MFS:
            raise ValueError("MFS is per-person; submit each spouse as a separate run")
        raise ValueError(
            f"Spouse information was submitted but filing status is "
            f"{filing_status.value}; clear the spouse section or choose MFJ"
        )

    adjustments = AdjustmentsData(
        student_loan_interest=form_money(fd, "adj_student_loan"),
        educator_expenses=form_money(fd, "adj_educator"),
        hsa_contributions=form_money(fd, "adj_hsa"),
        ira_contributions=form_money(fd, "adj_ira"),
        spouse_ira_contributions=form_money(fd, "adj_spouse_ira"),
        self_employment_tax_deduction=form_money(fd, "adj_se_tax"),
    )

    itemized = ItemizedDeductionData(
        medical_expenses=form_money(fd, "item_medical"),
        state_local_taxes=form_money(fd, "item_state_taxes"),
        real_estate_taxes=form_money(fd, "item_property_taxes"),
        mortgage_interest=form_money(fd, "item_mortgage"),
        charitable_cash=form_money(fd, "item_charitable_cash"),
        charitable_noncash=form_money(fd, "item_charitable_noncash"),
    )

    raw_children = str(fd.get("qualifying_children", "0")).strip()
    if not raw_children:
        qualifying_children = 0
    elif raw_children.isdigit():
        qualifying_children = min(int(raw_children), 20)
    else:
        # Silently coercing "-1" or "2.0" to 0 wiped the child tax credit
        # without feedback.
        raise ValueError("Qualifying children must be a whole number of 0 or more")

    raw_other_deps = str(fd.get("other_dependents", "0")).strip()
    if not raw_other_deps:
        other_dependents = 0
    elif raw_other_deps.isdigit():
        other_dependents = min(int(raw_other_deps), 20)
    else:
        raise ValueError("Other dependents must be a whole number of 0 or more")

    raw_care_persons = str(fd.get("care_persons", "0")).strip()
    if not raw_care_persons:
        care_persons = 0
    elif raw_care_persons.isdigit():
        care_persons = min(int(raw_care_persons), 20)
    else:
        raise ValueError("Care qualifying persons must be a whole number of 0 or more")

    return TaxReturnInput(
        tax_year=tax_year,
        filing_status=filing_status,
        taxpayers=taxpayers,
        state_of_residence=form_str(fd, "state_of_residence").upper(),
        adjustments=adjustments,
        estimated_tax_payments=form_money(fd, "estimated_payments"),
        other_income=form_money(fd, "other_income"),
        short_term_loss_carryover=form_money(fd, "st_loss_carryover"),
        long_term_loss_carryover=form_money(fd, "lt_loss_carryover"),
        itemized_deductions=itemized,
        qualifying_children=qualifying_children,
        other_dependents=other_dependents,
        education_students=parse_education_students(fd),
        llc_expenses=form_money(fd, "llc_expenses"),
        dependent_care_expenses=form_money(fd, "care_expenses"),
        dependent_care_qualifying_persons=care_persons,
        dependent_care_disabled_persons=_form_count(
            fd, "care_disabled_persons", "Disabled care persons"
        ),
        dependent_care_custodial_children=_form_count(
            fd, "care_custodial_children", "Care children under the separated-parents rule"
        ),
        nyc_full_year_resident=str(fd.get("nyc_resident", "")) == "1",
        yonkers_full_year_resident=str(fd.get("yonkers_resident", "")) == "1",
        ca_renter=str(fd.get("ca_renter", "")) == "1",
        nonresident_alien_spouse=str(fd.get("nra_spouse", "")) == "1",
        nonresident_spouse_election=str(fd.get("nra_election", "")) == "1",
        community_income_allocated=str(fd.get("community_allocated", "")) == "1",
        spouse_itemizes=str(fd.get("spouse_itemizes", "")) == "1",
        spouse_covered_by_retirement_plan=str(fd.get("spouse_plan", "")) == "1",
        lived_apart_all_year=str(fd.get("lived_apart", "")) == "1",
        lived_apart_last_6_months=str(fd.get("lived_apart_6", "")) == "1",
        can_be_claimed_as_dependent=str(fd.get("claimed_dependent", "")) == "1",
        dependency_not_claimed=str(fd.get("dependency_not_claimed", "")) == "1",
        qualifying_child_of_another=_yes_no(fd, "qc_of_another"),
        earned_income_under_half_support=_yes_no(fd, "aotc_support"),
        parent_alive_at_year_end=_yes_no(fd, "aotc_parent_alive"),
        eic_only_children=_form_count(fd, "eic_only_children", "EIC-only children"),
        qualifying_children_under_6=_form_count(
            fd, "children_under_6", "Children under 6"
        ),
        advance_child_tax_credit=_optional_money(fd, "advance_ctc"),
        economic_impact_payment_3=_optional_money(fd, "eip3"),
        us_main_home_over_half_year=str(fd.get("no_us_home", "")) != "1",
        car_loan_interest=form_money(fd, "car_loan_interest"),
    )
