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

"""What-if scenario engine.

MVP: compare filing statuses (MFJ vs MFS) by re-running the same input snapshot.
"""

from __future__ import annotations

from copy import deepcopy
from decimal import Decimal

from app.engine.calculator import CalculationEngine
from app.engine.rule_loader import RulePack
from app.engine.scenario_checks import check_computed_scenario
from app.models.domain import FilingStatus, ScenarioComparison, ScenarioRun, TaxReturnInput


class WhatIfEngine:
    """Compare tax outcomes across different filing strategies.

    MVP: compares MFJ vs MFS for the same household inputs.
    """

    def __init__(self, federal_pack: RulePack):
        self.fed = federal_pack

    def _unallocated_household_fields(self, base: TaxReturnInput) -> list[str]:
        """Name the entries that separate returns would need shared out between spouses.

        Each separate return is built from the household input with one
        spouse's record, so everything outside the records stands on both
        returns. That is right only for a fact about the couple or the year
        (the community income box, living apart), or for an entry a separate
        return does not use: education and dependent care expenses and the
        Form 8863 line 7 answers (no such credit on a separate return, IRC
        25A(g)(6) and 21(e)(2)), the earned income credit answers (the packs
        give a separate return no earned income credit) and the spouse's
        workplace plan (read only for an IRA contribution, which is refused).
        Every other amount, count or box belongs to one spouse, and the page
        does not ask which; it is named here, in the words of the pages.
        """
        zero = Decimal("0")
        adjustments = base.adjustments
        entered = {
            "Other Income": base.other_income != zero,
            # Pub. 550, Capital Losses: only the spouse who had the loss deducts it.
            "Short-Term Loss Carryover": base.short_term_loss_carryover != zero,
            "Long-Term Loss Carryover": base.long_term_loss_carryover != zero,
            "Student Loan Interest": adjustments.student_loan_interest != zero,
            "Educator Expenses": adjustments.educator_expenses != zero,
            "HSA Contributions": adjustments.hsa_contributions != zero,
            "IRA Contributions": adjustments.ira_contributions != zero,
            "Spouse IRA Contributions": adjustments.spouse_ira_contributions != zero,
            "SE Tax Deduction": adjustments.self_employment_tax_deduction != zero,
            "Itemized Deductions": any(
                value != zero for value in base.itemized_deductions.model_dump().values()
            ),
            "Qualified Car Loan Interest": base.car_loan_interest != zero,
            "Qualifying Children": base.qualifying_children != 0,
            # Pub. 501: a dependent is claimed on one return only.
            "Other Dependents": base.other_dependents != 0,
            "EIC children not counted in Qualifying Children": base.eic_only_children != 0,
            "Advance Child Tax Credit Received": (base.advance_child_tax_credit or zero) != 0,
            "Third Economic Impact Payment": (base.economic_impact_payment_3 or zero) != 0,
            "Estimated Payments": base.estimated_tax_payments != zero,
            # One box for the household, but each spouse's own answer on a
            # separate return, where it limits that spouse's standard deduction.
            "'Someone can claim me as a dependent'": (
                base.can_be_claimed_as_dependent or base.dependency_not_claimed
            ),
            # Both separate returns here take the standard deduction, so the box
            # would leave each spouse without any deduction.
            "'Married filing separately: my spouse itemizes'": base.spouse_itemizes,
            "a nonresident alien spouse (that spouse's separate return is a Form 1040-NR, "
            "which is not computed)": (
                base.nonresident_alien_spouse or base.nonresident_spouse_election
            ),
        }
        return [label for label, present in entered.items() if present]

    def _run_mfs_household(self, base: TaxReturnInput) -> tuple[Decimal, Decimal]:
        """Run MFS as one return per taxpayer and aggregate totals."""
        if not base.taxpayers:
            # With zero taxpayers the MFS side would total $0 while the MFJ
            # run still taxes household-level income, fabricating "savings".
            raise ValueError("What-if comparison requires at least one taxpayer")
        # One person has one separate return: nothing is shared out.
        unallocated = self._unallocated_household_fields(base) if len(base.taxpayers) > 1 else []
        if unallocated:
            raise ValueError(
                "MFS what-if cannot safely allocate household-level income, deductions, "
                "payments, or dependent counts across spouses. Entered for the household: "
                f"{'; '.join(unallocated)}. On separate returns each of these belongs to one "
                "spouse, and this page does not ask which. Clear those entries to compare "
                "the rest, or figure each spouse's separate return on the Calculate page."
            )

        total_tax = Decimal("0")
        total_refund_or_owed = Decimal("0")

        for tp in base.taxpayers:
            mfs_inp = deepcopy(base)
            mfs_inp.filing_status = FilingStatus.MFS
            mfs_inp.nonresident_spouse_election = False
            mfs_inp.taxpayers = [deepcopy(tp)]
            mfs_run = CalculationEngine(self.fed, mfs_inp).run()
            total_tax += mfs_run.output.federal_tax
            total_refund_or_owed += mfs_run.output.refund_or_owed

        return total_tax, total_refund_or_owed

    def compare_filing_status(self, base: TaxReturnInput) -> ScenarioComparison:
        """Compare one joint return with a separate return for each spouse.

        Both sides are federal only (no state pack is evaluated), and the
        separate side is the sum of the spouses' returns. The recommendation
        and ``savings`` come from the refund or amount owed, positive for a
        refund, so ``savings`` is the difference between the two bottom
        lines. ``total_tax`` is the tax after nonrefundable credits and is
        shown beside it, but it cannot decide the comparison: it leaves out
        the refundable credits a separate return loses (earned income,
        additional child tax, the refundable American opportunity credit)
        and the taxes figured after it (self-employment, Additional Medicare,
        net investment income), whose thresholds differ between the statuses.
        """
        a_inp = deepcopy(base)
        a_inp.filing_status = FilingStatus.MFJ

        a_run = CalculationEngine(self.fed, a_inp).run()

        a_tax = a_run.output.federal_tax
        a_refund_or_owed = a_run.output.refund_or_owed
        b_tax, b_refund_or_owed = self._run_mfs_household(base)

        scenario_a = ScenarioRun(
            scenario_name="mfj",
            filing_status=FilingStatus.MFJ,
            total_tax=a_tax,
            refund_or_owed=a_refund_or_owed,
        )
        scenario_b = ScenarioRun(
            scenario_name="mfs",
            filing_status=FilingStatus.MFS,
            total_tax=b_tax,
            refund_or_owed=b_refund_or_owed,
        )

        # A larger refund, or a smaller amount owed, is the better return; a
        # tie stays with the joint return.
        savings = a_refund_or_owed - b_refund_or_owed
        recommendation = "mfj" if savings >= 0 else "mfs"

        diffs = [
            {"metric": "federal_tax", "a": str(a_tax), "b": str(b_tax)},
            {
                "metric": "refund_or_owed",
                "a": str(a_refund_or_owed),
                "b": str(b_refund_or_owed),
            },
        ]

        return ScenarioComparison(
            scenario_a=scenario_a,
            scenario_b=scenario_b,
            diffs=diffs,
            recommendation=recommendation,
            savings=abs(savings),
        )

    def compare_combat_pay_election(self, base: TaxReturnInput) -> ScenarioComparison:
        """Compare the EITC combat pay election against not electing.

        The rule packs already take the better of the two EIC amounts, so a
        run with combat pay present IS the elected-when-beneficial outcome.
        The no-election EIC is read from that run (base tentative x
        eligibility), and the pack is evaluated once more with the credit
        fixed at that amount, so every rule that reads the credit follows it:
        Schedule 8812 line 24 subtracts it, and with three or more children a
        smaller EIC can raise the additional child tax credit. Box 12 Q is not
        zeroed for that second pass: combat pay stays in the Schedule 8812
        earned income, where inclusion is mandatory.
        """
        if all(tp.nontaxable_combat_pay == Decimal("0") for tp in base.taxpayers):
            raise ValueError(
                "Combat pay election what-if requires nontaxable combat pay "
                "(W-2 Box 12 code Q) on at least one taxpayer"
            )

        engine = CalculationEngine(self.fed, deepcopy(base))
        a_run = engine.run()

        yr = base.tax_year
        a_eic = a_run.output.earned_income_credit
        b_eic = (
            engine.resolved.get(f"fed.{yr}.credits.eic.tentative", Decimal("0"))
            * engine.resolved.get(f"fed.{yr}.credits.eic.eligible", Decimal("0"))
        ).quantize(Decimal("1"))

        without = CalculationEngine(self.fed, deepcopy(base))
        without.evaluate(fixed={f"fed.{yr}.credits.eic.final": b_eic})
        # A blank W-2 box can decide the credit on this side only: the smaller
        # EIC leaves more of line 23 standing.
        check_computed_scenario(base, yr, without.resolved, without.evaluated_with)
        a_refund = a_run.output.refund_or_owed
        b_refund = without.resolved[f"fed.{yr}.refund_or_owed"]

        scenario_a = ScenarioRun(
            scenario_name="elect combat pay",
            filing_status=base.filing_status,
            total_tax=a_run.output.federal_tax,
            refund_or_owed=a_refund,
        )
        scenario_b = ScenarioRun(
            scenario_name="no election",
            filing_status=base.filing_status,
            total_tax=without.resolved[f"fed.{yr}.tax.after_credits"],
            refund_or_owed=b_refund,
        )

        # Both credits are refundable, so the election moves the refund, not the tax.
        savings = a_refund - b_refund
        recommendation = "elect combat pay" if savings > 0 else "no election"

        diffs = [{"metric": "earned_income_credit", "a": str(a_eic), "b": str(b_eic)}]
        actc = f"fed.{yr}.credits.actc.final"
        a_actc = engine.resolved.get(actc, Decimal("0"))
        b_actc = without.resolved.get(actc, Decimal("0"))
        if a_actc != b_actc:
            diffs.append(
                {"metric": "additional_child_tax_credit", "a": str(a_actc), "b": str(b_actc)}
            )
        diffs.append({"metric": "refund_or_owed", "a": str(a_refund), "b": str(b_refund)})

        return ScenarioComparison(
            scenario_a=scenario_a,
            scenario_b=scenario_b,
            diffs=diffs,
            recommendation=recommendation,
            savings=abs(savings),
        )
