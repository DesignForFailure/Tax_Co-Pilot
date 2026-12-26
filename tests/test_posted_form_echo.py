# SPDX-License-Identifier: AGPL-3.0-or-later
"""A refused form comes back holding what the user typed.

The calculate and what-if pages hand the posted fields to forms.js in a
``data-posted`` attribute, because the page's Content Security Policy allows
no inline script. Expected tax figures are worked by hand from the 2024
Form 1040 Tax Table and Form 8863. All household data is synthetic.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from app.route_helpers.db_state import load_latest_run
from app.route_helpers.form_parsing import MAX_TEXT
from app.services.database import init_db
from main import app

CSRF = "echo-test-csrf-token"
PAGES = Path("app/templates/pages")

# Issue #100's own example: a 20-year-old full-time student claiming the
# American opportunity credit, with the two Form 8863 line 7 answers left out.
STUDENT = {
    "tax_year": "2024",
    "filing_status": "single",
    "p_first": "Ann",
    "p_last": "Lee",
    "p_age": "20",
    "p_student": "full",
    "p_w2_0_wages": "30000",
    "edu_0_student": "Ann",
    "edu_0_expenses": "4000",
}


@pytest.fixture(autouse=True)
def _ensure_db() -> None:
    init_db()


def _post(path: str, fields: dict[str, str]) -> Response:
    client = TestClient(app, base_url="http://localhost")
    client.cookies.set("csrf", CSRF)
    return client.post(path, data={"csrf_token": CSRF, **fields}, follow_redirects=False)


def _posted_attribute(html: str) -> str:
    found = re.findall(r"<form [^>]*data-posted='([^']*)'", html)
    assert len(found) == 1, found
    return str(found[0])


def _posted(html: str) -> dict[str, str]:
    posted: dict[str, str] = json.loads(_posted_attribute(html))
    return posted


def test_refused_calculation_returns_every_posted_field() -> None:
    response = _post("/calculate", STUDENT)
    assert response.status_code == 400
    assert "Form 8863 line 7" in response.text
    assert _posted(response.text) == STUDENT


def test_refused_what_if_returns_every_posted_field() -> None:
    fields = {**STUDENT, "scenario": "combat_pay_election", "p_combat_pay": "1000"}
    response = _post("/whatif", fields)
    assert response.status_code == 400
    assert "Cannot Compare This Scenario Yet" in response.text
    assert _posted(response.text) == fields


def test_what_if_result_keeps_the_form_filled_in() -> None:
    fields = {
        "tax_year": "2024",
        "scenario": "filing_status",
        "filing_status": "mfj",
        "community_allocated": "1",
        "p_first": "Pat",
        "p_last": "Sample",
        "p_w2_0_wages": "60000",
        "s_first": "Lee",
        "s_last": "Sample",
        "s_w2_3_wages": "20000",
    }
    response = _post("/whatif", fields)
    assert response.status_code == 200
    assert "Comparison Results" in response.text
    assert _posted(response.text) == fields


def test_the_csrf_token_is_never_echoed() -> None:
    for path in ("/calculate", "/whatif"):
        response = _post(path, {**STUDENT, "p_w2_0_wages": "abc"})
        assert response.status_code == 400
        assert "csrf_token" not in _posted(response.text)
        assert CSRF not in _posted_attribute(response.text)


@pytest.mark.parametrize("path", ["/calculate", "/whatif"])
def test_echoed_values_cannot_break_out_of_the_attribute(path: str) -> None:
    hostile = "'><script>x</script><img src=x onerror=\"y\">&amp;"
    fields = {**STUDENT, "p_first": hostile, "p_w2_0_employer": "</form>'\""}
    response = _post(path, fields)
    assert response.status_code == 400
    assert "<script>x" not in response.text
    assert "<img src=x" not in response.text
    assert "onerror=\"y\"" not in response.text
    # The value still round-trips exactly, so the field shows what was typed.
    posted = _posted(response.text)
    assert posted["p_first"] == hostile
    assert posted["p_w2_0_employer"] == "</form>'\""


def test_rows_are_echoed_under_the_indices_they_were_posted_with() -> None:
    # Removing a row leaves a gap in the numbering; the gap must survive.
    fields = {
        **STUDENT,
        "p_w2_4_wages": "1200",
        "p_1099int_2_interest": "50",
        "p_1099b_7_proceeds": "900",
        "p_1099b_7_long_term": "1",
        "edu_5_expenses": "1000",
    }
    del fields["p_w2_0_wages"]
    response = _post("/calculate", fields)
    assert response.status_code == 400
    assert _posted(response.text) == fields


def test_an_overlong_value_is_left_out_of_the_echo() -> None:
    # It was refused for its length and no field takes more, so sending it
    # back would only let one request inflate the page.
    response = _post("/calculate", {**STUDENT, "p_last": "x" * (MAX_TEXT + 1)})
    assert response.status_code == 400
    assert f"p_last exceeds {MAX_TEXT} characters" in response.text
    posted = _posted(response.text)
    assert "p_last" not in posted
    assert posted["p_first"] == "Ann"


@pytest.mark.parametrize("path", ["/calculate", "/whatif"])
def test_a_fresh_form_carries_no_posted_values(path: str) -> None:
    response = TestClient(app, base_url="http://localhost").get(path)
    assert response.status_code == 200
    assert "data-posted" not in response.text


@pytest.mark.parametrize("path", ["/calculate", "/whatif"])
def test_the_refusal_says_the_entries_were_kept(path: str) -> None:
    response = _post(path, {**STUDENT, "p_w2_0_wages": "abc"})
    assert response.status_code == 400
    assert "Your entries are kept in the form below" in response.text


def test_forms_script_reads_the_attribute_the_pages_write() -> None:
    script = Path("app/static/js/forms.js").read_text()
    assert "form[data-posted]" in script
    for page in ("calculate.html", "whatif.html"):
        assert "data-posted='{{ posted | tojson }}'" in (PAGES / page).read_text()


def test_answering_the_refusal_from_the_echoed_form_gives_the_credit() -> None:
    """2024, single, age 20, full-time student, wages 30,000, one student 4,000.

    Standard deduction 14,600, taxable income 15,400. Tax Table row
    15,400-15,450: 1,160 + 12% x (15,425 - 11,600) = 1,160 + 459 = 1,619.
    Form 8863 line 1: 2,000 + 25% x 2,000 = 2,500. The line 7 box applies
    (under 24, full-time student, earned income under half of support, a
    parent alive, not a joint return), so line 8 is 0 and the whole 2,500 is
    nonrefundable, limited to the tax of 1,619: tax after credits 0, nothing
    withheld, so nothing is refunded or owed. Without the student row the
    same return owes 1,619.
    """
    refused = _post("/calculate", STUDENT)
    assert refused.status_code == 400
    answered = {**_posted(refused.text), "aotc_support": "yes", "aotc_parent_alive": "yes"}
    saved = _post("/calculate", answered)
    assert saved.status_code == 303
    run = load_latest_run()
    assert run is not None
    assert run.output.taxable_income == Decimal("15400")
    assert run.output.tax_before_credits == Decimal("1619")
    assert run.output.federal_tax == Decimal("0")
    assert run.output.refund_or_owed == Decimal("0")

    without_student = {
        key: value for key, value in answered.items() if not key.startswith("edu_")
    }
    assert _post("/calculate", without_student).status_code == 303
    run = load_latest_run()
    assert run is not None
    assert run.output.refund_or_owed == Decimal("-1619")
