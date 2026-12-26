# SPDX-License-Identifier: AGPL-3.0-or-later
"""Child tax credit: a joint return entered with one person who has no SSN.

The spouse who is not entered on a joint return is taken as holding a Social
Security number (the what-if page says so under Filing Status). For 2025 the
child tax credit and the additional child tax credit need the number of one
spouse only on a joint return (2025 Instructions for Form 1040, Schedule
8812), so the spouse taken to hold one brings the credit when the person
entered holds an ITIN. Before 2025 the filer's kind of number does not decide
this credit. All people and amounts are made up.

2025 joint return, one qualifying child, standard deduction 31,500:
- wages 10,000, nothing withheld: no tax. Credit 2,200, of which refundable
  the least of 2,200, 1,700 and 15% of (10,000 - 2,500) = 1,125. Refund 1,125.
- wages 40,000, 2,000 withheld: taxable 8,500, tax 853 (Tax Table). Credit
  against tax 853; refundable the least of 2,200 - 853 = 1,347, 1,700 and 15%
  of 37,500. Refund 2,000 + 1,347 = 3,347.
The separate return of the person entered gets neither credit without a
number of their own: 10,000 gives 0; 40,000 less 15,750 is 24,250, tax 2,675,
so 675 is owed.
"""

from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.engine.scenario_checks import resolve_situation_inputs
from app.engine.whatif import WhatIfEngine
from app.models.domain import TaxpayerRole, TaxReturnInput, TinType, W2Data
from app.services.database import init_db, list_return_runs
from main import app
from tests.test_historical_federal import PACKS, YEARS, make, values
from tests.test_posted_form_echo import _post

FLAG = "input.flag.any_ssn"
ROLES = [TaxpayerRole.PRIMARY, TaxpayerRole.SPOUSE]
NO_SSN = [TinType.ITIN, TinType.NONE]
BEFORE_2025 = (2021, 2022, 2023, 2024)

# (wages, withheld) -> credit against tax, refundable credit, refund.
CASES_2025 = [(10000, 0, 0, 1125, 1125), (40000, 2000, 853, 1347, 3347)]

# Refunds of the one-person joint return before 2025, where an ITIN is enough
# for the credit. 2021: the credit of 3,000 is refundable and the dependent
# brings a recovery rebate of 1,400; tax on 14,900 is 1,493. 2022-2024: credit
# 2,000, refundable 15% of 7,500 = 1,125 on wages of 10,000; on 40,000 the tax
# is 1,413 (taxable 14,100), 1,233 (12,300) and 1,083 (10,800), and what the
# tax leaves of the credit is refunded.
REFUND_BEFORE_2025 = {
    (2021, 10000): 4400,
    (2021, 40000): 4907,
    (2022, 10000): 1125,
    (2022, 40000): 2587,
    (2023, 10000): 1125,
    (2023, 40000): 2767,
    (2024, 10000): 1125,
    (2024, 40000): 2917,
}


def _earner(tin: TinType, wages: int, withheld: int = 0, **extra: Any) -> dict[str, Any]:
    pay = [W2Data(wages=Decimal(wages), federal_withheld=Decimal(withheld))]
    return {"tin_type": tin, "w2s": pay, **extra}


def _joint(
    year: int,
    role: TaxpayerRole,
    earner: dict[str, Any],
    other: TinType | None,
    **fields: Any,
) -> TaxReturnInput:
    """A joint return with one child; ``other`` None leaves the second person out.

    ``role`` is the record of the earner. The other spouse, where entered, is
    40 and has no income.
    """
    partner = {"tin_type": other or TinType.SSN}
    first, second = (earner, partner) if role == TaxpayerRole.PRIMARY else (partner, earner)
    fields.setdefault("qualifying_children", 1)
    both = make(year, "mfj", primary=first, spouse=second, **fields)
    if other is not None:
        return both
    return both.model_copy(
        update={"taxpayers": [tp for tp in both.taxpayers if tp.role == role]}
    )


def _flag(inputs: TaxReturnInput) -> Decimal:
    return resolve_situation_inputs(inputs, inputs.tax_year)[FLAG]


# ─── What reads the flag ──────────────────────────────────────


def test_only_the_2025_pack_reads_the_flag() -> None:
    def readers(year: int) -> set[str]:
        return {
            rule_id.removeprefix(f"fed.{year}.")
            for rule_id, rule in PACKS[year].rules.items()
            if any(
                isinstance(source, dict) and source.get("ref") == FLAG
                for source in (rule.get("inputs") or {}).values()
            )
        }

    for year in BEFORE_2025:
        assert readers(year) == set()
    assert readers(2025) == {
        "credits.ctc.base",
        "credits.actc.cap",
        "schedule1a.tips",
        "schedule1a.overtime",
    }


# ─── The flag ─────────────────────────────────────────────────


@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("tin", NO_SSN)
def test_the_spouse_not_entered_counts_as_holding_a_number(
    year: int, role: TaxpayerRole, tin: TinType
) -> None:
    alone = _joint(year, role, _earner(tin, 10000), None)
    assert len(alone.taxpayers) == 1
    assert _flag(alone) == 1
    # What the earned income credit reads says the same of that spouse: it
    # fails only for the person entered.
    assert resolve_situation_inputs(alone, year)["input.flag.all_ssn"] == 0
    with_number = _joint(year, role, _earner(TinType.SSN, 10000), None)
    assert resolve_situation_inputs(with_number, year)["input.flag.all_ssn"] == 1
    assert _flag(with_number) == 1


@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("tin", NO_SSN)
@pytest.mark.parametrize("other", NO_SSN)
def test_two_people_entered_without_a_number_have_none(
    year: int, role: TaxpayerRole, tin: TinType, other: TinType
) -> None:
    assert _flag(_joint(year, role, _earner(tin, 10000), other)) == 0


@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("status", ["single", "hoh", "qss", "mfs"])
@pytest.mark.parametrize("tin", NO_SSN)
def test_a_return_that_is_not_joint_has_nobody_missing(
    year: int, status: str, tin: TinType
) -> None:
    inputs = make(
        year,
        status,
        primary=_earner(tin, 10000),
        qualifying_children=1,
        community_income_allocated=True,
    )
    assert _flag(inputs) == 0


@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("status", ["single", "mfj", "mfs", "hoh", "qss"])
def test_a_return_with_nobody_entered_keeps_the_flag(year: int, status: str) -> None:
    inputs = make(year, status, qualifying_children=1)
    assert _flag(inputs.model_copy(update={"taxpayers": []})) == 1


# ─── 2025: the credit of the joint return ─────────────────────


@pytest.mark.parametrize(("wages", "withheld", "credit", "refundable", "refund"), CASES_2025)
@pytest.mark.parametrize("role", ROLES)
def test_2025_itin_alone_gets_the_credit_of_a_spouse_with_a_number(
    role: TaxpayerRole, wages: int, withheld: int, credit: int, refundable: int, refund: int
) -> None:
    earner = _earner(TinType.ITIN, wages, withheld)
    alone = values(_joint(2025, role, earner, None))
    both = values(_joint(2025, role, earner, TinType.SSN))
    for got in (alone, both):
        assert got["credits.ctc.base"] == 2200
        assert got["credits.ctc.final"] == credit
        assert got["credits.actc.cap"] == 1700
        assert got["credits.actc.final"] == refundable
        assert got["refund_or_owed"] == refund
    # The number is the only thing taken for that spouse here: every amount
    # the pack figures is the one of the return with the spouse entered.
    figured = {key for key in both if not key.startswith("input.")}
    assert {key: alone.get(key) for key in figured} == {key: both[key] for key in figured}


# Without any number the person entered still stops the credit: Schedule 8812
# asks a taxpayer identification number of each filer by the due date.
@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("wages", [10000, 40000])
def test_2025_a_person_entered_without_any_number_gets_no_credit(
    role: TaxpayerRole, wages: int
) -> None:
    got = values(_joint(2025, role, _earner(TinType.NONE, wages), None))
    assert got["credits.ctc.final"] == 0
    assert got["credits.actc.final"] == 0


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("other", NO_SSN)
@pytest.mark.parametrize(("wages", "withheld"), [(10000, 0), (40000, 2000)])
def test_2025_two_people_entered_without_a_number_get_no_credit(
    role: TaxpayerRole, other: TinType, wages: int, withheld: int
) -> None:
    got = values(_joint(2025, role, _earner(TinType.ITIN, wages, withheld), other))
    assert got["credits.ctc.base"] == 0
    assert got["credits.ctc.final"] == 0
    assert got["credits.actc.cap"] == 0
    assert got["credits.actc.final"] == 0
    # 40,000: the tax of 853 stays, so 2,000 - 853 comes back.
    assert got["refund_or_owed"] == (0 if wages == 10000 else 1147)


@pytest.mark.parametrize("status", ["single", "hoh", "qss", "mfs"])
def test_2025_a_return_that_is_not_joint_gets_no_credit_without_a_number(status: str) -> None:
    got = values(
        make(
            2025,
            status,
            primary=_earner(TinType.ITIN, 10000),
            qualifying_children=1,
            community_income_allocated=True,
        )
    )
    assert got["credits.ctc.base"] == 0
    assert got["credits.actc.final"] == 0
    assert got["refund_or_owed"] == 0


# The tips and overtime deductions read the same flag, but count the amounts
# of a recipient with a number only, so the spouse taken to hold one brings
# nothing for the tips of the person entered.
@pytest.mark.parametrize("role", ROLES)
def test_2025_tips_and_overtime_of_a_person_without_a_number_stay_out(
    role: TaxpayerRole,
) -> None:
    earner = _earner(
        TinType.ITIN,
        40000,
        qualified_tips=Decimal(5000),
        qualified_overtime=Decimal(3000),
    )
    alone = values(_joint(2025, role, earner, None))
    both = values(_joint(2025, role, earner, TinType.SSN))
    for got in (alone, both):
        assert got["schedule1a.tips"] == 0
        assert got["schedule1a.overtime"] == 0
    assert alone["agi.total"] == both["agi.total"] == 40000


# ─── Before 2025: nothing moves ───────────────────────────────


@pytest.mark.parametrize(("year", "wages"), sorted(REFUND_BEFORE_2025))
@pytest.mark.parametrize("role", ROLES)
def test_before_2025_the_one_person_joint_return_is_unchanged(
    year: int, wages: int, role: TaxpayerRole
) -> None:
    earner = _earner(TinType.ITIN, wages, 2000 if wages == 40000 else 0)
    alone = values(_joint(year, role, earner, None))
    assert alone["refund_or_owed"] == REFUND_BEFORE_2025[year, wages]
    # An ITIN is enough for the credit in these years, so a spouse entered
    # with either number gets the same child tax credit.
    for other in (TinType.ITIN, TinType.SSN):
        both = values(_joint(year, role, earner, other))
        for line in ("credits.ctc.base", "credits.ctc.final", "credits.actc.final"):
            assert alone[line] == both[line]
    same = values(_joint(year, role, earner, TinType.ITIN))
    figured = {key for key in same if not key.startswith("input.")}
    assert {key: alone.get(key) for key in figured} == {key: same[key] for key in figured}


# ─── The MFJ vs MFS comparison built from one person ──────────


def _one_earner(year: int, wages: int, withheld: int) -> TaxReturnInput:
    """One person under another status, as the what-if page sends a blank Spouse section."""
    return make(
        year,
        "single",
        primary=_earner(TinType.ITIN, wages, withheld),
        qualifying_children=1,
        community_income_allocated=True,
    )


@pytest.mark.parametrize(
    ("wages", "withheld", "joint", "separate"),
    [(10000, 0, 1125, 0), (40000, 2000, 3347, -675)],
)
def test_2025_comparison_gives_the_joint_return_its_credit(
    wages: int, withheld: int, joint: int, separate: int
) -> None:
    result = WhatIfEngine(PACKS[2025]).compare_filing_status(_one_earner(2025, wages, withheld))
    assert result.scenario_a.refund_or_owed == joint
    assert result.scenario_b.refund_or_owed == separate
    assert result.recommendation == "mfj"
    assert result.savings == joint - separate


@pytest.mark.parametrize(("year", "wages"), sorted(REFUND_BEFORE_2025))
def test_before_2025_the_comparison_is_unchanged(year: int, wages: int) -> None:
    withheld = 2000 if wages == 40000 else 0
    result = WhatIfEngine(PACKS[year]).compare_filing_status(_one_earner(year, wages, withheld))
    assert result.scenario_a.refund_or_owed == REFUND_BEFORE_2025[year, wages]


# ─── The pages ────────────────────────────────────────────────

ONE_EARNER_FORM = {
    "scenario": "filing_status",
    "tax_year": "2025",
    "filing_status": "single",
    "community_allocated": "1",
    "p_first": "Ann",
    "p_last": "Tester",
    "p_age": "40",
    "p_tin": "itin",
    "p_w2_0_wages": "10000",
    "p_w2_0_federal_withheld": "0",
    "qualifying_children": "1",
}
MORE_PAY = {"p_w2_0_wages": "40000", "p_w2_0_federal_withheld": "2000"}


def _results(html: str) -> str:
    return " ".join(html.split('id="comparison-results"')[1].split())


def test_the_what_if_page_puts_the_joint_return_ahead_by_the_credit() -> None:
    response = _post("/whatif", ONE_EARNER_FORM)
    assert response.status_code == 200
    results = _results(response.text)
    assert 'MFJ — Federal Refund / Owed</div> <div class="value positive"> +$1,125' in results
    assert 'MFS — Federal Refund / Owed</div> <div class="value positive"> +$0' in results
    assert "No Federal Difference" not in results
    assert 'Recommendation: <span class="text-accent">MFJ</span>' in results
    assert 'improves the federal outcome by <strong class="positive">$1,125</strong>' in results


def test_the_what_if_page_with_tax_to_take_the_credit_from() -> None:
    response = _post("/whatif", {**ONE_EARNER_FORM, **MORE_PAY})
    assert response.status_code == 200
    results = _results(response.text)
    assert 'MFJ — Federal Refund / Owed</div> <div class="value positive"> +$3,347' in results
    assert "-$675" in results
    assert 'improves the federal outcome by <strong class="positive">$4,022</strong>' in results


# The joint figure of the comparison is the one the Calculate page gives the
# same couple with the other spouse entered and holding a number.
@pytest.mark.parametrize(
    ("pay", "credit", "refundable", "refund"),
    [({}, 0, 1125, 1125), (MORE_PAY, 853, 1347, 3347)],
)
def test_the_calculate_page_agrees_with_the_spouse_entered(
    pay: dict[str, str], credit: int, refundable: int, refund: int
) -> None:
    init_db()
    fields = {key: value for key, value in ONE_EARNER_FORM.items() if key != "scenario"}
    joint = {
        **fields,
        **pay,
        "filing_status": "mfj",
        "s_first": "Bob",
        "s_last": "Tester",
        "s_age": "40",
        "s_tin": "ssn",
    }
    assert _post("/calculate", joint).status_code == 303
    runs, _ = list_return_runs(page=1, page_size=1)
    client = TestClient(app, base_url="http://localhost")
    output = client.get(f"/runs/{runs[0]['id']}/export/json").json()["output"]
    assert Decimal(output["child_tax_credit"]) == credit
    assert Decimal(output["additional_child_tax_credit"]) == refundable
    assert Decimal(output["refund_or_owed"]) == refund
