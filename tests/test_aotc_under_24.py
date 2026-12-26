# SPDX-License-Identifier: AGPL-3.0-or-later
"""Refundable American opportunity credit: the under-24 test (Form 8863 line 7).

The Instructions for Form 8863 (2021-2025, "Line 7") bar the refundable 40%
when conditions 1 (a, b or c), 2 and 3 all apply: under 18, or 18 with earned
income under half of support, or 19 to 23 and a full-time student with earned
income under half of support; a parent alive at year end; not a joint return.
Every expected number is worked from Form 8863 and that year's Tax Table. All
people and amounts are made up.
"""

from decimal import Decimal
from html import unescape
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.datastructures import FormData

from app.engine.scenario_checks import UnsupportedScenarioError
from app.models.domain import EducationExpenseData, StudentStatus, TaxReturnInput, W2Data
from app.route_helpers.form_parsing import parse_tax_input_from_form
from app.services.database import init_db, list_return_runs
from main import app
from tests.test_historical_federal import YEARS, make, values

PAGES = Path("app/templates/pages")
FT, HT, NO = StudentStatus.FULL_TIME, StudentStatus.HALF_TIME, StudentStatus.NOT_A_STUDENT

# Single, wages 30,000: Form 1040 line 15 is 30,000 minus the standard deduction
# (12,550 / 12,950 / 13,850 / 14,600 / 15,750), and line 16 is the Single column
# of that year's Tax Table: rows 17,450 / 17,050 / 16,150 / 15,400 / 14,250.
TAX = {2021: 1898, 2022: 1844, 2023: 1721, 2024: 1619, 2025: 1475}
# The helper enters "no third payment" for 2021, so the recovery rebate credit
# of $1,400 (Form 1040 (2021) line 30) is part of that year's refund.
REBATE = {2021: 1400, 2022: 0, 2023: 0, 2024: 0, 2025: 0}

STUDENT = "full-time student"
SUPPORT = "less than half of your support"
PARENT = "parent of yours was alive"
AGE = "age at year end"


def _filer(
    year: int,
    status: str = "single",
    age: int | None = 20,
    wages: int = 30000,
    student: StudentStatus | None = NO,
    support: bool | None = None,
    parent: bool | None = None,
    person: dict[str, object] | None = None,
    spouse: dict[str, object] | None = None,
    **fields: object,
) -> TaxReturnInput:
    primary: dict[str, object] = {
        "w2s": [W2Data(wages=Decimal(wages))],
        "age_at_year_end": age,
        "student_status": student,
        **(person or {}),
    }
    fields.setdefault(
        "education_students", [EducationExpenseData(qualified_expenses=Decimal(4000))]
    )
    return make(
        year,
        status,
        wages,
        primary=primary,
        spouse=spouse,
        earned_income_under_half_support=support,
        parent_alive_at_year_end=parent,
        **fields,
    )


def _barred(year: int, got: dict[str, Decimal]) -> None:
    """Line 7 box checked: line 8 is skipped, line 9 = line 7 = 2,500, limited by the tax."""
    assert got["credits.edu.aotc"] == 2500
    assert got["credits.edu.aotc_refundable"] == 0
    assert got["credits.edu.aotc_nonrefundable"] == 2500
    assert got["tax.total_before_credits"] == TAX[year]
    assert got["tax.after_credits"] == 0
    assert got["refund_or_owed"] == REBATE[year]


def _not_barred(year: int, got: dict[str, Decimal]) -> None:
    """Line 8 = 2,500 x 0.40 = 1,000; line 9 = 1,500, which reduces the tax."""
    assert got["credits.edu.aotc"] == 2500
    assert got["credits.edu.aotc_refundable"] == 1000
    assert got["credits.edu.aotc_nonrefundable"] == 1500
    assert got["tax.total_before_credits"] == TAX[year]
    after = max(TAX[year] - 1500, 0)
    assert got["tax.after_credits"] == after
    assert got["refund_or_owed"] == 1000 + REBATE[year] - after


def _refusal(inputs: TaxReturnInput) -> str:
    with pytest.raises(UnsupportedScenarioError, match="Form 8863 line 7") as caught:
        values(inputs)
    return str(caught.value)


# Issue #100: single, age 20, wages 30,000, expenses 4,000. Line 27 = 4,000;
# line 30 = 2,000 + 25% x 2,000 = 2,500; line 6 = 1.000; line 7 = 2,500.
@pytest.mark.parametrize("year", YEARS)
def test_nothing_answered_is_refused(year: int) -> None:
    message = _refusal(_filer(year, student=None))
    for question in (STUDENT, SUPPORT, PARENT):
        assert question in message
    assert AGE not in message


# Questions 3, 5, 6 and 7 all end at "you don't qualify".
@pytest.mark.parametrize("year", YEARS)
def test_full_time_student_under_half_support_parent_alive_is_barred(year: int) -> None:
    _barred(year, values(_filer(year, student=FT, support=True, parent=True)))


# Question 3 "No, stop here": the other two answers are not needed.
@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("student", [NO, HT])
def test_not_a_full_time_student_keeps_the_refundable_part(
    year: int, student: StudentStatus
) -> None:
    _not_barred(year, values(_filer(year, student=student)))


# Question 5 "No, stop here" and question 6 "No, stop here".
@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize(
    ("support", "parent"), [(False, None), (False, True), (True, False), (None, False)]
)
def test_support_or_parent_answer_no_keeps_the_refundable_part(
    year: int, support: bool | None, parent: bool | None
) -> None:
    _not_barred(year, values(_filer(year, student=FT, support=support, parent=parent)))


@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize(
    ("student", "support", "parent", "asked", "not_asked"),
    [
        (FT, True, None, [PARENT], [STUDENT, SUPPORT]),
        (FT, None, True, [SUPPORT], [STUDENT, PARENT]),
        (None, True, True, [STUDENT], [SUPPORT, PARENT]),
        (FT, None, None, [SUPPORT, PARENT], [STUDENT]),
    ],
)
def test_only_the_open_questions_are_asked(
    year: int,
    student: StudentStatus | None,
    support: bool | None,
    parent: bool | None,
    asked: list[str],
    not_asked: list[str],
) -> None:
    message = _refusal(_filer(year, student=student, support=support, parent=parent))
    for question in asked:
        assert question in message
    for question in not_asked:
        assert question not in message


# Condition 1a: under 18 needs neither the support nor the student answer.
# Wages 6,000 are under every year's standard deduction, so the tax is 0 and
# the nonrefundable 2,500 is worth nothing.
@pytest.mark.parametrize("year", YEARS)
def test_under_18_with_a_parent_alive_is_barred(year: int) -> None:
    got = values(_filer(year, age=17, wages=6000, student=None, parent=True))
    assert got["credits.edu.aotc_refundable"] == 0
    assert got["credits.edu.aotc_nonrefundable"] == 2500
    assert got["tax.total_before_credits"] == 0
    assert got["tax.after_credits"] == 0
    assert got["refund_or_owed"] == REBATE[year]


@pytest.mark.parametrize("year", YEARS)
def test_under_18_with_no_parent_alive_keeps_the_refundable_part(year: int) -> None:
    got = values(_filer(year, age=17, wages=6000, student=None, parent=False))
    assert got["credits.edu.aotc_refundable"] == 1000
    assert got["credits.edu.aotc_nonrefundable"] == 1500
    assert got["tax.after_credits"] == 0
    assert got["refund_or_owed"] == 1000 + REBATE[year]


@pytest.mark.parametrize("year", YEARS)
def test_under_18_is_asked_only_about_a_parent(year: int) -> None:
    message = _refusal(_filer(year, age=17, wages=6000, student=None))
    assert PARENT in message
    for question in (STUDENT, SUPPORT, AGE):
        assert question not in message


# Condition 1b: at 18 the support test applies and the student answer does not.
@pytest.mark.parametrize("year", YEARS)
def test_age_18_under_half_support_is_barred(year: int) -> None:
    _barred(year, values(_filer(year, age=18, student=None, support=True, parent=True)))


@pytest.mark.parametrize("year", YEARS)
def test_age_18_half_or_more_support_keeps_the_refundable_part(year: int) -> None:
    _not_barred(year, values(_filer(year, age=18, student=None, support=False)))


@pytest.mark.parametrize("year", YEARS)
def test_age_18_is_asked_only_about_support(year: int) -> None:
    message = _refusal(_filer(year, age=18, student=None, parent=True))
    assert SUPPORT in message
    for question in (STUDENT, PARENT, AGE):
        assert question not in message


# Condition 1c runs from 19 to 23: both ends are tested like the example at 20.
@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("age", [19, 23])
def test_ages_19_and_23_are_barred(year: int, age: int) -> None:
    _barred(year, values(_filer(year, age=age, student=FT, support=True, parent=True)))


# Question 1 "No, stop here".
@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("age", [24, 40])
def test_age_24_and_over_is_never_asked(year: int, age: int) -> None:
    _not_barred(year, values(_filer(year, age=age, student=None)))


@pytest.mark.parametrize("year", YEARS)
def test_age_24_is_not_barred_whatever_the_answers(year: int) -> None:
    _not_barred(year, values(_filer(year, age=24, student=FT, support=True, parent=True)))


@pytest.mark.parametrize("year", YEARS)
def test_blank_age_is_refused(year: int) -> None:
    message = _refusal(_filer(year, age=None, student=None))
    assert AGE in message


# Condition 2 fails whatever the age.
@pytest.mark.parametrize("year", YEARS)
def test_blank_age_with_no_parent_alive_is_computed(year: int) -> None:
    _not_barred(year, values(_filer(year, age=None, student=None, parent=False)))


@pytest.mark.parametrize("year", YEARS)
def test_blank_age_of_a_filer_marked_65_or_older_is_computed(year: int) -> None:
    got = values(_filer(year, age=None, student=None, person={"is_65_or_older": True}))
    assert got["credits.edu.aotc_refundable"] == 1000
    assert got["credits.edu.aotc_nonrefundable"] == 1500


# Condition 3: a joint return is never barred, and neither spouse is asked.
@pytest.mark.parametrize("year", YEARS)
def test_joint_return_is_never_tested(year: int) -> None:
    spouse: dict[str, object] = {"age_at_year_end": 20, "student_status": None}
    got = values(_filer(year, "mfj", student=None, spouse=spouse))
    assert got["credits.edu.aotc_refundable"] == 1000
    assert got["credits.edu.aotc_nonrefundable"] == 1500
    barred_answers = values(
        _filer(year, "mfj", student=FT, support=True, parent=True, spouse=spouse)
    )
    assert barred_answers["credits.edu.aotc_refundable"] == 1000


# Pub. 970, item 3: head of household and qualifying surviving spouse are not
# joint returns.
@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("status", ["hoh", "qss"])
def test_head_of_household_and_surviving_spouse_are_tested(year: int, status: str) -> None:
    got = values(_filer(year, status, age=22, student=FT, support=True, parent=True))
    assert got["credits.edu.aotc_refundable"] == 0
    assert got["credits.edu.aotc_nonrefundable"] == 2500
    _refusal(_filer(year, status, age=22, student=FT))


# Married filing separately gets no education credit, so nothing is asked.
@pytest.mark.parametrize("year", YEARS)
def test_separate_return_is_not_asked(year: int) -> None:
    got = values(_filer(year, "mfs", age=22, student=None, community_income_allocated=True))
    assert got["credits.edu.aotc"] == 0
    assert got["credits.edu.aotc_refundable"] == 0
    assert got["credits.edu.aotc_nonrefundable"] == 0


# "Can be claimed" and "nobody claims me" play no part in the line 7 test.
@pytest.mark.parametrize("year", YEARS)
def test_unclaimed_dependent_who_is_not_a_student_keeps_the_refundable_part(year: int) -> None:
    got = values(
        _filer(year, can_be_claimed_as_dependent=True, dependency_not_claimed=True)
    )
    assert got["credits.edu.aotc_refundable"] == 1000
    assert got["credits.edu.aotc_nonrefundable"] == 1500


@pytest.mark.parametrize("year", YEARS)
def test_unclaimed_dependent_meeting_the_conditions_is_barred(year: int) -> None:
    got = values(
        _filer(
            year,
            student=FT,
            support=True,
            parent=True,
            can_be_claimed_as_dependent=True,
            dependency_not_claimed=True,
        )
    )
    assert got["credits.edu.aotc_refundable"] == 0
    assert got["credits.edu.aotc_nonrefundable"] == 2500


# A claimed dependent has no education credit at all, so nothing is asked.
@pytest.mark.parametrize("year", YEARS)
def test_claimed_dependent_is_not_asked(year: int) -> None:
    got = values(_filer(year, student=None, can_be_claimed_as_dependent=True))
    assert got["credits.edu.aotc"] == 0
    assert got["credits.edu.aotc_refundable"] == 0


# 2024 head of household, one child, wages 45,000. Standard deduction 21,900;
# taxable income 23,100; Tax Table row 23,100-23,150, head of household: 2,444.
# Barred: line 9 = 2,500, Form 8863 Credit Limit Worksheet line 7 = 2,444.
# Schedule 8812: line 12 2,000; line 13 = 2,444 - 2,444 = 0; line 14 0;
# line 16a 2,000; 16b 1,700; line 19 = 45,000 - 2,500 = 42,500; line 20 6,375;
# line 27 1,700.
def test_barred_credit_uses_up_the_tax_before_the_child_tax_credit() -> None:
    got = values(
        _filer(
            2024, "hoh", wages=45000, student=FT, support=True, parent=True, qualifying_children=1
        )
    )
    assert got["tax.total_before_credits"] == 2444
    assert got["credits.edu.aotc_refundable"] == 0
    assert got["credits.edu.aotc_nonrefundable"] == 2500
    assert got["credits.ctc.final"] == 0
    assert got["credits.actc.final"] == 1700
    assert got["tax.after_credits"] == 0


# Not barred: line 9 = 1,500; Schedule 8812 line 13 = 2,444 - 1,500 = 944;
# line 14 944; line 16a = 2,000 - 944 = 1,056; line 27 = 1,056.
def test_unbarred_credit_leaves_tax_for_the_child_tax_credit() -> None:
    got = values(_filer(2024, "hoh", wages=45000, qualifying_children=1))
    assert got["tax.total_before_credits"] == 2444
    assert got["credits.edu.aotc_refundable"] == 1000
    assert got["credits.edu.aotc_nonrefundable"] == 1500
    assert got["credits.ctc.final"] == 944
    assert got["credits.actc.final"] == 1056
    assert got["tax.after_credits"] == 0


# 2024 single, wages 85,000: Form 8863 line 4 = 90,000 - 85,000 = 5,000; line 6
# = 0.500; line 7 = 1,250. Taxable income 70,400; Tax Table row 70,400-70,450,
# Single: 10,547. With tax above line 7 the bar does not change the bottom line.
def test_phased_out_credit_barred() -> None:
    got = values(_filer(2024, age=22, wages=85000, student=FT, support=True, parent=True))
    assert got["credits.edu.aotc"] == 1250
    assert got["credits.edu.aotc_refundable"] == 0
    assert got["credits.edu.aotc_nonrefundable"] == 1250
    assert got["tax.total_before_credits"] == 10547
    assert got["tax.after_credits"] == 9297
    assert got["refund_or_owed"] == -9297


def test_phased_out_credit_not_barred() -> None:
    got = values(_filer(2024, age=22, wages=85000))
    assert got["credits.edu.aotc_refundable"] == 500
    assert got["credits.edu.aotc_nonrefundable"] == 750
    assert got["tax.after_credits"] == 9797
    assert got["refund_or_owed"] == -9297


# Without an American opportunity credit there is nothing to decide.
@pytest.mark.parametrize("year", YEARS)
def test_lifetime_learning_only_is_not_asked(year: int) -> None:
    got = values(
        _filer(year, student=None, education_students=[], llc_expenses=Decimal(5000))
    )
    assert got["credits.edu.aotc"] == 0
    assert got["credits.edu.llc"] == 1000


@pytest.mark.parametrize("year", YEARS)
def test_no_education_expenses_is_not_asked(year: int) -> None:
    got = values(_filer(year, student=None, education_students=[]))
    assert got["credits.edu.aotc"] == 0
    assert got["tax.after_credits"] == TAX[year]


def _form(**fields: str) -> TaxReturnInput:
    base = {"tax_year": "2024", "filing_status": "single", "p_first": "A", "p_last": "B"}
    return parse_tax_input_from_form(FormData({**base, **fields}), YEARS)


@pytest.mark.parametrize(
    ("posted", "answer"), [("yes", True), ("no", False), ("", None), (None, None)]
)
def test_the_two_answers_are_read_from_the_form(posted: str | None, answer: bool | None) -> None:
    support = _form() if posted is None else _form(aotc_support=posted)
    assert support.earned_income_under_half_support is answer
    assert support.parent_alive_at_year_end is None
    parent = _form() if posted is None else _form(aotc_parent_alive=posted)
    assert parent.parent_alive_at_year_end is answer
    assert parent.earned_income_under_half_support is None


@pytest.mark.parametrize("page", ["calculate", "whatif"])
def test_both_pages_ask_the_two_questions(page: str) -> None:
    text = (PAGES / f"{page}.html").read_text()
    card = text.split("<h2>Education Credits (Form 8863)</h2>")[1].split('<div class="card')[0]
    for name in ("aotc_support", "aotc_parent_alive"):
        select = card.split(f'name="{name}"')[1].split("</select>")[0]
        for option in ('value=""', 'value="no"', 'value="yes"'):
            assert option in select
    primary_label = text.split('name="p_student"')[0].rsplit("<label>", 1)[1]
    assert "refundable American opportunity credit at ages 19 to 23" in primary_label
    # A spouse is never tested: a joint return keeps the refundable part.
    spouse_label = text.split('name="s_student"')[0].rsplit("<label>", 1)[1]
    assert "American opportunity" not in spouse_label


def test_calculate_route_asks_then_computes() -> None:
    init_db()
    client = TestClient(app, base_url="http://localhost")
    client.cookies.set("csrf", "aotc-csrf")
    data = {
        "csrf_token": "aotc-csrf",
        "tax_year": "2024",
        "filing_status": "single",
        "p_first": "A",
        "p_last": "B",
        "p_age": "20",
        "p_student": "full",
        "p_w2_0_wages": "30000",
        "edu_0_expenses": "4000",
    }
    refused = client.post("/calculate", data=data, follow_redirects=False)
    assert refused.status_code == 400
    # The page itself names the form line, so match the part only the refusal has.
    assert (
        "Still needed: whether your earned income was less than half of your support; "
        "whether a parent of yours was alive at the end of the year"
    ) in unescape(refused.text)

    answered = client.post(
        "/calculate",
        data={**data, "aotc_support": "yes", "aotc_parent_alive": "yes"},
        follow_redirects=False,
    )
    assert answered.status_code == 303
    runs, _ = list_return_runs(page=1, page_size=1)
    exported = client.get(f"/runs/{runs[0]['id']}/export/json").json()
    # Form 8863 line 7 = 2,500, all of it nonrefundable: tax 1,619 - 1,619 = 0.
    assert Decimal(exported["output"]["education_credits"]) == 2500
    assert Decimal(exported["output"]["federal_tax"]) == 0
    assert Decimal(exported["output"]["refund_or_owed"]) == 0
    results = {node["rule_id"]: node["result"]["value"] for node in exported["trace"]}
    assert Decimal(results["fed.2024.credits.edu.aotc_refundable"]) == 0
    assert Decimal(results["fed.2024.credits.edu.aotc_nonrefundable"]) == 2500
    snapshot = exported["input_snapshot"]
    assert snapshot["earned_income_under_half_support"] is True
    assert snapshot["parent_alive_at_year_end"] is True


# Instructions for Form 8615 (2021-2025), "Certain January 1 birthdays": a child
# born on January 1 is considered one year older at the end of the year (2024:
# born January 1, 2007 is 18; 2006 is 19; 2001 is 24), and IRC 25A(i) bars the
# refundable part for the child that form is for. The age is taken as entered,
# so the pages say which age to enter. 2024, single, wages 6,000 (under the
# 14,600 standard deduction, so no tax), expenses 4,000, a parent alive. Form
# 8863 line 7 = 2,000 + 25% x 2,000 = 2,500. Barred: line 8 = 0, line 9 = 2,500,
# refund 0. Not barred: line 8 = 2,500 x 0.40 = 1,000, line 9 = 1,500, refund 1,000.
# Each pair of rows is the calendar age and the age such a filer counts as.
@pytest.mark.parametrize(
    ("student", "support", "age", "refundable"),
    [
        (FT, True, 23, 0),
        (FT, True, 24, 1000),
        (FT, False, 17, 0),
        (FT, False, 18, 1000),
        (NO, True, 18, 0),
        (NO, True, 19, 1000),
    ],
)
def test_january_1_birthday_gets_the_refund_at_the_age_it_counts_as(
    student: StudentStatus, support: bool, age: int, refundable: int
) -> None:
    got = values(_filer(2024, age=age, wages=6000, student=student, support=support, parent=True))
    assert got["credits.edu.aotc_refundable"] == refundable
    assert got["credits.edu.aotc_nonrefundable"] == 2500 - refundable
    assert got["tax.total_before_credits"] == 0
    assert got["refund_or_owed"] == refundable


@pytest.mark.parametrize("page", ["calculate", "whatif"])
def test_line_7_block_says_which_age_a_january_1_birthday_enters(page: str) -> None:
    text = (PAGES / f"{page}.html").read_text()
    block = text.split("(Form 8863 line 7)</h3>")[1].split("</p>")[0]
    assert "Born on January 1?" in block
    assert "one year older at the end of the year" in block
    assert "enter that age under Age at Year End" in block


def test_the_known_limit_is_gone() -> None:
    calculate = (PAGES / "calculate.html").read_text()
    notice = calculate.split("Not Calculated")[1].split("</ul>")[0]
    roadmap = Path("ROADMAP.md").read_text().split("### M41")[1].split("## Phase")[0]
    for text in (notice, roadmap):
        assert "under-24 test" not in text
        assert "Other filers under 24 are not tested" not in text
        assert "Others under 24 are not tested" not in text


@pytest.mark.parametrize("year", YEARS)
def test_rule_descriptions_name_the_instructions(year: int) -> None:
    rules = Path(f"rule_packs/federal/{year}/federal_{year}_rules.yaml").read_text()
    assert "unclaimed dependent under 24" not in rules
    assert (
        "none for a filer under 24 who meets the conditions in the Form 8863 line 7 "
        "instructions"
    ) in rules
    assert "line 7 minus line 8" in rules
