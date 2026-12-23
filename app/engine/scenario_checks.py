# SPDX-License-Identifier: AGPL-3.0-or-later
"""Filing situations: which ones are refused, and the flags rules read for the rest.

The engine prefers an explicit refusal to a plausible but wrong number.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal

from app.engine.rule_loader import RulePackError
from app.models.domain import (
    FilingStatus,
    ResidencyStatus,
    Taxpayer,
    TaxpayerRole,
    TaxReturnInput,
    TinType,
)

COMMUNITY_PROPERTY_STATES = frozenset({"AZ", "CA", "ID", "LA", "NV", "NM", "TX", "WA", "WI"})


class UnsupportedScenarioError(RulePackError):
    """The return describes a situation this engine cannot compute correctly."""


def check_supported_scenario(inputs: TaxReturnInput, year: int) -> None:
    """Refuse, before calculating, situations that would produce a wrong number."""
    status = inputs.filing_status
    for tp in inputs.taxpayers:
        if tp.residency_status == ResidencyStatus.DUAL_STATUS:
            raise UnsupportedScenarioError(
                "Unsupported: dual-status returns (IRS Publication 519) are not computed"
            )
        if tp.residency_status == ResidencyStatus.NONRESIDENT_ALIEN:
            if tp.role == TaxpayerRole.PRIMARY:
                raise UnsupportedScenarioError(
                    "Unsupported: nonresident alien returns (Form 1040-NR) are not computed"
                )
            if not (status == FilingStatus.MFJ and inputs.nonresident_spouse_election):
                raise UnsupportedScenarioError(
                    "Unsupported: a nonresident alien spouse can be on a joint return only "
                    "with an IRC 6013(g) or (h) election"
                )

    if inputs.nonresident_alien_spouse:
        if status == FilingStatus.SINGLE:
            raise UnsupportedScenarioError(
                "Unsupported: a married person cannot file as single"
            )
        if status == FilingStatus.MFJ and not inputs.nonresident_spouse_election:
            raise UnsupportedScenarioError(
                "Unsupported: a joint return with a nonresident alien spouse needs an "
                "IRC 6013(g) or (h) election"
            )

    if status == FilingStatus.MFS and not inputs.community_income_allocated:
        states = {tp.domicile_state.strip().upper() for tp in inputs.taxpayers}
        states.add(inputs.state_of_residence.strip().upper())
        community = sorted(states & COMMUNITY_PROPERTY_STATES)
        if community:
            raise UnsupportedScenarioError(
                f"Unsupported: married filing separately with a community property domicile "
                f"({', '.join(community)}) needs community income split first (IRS Publication "
                f"555; IRC 879 for a nonresident alien spouse). Enter the already-allocated "
                f"amounts and mark community income as allocated"
            )

    covered = any(
        _covered(tp.covered_by_retirement_plan, tp.is_active_duty_military)
        for tp in inputs.taxpayers
    )
    ira = inputs.adjustments.ira_contributions + inputs.adjustments.spouse_ira_contributions
    if ira > 0 and covered and inputs.total_social_security_benefits() > 0:
        raise UnsupportedScenarioError(
            "Unsupported: IRA deduction with both a workplace plan and Social Security "
            "benefits (IRS Publication 590-A Appendix B) is not computed"
        )

    if year == 2021:
        if inputs.economic_impact_payment_3 is None:
            raise UnsupportedScenarioError(
                "2021 needs the third economic impact payment received (IRS Letter 6475); "
                "enter 0 if none"
            )
        if inputs.qualifying_children > 0:
            if inputs.advance_child_tax_credit is None:
                raise UnsupportedScenarioError(
                    "2021 needs the advance child tax credit received (IRS Letter 6419); "
                    "enter 0 if none"
                )
            if not inputs.us_main_home_over_half_year:
                raise UnsupportedScenarioError(
                    "Unsupported: the 2021 child tax credit without a US main home for more "
                    "than half the year is not computed"
                )


def check_computed_scenario(
    inputs: TaxReturnInput, year: int, resolved: Mapping[str, Decimal]
) -> None:
    """Refuse situations that can only be detected from computed amounts."""
    if year == 2021:
        advance = inputs.advance_child_tax_credit or Decimal("0")
        allowed = resolved.get(f"fed.{year}.credits.ctc.after_phaseout", Decimal("0"))
        if advance > allowed:
            raise UnsupportedScenarioError(
                "Unsupported: advance child tax credit payments exceed the 2021 credit, and "
                "the Schedule 8812 Part III repayment is not computed"
            )


def _covered(flag: bool | None, active_duty: bool) -> bool:
    return active_duty if flag is None else flag


def _flag(value: bool) -> Decimal:
    return Decimal("1") if value else Decimal("0")


def resolve_situation_inputs(inputs: TaxReturnInput, year: int) -> dict[str, Decimal]:
    """``input.*`` values describing the household, derived from the return."""
    zero = Decimal("0")
    mfj = inputs.filing_status == FilingStatus.MFJ
    mfs = inputs.filing_status == FilingStatus.MFS
    primary = [tp for tp in inputs.taxpayers if tp.role == TaxpayerRole.PRIMARY]
    spouse = [tp for tp in inputs.taxpayers if tp.role == TaxpayerRole.SPOUSE]

    ages = [(tp.age_at_year_end, tp.is_65_or_older) for tp in inputs.taxpayers] or [(None, False)]
    childless_25_64 = any(
        not senior and (age is None or 25 <= age <= 64) for age, senior in ages
    )
    childless_19_up = any(age is None or age >= 19 for age, _ in ages)

    covered_p = any(
        _covered(tp.covered_by_retirement_plan, tp.is_active_duty_military) for tp in primary
    )
    covered_s = any(
        _covered(tp.covered_by_retirement_plan, tp.is_active_duty_military) for tp in spouse
    ) or (mfs and inputs.spouse_covered_by_retirement_plan)

    def over_49(people: list[Taxpayer]) -> bool:
        return any(
            tp.is_65_or_older or (tp.age_at_year_end or 0) >= 50 for tp in people
        )

    earned = sum(
        (
            sum((w.wages for w in tp.w2s), zero)
            + sum((n.nonemployee_compensation for n in tp.form_1099_necs), zero)
            for tp in inputs.taxpayers
        ),
        zero,
    )

    savers = [tp.retirement_savings_contributions for tp in inputs.taxpayers]
    all_ssn = all(tp.tin_type == TinType.SSN for tp in inputs.taxpayers)
    any_ssn = not inputs.taxpayers or any(tp.tin_type == TinType.SSN for tp in inputs.taxpayers)
    any_tin = not inputs.taxpayers or any(tp.tin_type != TinType.NONE for tp in inputs.taxpayers)

    # 2021 recovery rebate (IRC 6428B): $1,400 per person with an SSN, plus
    # dependents. On a joint return with an active service member, one SSN
    # covers both spouses (IRC 6428B(e)(2)(C)).
    military = any(tp.is_active_duty_military for tp in inputs.taxpayers)
    ssn_count = sum(tp.tin_type == TinType.SSN for tp in inputs.taxpayers)
    if mfj and military and ssn_count >= 1:
        ssn_count = len(inputs.taxpayers)
    dependents = inputs.qualifying_children + inputs.other_dependents
    rebate_persons = 0 if inputs.can_be_claimed_as_dependent else ssn_count + dependents

    return {
        "input.flag.spouse_itemizes": _flag(mfs and inputs.spouse_itemizes),
        "input.flag.dependent_filer": _flag(inputs.can_be_claimed_as_dependent),
        "input.flag.lived_apart": _flag(mfs and inputs.lived_apart_all_year),
        "input.flag.us_home": _flag(inputs.us_main_home_over_half_year),
        "input.flag.all_ssn": _flag(all_ssn),
        "input.flag.any_ssn": _flag(any_ssn),
        "input.flag.any_tin": _flag(any_tin),
        "input.flag.childless_age_25_64": _flag(childless_25_64),
        "input.flag.childless_age_19_up": _flag(childless_19_up),
        "input.earned_income.total": earned,
        "input.ira.spouse_contributions": inputs.adjustments.spouse_ira_contributions,
        "input.ira.primary_covered": _flag(covered_p),
        "input.ira.spouse_covered": _flag(covered_s),
        "input.ira.primary_age_50": _flag(over_49(primary)),
        "input.ira.spouse_age_50": _flag(over_49(spouse)),
        "input.savers.first": savers[0] if savers else zero,
        "input.savers.second": savers[1] if len(savers) > 1 else zero,
        "input.ctc.children_under_6": Decimal(
            min(inputs.qualifying_children_under_6, inputs.qualifying_children)
        ),
        "input.ctc.advance": inputs.advance_child_tax_credit or zero,
        "input.rebate.persons": Decimal(rebate_persons),
        "input.rebate.received": inputs.economic_impact_payment_3 or zero,
        "input.sched1a.tips": sum((tp.qualified_tips for tp in inputs.taxpayers), zero),
        "input.sched1a.overtime": sum((tp.qualified_overtime for tp in inputs.taxpayers), zero),
        "input.sched1a.car_loan_interest": inputs.car_loan_interest,
        "input.sched1a.seniors_with_ssn": Decimal(
            sum(tp.is_65_or_older and tp.tin_type == TinType.SSN for tp in inputs.taxpayers)
        ),
    }
