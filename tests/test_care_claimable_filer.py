# SPDX-License-Identifier: AGPL-3.0-or-later
"""Dependent care credit for a filer who can be claimed as a dependent (issue #105).

Form 2441 instructions (2021-2025), Qualifying Person(s): item 1 needs a child
"whom you can claim as a dependent"; item 2 (disabled spouse), item 3 (a disabled
person the filer could claim "except: ... c. You (or your spouse if filing
jointly) could be claimed as a dependent on another taxpayer's ... return") and
the special rule for children of divorced or separated parents or parents who
live apart do not. IRC 21(b)(1), 21(e)(5), 152(b)(1). All people are made up.
"""

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from starlette.datastructures import FormData

from app.engine.calculator import CalculationEngine
from app.engine.scenario_checks import UnsupportedScenarioError, result_notices
from app.models.domain import Form1099NECData, StudentStatus, TaxReturnInput, W2Data
from app.route_helpers.form_parsing import parse_tax_input_from_form
from tests.test_historical_federal import PACKS, make, values

YEARS = [2021, 2022, 2023, 2024, 2025]
PAGES = Path("app/templates/pages")


def _care(persons: int = 1, expenses: int = 3000, **counts: int) -> dict[str, Any]:
    return {
        "can_be_claimed_as_dependent": True,
        "dependent_care_expenses": Decimal(expenses),
        "dependent_care_qualifying_persons": persons,
        **{f"dependent_care_{name}": n for name, n in counts.items()},
    }


# Issue example (a): single, wages 60,000, 3,000 paid for a disabled brother.
# 2022-2025 Form 2441: line 3 = 3,000; line 4 = 60,000; line 6 = 3,000; line 7 =
# 60,000 ("43,000-No limit .20"); line 9a = 600. 2021: line 8 = .50 ("$125,000
# or less"), line 9a = 1,500, refundable (line B, US home).
# Tax before credits is the Tax Table amount for 60,000 less the standard
# deduction (12,550 / 12,950 / 13,850 / 14,600 / 15,750).
@pytest.mark.parametrize(
    ("year", "tax", "credit", "owed"),
    [
        (2021, 6193, 1500, 4693),
        (2022, 5974, 600, 5374),
        (2023, 5466, 600, 4866),
        (2024, 5219, 600, 4619),
        (2025, 5075, 600, 4475),
    ],
)
@pytest.mark.parametrize("unclaimed", [False, True])
def test_disabled_person_counts_for_a_claimable_filer(
    year: int, tax: int, credit: int, owed: int, unclaimed: bool
) -> None:
    inputs = make(
        year, "single", 60000, dependency_not_claimed=unclaimed, **_care(disabled_persons=1)
    )
    run = CalculationEngine(PACKS[year], inputs).run()
    got = values(inputs)
    assert got["tax.brackets"] == tax
    assert got["credits.care.persons_capped"] == 1
    assert got["credits.care.final"] == credit
    assert run.output.dependent_care_credit == credit
    assert run.output.refund_or_owed == -owed
    if year == 2021:
        assert got["credits.care.refundable"] == 1500
        assert got["credits.care.nonrefundable"] == 0
    assert not [n for n in result_notices(inputs) if n.startswith("Dependent care credit")]


# Issue example (b): head of household aged 22, wages 30,000, withholding 1,500,
# 3,000 paid for a child aged 3 whose other parent lived elsewhere all year.
# 2022-2025: line 7 = 30,000 ("29,000-31,000 .27"), line 9a = 810; the credit is
# limited to the tax (2025: 638). 2021: 1,500, refundable.
# refund = 1,500 withheld + earned income credit - tax after the care credit
# (2021: + 1,500 refundable care credit, tax not reduced).
@pytest.mark.parametrize(
    ("year", "tax", "eic", "credit", "after", "refund"),
    [
        (2021, 1123, 1939, 1500, 1123, 3816),
        (2022, 1063, 2152, 810, 253, 3399),
        (2023, 923, 2642, 810, 113, 4029),
        (2024, 813, 3046, 810, 3, 4543),
        (2025, 638, 3261, 810, 0, 4761),
    ],
)
def test_custodial_parent_child_counts_for_a_claimable_filer(
    year: int, tax: int, eic: int, credit: int, after: int, refund: int
) -> None:
    primary = {
        "age_at_year_end": 22,
        "student_status": StudentStatus.FULL_TIME,
        "w2s": [W2Data(wages=Decimal(30000), federal_withheld=Decimal(1500))],
    }
    inputs = make(
        year, "hoh", primary=primary, eic_only_children=1, **_care(custodial_children=1)
    )
    run = CalculationEngine(PACKS[year], inputs).run()
    got = values(inputs)
    assert got["tax.brackets"] == tax
    assert got["credits.eic.final"] == eic
    assert got["credits.care.final"] == credit
    assert got["tax.after_credits"] == after
    assert run.output.refund_or_owed == refund


# A person who is neither disabled nor under the special rule is not a qualifying
# person for a claimable filer (item 1). The answers contradict each other.
@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize(
    ("persons", "counts"),
    [(1, {}), (2, {"disabled_persons": 1}), (3, {"disabled_persons": 1, "custodial_children": 1})],
)
def test_claimable_filer_with_other_care_persons_is_refused(
    year: int, persons: int, counts: dict[str, int]
) -> None:
    with pytest.raises(UnsupportedScenarioError) as error:
        values(make(year, "single", 60000, **_care(persons, **counts)))
    message = str(error.value)
    assert message.startswith("You ticked 'Someone can claim me as a dependent'.")
    assert f"You entered {persons} Qualifying Persons for Dependent Care" in message
    assert f"and {sum(counts.values())} of those" in message
    assert "Form 2441 instructions, Qualifying Person(s)" in message


# The refusal also says when the box itself is wrong: Pub. 501, Joint Return Test
# ("only to claim a refund of income tax withheld or estimated tax paid"), and the
# Dependent Taxpayer Test exception, which Pub. 501 has from 2022.
@pytest.mark.parametrize("year", YEARS)
def test_refusal_says_when_to_clear_the_box(year: int) -> None:
    def message(status: str) -> str:
        spouse = {"w2s": [W2Data(wages=Decimal(20000))]} if status == "mfj" else None
        with pytest.raises(UnsupportedScenarioError) as error:
            values(make(year, status, 20000, spouse=spouse, **_care()))
        return str(error.value)

    joint = message("mfj")
    assert "so clear the box instead (Pub. 501, Joint Return Test)." in joint
    assert "not required to file" not in joint
    for status in ("single", "hoh"):
        alone = message(status)
        assert "Joint Return Test" not in alone
        assert ("is not required to file" in alone) == (year > 2021)


@pytest.mark.parametrize("claimable", [False, True])
def test_more_counted_than_qualifying_persons_is_refused(claimable: bool) -> None:
    fields = _care(1, disabled_persons=1, custodial_children=1)
    fields["can_be_claimed_as_dependent"] = claimable
    with pytest.raises(UnsupportedScenarioError, match="count nobody twice"):
        values(make(2024, "single", 60000, **fields))


def test_claimable_filer_without_care_expenses_is_not_refused() -> None:
    fields = _care(1, expenses=0)
    assert values(make(2024, "single", 60000, **fields))["credits.care.final"] == 0


# Line 3: 3,000 for one person, 6,000 for two or more (2021: 8,000 and 16,000).
# Single, wages 40,000: line 7 = 40,000 ("39,000-41,000 .22"); 2021 .50.
@pytest.mark.parametrize(
    ("year", "persons", "counts", "expenses", "credit"),
    [
        (2024, 2, {"disabled_persons": 1, "custodial_children": 1}, 7000, 1320),
        (2024, 3, {"disabled_persons": 3}, 9000, 1320),
        (2024, 2, {"custodial_children": 2}, 5000, 1100),
        (2021, 2, {"disabled_persons": 1, "custodial_children": 1}, 7000, 3500),
        (2021, 3, {"disabled_persons": 3}, 20000, 8000),
        (2021, 1, {"disabled_persons": 1}, 9000, 4000),
    ],
)
def test_expense_limit_counts_both_kinds(
    year: int, persons: int, counts: dict[str, int], expenses: int, credit: int
) -> None:
    got = values(make(year, "single", 40000, **_care(persons, expenses, **counts)))
    assert got["credits.care.persons_capped"] == min(persons, 2)
    assert got["credits.care.final"] == credit


# Line 6 is limited to earned income (2,000). 2022-2025: 2,000 x .35 = 700, but
# a dependent's standard deduction (earned income + 400/450) leaves no tax, so
# nothing is used. 2021: 2,000 x .50 = 1,000, refundable.
@pytest.mark.parametrize("year", YEARS)
def test_low_earner_gets_the_credit_only_when_refundable(year: int) -> None:
    inputs = make(year, "single", 2000, **_care(custodial_children=1))
    run = CalculationEngine(PACKS[year], inputs).run()
    got = values(inputs)
    assert got["taxable_income"] == 0
    assert got["credits.care.eligible_expenses"] == 2000
    assert got["credits.care.final"] == (1000 if year == 2021 else 700)
    assert run.output.refund_or_owed == (1000 if year == 2021 else 0)


# 2021 line B not ticked: nonrefundable, 6,193 - 1,500 = 4,693.
def test_2021_without_a_us_home_is_nonrefundable() -> None:
    inputs = make(
        2021, "single", 60000, us_main_home_over_half_year=False, **_care(disabled_persons=1)
    )
    got = values(inputs)
    assert got["credits.care.refundable"] == 0
    assert got["credits.care.nonrefundable"] == 1500
    assert got["tax.after_credits"] == 4693


# Item 2: a disabled spouse. Both earn 20,000: line 6 = 3,000, line 7 = 40,000
# (.22; 2021 .50).
@pytest.mark.parametrize("year", YEARS)
def test_disabled_spouse_counts_on_a_claimable_joint_return(year: int) -> None:
    spouse = {"w2s": [W2Data(wages=Decimal(20000))]}
    got = values(make(year, "mfj", 20000, spouse=spouse, **_care(disabled_persons=1)))
    assert got["credits.care.final"] == (1500 if year == 2021 else 660)


# IRC 21(e)(2) still applies.
@pytest.mark.parametrize("year", YEARS)
def test_claimable_married_filing_separately_still_gets_none(year: int) -> None:
    got = values(make(year, "mfs", 60000, **_care(disabled_persons=1)))
    assert got["credits.care.final"] == 0


# Not claimable: the two counts change nothing.
@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("status", ["single", "hoh", "mfj", "qss"])
@pytest.mark.parametrize("persons", [1, 2, 3])
def test_counts_do_not_matter_when_nobody_can_claim_the_filer(
    year: int, status: str, persons: int
) -> None:
    spouse = {"w2s": [W2Data(wages=Decimal(25000))]} if status == "mfj" else None
    plain: dict[str, Any] = {
        "dependent_care_expenses": Decimal(7000),
        "dependent_care_qualifying_persons": persons,
    }
    base = values(make(year, status, 35000, spouse=spouse, **plain))
    for counts in ({"disabled_persons": persons}, {"custodial_children": 1}):
        fields: dict[str, Any] = {**plain, **{f"dependent_care_{k}": v for k, v in counts.items()}}
        assert values(make(year, status, 35000, spouse=spouse, **fields)) == {
            **base,
            "input.care.disabled_persons": Decimal(counts.get("disabled_persons", 0)),
            "input.care.custodial_children": Decimal(counts.get("custodial_children", 0)),
        }
    assert base["credits.care.final"] > 0


def test_form_fields_reach_the_engine() -> None:
    form = {
        "tax_year": "2024",
        "filing_status": "hoh",
        "p_first": "A",
        "p_last": "B",
        "p_age": "22",
        "p_student": "full",
        "p_w2_0_wages": "30000",
        "p_w2_0_federal_withheld": "1500",
        "claimed_dependent": "1",
        "qc_of_another": "no",
        "eic_only_children": "1",
        "care_persons": "1",
        "care_expenses": "3000",
    }
    with pytest.raises(UnsupportedScenarioError, match="Qualifying Persons for Dependent Care"):
        CalculationEngine(PACKS[2024], parse_tax_input_from_form(FormData(form), YEARS)).run()
    inputs = parse_tax_input_from_form(FormData({**form, "care_custodial_children": "1"}), YEARS)
    assert inputs.dependent_care_custodial_children == 1
    assert inputs.dependent_care_disabled_persons == 0
    run = CalculationEngine(PACKS[2024], inputs).run()
    assert run.output.dependent_care_credit == 810
    assert run.output.refund_or_owed == 4543
    with pytest.raises(ValueError, match="whole number"):
        parse_tax_input_from_form(FormData({**form, "care_disabled_persons": "-1"}), YEARS)


def test_calculate_page_has_the_fields_and_drops_the_limit() -> None:
    page = (PAGES / "calculate.html").read_text()
    assert 'name="care_disabled_persons"' in page
    assert 'name="care_custodial_children"' in page
    for text in (page, Path("ROADMAP.md").read_text()):
        assert "the app gives none" not in text
        assert "Dependent care credit for a filer who can be claimed: none is given" not in text


# A run saved before the counts existed keeps its stored zero; say why.
def test_saved_run_without_the_counts_is_explained() -> None:
    old = TaxReturnInput.model_validate(
        {
            "tax_year": 2024,
            "filing_status": "single",
            "can_be_claimed_as_dependent": True,
            "dependent_care_expenses": "3000",
            "dependent_care_qualifying_persons": 1,
        }
    )
    (notice,) = [n for n in result_notices(old) if n.startswith("Dependent care credit")]
    assert "calculated before the app asked" in notice
    assert "Calculate the return again" in notice


# Form 2441 lines 4 and 5 are net of the deductible part of self-employment tax
# (issue #101), so a claimable filer with a credit gets no notice about it.
# Wages 5,000 and 1099-NEC 2,000: line 3 = 3,000; line 4 is over 6,800, so line
# 6 = 3,000; line 7 is under 7,000 ("$0-15,000 .35"); line 9a = 1,050.
def test_no_care_notice_for_a_claimable_filer_with_self_employment() -> None:
    primary = {
        "w2s": [W2Data(wages=Decimal(5000))],
        "form_1099_necs": [Form1099NECData(nonemployee_compensation=Decimal(2000))],
    }
    inputs = make(2024, "single", primary=primary, **_care(disabled_persons=1))
    assert values(inputs)["credits.care.final"] == 1050
    assert not [n for n in result_notices(inputs) if n.startswith("Dependent care credit")]
