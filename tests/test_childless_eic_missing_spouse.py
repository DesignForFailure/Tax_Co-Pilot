# SPDX-License-Identifier: AGPL-3.0-or-later
"""Earned income credit without a child: a joint return entered with one person.

IRC 32(c)(1)(A)(ii)(II): on a joint return the age test is met when either
spouse meets it. A joint return entered with one person (the what-if page
sends one when the Spouse section is blank and a status other than Married
Filing Jointly is selected) says nothing about the other spouse's age, so that
person stands as a spouse of unknown age: the return is refused where the age
could bring the credit, and figured where it cannot. All people and amounts
are made up.

Credit for wages of 9,000 on a joint return without a child (EIC Table, or
for 2021 the Pub. 596 (2021) table: 15.3% of the 9,025 row midpoint): 2021
1,381; 2022 560; 2023 600; 2024 632; 2025 649.
"""

from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.engine.calculator import CalculationEngine, UnsupportedScenarioError
from app.engine.scenario_checks import resolve_situation_inputs
from app.engine.whatif import WhatIfEngine
from app.models.domain import (
    FilingStatus,
    Form1099INTData,
    ScenarioComparison,
    StudentStatus,
    TaxReturnInput,
    TinType,
    W2Data,
)
from app.services.database import init_db, list_return_runs
from main import app
from tests.test_historical_federal import PACKS, YEARS, make, values
from tests.test_posted_form_echo import _post, _posted

CREDIT = {2021: 1381, 2022: 560, 2023: 600, 2024: 632, 2025: 649}
MISSING_SPOUSE = "this joint return has no spouse entered"
BLANK_AGE = "for you and on a joint return your spouse"

SENIOR: dict[str, Any] = {"age_at_year_end": 70, "is_65_or_older": True}
# The box alone, as the pages send it when the age field is left empty.
SENIOR_BOX: dict[str, Any] = {"age_at_year_end": None, "is_65_or_older": True}
YOUNG: dict[str, Any] = {"age_at_year_end": 22}
STUDENT_22: dict[str, Any] = {"age_at_year_end": 22, "student_status": StudentStatus.FULL_TIME}
HALF_TIME_20: dict[str, Any] = {"age_at_year_end": 20, "student_status": StudentStatus.HALF_TIME}
AGE_18: dict[str, Any] = {"age_at_year_end": 18}

# Who does not meet the age test alone. 2022-2025: under 25 or 65 and over.
# 2021: under 19, or under 24 for a specified student; there is no upper age.
OUTSIDE: list[tuple[int, dict[str, Any]]] = [
    *[(2021, person) for person in (AGE_18, STUDENT_22, HALF_TIME_20)],
    *[
        (year, person)
        for year in (2022, 2023, 2024, 2025)
        for person in (YOUNG, AGE_18, SENIOR, SENIOR_BOX)
    ],
]


def _alone(year: int, wages: int, person: dict[str, Any], **fields: Any) -> TaxReturnInput:
    """A joint return entered with one person."""
    both = make(year, "mfj", wages, primary=person, **fields)
    return both.model_copy(update={"taxpayers": both.taxpayers[:1]})


def _with_spouse(
    year: int, wages: int, person: dict[str, Any], spouse: dict[str, Any], **fields: Any
) -> TaxReturnInput:
    return make(year, "mfj", wages, primary=person, spouse=spouse, **fields)


def _eic(inputs: TaxReturnInput) -> Decimal:
    return values(inputs)["credits.eic.final"]


# ─── The refusal ──────────────────────────────────────────────


@pytest.mark.parametrize(("year", "person"), OUTSIDE)
def test_the_other_spouse_could_bring_the_credit(year: int, person: dict[str, Any]) -> None:
    # What a spouse aged 40 brings, and a spouse who does not meet the test either.
    assert _eic(_with_spouse(year, 9000, person, {"age_at_year_end": 40})) == CREDIT[year]
    assert _eic(_with_spouse(year, 9000, person, AGE_18)) == 0

    with pytest.raises(UnsupportedScenarioError) as refusal:
        values(_alone(year, 9000, person))
    message = str(refusal.value)
    assert "either spouse can meet the age test" in message
    assert MISSING_SPOUSE in message
    assert "add the spouse with their age at year end" in message
    assert ("whether they were a student" in message) is (year == 2021)


# The entered person's own blank answer comes first: it may settle the test.
@pytest.mark.parametrize("year", YEARS)
def test_the_entered_persons_own_blank_age_is_asked_first(year: int) -> None:
    with pytest.raises(UnsupportedScenarioError) as refusal:
        values(_alone(year, 9000, {"age_at_year_end": None}))
    assert BLANK_AGE in str(refusal.value)
    assert MISSING_SPOUSE not in str(refusal.value)


def test_the_2021_student_answer_of_the_entered_person_is_asked_first() -> None:
    with pytest.raises(UnsupportedScenarioError) as refusal:
        values(_alone(2021, 9000, {"age_at_year_end": 22, "student_status": None}))
    assert "whether you were a student" in str(refusal.value)
    assert MISSING_SPOUSE not in str(refusal.value)


# ─── Where the other spouse's age cannot change anything ──────


@pytest.mark.parametrize("year", YEARS)
def test_an_entered_person_who_meets_the_test_gets_the_credit_as_before(year: int) -> None:
    assert _eic(_alone(year, 9000, {"age_at_year_end": 40})) == CREDIT[year]


# 2021 has no upper age, so 70 meets the test there.
def test_2021_has_no_upper_age() -> None:
    assert _eic(_alone(2021, 9000, SENIOR)) == CREDIT[2021]
    assert _eic(_alone(2021, 9000, {"age_at_year_end": 22})) == CREDIT[2021]


# With a child the age test is not asked (IRC 32(c)(1)(A)(i)).
@pytest.mark.parametrize(("year", "person"), OUTSIDE)
@pytest.mark.parametrize("children", [{"qualifying_children": 1}, {"eic_only_children": 1}])
def test_a_child_makes_the_age_irrelevant(
    year: int, person: dict[str, Any], children: dict[str, int]
) -> None:
    alone = _eic(_alone(year, 9000, person, **children))
    assert alone > CREDIT[year]
    assert alone == _eic(_with_spouse(year, 9000, person, {"age_at_year_end": 40}, **children))


# 30,000 is above the joint limit without a child in every year (27,380 in
# 2021, the highest).
@pytest.mark.parametrize(("year", "person"), OUTSIDE)
def test_income_above_the_limit_is_not_asked(year: int, person: dict[str, Any]) -> None:
    assert _eic(_alone(year, 30000, person)) == 0
    assert _eic(_with_spouse(year, 30000, person, {"age_at_year_end": 40})) == 0


# Interest of 12,000 is over the investment income limit of every year (11,950
# in 2025, the highest), with AGI of 21,000 still under the income limit.
@pytest.mark.parametrize(("year", "person"), OUTSIDE)
def test_investment_income_over_the_limit_is_not_asked(year: int, person: dict[str, Any]) -> None:
    interest = [Form1099INTData(interest_income=Decimal(12000))]
    assert _eic(_alone(year, 9000, {**person, "form_1099_ints": interest})) == 0
    both = _with_spouse(
        year, 9000, {**person, "form_1099_ints": interest}, {"age_at_year_end": 40}
    )
    assert _eic(both) == 0


@pytest.mark.parametrize(
    "bar",
    [
        {"us_main_home_over_half_year": False},
        # Pub. 596: without a child, a filer who can be claimed gets no credit.
        {"can_be_claimed_as_dependent": True},
    ],
)
@pytest.mark.parametrize("year", YEARS)
def test_another_failed_test_is_not_asked(year: int, bar: dict[str, bool]) -> None:
    person = AGE_18 if year == 2021 else SENIOR
    assert _eic(_alone(year, 9000, person, **bar)) == 0
    assert _eic(_with_spouse(year, 9000, person, {"age_at_year_end": 40}, **bar)) == 0


@pytest.mark.parametrize("year", YEARS)
def test_an_entered_person_without_a_social_security_number_is_not_asked(year: int) -> None:
    person = {**(AGE_18 if year == 2021 else SENIOR), "tin_type": TinType.ITIN}
    assert _eic(_alone(year, 9000, person)) == 0


# ─── Returns that are not joint, and joint returns with both spouses ──


@pytest.mark.parametrize(("year", "person"), OUTSIDE)
@pytest.mark.parametrize("status", ["single", "hoh", "qss", "mfs"])
def test_a_return_that_is_not_joint_has_nobody_missing(
    year: int, person: dict[str, Any], status: str
) -> None:
    inputs = make(year, status, 9000, primary=person, community_income_allocated=True)
    assert _eic(inputs) == 0
    # The packs read one flag: the 2021 pack its own, the others the 25-to-64 one.
    flag = "childless_age_19_up" if year == 2021 else "childless_age_25_64"
    assert resolve_situation_inputs(inputs, year)[f"input.flag.{flag}"] == 0


@pytest.mark.parametrize(("year", "person"), OUTSIDE)
def test_two_spouses_who_both_miss_the_test_get_no_credit_and_no_question(
    year: int, person: dict[str, Any]
) -> None:
    assert _eic(_with_spouse(year, 9000, person, person)) == 0


@pytest.mark.parametrize(("year", "person"), OUTSIDE)
def test_a_spouse_entered_with_a_blank_age_is_asked_as_before(
    year: int, person: dict[str, Any]
) -> None:
    with pytest.raises(UnsupportedScenarioError) as refusal:
        values(_with_spouse(year, 9000, person, {"age_at_year_end": None}))
    assert BLANK_AGE in str(refusal.value)
    assert MISSING_SPOUSE not in str(refusal.value)


# The flag is what the packs read: a missing spouse counts like a blank age.
@pytest.mark.parametrize(("year", "person"), OUTSIDE)
def test_a_missing_spouse_sets_the_age_flag_like_a_blank_age(
    year: int, person: dict[str, Any]
) -> None:
    flag = "childless_age_19_up" if year == 2021 else "childless_age_25_64"
    alone = resolve_situation_inputs(_alone(year, 9000, person), year)
    blank = resolve_situation_inputs(
        _with_spouse(year, 9000, person, {"age_at_year_end": None, "student_status": None}), year
    )
    assert alone[f"input.flag.{flag}"] == blank[f"input.flag.{flag}"] == 1


# ─── The MFJ vs MFS comparison built from one person ──────────


def _compare(inputs: TaxReturnInput) -> ScenarioComparison:
    return WhatIfEngine(PACKS[inputs.tax_year]).compare_filing_status(inputs)


def _one_earner(year: int, person: dict[str, Any], **fields: Any) -> TaxReturnInput:
    """One person under another status, as the what-if page sends a blank Spouse section."""
    return make(
        year,
        "single",
        primary={
            **person,
            "w2s": [W2Data(wages=Decimal(10000), federal_withheld=Decimal(500))],
        },
        community_income_allocated=True,
        **fields,
    )


@pytest.mark.parametrize(("year", "person"), OUTSIDE)
def test_the_comparison_says_what_to_do_on_its_page(year: int, person: dict[str, Any]) -> None:
    with pytest.raises(UnsupportedScenarioError) as refusal:
        _compare(_one_earner(year, person, other_dependents=1))
    message = str(refusal.value)
    assert "either spouse can meet the age test" in message
    assert "the Spouse section is blank" in message
    assert "select Married Filing Jointly and enter the other spouse with their age" in message
    assert ("whether they were a student" in message) is (year == 2021)
    assert "entries made once for the household, such as dependents, are refused" in message
    assert "the note under Filing Status" in message
    assert "on the Calculate page" in message


@pytest.mark.parametrize("year", YEARS)
def test_a_one_earner_comparison_within_the_age_range_is_unchanged(year: int) -> None:
    result = _compare(_one_earner(year, {"age_at_year_end": 40}, other_dependents=1))
    # No tax on 10,000 under either status, and the 2021 recovery rebate is the
    # same on both sides; the joint side adds the credit of the 10,000 row,
    # which a separate return never gets.
    credit = values(make(year, "mfj", 10000))["credits.eic.final"]
    assert credit > 0
    rebate = 2800 if year == 2021 else 0
    assert result.scenario_a.refund_or_owed == 500 + rebate + credit
    assert result.scenario_b.refund_or_owed == 500 + rebate
    assert result.recommendation == "mfj"
    assert result.savings == credit


@pytest.mark.parametrize(("year", "person"), OUTSIDE)
def test_a_one_earner_comparison_above_the_income_limit_is_unchanged(
    year: int, person: dict[str, Any]
) -> None:
    earner = {**person, "w2s": [W2Data(wages=Decimal(60000), federal_withheld=Decimal(6000))]}
    alone = make(year, "single", primary=earner, community_income_allocated=True)
    result = _compare(alone)
    joint = values(alone.model_copy(update={"filing_status": FilingStatus.MFJ}))
    assert joint["credits.eic.final"] == 0
    assert result.scenario_a.refund_or_owed == joint["refund_or_owed"]


# ─── The what-if page ─────────────────────────────────────────

# The example of the review: one earner, 65 or older, wages 10,000 with 500
# withheld, one other dependent, Spouse section blank. 2024: no tax under
# either status. A spouse aged 25 to 64 brings a credit of 632 (EIC Table,
# 10,000 row, no child, joint), so the joint refund is 1,132 and not 500.
ONE_EARNER_FORM = {
    "scenario": "filing_status",
    "tax_year": "2024",
    "filing_status": "single",
    "community_allocated": "1",
    "p_first": "Ann",
    "p_last": "Tester",
    "p_65": "1",
    "p_student": "no",
    "p_w2_0_wages": "10000",
    "p_w2_0_federal_withheld": "500",
    "other_dependents": "1",
}


def _refusal(html: str) -> str:
    notice = html.split('class="notice notice-error"')[1].split("</div>")[0]
    return " ".join(notice.split())


def _results(html: str) -> str:
    return " ".join(html.split('id="comparison-results"')[1].split())


@pytest.mark.parametrize(
    "who",
    [{"p_65": "1"}, {"p_65": "", "p_age": "22"}, {"p_65": "1", "p_age": "70"}],
)
def test_the_page_refuses_the_one_earner_outside_the_age_range(who: dict[str, str]) -> None:
    fields = {key: value for key, value in {**ONE_EARNER_FORM, **who}.items() if value}
    response = _post("/whatif", fields)
    assert response.status_code == 400
    notice = _refusal(response.text)
    assert "Cannot Compare This Scenario Yet" in notice
    assert "either spouse can meet the age test" in notice
    assert "select Married Filing Jointly and enter the other spouse with their age" in notice
    assert "such as dependents, are refused" in notice
    assert "on the Calculate page" in notice
    assert 'id="comparison-results"' not in response.text
    assert _posted(response.text) == fields


def test_the_page_compares_the_one_earner_within_the_age_range() -> None:
    fields = {key: value for key, value in ONE_EARNER_FORM.items() if key != "p_65"}
    response = _post("/whatif", {**fields, "p_age": "40"})
    assert response.status_code == 200
    results = _results(response.text)
    assert 'MFJ — Federal Refund / Owed</div> <div class="value positive"> +$1,132' in results
    assert 'MFS — Federal Refund / Owed</div> <div class="value positive"> +$500' in results


# What the refusal says to do. With Married Filing Jointly the spouse's age is
# taken and the credit is in the joint figure; the dependent is refused there.
def test_the_advice_of_the_refusal_can_be_followed() -> None:
    joint = {**ONE_EARNER_FORM, "filing_status": "mfj", "s_age": "40", "s_student": "no"}
    refused = _post("/whatif", joint)
    assert refused.status_code == 400
    assert "Other Dependents" in _refusal(refused.text)

    del joint["other_dependents"]
    response = _post("/whatif", joint)
    assert response.status_code == 200
    results = _results(response.text)
    assert 'MFJ — Federal Refund / Owed</div> <div class="value positive"> +$1,132' in results
    assert 'MFS — Federal Refund / Owed</div> <div class="value positive"> +$500' in results

    # Two spouses of 65 or over: no credit, and nothing left to ask.
    both_old = {**joint, "s_65": "1", "s_age": "70"}
    response = _post("/whatif", both_old)
    assert response.status_code == 200
    assert 'MFJ — Federal Refund / Owed</div> <div class="value positive"> +$500' in _results(
        response.text
    )


# The other way the refusal names: both returns on the Calculate page, which
# takes the spouse's age and the dependent.
def test_the_calculate_page_takes_the_spouse_and_the_dependent() -> None:
    init_db()
    fields = {key: value for key, value in ONE_EARNER_FORM.items() if key != "scenario"}
    joint = {**fields, "filing_status": "mfj", "s_age": "40", "s_student": "no"}
    assert _post("/calculate", joint).status_code == 303
    runs, _ = list_return_runs(page=1, page_size=1)
    client = TestClient(app, base_url="http://localhost")
    output = client.get(f"/runs/{runs[0]['id']}/export/json").json()["output"]
    assert Decimal(output["earned_income_credit"]) == 632
    assert Decimal(output["refund_or_owed"]) == 1132

    separate = {**fields, "filing_status": "mfs"}
    assert _post("/calculate", separate).status_code == 303
    runs, _ = list_return_runs(page=1, page_size=1)
    output = client.get(f"/runs/{runs[0]['id']}/export/json").json()["output"]
    assert Decimal(output["refund_or_owed"]) == 500


# A two-person joint return on the Calculate page is asked as it was: the page
# always sends the spouse, here with a blank age.
def test_the_calculate_page_question_for_two_people_is_unchanged() -> None:
    init_db()
    fields = {key: value for key, value in ONE_EARNER_FORM.items() if key != "scenario"}
    response = _post("/calculate", {**fields, "filing_status": "mfj"})
    assert response.status_code == 400
    text = " ".join(response.text.split())
    assert (
        "The earned income credit without a child depends on age: enter the age at year "
        "end, for you and on a joint return your spouse (IRC 32(c)(1)(A))"
    ) in text
    assert "has no spouse entered" not in text


def _filing_status_hint() -> str:
    client = TestClient(app, base_url="http://localhost")
    page = client.get("/whatif").text
    hint = page.split('<select name="filing_status">')[1].split("</p>")[0]
    return " ".join(hint.split())


def test_the_filing_status_hint_names_the_other_spouses_age() -> None:
    hint = _filing_status_hint()
    assert "Nothing about the other spouse can be entered this way (age, student" in hint
    assert "65 or older, blind, ID type" in hint
    assert (
        "the other spouse is taken as under 65, not blind, holding a Social Security number "
        "and without a workplace retirement plan"
    ) in hint
    assert "earned income credit without a child" in hint
    assert "either spouse's age" in hint
    assert "the comparison is refused" in hint


# The combat pay comparison runs the return as entered. The page sends both
# spouses of a joint return, so it is asked as before; a joint return built
# through the engine with one person gets the engine's wording.
def test_the_combat_pay_comparison_is_unchanged_for_two_people() -> None:
    def soldier(spouse: dict[str, Any]) -> TaxReturnInput:
        return make(
            2024,
            "mfj",
            9000,
            primary={**SENIOR, "nontaxable_combat_pay": Decimal(3000)},
            spouse=spouse,
        )

    engine = WhatIfEngine(PACKS[2024])
    result = engine.compare_combat_pay_election(soldier({"age_at_year_end": 40}))
    assert result.diffs[0] == {"metric": "earned_income_credit", "a": "632", "b": "632"}
    with pytest.raises(UnsupportedScenarioError, match=BLANK_AGE):
        engine.compare_combat_pay_election(soldier({"age_at_year_end": None}))
    alone = soldier({"age_at_year_end": 40})
    alone = alone.model_copy(update={"taxpayers": alone.taxpayers[:1]})
    with pytest.raises(UnsupportedScenarioError, match=MISSING_SPOUSE):
        engine.compare_combat_pay_election(alone)


def test_the_engine_is_given_no_page_wording() -> None:
    engine = CalculationEngine(PACKS[2024], _alone(2024, 9000, SENIOR))
    with pytest.raises(UnsupportedScenarioError) as refusal:
        engine.run()
    assert "Filing Status" not in str(refusal.value)
    assert "Calculate page" not in str(refusal.value)
