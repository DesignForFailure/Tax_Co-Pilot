# SPDX-License-Identifier: AGPL-3.0-or-later
"""Route integration tests for rule pack editor."""

from __future__ import annotations

import shutil
from collections.abc import Generator
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path
from typing import IO

import pytest
import yaml as _yaml
from starlette.datastructures import FormData
from starlette.testclient import TestClient

from app.route_helpers.db_state import load_latest_run
from app.route_helpers.form_parsing import MAX_RULE_TEXT, MAX_TEXT, parse_rule_form
from app.services.database import init_db
from app.services.rule_pack_editor import (
    _FORM_COMMON_KEYS,
    _FORM_TYPE_KEYS,
    _keep_unedited_settings,
)
from main import app

CSRF = "test-csrf-token"
RULE_PACKS = Path(__file__).resolve().parent.parent / "rule_packs"


@pytest.fixture(autouse=True)
def _ensure_db() -> None:
    init_db()


def _client() -> TestClient:
    c = TestClient(app, base_url="http://localhost")
    c.cookies.set("csrf", CSRF)
    return c


@pytest.fixture(autouse=True)
def _cleanup_custom_packs() -> Generator[None, None, None]:
    """Remove any custom_v* directories created during tests."""
    yield
    base = Path(__file__).resolve().parent.parent / "rule_packs"
    for custom_dir in base.rglob("custom_v*"):
        if custom_dir.is_dir():
            shutil.rmtree(custom_dir, ignore_errors=True)


def test_rule_packs_list_page() -> None:
    c = _client()
    r = c.get("/rule-packs")
    assert r.status_code == 200
    assert "Rule Pack" in r.text
    assert "federal" in r.text.lower()


def test_rule_packs_create_form_lists_supported_jurisdictions() -> None:
    c = _client()
    r = c.get("/rule-packs")
    assert r.status_code == 200
    assert 'option value="AK"' in r.text
    assert 'option value="WY"' in r.text


def test_pack_detail_page() -> None:
    c = _client()
    r = c.get("/rule-packs/federal/2024/standard")
    assert r.status_code == 200
    assert "fed.2024" in r.text


def test_clone_pack_via_post() -> None:
    c = _client()
    r = c.post(
        "/rule-packs/federal/2024/standard/clone",
        data={"csrf_token": CSRF, "custom_name": "test_clone"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    loc = r.headers.get("location", "")
    assert "custom_v" in loc


def test_validate_pack_via_post() -> None:
    c = _client()
    r = c.post(
        "/rule-packs/federal/2024/standard/validate",
        data={"csrf_token": CSRF},
    )
    assert r.status_code == 200
    assert "valid" in r.text.lower() or "error" in r.text.lower()


def test_export_download() -> None:
    c = _client()
    r = c.get("/rule-packs/federal/2024/standard/export")
    assert r.status_code == 200
    assert "yaml" in r.headers.get("content-type", "").lower() or r.status_code == 200
    assert b"tax_year" in r.content


def test_create_custom_pack_via_post() -> None:
    c = _client()
    r = c.post(
        "/rule-packs/create",
        data={"csrf_token": CSRF, "jurisdiction": "federal", "year": "2024", "custom_name": "new_pack"},
        follow_redirects=False,
    )
    assert r.status_code == 303


def test_delete_custom_pack_via_post() -> None:
    c = _client()
    resp = c.post(
        "/rule-packs/federal/2024/standard/clone",
        data={"csrf_token": CSRF, "custom_name": "to_delete"},
        follow_redirects=False,
    )
    variant = resp.headers["location"].rstrip("/").split("/")[-1]
    r = c.post(
        f"/rule-packs/federal/2024/{variant}/delete",
        data={"csrf_token": CSRF},
        follow_redirects=False,
    )
    assert r.status_code == 303


def test_rule_editor_renders() -> None:
    c = _client()
    r = c.get("/rule-packs/federal/2024/standard/rules/fed.2024.gross_income.wages")
    assert r.status_code == 200
    assert "fed.2024.gross_income.wages" in r.text
    assert "sum" in r.text.lower()


def test_add_rule_form_renders() -> None:
    c = _client()
    resp = c.post(
        "/rule-packs/federal/2024/standard/clone",
        data={"csrf_token": CSRF, "custom_name": "for_add"},
        follow_redirects=False,
    )
    variant = resp.headers["location"].rstrip("/").split("/")[-1]
    r = c.get(f"/rule-packs/federal/2024/{variant}/rules/add")
    assert r.status_code == 200
    assert "Add Rule" in r.text or "New Rule" in r.text


def _clone(c: TestClient, custom_name: str) -> str:
    """Clone federal/2024/standard and return the new variant name."""
    resp = c.post(
        "/rule-packs/federal/2024/standard/clone",
        data={"csrf_token": CSRF, "custom_name": custom_name},
        follow_redirects=False,
    )
    return str(resp.headers["location"]).rstrip("/").split("/")[-1]


def _read_rule(variant: str, rule_id: str) -> dict[str, object]:
    """Read a rule back from the on-disk YAML the route wrote."""
    rules_path = (
        Path(__file__).resolve().parent.parent
        / "rule_packs"
        / "federal"
        / "2024"
        / variant
        / "rules.yaml"
    )
    data = _yaml.safe_load(rules_path.read_text())
    for rule in data["rules"]:
        if rule["id"] == rule_id:
            return dict(rule)
    raise AssertionError(f"{rule_id} not found in {rules_path}")


def test_save_rule_via_post() -> None:
    c = _client()
    variant = _clone(c, "for_save")
    r = c.post(
        f"/rule-packs/federal/2024/{variant}/rules/add",
        data={
            "csrf_token": CSRF,
            "rule_id": "fed.2024.my_new_rule",
            "rule_type": "formula",
            "description": "Test formula",
            "expression": "x",
            "input_name_0": "x",
            "input_type_0": "ref",
            "input_value_0": "input.w2.wages",
        },
        follow_redirects=False,
    )
    # A 200 here is the error re-render — only the redirect proves the save.
    assert r.status_code == 303
    saved = _read_rule(variant, "fed.2024.my_new_rule")
    assert saved["expression"] == "x"
    assert saved["inputs"] == {"x": {"ref": "input.w2.wages"}}


def test_list_shaped_sum_rule_renders() -> None:
    # gross_income.total's items is a LIST of refs; this view 500'd with
    # jinja2 UndefinedError before the sum section grew item rows.
    c = _client()
    r = c.get("/rule-packs/federal/2024/standard/rules/fed.2024.gross_income.total")
    assert r.status_code == 200
    assert "fed.2024.gross_income.wages" in r.text  # first item row echoed


def test_multi_item_sum_saves_as_list_and_round_trips() -> None:
    c = _client()
    variant = _clone(c, "for_list_sum")
    r = c.post(
        f"/rule-packs/federal/2024/{variant}/rules/add",
        data={
            "csrf_token": CSRF,
            "rule_id": "fed.2024.my_total",
            "rule_type": "sum",
            "description": "Two-part total",
            "sum_item_0": "fed.2024.gross_income.wages",
            "sum_item_1": "fed.2024.gross_income.interest",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    saved = _read_rule(variant, "fed.2024.my_total")
    assert saved["inputs"] == {
        "items": [
            {"ref": "fed.2024.gross_income.wages"},
            {"ref": "fed.2024.gross_income.interest"},
        ]
    }
    # A single item keeps the single-ref shape shipped packs use.
    r = c.post(
        f"/rule-packs/federal/2024/{variant}/rules/fed.2024.my_total",
        data={
            "csrf_token": CSRF,
            "rule_id": "fed.2024.my_total",
            "rule_type": "sum",
            "description": "One-part total",
            "sum_item_0": "input.w2.wages",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    saved = _read_rule(variant, "fed.2024.my_total")
    assert saved["inputs"] == {"items": {"ref": "input.w2.wages"}}


def test_save_formula_with_literal_input_via_post() -> None:
    c = _client()
    variant = _clone(c, "for_literal")
    r = c.post(
        f"/rule-packs/federal/2024/{variant}/rules/add",
        data={
            "csrf_token": CSRF,
            "rule_id": "fed.2024.flat_fee",
            "rule_type": "formula",
            "description": "Wages times a literal rate",
            "expression": "wages * rate",
            "input_name_0": "wages",
            "input_type_0": "ref",
            "input_value_0": "input.w2.wages",
            "input_name_1": "rate",
            "input_type_1": "literal",
            "input_value_1": "0.04",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    saved = _read_rule(variant, "fed.2024.flat_fee")
    assert saved["inputs"] == {
        "wages": {"ref": "input.w2.wages"},
        "rate": {"literal": "0.04"},
    }


def test_save_lookup_rule_via_post_round_trips() -> None:
    c = _client()
    variant = _clone(c, "for_lookup")
    r = c.post(
        f"/rule-packs/federal/2024/{variant}/rules/add",
        data={
            "csrf_token": CSRF,
            "rule_id": "fed.2024.my_lookup",
            "rule_type": "lookup",
            "description": "Standard deduction lookup",
            "lookup_table": "constants.standard_deduction",
            "lookup_key_ref": "input.filing_status",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    saved = _read_rule(variant, "fed.2024.my_lookup")
    assert saved["table"] == "constants.standard_deduction"
    assert saved["key"] == {"ref": "input.filing_status"}


def test_save_bracket_table_rule_via_post_round_trips() -> None:
    c = _client()
    variant = _clone(c, "for_brackets")
    data = {
        "csrf_token": CSRF,
        "rule_id": "fed.2024.my_brackets",
        "rule_type": "bracket_table",
        "description": "Two-bracket test schedule",
        "bracket_input_ref": "fed.2024.taxable_income",
        "bracket_key_ref": "input.filing_status",
    }
    for status in ("single", "mfj", "mfs", "hoh", "qss"):
        data[f"bracket_{status}_0_lower"] = "0"
        data[f"bracket_{status}_0_upper"] = "10000"
        data[f"bracket_{status}_0_rate"] = "0.10"
        data[f"bracket_{status}_1_lower"] = "10000"
        data[f"bracket_{status}_1_upper"] = ""
        data[f"bracket_{status}_1_rate"] = "0.20"
    r = c.post(
        f"/rule-packs/federal/2024/{variant}/rules/add",
        data=data,
        follow_redirects=False,
    )
    assert r.status_code == 303
    saved = _read_rule(variant, "fed.2024.my_brackets")
    tables = saved["tables"]
    assert isinstance(tables, dict) and set(tables) == {"single", "mfj", "mfs", "hoh", "qss"}
    assert tables["single"] == [
        {"lower": "0", "upper": "10000", "rate": "0.10"},
        {"lower": "10000", "upper": None, "rate": "0.20"},
    ]


def test_save_matrix_lookup_rule_via_post_round_trips() -> None:
    c = _client()
    variant = _clone(c, "for_matrix")
    data = {
        "csrf_token": CSRF,
        "rule_id": "fed.2024.my_matrix",
        "rule_type": "matrix_lookup",
        "description": "Status by children matrix",
        "matrix_key_0": "input.filing_status",
        "matrix_key_1": "fed.2024.credits.eic.num_children",
        "matrix_col_0": "0",
        "matrix_col_1": "1",
    }
    for i, status in enumerate(("single", "mfj", "mfs", "hoh", "qss")):
        data[f"matrix_row_{i}_key"] = status
        data[f"matrix_cell_{i}_0"] = "100"
        data[f"matrix_cell_{i}_1"] = "200"
    r = c.post(
        f"/rule-packs/federal/2024/{variant}/rules/add",
        data=data,
        follow_redirects=False,
    )
    assert r.status_code == 303
    saved = _read_rule(variant, "fed.2024.my_matrix")
    assert saved["keys"] == [
        {"ref": "input.filing_status"},
        {"ref": "fed.2024.credits.eic.num_children"},
    ]
    table = saved["table"]
    assert isinstance(table, dict)
    assert table["mfj"] == {"0": "100", "1": "200"}
    # The saved rule renders back into the grid editor.
    r = c.get(f"/rule-packs/federal/2024/{variant}/rules/fed.2024.my_matrix")
    assert r.status_code == 200
    assert "Matrix Lookup" in r.text and 'value="200"' in r.text


def test_invalid_rule_form_rerenders_editor_with_error() -> None:
    c = _client()
    variant = _clone(c, "for_bad_rule")
    r = c.post(
        f"/rule-packs/federal/2024/{variant}/rules/add",
        data={
            "csrf_token": CSRF,
            "rule_id": "fed.2024.broken",
            "rule_type": "formula",
            "description": "Uses an undeclared identifier",
            "expression": "wages + mystery",
            "input_name_0": "wages",
            "input_type_0": "ref",
            "input_value_0": "input.w2.wages",
        },
        follow_redirects=False,
    )
    # The editor re-renders with the engine's validation message instead
    # of writing a broken pack.
    assert r.status_code == 200
    assert "Validation failed" in r.text and "mystery" in r.text
    rules_path = (
        Path(__file__).resolve().parent.parent
        / "rule_packs"
        / "federal"
        / "2024"
        / variant
        / "rules.yaml"
    )
    data = _yaml.safe_load(rules_path.read_text())
    assert all(rule["id"] != "fed.2024.broken" for rule in data["rules"])


def test_save_existing_rule_via_post() -> None:
    c = _client()
    resp = c.post(
        "/rule-packs/federal/2024/standard/clone",
        data={"csrf_token": CSRF, "custom_name": "for_edit"},
        follow_redirects=False,
    )
    variant = resp.headers["location"].rstrip("/").split("/")[-1]
    r = c.post(
        f"/rule-packs/federal/2024/{variant}/rules/fed.2024.gross_income.wages",
        data={
            "csrf_token": CSRF,
            "rule_id": "fed.2024.gross_income.wages",
            "rule_type": "sum",
            "description": "Updated wages",
            "sum_items_ref": "input.w2.wages",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303


class _EditorForm(HTMLParser):
    """Collect what a browser would post from the rule editor form."""

    def __init__(self) -> None:
        super().__init__()
        self.fields: dict[str, str] = {}
        self._in_form = False
        self._select: str | None = None
        self._first_option: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = dict(attrs)
        if tag == "form" and attr.get("id") == "rule-editor-form":
            self._in_form = True
        if not self._in_form or "disabled" in attr:
            return
        name = attr.get("name")
        if tag == "input" and name:
            if attr.get("type") in ("checkbox", "radio") and "checked" not in attr:
                return
            self.fields[name] = attr.get("value") or ""
        elif tag == "select" and name:
            self._select = name
            self._first_option = None
        elif tag == "option" and self._select is not None:
            value = attr.get("value") or ""
            if self._first_option is None:
                # A select with nothing marked selected posts its first option.
                self._first_option = value
                self.fields[self._select] = value
            if "selected" in attr:
                self.fields[self._select] = value

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._in_form = False
        elif tag == "select":
            self._select = None


def _shipped_rule(rules_file: Path, rule_id: str) -> dict[str, object]:
    for rule in _yaml.safe_load(rules_file.read_text())["rules"]:
        if rule["id"] == rule_id:
            return dict(rule)
    raise AssertionError(f"{rule_id} not found in {rules_file}")


# The editor loads a rule into its form and posts every field back, so a
# shipped rule it cannot save unchanged cannot be edited at all.
@pytest.mark.parametrize(
    ("pack", "rules_file", "rule_id", "description_length"),
    [
        ("federal/2024", "federal_2024_rules.yaml", "fed.2024.credits.care.persons_capped", 290),
        ("federal/2024", "federal_2024_rules.yaml", "fed.2024.adjustments.ira_primary_line5", 451),
        ("state/CA/2024", "state_CA_2024_rules.yaml", "ca.2024.credits.other_state", 217),
    ],
)
def test_shipped_rule_with_a_long_description_saves_unchanged(
    pack: str, rules_file: str, rule_id: str, description_length: int
) -> None:
    c = _client()
    jurisdiction, year = pack.removeprefix("state/").split("/")
    shipped = _shipped_rule(RULE_PACKS / pack / rules_file, rule_id)
    assert len(str(shipped["description"])) == description_length

    resp = c.post(
        f"/rule-packs/{jurisdiction}/{year}/standard/clone",
        data={"csrf_token": CSRF, "custom_name": "long_text"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    variant = str(resp.headers["location"]).rstrip("/").split("/")[-1]
    url = f"/rule-packs/{jurisdiction}/{year}/{variant}/rules/{rule_id}"
    page = c.get(url)
    assert page.status_code == 200
    form = _EditorForm()
    form.feed(page.text)
    assert form.fields["description"] == shipped["description"]

    saved = c.post(url, data={**form.fields, "csrf_token": CSRF}, follow_redirects=False)
    assert saved.status_code == 303, saved.text
    stored = _shipped_rule(RULE_PACKS / pack / variant / "rules.yaml", rule_id)
    assert stored["description"] == shipped["description"]
    assert stored["expression"] == shipped["expression"]


def _as_the_form_saves_it(rule: dict[str, object]) -> dict[str, object]:
    """A shipped rule as an unchanged save from the form must store it.

    The form rewrites one thing: a matrix key written as a bare string
    (``- input.filing_status``) comes back as ``{"ref": ...}``, which is the
    only shape its key fields can post and which the loader reads the same
    way. Everything else has to be stored exactly as shipped.
    """
    if rule.get("type") != "matrix_lookup":
        return rule
    keys = rule["keys"]
    assert isinstance(keys, list)
    return {**rule, "keys": [{"ref": key} if isinstance(key, str) else key for key in keys]}


# The form has no control for a rule's rounding or for a bracket table's
# tax_table option, so a save has to carry them over: without them the engine
# falls back to two decimal places, half up, and the return changes.
@pytest.fixture
def _libyaml(monkeypatch: pytest.MonkeyPatch) -> None:
    """Read and write YAML with libyaml where PyYAML was built with it.

    Every save parses and rewrites the whole pack several times, and with
    PyYAML's pure-Python reader the 209 saves of the federal pack take three
    minutes. libyaml builds the same objects, and the test compares the
    stored pack as parsed YAML, so only the running time differs. Without
    libyaml the test runs unpatched.
    """
    loader = getattr(_yaml, "CSafeLoader", None)
    dumper = getattr(_yaml, "CSafeDumper", None)
    if loader is None or dumper is None:
        return

    def safe_load(stream: str | bytes | IO[str] | IO[bytes]) -> object:
        return _yaml.load(stream, Loader=loader)

    def safe_dump(
        data: object,
        stream: IO[str] | None = None,
        *,
        default_flow_style: bool | None = False,
        sort_keys: bool = True,
        allow_unicode: bool | None = None,
    ) -> str | None:
        text: str = _yaml.dump(
            data,
            Dumper=dumper,
            default_flow_style=default_flow_style,
            sort_keys=sort_keys,
            allow_unicode=allow_unicode,
        )
        if stream is None:
            return text
        stream.write(text)
        return None

    monkeypatch.setattr(_yaml, "safe_load", safe_load)
    monkeypatch.setattr(_yaml, "safe_dump", safe_dump)


@pytest.mark.usefixtures("_libyaml")
@pytest.mark.parametrize(
    ("pack", "rules_file"),
    [
        ("federal/2024", "federal_2024_rules.yaml"),
        ("state/NY/2024", "state_NY_2024_rules.yaml"),
    ],
)
def test_every_shipped_rule_saves_unchanged_from_the_editor_form(
    pack: str, rules_file: str
) -> None:
    c = _client()
    jurisdiction, year = pack.removeprefix("state/").split("/")
    shipped = _yaml.safe_load((RULE_PACKS / pack / rules_file).read_text())
    resp = c.post(
        f"/rule-packs/{jurisdiction}/{year}/standard/clone",
        data={"csrf_token": CSRF, "custom_name": "save_all"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    variant = str(resp.headers["location"]).rstrip("/").split("/")[-1]

    types_saved: set[str] = set()
    for rule in shipped["rules"]:
        url = f"/rule-packs/{jurisdiction}/{year}/{variant}/rules/{rule['id']}"
        page = c.get(url)
        assert page.status_code == 200, rule["id"]
        form = _EditorForm()
        form.feed(page.text)
        saved = c.post(url, data={**form.fields, "csrf_token": CSRF}, follow_redirects=False)
        if rule["type"] == "eic_table":
            # The form has no section for this type; the save is refused and
            # says so, which leaves the rule as shipped.
            assert saved.status_code == 200, rule["id"]
            assert "which the form editor cannot edit" in saved.text
            continue
        assert saved.status_code == 303, f"{rule['id']}: {saved.text}"
        types_saved.add(str(rule["type"]))

    stored = _yaml.safe_load((RULE_PACKS / pack / variant / "rules.yaml").read_text())
    assert stored["constants"] == shipped["constants"]
    assert [rule["id"] for rule in stored["rules"]] == [rule["id"] for rule in shipped["rules"]]
    changed = [
        after["id"]
        for before, after in zip(shipped["rules"], stored["rules"], strict=True)
        if after != _as_the_form_saves_it(before)
    ]
    assert changed == []
    assert {"sum", "formula", "lookup", "bracket_table"} <= types_saved
    if jurisdiction == "federal":
        assert "matrix_lookup" in types_saved


# Form 8863 (2024) line 17: "divide line 15 by line 16. Enter the result as a
# decimal (rounded to at least three places)". Single, modified AGI 86,670:
# (90,000 - 86,670) / 10,000 = 0.333; line 18 = 1,000 x 0.333 = 333. Taxable
# income 86,670 - 14,600 = 72,070, Tax Table 10,910; 10,910 - 333 = 10,577.
# Saved without its three-place rounding the ratio is 0.33 and the credit 330.
def test_unchanged_save_of_the_education_ratio_keeps_the_credit() -> None:
    c = _client()
    variant = _clone(c, "edu_ratio")
    url = f"/rule-packs/federal/2024/{variant}/rules/fed.2024.credits.edu.ratio"
    page = c.get(url)
    assert page.status_code == 200
    form = _EditorForm()
    form.feed(page.text)
    saved = c.post(url, data={**form.fields, "csrf_token": CSRF}, follow_redirects=False)
    assert saved.status_code == 303, saved.text

    for pack_variant in ("standard", variant):
        calculated = c.post(
            "/calculate",
            data={
                "csrf_token": CSRF,
                "tax_year": "2024",
                "filing_status": "single",
                "pack_variant": pack_variant,
                "p_first": "Ann",
                "p_last": "Lee",
                "p_age": "40",
                "p_w2_0_wages": "86670",
                "llc_expenses": "5000",
            },
            follow_redirects=False,
        )
        assert calculated.status_code == 303, calculated.text
        run = load_latest_run()
        assert run is not None
        values = {node.rule_id: node.result["value"] for node in run.trace}
        assert Decimal(str(values["fed.2024.credits.edu.ratio"])) == Decimal("0.333")
        assert Decimal(str(values["fed.2024.credits.edu.llc"])) == Decimal("333")
        assert run.output.tax_before_credits == Decimal("10910")
        assert run.output.federal_tax == Decimal("10577")


# Rounding says how a line is written (whole dollars, a three-place ratio),
# not how it is figured, and the form cannot re-enter it: it follows the rule
# into another type that rounds. A bracket table's tax_table option means
# nothing to another type and is left behind.
def test_changing_the_type_in_the_form_keeps_rounding_and_drops_type_settings() -> None:
    c = _client()
    variant = _clone(c, "type_change")
    rule_id = "fed.2024.tax.other_taxes"
    before = _read_rule(variant, rule_id)
    assert before["type"] == "sum"
    assert (before["rounding"], before["rounding_precision"]) == ("ROUND_HALF_UP", 0)
    r = c.post(
        f"/rule-packs/federal/2024/{variant}/rules/{rule_id}",
        data={
            "csrf_token": CSRF,
            "rule_id": rule_id,
            "rule_type": "formula",
            "description": str(before["description"]),
            "form_line": str(before["form_line"]),
            "expression": "se + niit + medicare",
            "input_name_0": "se",
            "input_type_0": "ref",
            "input_value_0": "fed.2024.se.total",
            "input_name_1": "niit",
            "input_type_1": "ref",
            "input_value_1": "fed.2024.niit.final",
            "input_name_2": "medicare",
            "input_type_2": "ref",
            "input_value_2": "fed.2024.addl_medicare.final",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    after = _read_rule(variant, rule_id)
    assert after["type"] == "formula"
    assert (after["rounding"], after["rounding_precision"]) == ("ROUND_HALF_UP", 0)

    tax_rule = "fed.2024.tax.brackets"
    assert "tax_table" in _read_rule(variant, tax_rule)
    r = c.post(
        f"/rule-packs/federal/2024/{variant}/rules/{tax_rule}",
        data={
            "csrf_token": CSRF,
            "rule_id": tax_rule,
            "rule_type": "formula",
            "description": "Flat tax",
            "expression": "income * rate",
            "input_name_0": "income",
            "input_type_0": "ref",
            "input_value_0": "fed.2024.taxable_income",
            "input_name_1": "rate",
            "input_type_1": "literal",
            "input_value_1": "0.10",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    flat = _read_rule(variant, tax_rule)
    assert set(flat) == {
        "id",
        "type",
        "description",
        "expression",
        "inputs",
        "rounding",
        "rounding_precision",
    }

    # A lookup does not round, so it takes no rounding keys with it.
    r = c.post(
        f"/rule-packs/federal/2024/{variant}/rules/{rule_id}",
        data={
            "csrf_token": CSRF,
            "rule_id": rule_id,
            "rule_type": "lookup",
            "description": "Lookup",
            "lookup_table": "constants.standard_deduction",
            "lookup_key_ref": "input.filing_status",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    assert set(_read_rule(variant, rule_id)) == {"id", "type", "description", "table", "key"}


# The save keeps every stored key the form does not write for the rule's type,
# so the two lists must agree: a field added to the form but not to the list
# would be merged back after the user cleared it.
@pytest.mark.parametrize("rule_type", ["sum", "formula", "lookup", "bracket_table", "matrix_lookup"])
def test_the_save_replaces_exactly_the_keys_the_form_writes(rule_type: str) -> None:
    posted = FormData(
        {
            "rule_id": "fed.2024.example",
            "rule_type": rule_type,
            "description": "Example",
            "form_line": "Line 1",
            "sum_item_0": "input.w2.wages",
            "expression": "x",
            "input_name_0": "x",
            "input_type_0": "ref",
            "input_value_0": "input.w2.wages",
            "lookup_table": "constants.standard_deduction",
            "lookup_key_ref": "input.filing_status",
            "bracket_input_ref": "fed.2024.taxable_income",
            "bracket_key_ref": "input.filing_status",
            "bracket_single_0_lower": "0",
            "bracket_single_0_upper": "",
            "bracket_single_0_rate": "0.10",
            "matrix_key_0": "input.filing_status",
            "matrix_key_1": "fed.2024.credits.eic.num_children",
            "matrix_col_0": "0",
            "matrix_row_0_key": "single",
            "matrix_cell_0_0": "1",
        }
    )
    assert set(parse_rule_form(posted)) == _FORM_COMMON_KEYS | _FORM_TYPE_KEYS[rule_type]


def test_a_key_the_form_does_not_know_stays_until_the_type_changes() -> None:
    stored = {
        "id": "fed.2024.example",
        "description": "Example",
        "form_line": "Line 1",
        "type": "formula",
        "expression": "x",
        "inputs": {"x": {"ref": "input.w2.wages"}},
        "rounding": "ROUND_UP",
        "rounding_precision": 3,
        "reviewed_by": "hand-written pack",
    }
    posted = {
        "id": "fed.2024.example",
        "type": "formula",
        "description": "Example, reworded",
        "expression": "x + 0",
        "inputs": {"x": {"ref": "input.w2.wages"}},
    }
    saved = _keep_unedited_settings(stored, posted)
    # The cleared form line goes; the three keys with no control stay, and the
    # stored key order is kept.
    assert saved == {
        "id": "fed.2024.example",
        "description": "Example, reworded",
        "type": "formula",
        "expression": "x + 0",
        "inputs": {"x": {"ref": "input.w2.wages"}},
        "rounding": "ROUND_UP",
        "rounding_precision": 3,
        "reviewed_by": "hand-written pack",
    }
    assert list(saved) == [key for key in stored if key != "form_line"]

    as_sum = {
        "id": "fed.2024.example",
        "type": "sum",
        "description": "Example",
        "inputs": {"items": {"ref": "input.w2.wages"}},
    }
    assert _keep_unedited_settings(stored, as_sum) == {
        **as_sum,
        "rounding": "ROUND_UP",
        "rounding_precision": 3,
    }
    as_lookup = {
        "id": "fed.2024.example",
        "type": "lookup",
        "description": "Example",
        "table": "constants.standard_deduction",
        "key": {"ref": "input.filing_status"},
    }
    assert _keep_unedited_settings(stored, as_lookup) == as_lookup


def test_every_shipped_rule_fits_the_editor_limits() -> None:
    rules_files = sorted(RULE_PACKS.rglob("*_rules.yaml"))
    # One per shipped pack, so a renamed file cannot empty the check.
    assert len(rules_files) == len(list(RULE_PACKS.rglob("*_manifest.yaml"))) > 0
    too_long: list[str] = []
    for rules_file in rules_files:
        for rule in _yaml.safe_load(rules_file.read_text())["rules"]:
            for field, limit in (
                ("id", MAX_TEXT),
                ("form_line", MAX_TEXT),
                ("description", MAX_RULE_TEXT),
                ("expression", MAX_RULE_TEXT),
            ):
                if len(str(rule.get(field, ""))) > limit:
                    too_long.append(f"{rule['id']} {field}")
    assert too_long == []


def test_rule_text_longer_than_the_editor_limit_is_still_refused() -> None:
    c = _client()
    variant = _clone(c, "too_long")
    r = c.post(
        f"/rule-packs/federal/2024/{variant}/rules/fed.2024.gross_income.wages",
        data={
            "csrf_token": CSRF,
            "rule_id": "fed.2024.gross_income.wages",
            "rule_type": "sum",
            "description": "x" * (MAX_RULE_TEXT + 1),
            "sum_items_ref": "input.w2.wages",
        },
        follow_redirects=False,
    )
    assert r.status_code == 400
    assert f"description exceeds {MAX_RULE_TEXT} characters" in r.text


def test_delete_rule_via_post() -> None:
    c = _client()
    resp = c.post(
        "/rule-packs/federal/2024/standard/clone",
        data={"csrf_token": CSRF, "custom_name": "for_rule_del"},
        follow_redirects=False,
    )
    variant = resp.headers["location"].rstrip("/").split("/")[-1]
    # refund_or_owed is a leaf rule: nothing references it, so deletion
    # leaves the pack loadable and passes validate-before-write.
    r = c.post(
        f"/rule-packs/federal/2024/{variant}/rules/fed.2024.refund_or_owed/delete",
        data={"csrf_token": CSRF},
        follow_redirects=False,
    )
    assert r.status_code == 303


def test_delete_referenced_rule_via_post_is_rejected() -> None:
    c = _client()
    resp = c.post(
        "/rule-packs/federal/2024/standard/clone",
        data={"csrf_token": CSRF, "custom_name": "for_rule_del_ref"},
        follow_redirects=False,
    )
    variant = resp.headers["location"].rstrip("/").split("/")[-1]
    # gross_income.wages is referenced by downstream rules; deleting it
    # previously wrote an unloadable pack to disk.
    r = c.post(
        f"/rule-packs/federal/2024/{variant}/rules/fed.2024.gross_income.wages/delete",
        data={"csrf_token": CSRF},
        follow_redirects=False,
    )
    assert r.status_code == 400


def test_import_page_renders() -> None:
    c = _client()
    r = c.get("/rule-packs/import")
    assert r.status_code == 200
    assert "Import" in r.text


def test_import_upload_valid() -> None:
    c = _client()
    manifest = _yaml.dump(
        {"version": "1.2.3", "tax_year": 2024, "jurisdiction": "federal"}
    ).encode()
    rules = _yaml.dump(
        {
            "constants": {},
            "rules": [
                {
                    "id": "fed.2024.imported_rule",
                    "description": "Imported",
                    "type": "formula",
                    "expression": "x",
                    "inputs": {"x": {"ref": "input.w2.wages"}},
                }
            ],
        }
    ).encode()
    r = c.post(
        "/rule-packs/import",
        data={"csrf_token": CSRF, "custom_name": "uploaded"},
        files={
            "manifest_file": ("manifest.yaml", manifest, "application/x-yaml"),
            "rules_file": ("rules.yaml", rules, "application/x-yaml"),
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert "custom_v" in r.headers.get("location", "")



def test_calculate_with_custom_variant_param() -> None:
    """The calculate form should accept a pack_variant parameter."""
    c = _client()
    r = c.get("/calculate")
    assert r.status_code == 200
    assert "pack_variant" in r.text or "Rule Pack" in r.text
