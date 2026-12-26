# SPDX-License-Identifier: AGPL-3.0-or-later
"""Regressions from the final review of the 2021-2025 federal packs.

Expected figures are worked from the statute, form or instructions named above
each test. All household data is synthetic.
"""

import re
from decimal import Decimal
from html import unescape
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.datastructures import FormData

from app.engine.calculator import CalculationEngine
from app.engine.scenario_checks import UnsupportedScenarioError, result_notices
from app.models.domain import (
    AdjustmentsData,
    EducationExpenseData,
    Form1099NECData,
    ReturnRun,
    StudentStatus,
    TaxReturnInput,
    TinType,
    W2Data,
)
from app.route_helpers.form_parsing import parse_tax_input_from_form
from app.services.database import init_db
from app.services.form_mapper import map_return_run
from main import app
from tests.test_historical_federal import PACKS, YEARS, make, values

PAGES = Path("app/templates/pages")


def _pay(wages: int, **extra: Any) -> dict[str, Any]:
    return {"w2s": [W2Data(wages=Decimal(wages))], **extra}


def _form(**fields: str) -> Any:
    base = {"tax_year": "2024", "filing_status": "single", "p_first": "A", "p_last": "B"}
    return parse_tax_input_from_form(FormData({**base, **fields}), YEARS)


def _eic(inputs: Any) -> Decimal:
    return values(inputs)["credits.eic.final"]


# 1. IRC 32(c)(1)(B): a qualifying child of another taxpayer gets no EIC, whether
# or not anyone can claim them as a dependent.
@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("children", [0, 1])
def test_qualifying_child_of_another_gets_no_eic(year: int, children: int) -> None:
    age = 22 if children else 26
    inputs = make(
        year,
        "single",
        8000,
        primary={"age_at_year_end": age},
        eic_only_children=children,
        qualifying_child_of_another=True,
    )
    assert _eic(inputs) == 0


@pytest.mark.parametrize("year", YEARS)
def test_qualifying_child_answer_counts_through_the_web_form(year: int) -> None:
    fields = {"tax_year": str(year), "p_age": "22", "p_w2_0_wages": "12000", "eip3": "0"}
    yes = _form(**fields, eic_only_children="1", qc_of_another="yes")
    no = _form(**fields, eic_only_children="1", qc_of_another="no")
    assert _eic(yes) == 0
    assert _eic(no) > 3000


@pytest.mark.parametrize("children", [0, 1])
def test_unanswered_qualifying_child_question_is_asked(children: int) -> None:
    inputs = make(
        2024,
        "single",
        8000,
        primary={"age_at_year_end": 30},
        eic_only_children=children,
        qualifying_child_of_another=None,
    )
    with pytest.raises(UnsupportedScenarioError, match="qualifying child of"):
        values(inputs)


# IRC 152(c)(1)(E) and Pub. 596: spouses who file jointly to claim the EIC are
# nobody's qualifying child.
@pytest.mark.parametrize("answer", [None, True, False])
def test_joint_filers_are_not_barred_as_qualifying_children(answer: bool | None) -> None:
    inputs = make(
        2024,
        "mfj",
        12000,
        primary={"age_at_year_end": 22},
        spouse={"age_at_year_end": 22},
        eic_only_children=1,
        qualifying_child_of_another=answer,
    )
    assert _eic(inputs) > 3000


@pytest.mark.parametrize("page", ["calculate", "whatif"])
def test_both_pages_ask_the_qualifying_child_question(page: str) -> None:
    text = (PAGES / f"{page}.html").read_text()
    assert 'name="qc_of_another"' in text
    assert "If someone can claim you and you have a child" not in text


# 2. Form 8863 instructions, line 7: the refundable part is lost only by a filer
# under 24 who is not filing jointly.
def _aotc(year: int, status: str, age: int | None, **fields: Any) -> Any:
    return make(
        year,
        status,
        15000,
        primary=_pay(15000, age_at_year_end=age),
        can_be_claimed_as_dependent=True,
        dependency_not_claimed=True,
        education_students=[EducationExpenseData(qualified_expenses=Decimal(4000))],
        **fields,
    )


@pytest.mark.parametrize("year", YEARS)
def test_blank_age_is_asked_for_the_refundable_education_credit(year: int) -> None:
    with pytest.raises(UnsupportedScenarioError, match="age at year end"):
        values(_aotc(year, "single", None))


@pytest.mark.parametrize("year", YEARS)
def test_joint_return_keeps_the_refundable_education_credit(year: int) -> None:
    got = values(_aotc(year, "mfj", 22, spouse={"age_at_year_end": 30}))
    assert got["credits.edu.aotc_refundable"] == 1000


# 3. The claimable filer's own EIC child goes in the EIC-children field.
def test_gap_c_advice_keeps_the_eic_child() -> None:
    page = (PAGES / "calculate.html").read_text()
    line = next(x for x in page.splitlines() if "cannot claim dependents" in x)
    assert 'name="claimed_dependent"' in line
    assert "EIC children field" in line
    assert "If someone can claim you, count every EIC child here" in page


# 4. IRC 25B(c): no saver's credit under age 18 or for a full-time student.
def _saver(year: int, age: int | None, student: StudentStatus | None) -> Any:
    primary = _pay(
        20000, age_at_year_end=age, student_status=student, retirement_savings_contributions=2000
    )
    return make(year, "single", 20000, primary=primary)


@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize(
    ("age", "student"), [(16, StudentStatus.NOT_A_STUDENT), (20, StudentStatus.FULL_TIME)]
)
def test_savers_credit_barred_under_18_and_for_full_time_students(
    year: int, age: int, student: StudentStatus
) -> None:
    assert values(_saver(year, age, student))["credits.saver.final"] == 0


@pytest.mark.parametrize(
    ("age", "student"), [(None, StudentStatus.NOT_A_STUDENT), (30, None)]
)
def test_savers_credit_asks_for_blank_age_or_student_status(
    age: int | None, student: StudentStatus | None
) -> None:
    with pytest.raises(UnsupportedScenarioError, match="saver"):
        values(_saver(2024, age, student))


def test_savers_credit_for_an_eligible_adult() -> None:
    got = values(_saver(2024, 30, StudentStatus.HALF_TIME))
    assert got["credits.saver.final"] > 0


# Pub. 596 (2021), Rule 11: a specified (half-time) student needs age 24.
@pytest.mark.parametrize(
    ("status", "allowed"),
    [
        (StudentStatus.NOT_A_STUDENT, True),
        (StudentStatus.HALF_TIME, False),
        (StudentStatus.FULL_TIME, False),
    ],
)
def test_2021_childless_student_age_rule(status: StudentStatus, allowed: bool) -> None:
    inputs = make(2021, "single", 8000, primary={"age_at_year_end": 20, "student_status": status})
    assert (_eic(inputs) > 0) is allowed


def test_2021_childless_young_filer_is_asked_about_study() -> None:
    with pytest.raises(UnsupportedScenarioError, match="student"):
        values(make(2021, "single", 8000, primary={"age_at_year_end": 20, "student_status": None}))


@pytest.mark.parametrize("status", ["single", "hoh", "qss"])
def test_blank_age_is_asked_for_any_childless_eic(status: str) -> None:
    with pytest.raises(UnsupportedScenarioError, match="age at year end"):
        values(make(2024, status, 8000, primary={"age_at_year_end": None}))


def test_student_answer_is_read_from_the_form() -> None:
    assert _form(p_student="full").taxpayers[0].student_status == StudentStatus.FULL_TIME
    assert _form(p_student="").taxpayers[0].student_status is None
    for page in ("calculate", "whatif"):
        assert 'name="p_student"' in (PAGES / f"{page}.html").read_text()


# 5. IRC 7703(b)(3) and 32(d)(2)(B): living apart for the last 6 months is enough.
def _hoh(year: int, **fields: Any) -> Any:
    fields.setdefault("qualifying_children", 1)
    return make(
        year,
        "hoh",
        25000,
        primary=_pay(25000, age_at_year_end=30),
        nonresident_alien_spouse=True,
        state_of_residence="GA",
        adjustments=AdjustmentsData(student_loan_interest=Decimal(2000)),
        llc_expenses=Decimal(5000),
        advance_child_tax_credit=Decimal(0),
        **fields,
    )


@pytest.mark.parametrize("year", YEARS)
def test_spouse_gone_for_the_last_six_months(year: int) -> None:
    got = values(_hoh(year, lived_apart_last_6_months=True))
    assert got["credits.eic.final"] > 0
    assert got["adjustments.student_loan"] == 2000
    assert got["credits.edu.llc"] > 0


def test_last_six_months_is_read_from_the_form() -> None:
    assert _form(lived_apart_6="1").lived_apart_last_6_months
    assert 'name="lived_apart_6"' in (PAGES / "calculate.html").read_text()


def test_separate_filer_social_security_still_needs_all_year() -> None:
    got = values(
        make(2024, "mfs", 30000, lived_apart_last_6_months=True, community_income_allocated=True)
    )
    assert got["adjustments.ira"] == 0
    flags = CalculationEngine(
        PACKS[2024],
        make(2024, "mfs", 30000, lived_apart_last_6_months=True, community_income_allocated=True),
    )
    flags.run()
    assert flags.resolved["input.flag.lived_apart"] == 0


# IRC 7703(b)(1) needs a child; a dependent parent in care does not count.
def test_married_head_of_household_needs_a_child_not_a_care_person() -> None:
    got = values(
        _hoh(
            2024,
            qualifying_children=0,
            lived_apart_all_year=True,
            dependent_care_qualifying_persons=1,
        )
    )
    assert got["adjustments.student_loan"] == 0


# 6. Pub. 596 Rule 8: children under 19 count for the EIC.
def test_eic_children_label_names_teenagers() -> None:
    text = (PAGES / "calculate.html").read_text()
    label = text.split('name="eic_only_children"')[0][-700:]
    assert "17 or 18" in label


# 7. Schedule 8812 instructions: the filer (and spouse) need an SSN or ITIN.
@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("status", ["single", "mfj"])
def test_no_child_or_other_dependent_credit_without_a_tin(year: int, status: str) -> None:
    extra: dict[str, Any] = {"spouse": {"tin_type": TinType.NONE}} if status == "mfj" else {}
    primary = _pay(30000, age_at_year_end=30)
    if status == "single":
        primary["tin_type"] = TinType.NONE
    got = values(
        make(
            year,
            status,
            30000,
            primary=primary,
            qualifying_children=1,
            other_dependents=1,
            **extra,
        )
    )
    assert got["credits.ctc.final"] == 0
    assert got["credits.actc.final"] == 0


# 8. The under-24 test is applied from the filer's answers, so neither text
# lists it as a limit and the page asks the two questions.
def test_gap_e_text_is_current() -> None:
    for path in (PAGES / "calculate.html", Path("ROADMAP.md")):
        text = path.read_text()
        assert "no under-24 test" not in text
        assert "under 24 are not tested" not in text
    page = (PAGES / "calculate.html").read_text()
    assert 'name="aotc_support"' in page
    assert 'name="aotc_parent_alive"' in page


# Notes: the 2021 rebate worksheet skips the dependent question on a joint return.
def test_2021_rebate_on_a_claimable_joint_return() -> None:
    got = values(make(2021, "mfj", 30000, can_be_claimed_as_dependent=True))
    assert got["credits.rebate.final"] == 2800


# Form 1040 line 13 is the QBI deduction, never the standard deduction.
@pytest.mark.parametrize("year", YEARS)
def test_standard_deduction_is_not_line_13(year: int) -> None:
    run = CalculationEngine(PACKS[year], make(year, "single", 50000)).run()
    assert not any(t.form_line == "1040 Line 13" for t in run.trace)
    assert "line_13" not in map_return_run(run).form_1040.model_dump()
    assert '"Standard deduction", packet' not in (PAGES / "forms_view.html").read_text()


@pytest.mark.parametrize(
    ("year", "labels"),
    [(2021, ["1", "12c", "27a"]), (2024, ["1a", "12", "27"]), (2025, ["11a", "12e", "27a"])],
)
def test_form_view_uses_the_line_numbers_of_the_year(year: int, labels: list[str]) -> None:
    from jinja2 import Environment, FileSystemLoader

    packet = map_return_run(CalculationEngine(PACKS[year], make(year, "single", 50000)).run())
    env = Environment(loader=FileSystemLoader("app/templates"), autoescape=True)
    html = env.get_template("pages/forms_view.html").render(
        packet=packet, run=None, request=SimpleNamespace(url=SimpleNamespace(path="/"))
    )
    for label in labels:
        assert f"<strong>{label}</strong>" in html


# Sweep: an answer is never ignored, and a blank that decides a figure is asked.
@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"dependency_not_claimed": True}, "Someone can claim me"),
        ({"dependent_care_expenses": Decimal(3000)}, "Qualifying Persons"),
        ({"nonresident_spouse_election": True}, "joint return"),
        ({"qualifying_children_under_6": 1}, "Children Under 6"),
    ],
)
def test_contradicting_answers_are_refused(fields: dict[str, Any], message: str) -> None:
    with pytest.raises(UnsupportedScenarioError, match=message):
        values(make(2024, "single", 50000, **fields))


def test_age_65_counts_without_the_box() -> None:
    by_age = values(make(2024, "single", 40000, primary=_pay(40000, age_at_year_end=70)))
    by_box = values(make(2024, "single", 40000, primary=_pay(40000, is_65_or_older=True)))
    assert by_age["taxable_income"] == by_box["taxable_income"]


def test_65_box_with_a_young_age_is_refused() -> None:
    primary = _pay(40000, age_at_year_end=40, is_65_or_older=True)
    with pytest.raises(UnsupportedScenarioError, match="65"):
        values(make(2024, "single", 40000, primary=primary))


def test_blank_age_is_asked_when_it_limits_the_ira_deduction() -> None:
    adjustments = AdjustmentsData(ira_contributions=Decimal(7500))
    with pytest.raises(UnsupportedScenarioError, match="IRA"):
        values(
            make(
                2024,
                "single",
                50000,
                primary={"age_at_year_end": None},
                adjustments=adjustments,
            )
        )
    fifty = make(
        2024, "single", 50000, primary=_pay(50000, age_at_year_end=55), adjustments=adjustments
    )
    assert values(fifty)["adjustments.ira"] == 7500


@pytest.mark.parametrize("page", ["calculate", "whatif"])
def test_active_duty_can_be_entered(page: str) -> None:
    assert _form(p_active="1").taxpayers[0].is_active_duty_military
    assert 'name="p_active"' in (PAGES / f"{page}.html").read_text()


@pytest.mark.parametrize(
    "item",
    [
        "married head of household living with",
        "without an SSN or ATIN",
        "separated spouse",
        "foster or homeless youth",
    ],
)
def test_remaining_limits_are_listed(item: str) -> None:
    notice = (PAGES / "calculate.html").read_text().split("Not Calculated")[1].split("</ul>")[0]
    assert item in notice
    assert item in Path("ROADMAP.md").read_text().split("### M41")[1].split("## Phase")[0]


# Pub. 590-A, "What Is Compensation?": self-employment income counts only after
# the deductible part of self-employment tax (IRC 219(f)(1), 401(c)(2)).
@pytest.mark.parametrize("year", YEARS)
def test_ira_compensation_is_reduced_by_deductible_se_tax(year: int) -> None:
    got = values(
        make(
            year,
            "single",
            primary={"form_1099_necs": [Form1099NECData(nonemployee_compensation=Decimal(6000))]},
            other_income=Decimal(40000),
            adjustments=AdjustmentsData(ira_contributions=Decimal(6000)),
        )
    )
    # 6,000 x 92.35% x 15.3% = 848, half deductible = 424.
    assert got["adjustments.ira"] == 5576


# Form 8863 instructions, Table 1, "TIN needed by filing due date": the American
# opportunity credit needs the filers' and the student's number; the lifetime
# learning credit needs only the student's (IRC 25A(g)(1) as it reads for
# 2021-2025).
def _spouse_without_tin(year: int, **fields: Any) -> Any:
    return make(
        year,
        "mfj",
        primary=_pay(60000),
        spouse={"tin_type": TinType.NONE},
        **fields,
    )


def test_lifetime_learning_refund_with_a_spouse_without_a_tin() -> None:
    primary = {"w2s": [W2Data(wages=Decimal(60000), federal_withheld=Decimal(4000))]}
    inputs = make(
        2024,
        "mfj",
        primary=primary,
        spouse={"tin_type": TinType.NONE},
        llc_expenses=Decimal(5000),
    )
    run = CalculationEngine(PACKS[2024], inputs).run()
    assert run.output.education_credits == 1000
    assert run.output.refund_or_owed == 1765


@pytest.mark.parametrize("year", YEARS)
def test_lifetime_learning_credit_survives_a_spouse_without_a_tin(year: int) -> None:
    got = values(_spouse_without_tin(year, llc_expenses=Decimal(5000)))
    assert got["credits.edu.llc"] == 1000


@pytest.mark.parametrize("year", YEARS)
def test_only_the_american_opportunity_credit_needs_the_filers_tin(year: int) -> None:
    got = values(
        _spouse_without_tin(
            year,
            llc_expenses=Decimal(5000),
            education_students=[EducationExpenseData(qualified_expenses=Decimal(4000))],
        )
    )
    assert got["credits.edu.aotc"] == 0
    assert got["credits.edu.aotc_refundable"] == 0
    assert got["credits.edu.aotc_nonrefundable"] == 0
    assert got["credits.edu.llc"] == 1000


@pytest.mark.parametrize("year", YEARS)
def test_no_american_opportunity_credit_without_a_tin(year: int) -> None:
    inputs = make(
        year,
        "single",
        primary=_pay(60000, tin_type=TinType.NONE),
        education_students=[EducationExpenseData(qualified_expenses=Decimal(4000))],
    )
    got = values(inputs)
    assert got["credits.edu.aotc"] == 0
    assert got["credits.edu.aotc_refundable"] == 0
    assert got["credits.edu.aotc_nonrefundable"] == 0


def _llc_notices(inputs: Any) -> list[str]:
    return [n for n in result_notices(inputs) if n.startswith("Lifetime learning credit")]


@pytest.mark.parametrize("year", YEARS)
def test_lifetime_learning_notice_when_someone_has_no_tin(year: int) -> None:
    (notice,) = _llc_notices(_spouse_without_tin(year, llc_expenses=Decimal(5000)))
    assert "only if the student has an SSN or ITIN" in notice
    assert "does not ask who the student is" in notice
    # Form 8863 instructions, "Who cannot claim a credit", item 5: every year.
    assert "by the due date of the return (including extensions)" in notice


@pytest.mark.parametrize("tin", [TinType.SSN, TinType.ITIN])
def test_no_lifetime_learning_notice_when_everyone_has_a_number(tin: TinType) -> None:
    inputs = make(2024, "mfj", 60000, spouse={"tin_type": tin}, llc_expenses=Decimal(5000))
    assert not _llc_notices(inputs)


def test_no_lifetime_learning_notice_without_lifetime_learning_expenses() -> None:
    students = [EducationExpenseData(qualified_expenses=Decimal(4000))]
    assert not _llc_notices(_spouse_without_tin(2024, education_students=students))


# Form 8863 instructions, "Who Can Claim an Education Credit": the student is the
# filer, the spouse on a joint return or a dependent claimed on the return. "Who
# cannot claim a credit", item 5 (2021-2025): no credit if the student has no TIN
# by the due date. When every filer is marked "None yet" and no dependent is
# entered, no student can have one, so the lifetime learning credit is zero.
def _withheld(wages: int, withheld: int, **extra: Any) -> dict[str, Any]:
    w2 = W2Data(wages=Decimal(wages), federal_withheld=Decimal(withheld))
    return {"w2s": [w2], **extra}


def _run_return(inputs: TaxReturnInput) -> ReturnRun:
    return CalculationEngine(PACKS[inputs.tax_year], inputs).run()


# Issue #98 example. Wages 60,000 less the standard deduction; Tax Table tax for
# single filers; no credit; 9,000 withheld. Before the fix each refund was 1,000 more.
@pytest.mark.parametrize(
    ("year", "tax", "refund"),
    [
        (2021, 6193, 2807),
        (2022, 5974, 3026),
        (2023, 5466, 3534),
        (2024, 5219, 3781),
        (2025, 5075, 3925),
    ],
)
def test_no_lifetime_learning_credit_for_a_lone_filer_without_a_tin(
    year: int, tax: int, refund: int
) -> None:
    inputs = make(
        year,
        "single",
        primary=_withheld(60000, 9000, tin_type=TinType.NONE),
        llc_expenses=Decimal(5000),
    )
    engine = CalculationEngine(PACKS[year], inputs)
    run = engine.run()
    assert engine.resolved[f"fed.{year}.credits.edu.llc_tentative"] == 1000
    assert engine.resolved[f"fed.{year}.credits.edu.llc"] == 0
    assert engine.resolved[f"fed.{year}.tax.brackets"] == tax
    assert run.output.education_credits == 0
    assert run.output.total_credits == 0
    assert run.output.refund_or_owed == refund


@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("tin", [TinType.SSN, TinType.ITIN])
def test_lone_filer_with_a_number_keeps_the_lifetime_learning_credit(
    year: int, tin: TinType
) -> None:
    inputs = make(
        year, "single", primary=_pay(60000, tin_type=tin), llc_expenses=Decimal(5000)
    )
    assert values(inputs)["credits.edu.llc"] == 1000


@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("status", ["hoh", "qss"])
def test_no_lifetime_learning_credit_without_a_tin_or_a_dependent(year: int, status: str) -> None:
    inputs = make(
        year, status, primary=_pay(60000, tin_type=TinType.NONE), llc_expenses=Decimal(5000)
    )
    assert values(inputs)["credits.edu.llc"] == 0


@pytest.mark.parametrize("year", YEARS)
def test_no_lifetime_learning_credit_when_neither_spouse_has_a_tin(year: int) -> None:
    none = {"tin_type": TinType.NONE}
    inputs = make(
        year, "mfj", primary=_pay(60000, **none), spouse=none, llc_expenses=Decimal(5000)
    )
    assert values(inputs)["credits.edu.llc"] == 0


def test_refund_when_neither_spouse_has_a_tin() -> None:
    # 2024 joint: 60,000 - 29,200 = 30,800; Tax Table 3,235; 4,000 withheld.
    inputs = make(
        2024,
        "mfj",
        primary=_withheld(60000, 4000, tin_type=TinType.NONE),
        spouse={"tin_type": TinType.NONE},
        llc_expenses=Decimal(5000),
    )
    run = CalculationEngine(PACKS[2024], inputs).run()
    assert run.output.education_credits == 0
    assert run.output.refund_or_owed == 765


# A dependent may be the student and the app does not ask for a dependent's
# number, so the credit stays and the notice asks the filer to check.
@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("dependents", [{"qualifying_children": 1}, {"other_dependents": 1}])
def test_lifetime_learning_credit_stays_when_a_dependent_may_be_the_student(
    year: int, dependents: dict[str, Any]
) -> None:
    inputs = make(
        year,
        "hoh",
        primary=_pay(60000, tin_type=TinType.NONE),
        llc_expenses=Decimal(5000),
        **dependents,
    )
    assert values(inputs)["credits.edu.llc"] == 1000
    (notice,) = _llc_notices(inputs)
    assert "does not ask who the student is" in notice


def test_claimable_filer_without_a_tin_gets_no_lifetime_learning_credit() -> None:
    inputs = make(
        2024,
        "single",
        primary=_pay(60000, tin_type=TinType.NONE),
        llc_expenses=Decimal(5000),
        can_be_claimed_as_dependent=True,
        dependency_not_claimed=True,
    )
    assert values(inputs)["credits.edu.llc"] == 0


# Form 8863 lines 10-18: 12,000 is capped at 10,000; 20% is 2,000; MAGI 85,000
# leaves (90,000 - 85,000) / 10,000 = 0.500, so 1,000. Without a number, zero.
@pytest.mark.parametrize(("tin", "credit"), [(TinType.SSN, 1000), (TinType.NONE, 0)])
def test_tin_rule_applies_after_the_phaseout(tin: TinType, credit: int) -> None:
    inputs = make(
        2024, "single", primary=_pay(85000, tin_type=tin), llc_expenses=Decimal(12000)
    )
    assert values(inputs)["credits.edu.llc"] == credit


@pytest.mark.parametrize("year", YEARS)
def test_notice_says_the_lifetime_learning_credit_is_not_allowed(year: int) -> None:
    inputs = make(
        year, "single", primary=_pay(60000, tin_type=TinType.NONE), llc_expenses=Decimal(5000)
    )
    (notice,) = _llc_notices(inputs)
    assert "not allowed on this return" in notice
    assert "by the due date of the return (including extensions)" in notice
    assert "Every filer here is marked 'None yet' and no dependents are entered" in notice
    assert "count that dependent under Qualifying Children or Other Dependents" in notice
    assert "check this yourself" not in notice


def test_a_joint_return_entered_with_one_person_is_not_decided() -> None:
    inputs = make(
        2024, "mfj", primary=_pay(60000, tin_type=TinType.NONE), llc_expenses=Decimal(5000)
    )
    inputs.taxpayers = inputs.taxpayers[:1]
    assert values(inputs)["credits.edu.llc"] == 1000
    (notice,) = _llc_notices(inputs)
    assert "does not ask who the student is" in notice


def test_calculate_page_and_roadmap_state_the_education_limit() -> None:
    page = (PAGES / "calculate.html").read_text()
    limits = page.split("Not Calculated")[1].split("</ul>")[0]
    roadmap = Path("ROADMAP.md").read_text().split("### M41")[1].split("## Phase")[0]
    for text in (limits, roadmap):
        assert "by the due date of the return, including extensions" in text
        assert "for 2022-2025" not in text.split("Education credits:")[1].split("\n")[0]
        assert "every filer is marked 'None yet' and no dependents are entered" in text
        assert "not a US citizen, national or resident alien has no field" in text


# Issue #98 item 3: a saved run shows its notices.
def test_notices_are_shown_on_a_saved_run() -> None:
    from app.route_helpers.db_state import load_latest_run

    text = "only if the student has an SSN or ITIN"
    _post("/calculate", s_tin="none", llc_expenses="5000")
    with_notice = load_latest_run()
    _post("/calculate", llc_expenses="5000")
    without_notice = load_latest_run()
    assert with_notice is not None and without_notice is not None
    assert with_notice.id != without_notice.id
    client = TestClient(app, base_url="http://localhost")
    shown = client.get(f"/runs/{with_notice.id}")
    assert shown.status_code == 200
    assert text in unescape(shown.text)
    assert text not in unescape(client.get(f"/runs/{without_notice.id}").text)


# A custom variant is a copy: it keeps the rules it was copied with, and the
# notices and the list on the calculate page describe the standard pack.
def test_rule_pack_variant_field_says_a_custom_variant_is_a_copy() -> None:
    text = (PAGES / "calculate.html").read_text()
    block = text.split('name="pack_variant"')[1].split("</div>")[0]
    assert "keeps the rules it was copied with" in block
    assert "does not get later fixes to the standard pack" in block
    assert "clone the standard pack again after an update" in block


# A saved run is sealed: its figures are those of the pack version it names.
def test_run_page_says_a_saved_run_keeps_its_pack_version() -> None:
    from app.route_helpers.db_state import load_latest_run

    _post("/calculate")
    run = load_latest_run()
    assert run is not None
    shown = unescape(TestClient(app, base_url="http://localhost").get(f"/runs/{run.id}").text)
    assert f"with rule pack {run.rule_pack_version}." in shown
    assert "keeps the figures of that pack version" in shown
    assert "calculate the return again" in shown


def test_zero_credit_notice_is_shown_with_the_result() -> None:
    page = _post(
        "/calculate",
        filing_status="single",
        p_tin="none",
        llc_expenses="5000",
        s_first="",
        s_last="",
    )
    assert "Lifetime learning credit: not allowed on this return" in page


# Issue #98 item 3: the what-if page can now say who has no number.
def test_what_if_page_asks_the_taxpayer_id_type() -> None:
    text = (PAGES / "whatif.html").read_text()
    assert 'name="p_tin"' in text
    assert 'name="s_tin"' in text


# The Form 8863 line 7 block tells most filers to skip it, so nothing that
# every filer must answer may sit under its heading.
def test_what_if_household_fields_are_not_under_the_line_7_heading() -> None:
    page = TestClient(app, base_url="http://localhost").get("/whatif").text
    cards = {
        found.group(1): body
        for body in page.split('<div class="card')[1:]
        if (found := re.match(r'[^>]*id="([\w-]+)"', body))
    }
    education = cards["whatif-education"]
    heading = education.index("(Form 8863 line 7)</h3>")
    assert education.index('name="llc_expenses"') < heading
    assert heading < education.index('name="aotc_support"')
    assert heading < education.index('name="aotc_parent_alive"')
    assert re.findall(r'name="(\w+)"', education[heading:]) == [
        "aotc_support",
        "aotc_parent_alive",
    ]
    for name in ("children_under_6", "advance_ctc", "eip3"):
        assert f'name="{name}"' in cards["whatif-dependents"]
    # The earned income credit's main-home answer sits with the other
    # household answers above the taxpayer sections.
    household = page.split('name="qc_of_another"')[1].split('id="whatif-primary"')[0]
    assert 'name="no_us_home"' in household
    for name in ("no_us_home", "children_under_6", "advance_ctc", "eip3"):
        assert page.count(f'name="{name}"') == 1


# Pub. 596, Rule 8, "Foster child" (2021-2025).
@pytest.mark.parametrize("page", ["calculate", "whatif"])
def test_qualifying_child_question_defines_a_foster_parent(page: str) -> None:
    text = (PAGES / f"{page}.html").read_text()
    block = text.split('name="qc_of_another"')[1].split("</div>")[0]
    assert "authorized placement agency or a court order placed you with them" in block


# Issue #105 item 2. Pub. 501, Dependent Taxpayer Test: a filer who can be
# claimed cannot claim dependents, so only the filer (and a spouse on a joint
# return) can be the student.
def _claimable(
    year: int, rows: int, *, unclaimed: bool = True, status: str = "single", **fields: Any
) -> TaxReturnInput:
    students = [EducationExpenseData(qualified_expenses=Decimal(4000)) for _ in range(rows)]
    return make(
        year,
        status,
        primary=_withheld(40000, 5000, age_at_year_end=30),
        can_be_claimed_as_dependent=True,
        dependency_not_claimed=unclaimed,
        education_students=students,
        **fields,
    )


def _education_notices(inputs: TaxReturnInput) -> list[str]:
    return [n for n in result_notices(inputs) if n.startswith("Education credits")]


@pytest.mark.parametrize("year", YEARS)
def test_claimable_filer_is_told_a_child_brings_no_education_credit(year: int) -> None:
    inputs = _claimable(year, 1)
    # One student can be the filer, so the credit is computed: 2,000 + 25% x 2,000.
    assert values(inputs)["credits.edu.aotc"] == 2500
    (notice,) = _education_notices(inputs)
    assert "you cannot claim dependents" in notice
    assert "Tuition for your child or for anyone else brings no credit" in notice
    assert "check this yourself" in notice
    assert "joint return" not in notice


def test_claimable_filer_notice_covers_lifetime_learning_expenses() -> None:
    inputs = _claimable(2024, 0, llc_expenses=Decimal(4000))
    assert values(inputs)["credits.edu.llc"] == 800
    assert len(_education_notices(inputs)) == 1


@pytest.mark.parametrize(
    "inputs",
    [
        _claimable(2024, 0),
        _claimable(2024, 1, unclaimed=False),
        make(2024, "single", 40000, llc_expenses=Decimal(4000)),
    ],
)
def test_no_claimable_filer_notice_otherwise(inputs: TaxReturnInput) -> None:
    assert not _education_notices(inputs)


@pytest.mark.parametrize("year", YEARS)
def test_claimable_filer_cannot_enter_a_second_student(year: int) -> None:
    with pytest.raises(UnsupportedScenarioError, match="entered 2 American opportunity") as err:
        _run_return(_claimable(year, 2))
    assert "the student can only be you:" in str(err.value)
    assert ("clear the box instead" in str(err.value)) is (year > 2021)


# Pub. 501, Joint Return Test, Example 3 (2021-2025): a couple who file jointly to
# claim an education credit cannot be claimed, so the box is wrong on that return.
@pytest.mark.parametrize("year", YEARS)
def test_claimable_joint_filers_are_told_to_clear_the_box(year: int) -> None:
    joint = _claimable(year, 2, status="mfj")
    # Two students of 4,000 each: 2 x (2,000 + 25% x 2,000).
    assert _run_return(joint).output.education_credits == 5000
    (notice,) = _education_notices(joint)
    assert "on a joint return" in notice
    assert "nobody can claim either of you" in notice
    assert "Clear the box" in notice
    assert "only for your own education expenses" not in notice
    with pytest.raises(UnsupportedScenarioError, match="on a joint return and entered 3") as err:
        _run_return(_claimable(year, 3, status="mfj"))
    assert "nobody can claim either of you" in str(err.value)
    assert "clear the box and count each dependent student" in str(err.value)
    assert "the student can only be you" not in str(err.value)


# Pub. 501, Joint Return Test: a couple who file jointly only to get back
# withheld or estimated tax can still be claimed. A lifetime learning credit
# with no tax to reduce claims nothing, so the notice must not say outright
# that the box is wrong. 2024, both 30, wages 12,000, 600 withheld: the
# dependent's standard deduction is 12,000 + 450 = 12,450, taxable income 0,
# tax 0, refund 600, with or without the 5,000 of expenses.
@pytest.mark.parametrize("expenses", [0, 5000])
def test_claimable_joint_filers_without_a_credit_are_not_told_the_box_is_wrong(
    expenses: int,
) -> None:
    joint = make(
        2024,
        "mfj",
        primary=_withheld(12000, 600, age_at_year_end=30),
        spouse={"age_at_year_end": 30},
        can_be_claimed_as_dependent=True,
        dependency_not_claimed=True,
        llc_expenses=Decimal(expenses),
    )
    run = _run_return(joint)
    assert run.output.tax_before_credits == 0
    assert run.output.refund_or_owed == 600
    notices = _education_notices(joint)
    assert len(notices) == (1 if expenses else 0)
    for notice in notices:
        assert "If this return takes an education credit" in notice
        assert "If it takes none" in notice
        assert "A joint return that claims an education credit is not filed" not in notice


# Form 8863 instructions (2021-2025), "Who cannot claim a credit": 1. a filer
# claimed as a dependent on another person's return; 2. married filing
# separately. The notices then name that reason, not the student's number, and
# give no advice that cannot bring a credit.
def _barred_notices(inputs: TaxReturnInput) -> list[str]:
    return [n for n in result_notices(inputs) if n.startswith("No education credit")]


def _no_number(status: str, **fields: Any) -> TaxReturnInput:
    return make(
        2024,
        status,
        primary=_pay(30000, age_at_year_end=40, tin_type=TinType.NONE),
        llc_expenses=Decimal(5000),
        **fields,
    )


@pytest.mark.parametrize("dependents", [0, 1])
def test_separate_return_notice_names_the_filing_status(dependents: int) -> None:
    inputs = _no_number("mfs", other_dependents=dependents)
    assert values(inputs)["credits.edu.llc"] == 0
    (notice,) = _barred_notices(inputs)
    assert "your filing status is married filing separately" in notice
    assert "Who cannot claim a credit" in notice
    assert not _llc_notices(inputs)
    assert not _education_notices(inputs)


def test_claimed_filer_notice_names_the_claim() -> None:
    inputs = _no_number("single", can_be_claimed_as_dependent=True)
    assert values(inputs)["credits.edu.llc"] == 0
    (notice,) = _barred_notices(inputs)
    assert "you are claimed as a dependent on another person's return" in notice
    assert not _llc_notices(inputs)
    assert not _education_notices(inputs)


def test_separate_return_gets_no_claimable_filer_notice() -> None:
    inputs = _claimable(2024, 1, status="mfs")
    assert values(inputs)["credits.edu.aotc"] == 0
    assert len(_barred_notices(inputs)) == 1
    assert not _education_notices(inputs)


def test_no_barred_notice_without_education_expenses_or_a_bar() -> None:
    assert not _barred_notices(make(2024, "mfs", 30000))
    assert not _barred_notices(_claimable(2024, 0, unclaimed=False))
    assert not _barred_notices(_claimable(2024, 1))
    assert not _barred_notices(make(2024, "single", 40000, llc_expenses=Decimal(4000)))


# A claimable filer cannot claim dependents (Pub. 501, Dependent Taxpayer Test),
# and entering one is refused, so the zero-credit notice must not tell this
# filer to count a dependent. Single, wages 30,000, both boxes ticked: taxable
# income 30,000 - 14,600 = 15,400; Tax Table row 15,400-15,450:
# 1,160 + 12% x (15,425 - 11,600) = 1,619.
def test_claimable_filer_is_not_told_to_count_a_dependent() -> None:
    inputs = _no_number("single", can_be_claimed_as_dependent=True, dependency_not_claimed=True)
    got = values(inputs)
    assert got["credits.edu.llc"] == 0
    assert got["tax.total_before_credits"] == 1619
    (zero_credit,) = _llc_notices(inputs)
    assert "not allowed on this return" in zero_credit
    assert "count that dependent" not in zero_credit
    (claimable,) = _education_notices(inputs)
    assert "you cannot claim dependents" in claimable
    assert not _barred_notices(inputs)
    with pytest.raises(UnsupportedScenarioError, match="you cannot claim dependents"):
        _run_return(
            _no_number(
                "single",
                can_be_claimed_as_dependent=True,
                dependency_not_claimed=True,
                other_dependents=1,
            )
        )


def test_claimed_filer_with_two_students_is_not_refused() -> None:
    # The credit is already zero (Form 8863 instructions, Who cannot claim a credit, item 1).
    assert _run_return(_claimable(2024, 2, unclaimed=False)).output.education_credits == 0


def test_more_students_than_people_on_the_return_is_refused() -> None:
    students = [EducationExpenseData(qualified_expenses=Decimal(4000)) for _ in range(2)]
    alone = make(2024, "single", 40000, education_students=students)
    with pytest.raises(UnsupportedScenarioError, match="only 1 person on this return") as err:
        _run_return(alone)
    # Schedule 8812 instructions, credit for other dependents, condition 3.
    assert "not a US citizen, national or resident alien has no field" in str(err.value)
    with_dependent = make(2024, "single", 40000, education_students=students, other_dependents=1)
    assert _run_return(with_dependent).output.education_credits == 5000
    joint = make(2024, "mfj", 40000, education_students=students)
    assert _run_return(joint).output.education_credits == 5000
    # A row without expenses is not a student.
    rows = [*students[:1], EducationExpenseData(student_name="x")]
    blank = make(2024, "single", 40000, education_students=rows)
    assert _run_return(blank).output.education_credits == 2500


def test_what_if_is_not_refused_on_the_separate_side() -> None:
    from app.engine.whatif import WhatIfEngine

    students = [EducationExpenseData(qualified_expenses=Decimal(4000)) for _ in range(2)]
    base = make(
        2024,
        "mfj",
        primary=_pay(40000),
        spouse=_pay(30000),
        education_students=students,
        community_income_allocated=True,
        state_of_residence="GA",
    )
    comparison = WhatIfEngine(PACKS[2024]).compare_filing_status(base)
    # Joint: 70,000 - 29,200 = 40,800; Tax Table row 40,800-40,850:
    # 2,320 + 12% x (40,825 - 23,200) = 4,435. Credit 2 x 2,500 = 5,000, of which
    # 40% = 2,000 is refundable and 3,000 reduces the tax to 1,435; refund 565.
    assert comparison.scenario_a.total_tax == 1435
    assert comparison.scenario_a.refund_or_owed == 565
    # Separate, no education credit: 40,000 - 14,600 = 25,400, row midpoint
    # 1,160 + 12% x (25,425 - 11,600) = 2,819; 30,000 - 14,600 = 15,400,
    # 1,160 + 12% x (15,425 - 11,600) = 1,619.
    assert comparison.scenario_b.total_tax == 2819 + 1619


# Form 2441 instructions, earned income: Schedule SE line 3 less the deductible
# part of self-employment tax. The packs compute it, so no notice is due.
def _care(nec: int, expenses: int) -> Any:
    primary = _pay(40000, form_1099_necs=[])
    if nec:
        primary["form_1099_necs"] = [Form1099NECData(nonemployee_compensation=Decimal(nec))]
    return make(
        2024,
        "single",
        primary=primary,
        dependent_care_expenses=Decimal(expenses),
        dependent_care_qualifying_persons=1 if expenses else 0,
    )


@pytest.mark.parametrize(("nec", "expenses"), [(2500, 3000), (0, 3000), (2500, 0)])
def test_no_dependent_care_self_employment_notice(nec: int, expenses: int) -> None:
    # Form 2441 lines 4 and 5 subtract each person's Schedule SE line 13.
    notices = result_notices(_care(nec, expenses))
    assert not any(n.startswith("Dependent care credit") for n in notices)


_WEB = {
    "csrf_token": "token",
    "tax_year": "2024",
    "filing_status": "mfj",
    "community_allocated": "1",
    "p_first": "Pat",
    "p_last": "Sample",
    "p_w2_0_wages": "60000",
    "s_first": "Lee",
    "s_last": "Sample",
}


def _post(path: str, **fields: str) -> str:
    init_db()
    client = TestClient(app, base_url="http://localhost")
    client.cookies.set("csrf", "token")
    response = client.post(path, data={**_WEB, **fields})
    assert response.status_code == 200, response.text
    return unescape(response.text)


@pytest.mark.parametrize("path", ["/calculate", "/whatif"])
def test_lifetime_learning_notice_is_shown_with_the_result(path: str) -> None:
    text = "only if the student has an SSN or ITIN"
    assert text in _post(path, s_tin="none", llc_expenses="5000")
    assert text not in _post(path, llc_expenses="5000")


def _what_if_joint_tax(page: str) -> str:
    found = re.search(r'MFJ — Federal Tax</div>\s*<div class="value">(\$[\d,]+)</div>', page)
    assert found is not None
    return found.group(1)


# 2024 joint return, wages 60,000: 60,000 - 29,200 = 30,800; Tax Table row
# 30,800-30,850, joint column: 2,320 + 12% x (30,825 - 23,200) = 3,235.
# Lifetime learning credit 20% x 5,000 = 1,000, so 2,235 with the credit.
def test_what_if_notice_describes_the_joint_return_that_was_run() -> None:
    # The MFJ vs MFS comparison ignores the posted status. A single filer with
    # no number gets no credit, but the joint return run here has one person
    # entered, which is not decided, so the credit is in the joint figure.
    page = _post(
        "/whatif",
        scenario="filing_status",
        filing_status="single",
        p_tin="none",
        llc_expenses="5000",
        s_first="",
        s_last="",
    )
    assert _what_if_joint_tax(page) == "$2,235"
    assert "does not ask who the student is, so check this yourself" in page
    assert "the app gives no lifetime learning credit" not in page


def test_what_if_notice_still_says_when_the_joint_return_gets_no_credit() -> None:
    page = _post(
        "/whatif", scenario="filing_status", p_tin="none", s_tin="none", llc_expenses="5000"
    )
    assert _what_if_joint_tax(page) == "$3,235"
    assert "Lifetime learning credit: not allowed on this return" in page
    assert "the app gives no lifetime learning credit" in page


def test_combat_pay_what_if_notice_follows_the_posted_status() -> None:
    # This scenario runs the status that was posted, so a single filer with
    # no number is told that no lifetime learning credit is given.
    page = _post(
        "/whatif",
        scenario="combat_pay_election",
        filing_status="single",
        p_tin="none",
        p_age="30",
        p_combat_pay="1000",
        qc_of_another="no",
        llc_expenses="5000",
        s_first="",
        s_last="",
    )
    assert "the app gives no lifetime learning credit" in page


@pytest.mark.parametrize("path", ["/calculate", "/whatif"])
def test_no_self_employment_notice_for_the_dependent_care_credit(path: str) -> None:
    # Form 2441 lines 4 and 5 are now net of each person's Schedule SE line 13.
    care = {"care_persons": "1", "care_expenses": "3000"}
    page = _post(path, p_1099nec_0_compensation="2500", **care)
    assert "self-employment income is not reduced" not in page
    assert "can be too high when that income is below the expense limit" not in page


# Pub. 596, Rules 10 and 13 (all five years).
@pytest.mark.parametrize("page", ["calculate", "whatif"])
def test_qualifying_child_question_gives_the_tests(page: str) -> None:
    text = (PAGES / f"{page}.html").read_text()
    block = text.split('name="qc_of_another"')[0].rsplit("<div>", 1)[1]
    block += text.split('name="qc_of_another"')[1].split("</div>")[0]
    for part in (
        "grandparent",
        "stepparent",
        "foster parent",
        "half or step brother or sister",
        "aunt or uncle",
        "under 19",
        "under 24 and a full-time student",
        "younger than that person",
        "permanently and totally disabled",
        "more than half the year",
        "temporary absence",
        "whether or not they claim you",
        "not required to file",
        "withheld or estimated tax",
        "joint return",
    ):
        assert part in block, part


# Pub. 596 Rule 12: on a joint return that claims the credit neither spouse can
# be claimed as a dependent.
def test_claimable_box_explains_the_joint_return_case() -> None:
    text = (PAGES / "calculate.html").read_text()
    block = text.split('name="claimed_dependent"')[1].split("</div>")[0]
    assert "neither spouse can be claimed as a dependent" in block


@pytest.mark.parametrize("page", ["calculate", "whatif"])
def test_student_question_covers_less_than_half_time(page: str) -> None:
    text = (PAGES / f"{page}.html").read_text()
    assert text.count('<option value="no">No, or less than half-time</option>') == 2


# IRC 21(e)(4): a spouse gone for the last 6 months is enough for the care credit.
@pytest.mark.parametrize("year", YEARS)
def test_care_credit_after_the_spouse_is_gone_six_months(year: int) -> None:
    care: dict[str, Any] = {
        "dependent_care_expenses": Decimal(3000),
        "dependent_care_qualifying_persons": 1,
    }
    assert values(_hoh(year, lived_apart_last_6_months=True, **care))["credits.care.final"] > 0
    assert values(_hoh(year, **care))["credits.care.final"] == 0


# Pub. 590-A: contributions to the filer's own self-employed plan also reduce
# compensation; there is no field for them. Form 8863: the student needs a number.
@pytest.mark.parametrize("item", ["SEP", "who the student is"])
def test_new_limits_are_listed(item: str) -> None:
    test_remaining_limits_are_listed(item)
