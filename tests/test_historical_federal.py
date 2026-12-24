# SPDX-License-Identifier: AGPL-3.0-or-later
"""Federal packs for tax years 2021-2025 against values the IRS publishes.

Every expected number is copied from an IRS publication for that year or, for
the statutory rules, worked from the figure cited beside it. All household data
is synthetic.
"""

from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import pytest
from starlette.datastructures import FormData

from app.engine.calculator import CalculationEngine, tax_table_midpoint
from app.engine.rule_loader import RulePack, RulePackError
from app.engine.scenario_checks import UnsupportedScenarioError
from app.models.domain import (
    AdjustmentsData,
    EducationExpenseData,
    FilingStatus,
    Form1099INTData,
    Form1099SSAData,
    ItemizedDeductionData,
    ResidencyStatus,
    StudentStatus,
    Taxpayer,
    TaxpayerRole,
    TaxReturnInput,
    TinType,
    W2Data,
)
from app.route_helpers.form_parsing import parse_tax_input_from_form
from app.services.rule_pack_editor import save_rule
from tests.irs_table_values import EIC_TABLE, TAX_COMPUTATION_WORKSHEET, TAX_TABLE

YEARS = (2021, 2022, 2023, 2024, 2025)
PACKS = {y: RulePack.load(Path(f"rule_packs/federal/{y}")) for y in YEARS}


def make(
    year: int,
    status: str = "single",
    wages: int | str | Decimal = 0,
    *,
    primary: dict[str, Any] | None = None,
    spouse: dict[str, Any] | None = None,
    **fields: Any,
) -> TaxReturnInput:
    w2s = [W2Data(wages=Decimal(wages))] if Decimal(wages) else []
    # Adults who are not students unless a test says otherwise.
    adult: dict[str, Any] = {"age_at_year_end": 40, "student_status": StudentStatus.NOT_A_STUDENT}

    def age_default(extra: dict[str, Any] | None) -> dict[str, Any]:
        return {**adult, "age_at_year_end": 70} if (extra or {}).get("is_65_or_older") else adult

    people = [
        Taxpayer(
            role=TaxpayerRole.PRIMARY, **{**age_default(primary), "w2s": w2s, **(primary or {})}
        )
    ]
    if status == "mfj" or spouse is not None:
        people.append(
            Taxpayer(role=TaxpayerRole.SPOUSE, **{**age_default(spouse), **(spouse or {})})
        )
    fields.setdefault("qualifying_child_of_another", False)
    if status == "mfs":
        fields.setdefault("state_of_residence", "GA")
    if year == 2021:
        fields.setdefault("economic_impact_payment_3", Decimal("0"))
        fields.setdefault("advance_child_tax_credit", Decimal("0"))
    return TaxReturnInput(
        tax_year=year, filing_status=FilingStatus(status), taxpayers=people, **fields
    )


def values(inputs: TaxReturnInput) -> dict[str, Decimal]:
    """Every computed rule, keyed without the 'fed.YYYY.' prefix."""
    engine = CalculationEngine(PACKS[inputs.tax_year], inputs)
    engine.run()
    return {k.removeprefix(f"fed.{inputs.tax_year}."): v for k, v in engine.resolved.items()}


def tax_on(year: int, status: str, taxable: int | str) -> Decimal:
    standard = PACKS[year].constants["standard_deduction"][status]
    wages = Decimal(taxable) + Decimal(standard)
    result = values(make(year, status, wages, primary={"age_at_year_end": 30}))
    assert result["taxable_income"] == Decimal(taxable)
    return result["tax.brackets"]


# ── Tax Table and Tax Computation Worksheet ─────────────────


@pytest.mark.parametrize("year", YEARS)
def test_tax_table_extracts(year: int) -> None:
    for low, single, joint, separate in TAX_TABLE[year]:
        income = max(low, 1)
        for status, printed in (("single", single), ("mfj", joint), ("mfs", separate)):
            assert tax_on(year, status, income) == printed, (year, status, low)


@pytest.mark.parametrize(
    ("year", "printed"), [(2021, 2641), (2022, 2628), (2023, 2599), (2024, 2575), (2025, 2562)]
)
def test_tax_table_sample_from_instructions(year: int, printed: int) -> None:
    """1040 instructions, "Sample Table": joint filers with $25,300."""
    assert tax_on(year, "mfj", 25300) == printed
    assert tax_on(year, "mfj", 25349) == printed


@pytest.mark.parametrize(
    ("income", "midpoint"),
    [(4, 0), (5, 10), (15, 20), (25, "37.5"), (2999, "2987.5"), (3000, 3025), (99999, 99975)],
)
def test_tax_table_row_midpoints(income: int, midpoint: int | str) -> None:
    assert tax_table_midpoint(Decimal(income)) == Decimal(str(midpoint))


@pytest.mark.parametrize("year", YEARS)
def test_tax_computation_worksheet_from_100000(year: int) -> None:
    rows = TAX_COMPUTATION_WORKSHEET[year]
    for index, (status, over, rate, subtraction) in enumerate(rows):
        if status == "hoh":
            continue
        later = rows[index + 1] if index + 1 < len(rows) else None
        ceiling = later[1] if later and later[0] == status else over + 1000
        # The first row is "at least $100,000"; later rows are "over" their bound.
        for income in (over if over == 100000 else over + 1, ceiling):
            expected = Decimal(income) * rate / 100 - Decimal(subtraction)
            assert tax_on(year, status, income) == expected.quantize(
                Decimal("1"), ROUND_HALF_UP
            ), (year, status, income)


# ── Earned income credit ────────────────────────────────────


@pytest.mark.parametrize("year", YEARS)
def test_eic_table_extracts(year: int) -> None:
    for low, joint, children, printed in EIC_TABLE[year]:
        status = "mfj" if joint else "single"
        got = values(
            make(year, status, low, primary={"age_at_year_end": 30}, qualifying_children=children)
        )
        assert got["credits.eic.final"] == printed, (year, status, children, low)


@pytest.mark.parametrize("year", YEARS)
def test_eic_instructions_example(year: int) -> None:
    """1040 instructions, line 27: $2,455 with one child gives $842."""
    got = values(make(year, "single", 2455, qualifying_children=1))
    assert got["credits.eic.final"] == 842


# Footnotes to the EIC Table: (year, "at least", "less than", children, joint, credit)
EIC_PARTIAL_ROWS = [
    (2021, 21400, 21430, 0, False, 2),
    (2021, 27350, 27380, 0, True, 2),
    (2021, 57400, 57414, 3, True, 2),
    (2022, 16450, 16480, 0, False, 1),
    (2022, 49350, 49399, 2, False, 5),
    (2023, 46550, 46560, 1, False, 1),
    (2023, 63350, 63398, 3, True, 5),
    (2024, 18550, 18591, 0, False, 2),
    (2024, 25500, 25511, 0, True, 0),
    (2024, 49050, 49084, 1, False, 3),
    (2024, 59850, 59899, 3, False, 5),
    (2025, 50400, 50434, 1, False, 3),
    (2025, 68650, 68675, 3, True, 3),
]


@pytest.mark.parametrize(("year", "low", "high", "children", "joint", "credit"), EIC_PARTIAL_ROWS)
def test_eic_partial_rows(
    year: int, low: int, high: int, children: int, joint: bool, credit: int
) -> None:
    status = "mfj" if joint else "single"
    age = {"age_at_year_end": 30}
    inside = values(make(year, status, low, primary=age, qualifying_children=children))
    beyond = values(make(year, status, high, primary=age, qualifying_children=children))
    assert inside["credits.eic.final"] == credit
    assert beyond["credits.eic.final"] == 0


@pytest.mark.parametrize(
    ("age", "year", "allowed"),
    [(24, 2022, False), (25, 2022, True), (24, 2021, True), (19, 2021, True), (65, 2023, False)],
)
def test_childless_eic_age(age: int, year: int, allowed: bool) -> None:
    """IRC 32(c)(1)(A)(ii); 2021 lowered the floor to 19 (ARPA 9621)."""
    got = values(make(year, "single", 8000, primary={"age_at_year_end": age}))
    assert (got["credits.eic.final"] > 0) is allowed


def test_eic_needs_social_security_numbers() -> None:
    got = values(
        make(2024, "mfj", 20000, spouse={"tin_type": TinType.ITIN}, qualifying_children=1)
    )
    assert got["credits.eic.final"] == 0


# ── Worked examples in IRS publications ─────────────────────


@pytest.mark.parametrize("year", YEARS)
def test_pub_915_example_1(year: int) -> None:
    """Pub. 915 Example 1: $5,980 of benefits, $2,990 taxable."""
    inputs = make(
        year,
        "single",
        9400,
        primary={
            "w2s": [W2Data(wages=Decimal("9400"))],
            "form_1099_ssas": [Form1099SSAData(total_benefits=Decimal("5980"))],
            "form_1099_ints": [Form1099INTData(interest_income=Decimal("990"))],
        },
        other_income=Decimal("18600"),
    )
    assert values(inputs)["gross_income.social_security"] == 2990


@pytest.mark.parametrize(("year", "limit"), [(2021, 6000), (2023, 6500), (2025, 7000)])
def test_ira_limit_and_compensation(year: int, limit: int) -> None:
    """Pub. 590-A: the smaller of the year's limit and taxable compensation."""
    plenty = make(year, wages=24000, adjustments=AdjustmentsData(ira_contributions=Decimal("9000")))
    student = make(year, wages=3500, adjustments=AdjustmentsData(ira_contributions=Decimal("9000")))
    assert values(plenty)["adjustments.ira"] == limit
    assert values(student)["adjustments.ira"] == 3500


def test_ira_phaseout_for_active_duty() -> None:
    """2024 single and covered: $77,000-$87,000 (Notice 2023-75); half way is half."""
    inputs = make(
        2024,
        wages=82000,
        primary={"w2s": [W2Data(wages=Decimal("82000"))], "is_active_duty_military": True},
        adjustments=AdjustmentsData(ira_contributions=Decimal("7000")),
    )
    assert values(inputs)["adjustments.ira"] == 3500


# ── Rules corrected in the existing packs ───────────────────


@pytest.mark.parametrize("year", YEARS)
def test_student_loan_interest_phaseout_and_mfs_bar(year: int) -> None:
    paid = AdjustmentsData(student_loan_interest=Decimal("2500"))
    assert values(make(year, wages=50000, adjustments=paid))["adjustments.student_loan"] == 2500
    assert values(make(year, wages=120000, adjustments=paid))["adjustments.student_loan"] == 0
    assert values(make(year, "mfs", 50000, adjustments=paid))["adjustments.student_loan"] == 0


@pytest.mark.parametrize("year", YEARS)
def test_dependent_care_credit_barred_for_mfs(year: int) -> None:
    fields: dict[str, Any] = {
        "dependent_care_expenses": Decimal("5000"),
        "dependent_care_qualifying_persons": 1,
    }
    assert values(make(year, wages=60000, **fields))["credits.care.final"] > 0
    assert values(make(year, "mfs", 60000, **fields))["credits.care.final"] == 0


@pytest.mark.parametrize("year", YEARS)
def test_qualifying_surviving_spouse_thresholds(year: int) -> None:
    """Form 8959 and Schedule 8812 use $200,000 for this status, not the joint figure."""
    got = values(make(year, "qss", 210000, qualifying_children=1))
    assert got["addl_medicare.threshold"] == 200000
    assert got["credits.ctc.threshold"] == 200000


@pytest.mark.parametrize(
    ("year", "earned", "expected"),
    [(2021, 100, 1100), (2022, 800, 1200), (2023, 1000, 1400), (2024, 5000, 5450), (2025, 9000, 9450)],
)
def test_dependent_standard_deduction(year: int, earned: int, expected: int) -> None:
    """Rev. Proc. amounts: the greater of the floor and earned income plus the add-on."""
    got = values(make(year, wages=earned, can_be_claimed_as_dependent=True))
    assert got["deductions.standard_total"] == expected


def test_mfs_spouse_itemizes_zeroes_standard_deduction() -> None:
    got = values(make(2023, "mfs", 40000, spouse_itemizes=True))
    assert got["deductions.standard_total"] == 0
    assert got["taxable_income"] == 40000


@pytest.mark.parametrize("year", YEARS)
def test_mfs_lived_apart_uses_single_social_security_base(year: int) -> None:
    benefits = {"form_1099_ssas": [Form1099SSAData(total_benefits=Decimal("10000"))]}
    together = make(year, "mfs", primary=benefits)
    apart = make(year, "mfs", primary=benefits, lived_apart_all_year=True)
    assert values(together)["gross_income.social_security"] > 0
    assert values(apart)["gross_income.social_security"] == 0


@pytest.mark.parametrize("year", YEARS)
def test_capital_loss_limit(year: int) -> None:
    for status, limit in (("single", 3000), ("mfs", 1500)):
        got = values(make(year, status, 50000, long_term_loss_carryover=Decimal("10000")))
        assert got["gross_income.capital_gains_limited"] == -limit


@pytest.mark.parametrize(
    ("year", "cap"),
    [(2021, 10000), (2022, 10000), (2023, 10000), (2024, 10000), (2025, 40000)],
)
def test_salt_cap(year: int, cap: int) -> None:
    taxes = ItemizedDeductionData(state_local_taxes=Decimal("60000"))
    got = values(make(year, wages=200000, itemized_deductions=taxes))
    assert got["itemized.salt_total"] == cap
    separate = values(make(year, "mfs", 200000, itemized_deductions=taxes))
    assert separate["itemized.salt_total"] == cap / 2


@pytest.mark.parametrize("year", YEARS)
def test_education_credits_not_for_dependents(year: int) -> None:
    students = [EducationExpenseData(qualified_expenses=Decimal("4000"))]
    claimed = make(year, wages=30000, education_students=students, can_be_claimed_as_dependent=True)
    assert values(claimed)["credits.edu.aotc_nonrefundable"] == 0
    assert values(claimed)["credits.edu.aotc_refundable"] == 0


@pytest.mark.parametrize(
    ("year", "agi", "credit"),
    [(2021, 19750, 1000), (2022, 20500, 1000), (2023, 21750, 1000), (2024, 23000, 1000),
     (2025, 23750, 1000), (2024, 40000, 0)],
)
def test_savers_credit(year: int, agi: int, credit: int) -> None:
    """Form 8880: 50% of up to $2,000 at or below the year's first limit."""
    inputs = make(
        year,
        wages=agi,
        primary={
            "w2s": [W2Data(wages=Decimal(agi))],
            "retirement_savings_contributions": Decimal("2500"),
        },
    )
    assert values(inputs)["credits.saver.final"] == credit


# ── 2021 (American Rescue Plan) ─────────────────────────────


def test_2021_child_tax_credit_amounts_and_advance() -> None:
    """Schedule 8812 (2021): $3,600 under 6, $3,000 otherwise, less Letter 6419."""
    got = values(
        make(
            2021,
            wages=50000,
            qualifying_children=2,
            qualifying_children_under_6=1,
            advance_child_tax_credit=Decimal("3300"),
        )
    )
    assert got["credits.ctc.after_phaseout"] == 6600
    assert got["credits.ctc.after_advance"] == 3300


def test_2021_child_tax_credit_first_phaseout() -> None:
    """Over $75,000 single, $50 per $1,000 until the increase is gone."""
    got = values(
        make(2021, wages=85000, qualifying_children=1, qualifying_children_under_6=1)
    )
    assert got["credits.ctc.after_phaseout"] == 3100


def test_2021_recovery_rebate() -> None:
    """IRC 6428B: $1,400 a person, phased out $75,000-$80,000 single."""
    assert values(make(2021, wages=50000))["credits.rebate.final"] == 1400
    assert values(make(2021, wages=77500))["credits.rebate.final"] == 700
    assert values(make(2021, wages=80000))["credits.rebate.final"] == 0
    paid = make(2021, wages=50000, economic_impact_payment_3=Decimal("1400"))
    assert values(paid)["credits.rebate.final"] == 0


def test_2021_rebate_military_joint_return_needs_one_ssn() -> None:
    """IRC 6428B(e)(2)(C)."""
    spouse = {"tin_type": TinType.ITIN}
    civilian = make(2021, "mfj", 50000, spouse=spouse)
    military = make(
        2021,
        "mfj",
        50000,
        primary={"w2s": [W2Data(wages=Decimal("50000"))], "is_active_duty_military": True},
        spouse=spouse,
    )
    assert values(civilian)["credits.rebate.final"] == 1400
    assert values(military)["credits.rebate.final"] == 2800


def test_2021_dependent_care_credit_is_half_and_refundable() -> None:
    """Form 2441 (2021): 50% of up to $8,000 for one person, AGI to $125,000."""
    got = values(
        make(
            2021,
            wages=100000,
            dependent_care_expenses=Decimal("9000"),
            dependent_care_qualifying_persons=1,
        )
    )
    assert got["credits.care.final"] == 4000
    assert got["credits.care.refundable"] == 4000


@pytest.mark.parametrize(("status", "cash", "allowed"), [
    ("single", 500, 300), ("mfj", 900, 600), ("mfs", 500, 300)])
def test_2021_non_itemizer_charity(status: str, cash: int, allowed: int) -> None:
    given = ItemizedDeductionData(charitable_cash=Decimal(cash))
    got = values(make(2021, status, 50000, itemized_deductions=given))
    assert got["deductions.charity_nonitemizer"] == allowed


# ── 2025 (P.L. 119-21) ──────────────────────────────────────


def test_2025_schedule_1a_tips_and_seniors() -> None:
    inputs = make(
        2025,
        wages=60000,
        primary={
            "w2s": [W2Data(wages=Decimal("60000"))],
            "qualified_tips": Decimal("30000"),
            "is_65_or_older": True,
        },
    )
    plain = values(make(2025, wages=60000))
    got = values(inputs)
    # $25,000 tip cap, $6,000 senior deduction, $2,000 age add-on (Rev. Proc. 2025-32).
    assert plain["taxable_income"] - got["taxable_income"] == 25000 + 6000 + 2000


# ── Situations refused rather than guessed ──────────────────


@pytest.mark.parametrize(
    ("inputs", "message"),
    [
        (make(2024, "single", 50000, nonresident_alien_spouse=True), "cannot file as single"),
        (make(2024, "mfj", 50000, nonresident_alien_spouse=True), "6013"),
        (
            make(2024, "mfj", 50000,
                 spouse={"residency_status": ResidencyStatus.NONRESIDENT_ALIEN}),
            "6013",
        ),
        (
            make(2024, primary={"residency_status": ResidencyStatus.DUAL_STATUS}),
            "(?i)dual",
        ),
        (
            make(2024, "mfs", 50000,
                 primary={"w2s": [W2Data(wages=Decimal("50000"))], "domicile_state": "TX"}),
            "community property",
        ),
        (
            TaxReturnInput(tax_year=2021, filing_status=FilingStatus.SINGLE),
            "6475",
        ),
        (make(2021, qualifying_children=1, advance_child_tax_credit=None), "6419"),
        (
            make(2021, wages=500000, qualifying_children=1,
                 advance_child_tax_credit=Decimal("1500")),
            "exceed",
        ),
    ],
)
def test_unsupported_scenarios_are_refused(inputs: TaxReturnInput, message: str) -> None:
    with pytest.raises(UnsupportedScenarioError, match=message):
        CalculationEngine(PACKS[inputs.tax_year], inputs).run()


def test_joint_return_with_election_is_computed() -> None:
    inputs = make(
        2024,
        "mfj",
        50000,
        nonresident_alien_spouse=True,
        nonresident_spouse_election=True,
    )
    assert values(inputs)["deductions.standard_total"] == 29200


# ── Pack metadata, loader checks, editor ────────────────────


# The Revenue Procedure with each year's inflation adjustments.
REVENUE_PROCEDURE = {2021: "2020-45", 2022: "2021-45", 2023: "2022-38", 2024: "2023-34",
                     2025: "2024-40"}
SOURCE_GROUPS = {
    "brackets", "tax_table", "standard_deduction", "capital_gains", "eitc", "child_tax_credit",
    "dependent_care", "education", "retirement", "hsa", "social_security", "itemized",
    "surtaxes", "self_employment", "military",
}


@pytest.mark.parametrize("year", YEARS)
def test_federal_pack_cites_sources(year: int) -> None:
    import yaml

    manifest = yaml.safe_load(
        Path(f"rule_packs/federal/{year}/federal_{year}_manifest.yaml").read_text()
    )
    sources = manifest["sources"]
    assert not SOURCE_GROUPS - set(sources)
    for group in ("brackets", "standard_deduction", "capital_gains", "eitc"):
        assert f"Rev. Proc. {REVENUE_PROCEDURE[year]} section" in sources[group], group
    for group in ("tax_table", "child_tax_credit", "dependent_care", "itemized", "military"):
        assert f"--{year}.pdf" in sources[group], group


def _write_pack(tmp: Path, rule: str, manifest_extra: str = "") -> Path:
    (tmp / "manifest.yaml").write_text(
        'version: "1.0.0"\ntax_year: 2024\njurisdiction: "federal"\n' + manifest_extra
    )
    (tmp / "rules.yaml").write_text("rules:\n" + rule)
    return tmp


BRACKETS = """  - id: "fed.2024.tax.brackets"
    type: "bracket_table"
    description: "d"
    input: { literal: "1000" }
    key: { ref: "input.filing_status" }
    tables:
      single: [{ lower: "0", upper: null, rate: "0.10" }]
"""


@pytest.mark.parametrize(
    ("rule", "manifest_extra"),
    [
        (BRACKETS, "sources: [a]\n"),
        (BRACKETS, "sources: {a: 1}\n"),
        (BRACKETS + '    tax_table: { above: "1" }\n', ""),
        (
            '  - id: "fed.2024.x"\n    type: "eic_table"\n    description: "d"\n'
            '    earned_income: { literal: "1" }\n',
            "",
        ),
    ],
)
def test_loader_rejects_malformed_additions(
    tmp_path: Path, rule: str, manifest_extra: str
) -> None:
    with pytest.raises(RulePackError):
        RulePack.load(_write_pack(tmp_path, rule, manifest_extra))


def test_editor_keeps_tax_table_and_refuses_to_replace_eic_table(tmp_path: Path) -> None:
    import shutil

    import yaml

    custom = tmp_path / "federal" / "2024" / "custom_v1"
    custom.mkdir(parents=True)
    source = Path("rule_packs/federal/2024")
    shutil.copy(source / "federal_2024_manifest.yaml", custom / "manifest.yaml")
    shutil.copy(source / "federal_2024_rules.yaml", custom / "rules.yaml")
    rules = {r["id"]: r for r in yaml.safe_load((custom / "rules.yaml").read_text())["rules"]}

    edited = {k: v for k, v in rules["fed.2024.tax.brackets"].items() if k != "tax_table"}
    save_rule("federal", 2024, "custom_v1", "fed.2024.tax.brackets", edited, base_dir=tmp_path)
    saved = {r["id"]: r for r in yaml.safe_load((custom / "rules.yaml").read_text())["rules"]}
    assert saved["fed.2024.tax.brackets"]["tax_table"] == {"below": "100000"}

    eic = "fed.2024.credits.eic.tentative"
    with pytest.raises(ValueError, match="eic_table"):
        save_rule(
            "federal", 2024, "custom_v1", eic,
            {"id": eic, "type": "sum", "description": "d", "inputs": {"items": []}},
            base_dir=tmp_path,
        )


# ── Web form ────────────────────────────────────────────────


def _form(**extra: str) -> dict[str, str]:
    return {
        "tax_year": "2021",
        "filing_status": "single",
        "p_first": "Test",
        "p_last": "Person",
        "p_w2_0_wages": "50000",
        **extra,
    }


def test_web_form_collects_situation_fields() -> None:
    blank = parse_tax_input_from_form(FormData(_form()), YEARS)
    assert blank.economic_impact_payment_3 is None  # refused later, not assumed zero
    filled = parse_tax_input_from_form(
        FormData(_form(eip3="0", p_age="30", p_plan="no", p_tin="itin", nra_spouse="1")), YEARS
    )
    assert filled.economic_impact_payment_3 == 0
    assert filled.nonresident_alien_spouse
    person = filled.taxpayers[0]
    assert (person.age_at_year_end, person.covered_by_retirement_plan) == (30, False)
    assert person.tin_type == TinType.ITIN


def test_calculate_page_offers_the_new_fields() -> None:
    page = Path("app/templates/pages/calculate.html").read_text()
    for name in ("eip3", "advance_ctc", "nra_spouse", "community_allocated", "p_age", "s_tin"):
        assert f'name="{name}"' in page
