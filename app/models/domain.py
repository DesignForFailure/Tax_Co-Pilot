# SPDX-License-Identifier: AGPL-3.0-or-later
# Tax_Co-Pilot - Local-first personal tax software system
# Copyright (C) 2026  Tax_Co-Pilot Contributors
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published
# by the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""Core domain models for Tax Copilot.

Security/QA notes:
- Use `default_factory=list` for all list fields to avoid shared mutable defaults.
- Keep models pure (no DB / IO side effects) to preserve auditability.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, model_validator


def new_id() -> str:
    return str(uuid.uuid4())


class FilingStatus(StrEnum):
    SINGLE = "single"
    MFJ = "mfj"
    MFS = "mfs"
    HOH = "hoh"
    QSS = "qss"


class TaxpayerRole(StrEnum):
    PRIMARY = "primary"
    SPOUSE = "spouse"


class ResidencyStatus(StrEnum):
    """Federal income tax residency of a person for the whole tax year."""

    CITIZEN_OR_RESIDENT = "citizen_or_resident"
    NONRESIDENT_ALIEN = "nonresident_alien"
    DUAL_STATUS = "dual_status"


class StudentStatus(StrEnum):
    """Enrolment during at least 5 calendar months of the year."""

    NOT_A_STUDENT = "no"
    HALF_TIME = "half"  # at least half-time, not full-time
    FULL_TIME = "full"


class TinType(StrEnum):
    """Kind of taxpayer identification number; several credits require an SSN."""

    SSN = "ssn"
    ITIN = "itin"
    NONE = "none"


# ─── Input Models ─────────────────────────────────────────────


class W2Data(BaseModel):
    """W-2 form fields relevant to MVP."""

    employer_name: str = ""
    employer_ein: str = ""
    wages: Decimal = Decimal("0")  # Box 1
    federal_withheld: Decimal = Decimal("0")  # Box 2
    # None = left blank, which is not the same as a printed zero (a job outside
    # Social Security): Box 1 then stands in for boxes 3 and 7.
    social_security_wages: Decimal | None = None  # Box 3
    # None = left blank, which is not the same as a printed zero (a job outside
    # Social Security): Schedule 8812 Part II-B cannot be figured from a blank.
    social_security_tax: Decimal | None = None  # Box 4
    medicare_wages: Decimal = Decimal("0")  # Box 5
    medicare_tax: Decimal = Decimal("0")  # Box 6
    tips: Decimal | None = None  # Box 7
    state: str = ""  # Box 15
    state_wages: Decimal = Decimal("0")  # Box 16
    state_withheld: Decimal = Decimal("0")  # Box 17


class Form1099INTData(BaseModel):
    payer_name: str = ""
    interest_income: Decimal = Decimal("0")  # Box 1
    tax_exempt_interest: Decimal = Decimal("0")  # Box 8
    federal_withheld: Decimal = Decimal("0")


class Form1099DIVData(BaseModel):
    payer_name: str = ""
    ordinary_dividends: Decimal = Decimal("0")  # Box 1a
    qualified_dividends: Decimal = Decimal("0")  # Box 1b
    federal_withheld: Decimal = Decimal("0")


class Form1099BData(BaseModel):
    description: str = ""
    proceeds: Decimal = Decimal("0")
    cost_basis: Decimal = Decimal("0")
    is_long_term: bool = False
    federal_withheld: Decimal = Decimal("0")

    @property
    def net_gain(self) -> Decimal:
        return self.proceeds - self.cost_basis


class Form1099NECData(BaseModel):
    """1099-NEC nonemployee compensation."""

    payer_name: str = ""
    nonemployee_compensation: Decimal = Decimal("0")  # Box 1
    federal_withheld: Decimal = Decimal("0")  # Box 4


class Form1099SSAData(BaseModel):
    """SSA-1099 Social Security benefits."""

    payer_name: str = ""
    total_benefits: Decimal = Decimal("0")  # Box 5
    federal_withheld: Decimal = Decimal("0")  # Box 6


class AdjustmentsData(BaseModel):
    """Above-the-line deductions (Schedule 1 Part II)."""

    student_loan_interest: Decimal = Decimal("0")
    ira_contributions: Decimal = Decimal("0")
    hsa_contributions: Decimal = Decimal("0")
    educator_expenses: Decimal = Decimal("0")
    self_employment_tax_deduction: Decimal = Decimal("0")
    # ira_contributions above is the primary taxpayer's; the phaseout and
    # compensation limits are per person.
    spouse_ira_contributions: Decimal = Decimal("0")


class EducationExpenseData(BaseModel):
    """Qualified education expenses for one AOTC-eligible student (Form 8863 Part III)."""

    student_name: str = ""
    qualified_expenses: Decimal = Decimal("0")


class ItemizedDeductionData(BaseModel):
    """Schedule A itemized deductions."""

    medical_expenses: Decimal = Decimal("0")
    state_local_taxes: Decimal = Decimal("0")
    real_estate_taxes: Decimal = Decimal("0")
    mortgage_interest: Decimal = Decimal("0")
    charitable_cash: Decimal = Decimal("0")
    charitable_noncash: Decimal = Decimal("0")


# ─── Taxpayer ─────────────────────────────────────────────────


class Taxpayer(BaseModel):
    id: str = Field(default_factory=new_id)
    role: TaxpayerRole
    first_name: str = ""
    last_name: str = ""
    is_active_duty_military: bool = False
    domicile_state: str = ""
    # Age/blindness checkboxes (M25): the IRS tests "born before January 2
    # of {year+1}" and legal blindness on the last day of the year; the
    # flags keep birth dates out of the data model.
    is_65_or_older: bool = False
    is_blind: bool = False
    # Military service (M24). Combat pay is W-2 Box 12 code Q — the employer
    # already excludes it from Box 1 wages, so the engine must never
    # re-subtract it; it feeds the EITC election and the officer-cap check.
    nontaxable_combat_pay: Decimal = Decimal("0")
    is_commissioned_officer: bool = False
    combat_zone_months: int = Field(default=0, ge=0, le=12)
    active_duty_moving_expenses: Decimal = Decimal("0")
    reservist_travel_expenses: Decimal = Decimal("0")
    residency_status: ResidencyStatus = ResidencyStatus.CITIZEN_OR_RESIDENT
    tin_type: TinType = TinType.SSN
    # None = not stated; age tests are then assumed met (except as implied by
    # is_65_or_older).
    age_at_year_end: int | None = Field(default=None, ge=0, le=130)
    # None = not answered. Used by the saver's credit, the 2021 childless EIC and
    # Form 8863 line 7.
    student_status: StudentStatus | None = None
    # Active participant in an employer retirement plan (W-2 box 13). None =
    # follow is_active_duty_military.
    covered_by_retirement_plan: bool | None = None
    # Contributions eligible for the saver's credit (Form 8880), already net
    # of distributions.
    retirement_savings_contributions: Decimal = Decimal("0")
    # Schedule 1-A (2025): qualified tips and qualified overtime premium.
    qualified_tips: Decimal = Decimal("0")
    qualified_overtime: Decimal = Decimal("0")
    w2s: list[W2Data] = Field(default_factory=list)
    form_1099_ints: list[Form1099INTData] = Field(default_factory=list)
    form_1099_divs: list[Form1099DIVData] = Field(default_factory=list)
    form_1099_bs: list[Form1099BData] = Field(default_factory=list)
    form_1099_necs: list[Form1099NECData] = Field(default_factory=list)
    form_1099_ssas: list[Form1099SSAData] = Field(default_factory=list)

    @model_validator(mode="after")
    def _age_implies_65(self) -> Taxpayer:
        if self.age_at_year_end is not None and self.age_at_year_end >= 65:
            self.is_65_or_older = True
        return self


# ─── Tax Return Input (snapshot) ──────────────────────────────


class TaxReturnInput(BaseModel):
    """All inputs for a single return calculation."""

    tax_year: int
    filing_status: FilingStatus
    taxpayers: list[Taxpayer] = Field(default_factory=list)
    # Two-letter residence state. When set, W-2 states other than it run
    # as nonresident (wage-apportioned) returns and the residence state
    # grants a credit for taxes paid to them. Empty = every state runs
    # as a full-year resident return (the pre-M31 behavior).
    state_of_residence: str = ""
    other_income: Decimal = Decimal("0")
    # Prior-year capital loss carryovers, entered as positive amounts
    # (Schedule D lines 6 and 14).
    short_term_loss_carryover: Decimal = Decimal("0")
    long_term_loss_carryover: Decimal = Decimal("0")
    adjustments: AdjustmentsData = Field(default_factory=AdjustmentsData)
    estimated_tax_payments: Decimal = Decimal("0")
    itemized_deductions: ItemizedDeductionData = Field(default_factory=ItemizedDeductionData)
    qualifying_children: int = 0
    other_dependents: int = 0
    education_students: list[EducationExpenseData] = Field(default_factory=list)
    llc_expenses: Decimal = Decimal("0")
    dependent_care_expenses: Decimal = Decimal("0")
    dependent_care_qualifying_persons: int = 0
    # Counted within dependent_care_qualifying_persons. Only these still count for
    # a filer who can be claimed as a dependent (IRC 21(b)(1)(B), (C) and 21(e)(5)).
    dependent_care_disabled_persons: int = Field(default=0, ge=0)
    dependent_care_custodial_children: int = Field(default=0, ge=0)
    nyc_full_year_resident: bool = False
    yonkers_full_year_resident: bool = False
    ca_renter: bool = False
    # Filing situations (see the unsupported-scenario checks in the engine).
    nonresident_alien_spouse: bool = False
    nonresident_spouse_election: bool = False  # IRC 6013(g) or (h) in effect
    community_income_allocated: bool = False  # entries already split per state law / IRC 879
    spouse_itemizes: bool = False  # MFS only: forces a zero standard deduction
    spouse_covered_by_retirement_plan: bool = False  # MFS only
    lived_apart_all_year: bool = False
    # IRC 7703(b)(3), 32(d)(2)(B): spouse not in the home for the last 6 months.
    lived_apart_last_6_months: bool = False
    can_be_claimed_as_dependent: bool = False
    # Claimable, but nobody claims them: education and saver's credits stay open
    # (IRC 25A(g)(3), 25B(c)(2)(A)).
    dependency_not_claimed: bool = False
    # For a claimable filer with a child: are they a qualifying child of another
    # taxpayer (Pub. 596 Rule 10)? None = not answered.
    qualifying_child_of_another: bool | None = None
    # Form 8863 line 7 (refundable American opportunity credit; a filer under 24
    # who is not filing jointly). None = not answered.
    earned_income_under_half_support: bool | None = None  # question 5
    parent_alive_at_year_end: bool | None = None  # question 6
    # 2021 (American Rescue Plan). qualifying_children for 2021 includes
    # 17-year-olds. None = not stated, which the 2021 calculation refuses.
    # Children who count for the EIC but not the child tax credit (students
    # aged 18-23, or permanently disabled at any age).
    eic_only_children: int = Field(default=0, ge=0)
    qualifying_children_under_6: int = Field(default=0, ge=0)
    advance_child_tax_credit: Decimal | None = None  # Letter 6419
    economic_impact_payment_3: Decimal | None = None  # Letter 6475
    us_main_home_over_half_year: bool = True  # includes military stationed abroad
    # Schedule 1-A (2025) qualified passenger vehicle loan interest.
    car_loan_interest: Decimal = Decimal("0")

    @model_validator(mode="after")
    def _exclusive_ny_city_residency(self) -> TaxReturnInput:
        # NYC and Yonkers residency are modeled full-year only, so both
        # city taxes applying at once would double-tax the filer.
        if self.nyc_full_year_resident and self.yonkers_full_year_resident:
            raise ValueError(
                "Full-year residency in both New York City and Yonkers is not "
                "possible; select at most one"
            )
        return self

    def total_wages(self) -> Decimal:
        return sum((w.wages for tp in self.taxpayers for w in tp.w2s), Decimal("0"))

    def total_medicare_wages(self) -> Decimal:
        """W-2 Box 5 total, falling back to Box 1 per W-2 when Box 5 is blank.

        Box 5 is usually >= Box 1 (pre-tax retirement deferrals do not
        reduce Medicare wages), so a blank Box 5 means "not entered",
        not "zero Medicare wages".
        """
        return sum(
            (
                w.medicare_wages if w.medicare_wages > 0 else w.wages
                for tp in self.taxpayers
                for w in tp.w2s
            ),
            Decimal("0"),
        )

    def total_medicare_withheld(self) -> Decimal:
        """W-2 Box 6 total (regular 1.45% plus any 0.9% surtax withheld)."""
        return sum((w.medicare_tax for tp in self.taxpayers for w in tp.w2s), Decimal("0"))

    def social_security_withheld_for(self, role: TaxpayerRole) -> Decimal:
        """One person's W-2 Box 4 total (Schedule 3 line 11 is figured per person)."""
        return sum(self._box_4_amounts(role), Decimal("0"))

    def largest_social_security_withheld_for(self, role: TaxpayerRole) -> Decimal:
        """The most any single W-2 of one person shows in Box 4."""
        return max(self._box_4_amounts(role), default=Decimal("0"))

    def _box_4_amounts(self, role: TaxpayerRole) -> list[Decimal]:
        return [
            w.social_security_tax or Decimal("0")
            for tp in self.taxpayers
            if tp.role == role
            for w in tp.w2s
        ]

    def wages_missing_box_4(self) -> Decimal:
        """Wages on W-2s whose Box 4 is blank: Social Security tax may have been withheld.

        Box 4 is the tax on boxes 3 and 7, so an entered Box 3 (a typed 0
        included) settles the base. Only a blank Box 3 leaves the larger of
        Box 1 and Box 5 to stand in for it.
        """
        return sum(
            (
                self._payroll_wage_base(w)
                if w.social_security_wages is None
                else w.social_security_wages + (w.tips or Decimal("0"))
                for tp in self.taxpayers
                for w in tp.w2s
                if w.social_security_tax is None
            ),
            Decimal("0"),
        )

    def wages_missing_box_6(self) -> Decimal:
        """Wages on W-2s whose Box 6 is empty although the W-2 points to Medicare tax.

        Box 6 has no blank state, so an empty one counts as not entered when Box 4
        is blank too, when Box 4 holds an amount, or when Medicare wages were
        entered. A W-2 with 0 typed in Box 4 and nothing in boxes 5 and 6 is taken
        to have no Medicare tax withheld.
        """
        zero = Decimal("0")
        total = zero
        for tp in self.taxpayers:
            for w in tp.w2s:
                box_4 = w.social_security_tax
                # Medicare wages always include Social Security wages, and Box 6 is
                # 1.45% of Box 5: either one beside an empty Box 6 means Box 6 was
                # not entered.
                if w.medicare_tax == 0 and (box_4 is None or box_4 > 0 or w.medicare_wages > 0):
                    total += self._payroll_wage_base(w)
        return total

    @staticmethod
    def _payroll_wage_base(w: W2Data) -> Decimal:
        """The most one W-2's wages subject to Social Security or Medicare tax can be.

        The larger of its Social Security wages and tips (boxes 3 and 7) and its
        Medicare wages (Box 5), with Box 1 standing in for a blank box.
        """
        ss_wages = (
            w.wages
            if w.social_security_wages is None
            else w.social_security_wages + (w.tips or Decimal("0"))
        )
        medicare_wages = w.medicare_wages if w.medicare_wages > 0 else w.wages
        return max(ss_wages, medicare_wages)

    def total_interest(self) -> Decimal:
        return sum(
            (f.interest_income for tp in self.taxpayers for f in tp.form_1099_ints), Decimal("0")
        )

    def total_dividends(self) -> Decimal:
        return sum(
            (f.ordinary_dividends for tp in self.taxpayers for f in tp.form_1099_divs), Decimal("0")
        )

    def total_capital_gains(self) -> Decimal:
        return sum((f.net_gain for tp in self.taxpayers for f in tp.form_1099_bs), Decimal("0"))

    def total_long_term_capital_gains(self) -> Decimal:
        return sum(
            (f.net_gain for tp in self.taxpayers for f in tp.form_1099_bs if f.is_long_term),
            Decimal("0"),
        )

    def total_short_term_capital_gains(self) -> Decimal:
        return sum(
            (f.net_gain for tp in self.taxpayers for f in tp.form_1099_bs if not f.is_long_term),
            Decimal("0"),
        )

    def total_federal_withholding(self) -> Decimal:
        total = Decimal("0")
        for tp in self.taxpayers:
            for w in tp.w2s:
                total += w.federal_withheld
            for i in tp.form_1099_ints:
                total += i.federal_withheld
            for d in tp.form_1099_divs:
                total += d.federal_withheld
            for b in tp.form_1099_bs:
                total += b.federal_withheld
            for n in tp.form_1099_necs:
                total += n.federal_withheld
            for s in tp.form_1099_ssas:
                total += s.federal_withheld
        return total

    def total_self_employment_income(self) -> Decimal:
        return sum(
            (f.nonemployee_compensation for tp in self.taxpayers for f in tp.form_1099_necs),
            Decimal("0"),
        )

    def self_employment_income_for(self, role: TaxpayerRole) -> Decimal:
        """One person's 1099-NEC total (Schedule SE is filed per person)."""
        return sum(
            (
                f.nonemployee_compensation
                for tp in self.taxpayers
                if tp.role == role
                for f in tp.form_1099_necs
            ),
            Decimal("0"),
        )

    def social_security_wages_for(self, role: TaxpayerRole) -> Decimal:
        """One person's W-2 boxes 3 and 7 (Schedule SE line 8a).

        Box 1 stands in per W-2 when Box 3 is blank; it already includes tips.
        """
        return sum(
            (
                w.wages
                if w.social_security_wages is None
                else w.social_security_wages + (w.tips or Decimal("0"))
                for tp in self.taxpayers
                if tp.role == role
                for w in tp.w2s
            ),
            Decimal("0"),
        )

    def total_social_security_benefits(self) -> Decimal:
        return sum(
            (f.total_benefits for tp in self.taxpayers for f in tp.form_1099_ssas),
            Decimal("0"),
        )

    def total_adjustments(self) -> Decimal:
        a = self.adjustments
        return (
            a.student_loan_interest
            + a.ira_contributions
            + a.hsa_contributions
            + a.educator_expenses
            + a.self_employment_tax_deduction
        )

    def earned_income_primary(self) -> Decimal:
        """Primary taxpayer's earned income: wages + 1099-NEC compensation.

        Before the deduction for one-half of self-employment tax; the federal
        packs subtract each person's own (Form 2441 lines 4 and 5).
        """
        return self._earned_income_for_role(TaxpayerRole.PRIMARY)

    def earned_income_spouse(self) -> Decimal:
        """Spouse's earned income: wages + 1099-NEC compensation."""
        return self._earned_income_for_role(TaxpayerRole.SPOUSE)

    def _earned_income_for_role(self, role: TaxpayerRole) -> Decimal:
        total = Decimal("0")
        for tp in self.taxpayers:
            if tp.role != role:
                continue
            total += sum((w.wages for w in tp.w2s), Decimal("0"))
            total += sum(
                (n.nonemployee_compensation for n in tp.form_1099_necs), Decimal("0")
            )
        return total

    def age_blind_boxes(self) -> Decimal:
        """Count of checked age-65+/blind conditions (1040 Standard Deduction chart).

        MFS filers may also check boxes for a non-filing spouse with no
        income; that exception is unmodeled — only taxpayers on the return
        are counted.
        """
        return Decimal(
            sum(int(tp.is_65_or_older) + int(tp.is_blind) for tp in self.taxpayers)
        )

    def seniors_count(self) -> Decimal:
        """Taxpayers on the return who are 65 or older."""
        return Decimal(sum(1 for tp in self.taxpayers if tp.is_65_or_older))

    def blind_count(self) -> Decimal:
        """Taxpayers on the return who are legally blind."""
        return Decimal(sum(1 for tp in self.taxpayers if tp.is_blind))

    def total_dependents(self) -> Decimal:
        """CTC qualifying children plus other dependents (state exemptions)."""
        return Decimal(self.qualifying_children + self.other_dependents)

    def total_combat_pay(self) -> Decimal:
        """Household W-2 Box 12 code Q total (already excluded from wages)."""
        return sum((tp.nontaxable_combat_pay for tp in self.taxpayers), Decimal("0"))

    def officer_combat_pay(self) -> Decimal:
        """Combat pay reported by commissioned officers, whose exclusion is capped."""
        return sum(
            (tp.nontaxable_combat_pay for tp in self.taxpayers if tp.is_commissioned_officer),
            Decimal("0"),
        )

    def officer_combat_months(self) -> Decimal:
        """Qualifying combat-zone months across commissioned officers."""
        return Decimal(
            sum(tp.combat_zone_months for tp in self.taxpayers if tp.is_commissioned_officer)
        )

    def total_military_moving_expenses(self) -> Decimal:
        """Unreimbursed PCS moving expenses (Form 3903, IRC 217(g))."""
        return sum((tp.active_duty_moving_expenses for tp in self.taxpayers), Decimal("0"))

    def total_reservist_travel_expenses(self) -> Decimal:
        """Overnight reserve-duty travel over 100 miles (IRC 62(a)(2)(E))."""
        return sum((tp.reservist_travel_expenses for tp in self.taxpayers), Decimal("0"))

    def aotc_expenses_tier1(self) -> Decimal:
        """Sum of per-student AOTC expenses capped at $2,000 (Form 8863 Part III line 28).

        The $2,000/$4,000 per-student tiers are part of the Form 8863 line
        structure (unchanged since 2009); the credit arithmetic itself stays
        in the rule packs.
        """
        return sum(
            (min(s.qualified_expenses, Decimal("2000")) for s in self.education_students),
            Decimal("0"),
        )

    def aotc_expenses_tier2(self) -> Decimal:
        """Sum of per-student AOTC expenses capped at $4,000 (Form 8863 Part III line 27)."""
        return sum(
            (min(s.qualified_expenses, Decimal("4000")) for s in self.education_students),
            Decimal("0"),
        )

    def total_qualified_dividends(self) -> Decimal:
        return sum(
            (f.qualified_dividends for tp in self.taxpayers for f in tp.form_1099_divs),
            Decimal("0"),
        )

    def total_tax_exempt_interest(self) -> Decimal:
        return sum(
            (f.tax_exempt_interest for tp in self.taxpayers for f in tp.form_1099_ints),
            Decimal("0"),
        )


# ─── Trace / Audit Models ────────────────────────────────────


class TraceNode(BaseModel):
    """One step in the calculation trace."""

    node_id: str
    rule_id: str
    rule_pack_version: str
    description: str
    inputs: dict[str, Any]
    intermediates: list[dict[str, Any]] = Field(default_factory=list)
    result: dict[str, Any]
    explanation: str
    form_line: str = ""


class ReturnOutput(BaseModel):
    """Final computed values."""

    gross_income: Decimal
    agi: Decimal
    standard_deduction: Decimal
    taxable_income: Decimal
    federal_tax: Decimal
    total_withholding: Decimal
    refund_or_owed: Decimal  # positive = refund, negative = owed
    adjustments_total: Decimal = Decimal("0")
    estimated_tax_payments: Decimal = Decimal("0")
    total_payments: Decimal = Decimal("0")
    itemized_deductions: Decimal = Decimal("0")
    deduction_applied: Decimal = Decimal("0")
    child_tax_credit: Decimal = Decimal("0")
    total_credits: Decimal = Decimal("0")
    tax_before_credits: Decimal = Decimal("0")
    self_employment_tax: Decimal = Decimal("0")
    earned_income_credit: Decimal = Decimal("0")
    education_credits: Decimal = Decimal("0")
    dependent_care_credit: Decimal = Decimal("0")
    net_investment_income_tax: Decimal = Decimal("0")
    additional_child_tax_credit: Decimal = Decimal("0")
    additional_medicare_tax: Decimal = Decimal("0")
    capital_loss_carryover_next: Decimal = Decimal("0")


class StateReturnOutput(BaseModel):
    state: str
    state_agi: Decimal = Decimal("0")
    state_standard_deduction: Decimal = Decimal("0")
    state_personal_exemption: Decimal = Decimal("0")
    state_taxable_income: Decimal = Decimal("0")
    state_tax: Decimal = Decimal("0")
    state_credits: Decimal = Decimal("0")
    state_city_tax: Decimal = Decimal("0")
    state_withholding: Decimal = Decimal("0")
    state_refund_or_owed: Decimal = Decimal("0")


class ScenarioRun(BaseModel):
    scenario_name: str
    filing_status: FilingStatus
    total_tax: Decimal
    refund_or_owed: Decimal


class ScenarioComparison(BaseModel):
    scenario_a: ScenarioRun
    scenario_b: ScenarioRun
    diffs: list[dict[str, Any]] = Field(default_factory=list)
    recommendation: str
    savings: Decimal


class ReturnRun(BaseModel):
    """Immutable snapshot of a complete calculation run."""

    id: str = Field(default_factory=new_id)
    tax_year: int
    filing_status: FilingStatus
    scenario_name: str = "baseline"
    rule_pack_version: str
    rule_pack_checksum: str
    input_snapshot: TaxReturnInput
    output: ReturnOutput
    state_outputs: list[StateReturnOutput] = Field(default_factory=list)
    trace: list[TraceNode] = Field(default_factory=list)
    created_at: str = Field(
        default_factory=lambda: datetime.now(UTC).isoformat(timespec="seconds")
    )
    tags: str = ""
    notes: str = ""
    integrity_hash: str = ""
    previous_hash: str = ""
