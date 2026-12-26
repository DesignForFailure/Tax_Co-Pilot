# SPDX-License-Identifier: AGPL-3.0-or-later
"""Filing situations: which ones are refused, and the flags rules read for the rest.

The engine prefers an explicit refusal to a plausible but wrong number.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from decimal import Decimal
from itertools import combinations

from app.engine.rule_loader import RulePackError
from app.models.domain import (
    FilingStatus,
    ResidencyStatus,
    StudentStatus,
    Taxpayer,
    TaxpayerRole,
    TaxReturnInput,
    TinType,
)

COMMUNITY_PROPERTY_STATES = frozenset({"AZ", "CA", "ID", "LA", "NV", "NM", "TX", "WA", "WI"})


STATE_CODES = COMMUNITY_PROPERTY_STATES | frozenset(
    (
        "AK AL AR AS CO CT DC DE FL GA GU HI IA IL IN KS KY MA MD ME MI MN MO MP MS MT "
        "NC ND NE NH NJ NY OH OK OR PA PR RI SC SD TN UT VA VI VT WV WY"
    ).split()
)


class UnsupportedScenarioError(RulePackError):
    """The return describes a situation this engine cannot compute correctly."""


class SpouseNotEnteredError(UnsupportedScenarioError):
    """A joint return entered with one person needs the other spouse's age.

    Its own class because the what-if comparison builds such a return from one
    person and has to word the way out for its own page.
    """


# Figures the same return on the same pack again with the given ``input.*``
# values in place of the resolved ones, and returns every resolved value.
Reevaluate = Callable[[Mapping[str, Decimal]], Mapping[str, Decimal]]


def _check_community_property(inputs: TaxReturnInput) -> None:
    """Ask whether community income has been allocated when it may matter.

    Applies to married filing separately, and to head of household with a
    nonresident alien spouse. A person's legal domicile governs; the state of
    residence stands in only when no domicile is given.
    """
    status = inputs.filing_status
    nonresident = inputs.nonresident_alien_spouse
    married_apart = status == FilingStatus.MFS or (status == FilingStatus.HOH and nonresident)
    if not married_apart or inputs.community_income_allocated:
        return
    residence = inputs.state_of_residence.strip().upper()
    states = {tp.domicile_state.strip().upper() or residence for tp in inputs.taxpayers}
    states = states or {residence}
    mistyped = sorted(states - STATE_CODES - {""})
    if mistyped:
        raise UnsupportedScenarioError(
            f"Unsupported: {', '.join(mistyped)} is not a two-letter state code. Enter the "
            "state of legal domicile so community property can be checked"
        )
    community = sorted(states & COMMUNITY_PROPERTY_STATES)
    if not community and states != {""}:
        return
    where = (
        f"a community property domicile ({', '.join(community)})"
        if community
        else "a return whose state is blank (enter your state of legal domicile, or confirm)"
    )
    if nonresident:
        rule = (
            "With a nonresident alien spouse and no joint-return election, IRC 879(a)(1) "
            "earned income stays with the spouse who earned it, and income from separate "
            "property stays with its owner; community interest, dividends and gains may "
            "still need a split under state law"
        )
    else:
        rule = "Community income is split between the spouses (IRS Publication 555)"
    raise UnsupportedScenarioError(
        f"Unsupported: {where}. {rule}. Enter the amounts as they belong on this return "
        "and tick the community income box"
    )


def _check_contradictions(inputs: TaxReturnInput, year: int) -> None:
    """Refuse answers that would otherwise be dropped without a word."""
    if inputs.dependency_not_claimed and not inputs.can_be_claimed_as_dependent:
        raise UnsupportedScenarioError(
            "You marked that nobody claims you: also tick 'Someone can claim me as a "
            "dependent', or clear that box"
        )
    if inputs.can_be_claimed_as_dependent and inputs.total_dependents() > 0:
        # Pub. 501, Dependent Taxpayer Test (IRC 152(b)(1)); the exception is in
        # the instructions from 2022.
        exception = (
            " If that person is not required to file and either does not file or files only "
            "to get back withheld or estimated tax, clear the box instead."
            if year > 2021
            else ""
        )
        ticked = "You ticked 'Someone can claim me as a dependent'"
        household = ""
        if (
            inputs.filing_status == FilingStatus.HOH
            and inputs.other_dependents > 0
            and inputs.qualifying_children + inputs.eic_only_children == 0
        ):
            # Pub. 501, Table 4.
            household = (
                " If the box stays ticked, a parent or other relative who is not your "
                "qualifying child does not make you head of household (Pub. 501, Table 4): "
                "without a qualifying child, choose another filing status."
            )
        if inputs.filing_status == FilingStatus.MFJ:
            # IRC 152(b)(2). Claiming the earned income credit is a reason beyond a
            # refund, so no EIC children advice here.
            raise UnsupportedScenarioError(
                f"{ticked} on a joint return. If you file jointly for any reason other than "
                "only getting back withheld or estimated tax, nobody can claim either of "
                "you, so clear the box and keep the dependents (Pub. 501, Joint Return "
                "Test). Only if getting that tax back is your sole reason and the box is "
                "right, you cannot claim dependents (neither of you can): enter 0 for "
                f"Qualifying Children and Other Dependents.{exception}"
            )
        raise UnsupportedScenarioError(
            f"{ticked}, so you cannot claim dependents (on a joint return, neither of you "
            "can): enter 0 for Qualifying Children and Other Dependents. A child who counts "
            f"for the earned income credit goes in the EIC children field.{exception}{household}"
        )
    if inputs.dependent_care_expenses > 0 and inputs.dependent_care_qualifying_persons == 0:
        raise UnsupportedScenarioError(
            "Dependent care expenses were entered: enter the number of Qualifying Persons "
            "for Dependent Care (Form 2441)"
        )
    still_count = (
        inputs.dependent_care_disabled_persons + inputs.dependent_care_custodial_children
    )
    if still_count > inputs.dependent_care_qualifying_persons:
        raise UnsupportedScenarioError(
            "The disabled persons and the children under the separated-parents rule entered "
            "for dependent care are more than the Qualifying Persons for Dependent Care: "
            "count each of them there too, and count nobody twice"
        )
    if (
        inputs.can_be_claimed_as_dependent
        and inputs.dependent_care_expenses > 0
        and still_count < inputs.dependent_care_qualifying_persons
    ):
        # Form 2441 instructions, Qualifying Person(s): item 1 needs a child the
        # filer can claim; items 2 and 3 and the special rule do not.
        box = ""
        if inputs.filing_status == FilingStatus.MFJ:
            # Pub. 501, Joint Return Test (IRC 152(b)(2)).
            box = (
                " Joint return: if you file jointly for any reason other than only getting "
                "back withheld or estimated tax, nobody can claim either of you, so clear "
                "the box instead (Pub. 501, Joint Return Test)."
            )
        elif year > 2021:
            # Pub. 501, Dependent Taxpayer Test: the exception is there from 2022.
            box = (
                " If the person who can claim you is not required to file and either does "
                "not file or files only to get back withheld or estimated tax, clear the "
                "box instead."
            )
        raise UnsupportedScenarioError(
            "You ticked 'Someone can claim me as a dependent'. A person then counts for the "
            "dependent care credit only if they are disabled, or are your child under the "
            "rule for children of divorced or separated parents or parents who live apart "
            "(Form 2441 instructions, Qualifying Person(s)). You entered "
            f"{inputs.dependent_care_qualifying_persons} Qualifying Persons for Dependent "
            f"Care and {still_count} of those in the two fields below it. Count there every "
            "person who qualifies; leave out the others and their care expenses (enter 0 "
            f"persons and 0 expenses if nobody qualifies).{box}"
        )
    if inputs.nonresident_spouse_election and inputs.filing_status != FilingStatus.MFJ:
        raise UnsupportedScenarioError(
            "Unsupported: the IRC 6013(g) or (h) election needs a joint return"
        )
    if inputs.qualifying_children_under_6 > inputs.qualifying_children:
        raise UnsupportedScenarioError(
            "Children Under 6 is more than the Qualifying Children entered"
        )
    for tp in inputs.taxpayers:
        # Born on January 1: 64 at year end and still counted as 65.
        if tp.is_65_or_older and tp.age_at_year_end is not None and tp.age_at_year_end < 64:
            raise UnsupportedScenarioError(
                "The 65-or-older box is ticked but the age at year end is under 64"
            )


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

    _check_community_property(inputs)
    _check_contradictions(inputs, year)

    if inputs.adjustments.spouse_ira_contributions > 0 and status != FilingStatus.MFJ:
        raise UnsupportedScenarioError(
            "Unsupported: spouse IRA contributions are deducted only on a joint return "
            "(IRS Publication 590-A); on any other status enter them on the spouse's return"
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
    inputs: TaxReturnInput,
    year: int,
    resolved: Mapping[str, Decimal],
    with_inputs: Reevaluate | None = None,
) -> None:
    """Refuse situations that can only be detected from computed amounts.

    ``with_inputs`` figures the return again with some inputs changed; without
    it a blank age beside an IRA contribution is always asked for.
    """
    zero = Decimal("0")
    credit = resolved.get(f"fed.{year}.credits.eic.final", zero)
    if credit > 0 and _childless_age_unknown(inputs, year):
        if _childless_age_unknown(inputs, year, entered_only=True):
            # An answer of someone entered is missing, and it may settle the test.
            study = " and whether you were a student" if year == 2021 else ""
            raise UnsupportedScenarioError(
                "The earned income credit without a child depends on age: enter the age at "
                f"year end{study}, for you and on a joint return your spouse (IRC 32(c)(1)(A))"
            )
        study = " and whether they were a student" if year == 2021 else ""
        raise SpouseNotEnteredError(
            "The earned income credit without a child depends on age, and on a joint return "
            "either spouse can meet the age test (IRC 32(c)(1)(A)). The person entered does "
            "not meet it and this joint return has no spouse entered: add the spouse with "
            f"their age at year end{study}"
        )
    # On a joint return that claims the credit neither spouse is anyone's
    # qualifying child (IRC 152(c)(1)(E), Pub. 596).
    if (
        credit > 0
        and inputs.filing_status != FilingStatus.MFJ
        and inputs.qualifying_child_of_another is None
    ):
        raise UnsupportedScenarioError(
            "The earned income credit depends on whether you are a qualifying child of "
            "another taxpayer: answer that question (IRS Publication 596)"
        )
    _check_ira_with_benefits(inputs, year, resolved)
    _check_pack_has_later_fixes(inputs, year, resolved)
    _check_savers_answers(inputs, year, resolved)
    _check_aotc_under_24(inputs, year, resolved)
    _check_blank_ages(inputs, year, resolved, with_inputs)
    _check_education_students(inputs, year, resolved)
    if resolved.get(f"fed.{year}.credits.actc.blank_box_effect", zero) > 0:
        raise UnsupportedScenarioError(
            "The additional child tax credit with three or more children depends on the "
            "Social Security and Medicare tax withheld (Schedule 8812 Part II-B): enter "
            "boxes 4 and 6 of every W-2, with 0 in box 4 where the W-2 shows none"
        )
    if year == 2021:
        advance = inputs.advance_child_tax_credit or Decimal("0")
        allowed = resolved.get(f"fed.{year}.credits.ctc.after_phaseout", Decimal("0"))
        if advance > allowed:
            raise UnsupportedScenarioError(
                "Unsupported: advance child tax credit payments exceed the 2021 credit, and "
                "the Schedule 8812 Part III repayment is not computed"
            )


# Said in each refusal of a pack copied before a fix: the guards go by the kind
# of return and the rule the pack lacks, so a return is also refused where the
# old rules would have reached the same figure. That is the safe side.
_STALE_PACK_REMEDY = (
    "A copy made before that fix is refused for every return of this kind, also where "
    "its figure would be the same. Use the standard federal pack, or a copy made from "
    "it after this update"
)


def _check_ira_with_benefits(
    inputs: TaxReturnInput, year: int, resolved: Mapping[str, Decimal]
) -> None:
    """Refuse on a pack whose IRA modified AGI leaves out Social Security benefits.

    Every return with a contribution, a workplace plan that counts and benefits
    is refused on such a pack, whether or not the benefits would have changed
    the deduction.
    """
    if f"fed.{year}.adjustments.ira_ss_taxable" in resolved:
        return
    zero = Decimal("0")
    paid = inputs.adjustments.ira_contributions + inputs.adjustments.spouse_ira_contributions
    own_plan = resolved.get("input.ira.primary_covered", zero) > 0
    # A separate filer who lived apart all year is not covered through the
    # spouse (IRC 219(g)(4)); such a pack computes that return correctly.
    apart = resolved.get("input.flag.lived_apart", zero) > 0
    spouse_plan = resolved.get("input.ira.spouse_covered", zero) > 0 and not apart
    if paid > 0 and (own_plan or spouse_plan) and inputs.total_social_security_benefits() > 0:
        raise UnsupportedScenarioError(
            "Unsupported: this rule pack does not apply IRS Publication 590-A Appendix B "
            "(IRA deduction with a workplace plan and Social Security benefits). "
            + _STALE_PACK_REMEDY
        )


def _check_pack_has_later_fixes(
    inputs: TaxReturnInput, year: int, resolved: Mapping[str, Decimal]
) -> None:
    """Refuse three kinds of return on a pack copied before the fixes for them.

    The notices and the page describe the standard pack, so an older copy must
    not answer in their name. Each guard goes by the kind of return and the rule
    the pack lacks, not by whether the old rules would have given another
    figure: a claimable filer with care expenses, a lifetime learning credit
    amount when nobody can be a student with a number, and three or more
    children with an additional child tax credit below line 17. Many such
    returns come out the same on the old rules and are refused all the same;
    telling them apart would mean keeping the old rules here. A pack that has
    no such credit at all is left alone.
    """
    zero = Decimal("0")
    remedy = _STALE_PACK_REMEDY
    care = f"fed.{year}.credits.care."
    if (
        inputs.can_be_claimed_as_dependent
        and inputs.dependent_care_expenses > 0
        and care + "final" in resolved
        and care + "earned_primary" not in resolved
    ):
        raise UnsupportedScenarioError(
            "Unsupported: this rule pack does not figure the dependent care credit for a "
            f"filer who can be claimed as a dependent (Form 2441). {remedy}"
        )
    if (
        inputs.llc_expenses > 0
        and _no_student_with_tin(inputs)
        and resolved.get(f"fed.{year}.credits.edu.llc", zero) > 0
    ):
        raise UnsupportedScenarioError(
            "Unsupported: this rule pack gives a lifetime learning credit although nobody "
            f"on the return can be a student with an SSN or ITIN (Form 8863). {remedy}"
        )
    actc = f"fed.{year}.credits.actc."
    given = resolved.get(actc + "final")
    unused = resolved.get(actc + "unused")
    cap = resolved.get(actc + "cap")
    if (
        year > 2021
        and inputs.qualifying_children >= 3
        and actc + "part_iib" not in resolved
        and given is not None
        and unused is not None
        and cap is not None
        # At line 17 already: Part II-B could not add anything. Below it the
        # part may or may not add something; that is not worked out here.
        and given < min(unused, cap)
    ):
        raise UnsupportedScenarioError(
            "Unsupported: this rule pack does not figure Schedule 8812 Part II-B (additional "
            f"child tax credit with three or more children). {remedy}"
        )


def _spouse_not_entered(inputs: TaxReturnInput) -> bool:
    """A joint return entered with fewer than two people."""
    return inputs.filing_status == FilingStatus.MFJ and len(inputs.taxpayers) < 2


def _childless_age_unknown(
    inputs: TaxReturnInput, year: int, *, entered_only: bool = False
) -> bool:
    """A childless return where only an unanswered question could meet the age test.

    On a joint return either spouse can meet it (IRC 32(c)(1)(A)(ii)(II)), so a
    spouse who is not entered is an unanswered question too. ``entered_only``
    leaves that spouse out, to tell whether an answer of the people entered is
    missing as well.
    """
    if inputs.qualifying_children + inputs.eic_only_children > 0:
        return False
    unknown = not entered_only and _spouse_not_entered(inputs)
    for tp in inputs.taxpayers:
        age = tp.age_at_year_end
        if year == 2021:
            # At least 19 with no upper limit; 24 for a specified student.
            if tp.is_65_or_older:
                return False
            if age is None:
                unknown = True
            elif age >= 24 or (age >= 19 and tp.student_status == StudentStatus.NOT_A_STUDENT):
                return False
            elif age >= 19 and tp.student_status is None:
                unknown = True
        elif not tp.is_65_or_older:
            if age is None:
                unknown = True
            elif 25 <= age <= 64:
                return False
    return unknown


def _check_savers_answers(
    inputs: TaxReturnInput, year: int, resolved: Mapping[str, Decimal]
) -> None:
    if resolved.get(f"fed.{year}.credits.saver.final", Decimal("0")) <= 0:
        return
    for tp in inputs.taxpayers:
        if tp.retirement_savings_contributions <= 0 or _savers_barred(tp):
            continue
        age_unknown = tp.age_at_year_end is None and not tp.is_65_or_older
        if age_unknown or tp.student_status is None:
            raise UnsupportedScenarioError(
                "The saver's credit needs the age at year end and the student answer for "
                "each person who contributed (IRC 25B(c))"
            )


def _savers_barred(tp: Taxpayer) -> bool:
    under_18 = tp.age_at_year_end is not None and tp.age_at_year_end < 18
    return under_18 or tp.student_status == StudentStatus.FULL_TIME


def _and3(first: bool | None, second: bool | None) -> bool | None:
    """Three-valued 'and': a known No settles it; otherwise a blank leaves it open."""
    if first is False or second is False:
        return False
    if first is None or second is None:
        return None
    return True


def _aotc_refundable_bar(inputs: TaxReturnInput) -> tuple[bool | None, list[str]]:
    """Form 8863 line 7: is the refundable part barred, and what is still unanswered.

    Barred only when conditions 1 (a, b or c), 2 and 3 of the instructions all
    apply. None means only an unanswered question could decide it; the list then
    names those questions.
    """
    parent = inputs.parent_alive_at_year_end
    # Conditions 2 and 3 fail outright: no age or other answer is needed.
    if inputs.filing_status == FilingStatus.MFJ or parent is False:
        return False, []
    primary = next((tp for tp in inputs.taxpayers if tp.role == TaxpayerRole.PRIMARY), None)
    if primary is not None and primary.is_65_or_older:
        return False, []
    age = primary.age_at_year_end if primary is not None else None
    if age is None:
        return None, ["the age at year end"]
    if age >= 24:
        return False, []
    # Condition 1: under 18 outright; from 18 the support test; from 19 also a
    # full-time student.
    student: bool | None = True
    support: bool | None = True
    if age >= 18:
        support = inputs.earned_income_under_half_support
    if age >= 19:
        status = primary.student_status if primary is not None else None
        student = None if status is None else status == StudentStatus.FULL_TIME
    barred = _and3(_and3(student, support), parent)
    if barred is not None:
        return barred, []
    missing = []
    if student is None:
        missing.append("whether you were a full-time student (the Student question)")
    if support is None:
        missing.append("whether your earned income was less than half of your support")
    if parent is None:
        missing.append("whether a parent of yours was alive at the end of the year")
    return None, missing


def _check_aotc_under_24(
    inputs: TaxReturnInput, year: int, resolved: Mapping[str, Decimal]
) -> None:
    """Refuse when an unanswered question decides the refundable education credit."""
    if resolved.get(f"fed.{year}.credits.edu.aotc", Decimal("0")) <= 0:
        return
    barred, missing = _aotc_refundable_bar(inputs)
    if barred is None:
        raise UnsupportedScenarioError(
            "The refundable American opportunity credit is not given to some filers under "
            "24 who are not filing jointly (Form 8863 line 7). Still needed: "
            + "; ".join(missing)
        )


def _check_blank_ages(
    inputs: TaxReturnInput,
    year: int,
    resolved: Mapping[str, Decimal],
    with_inputs: Reevaluate | None,
) -> None:
    """Refuse where a blank age changes the IRA deduction.

    A blank age is figured as under 50. The return is figured again with each
    such person taken as 50 or over, alone and together; any other deduction
    means the age is needed. Comparing the finished amounts covers the $200
    floor, the compensation limit and the other spouse's line 5 without
    repeating the pack's arithmetic here. A joint return entered with one
    person leaves the other's age blank too, as it does for the earned income
    credit without a child (``_childless_age_unknown``); the refusal names
    that person only where their age changes a deduction.
    """
    adjustments = inputs.adjustments
    # Each person's amount is floored at zero in the packs, so a negative
    # amount for one spouse does not cancel a contribution of the other.
    paid = adjustments.ira_contributions > 0 or adjustments.spouse_ira_contributions > 0
    joint = inputs.filing_status == FilingStatus.MFJ
    entered = {tp.role for tp in inputs.taxpayers}
    absent = [role for role in TaxpayerRole if joint and role not in entered]
    blank = sorted(
        {
            f"input.ira.{tp.role}_age_50"
            for tp in inputs.taxpayers
            if tp.age_at_year_end is None and not tp.is_65_or_older
        }
        | {f"input.ira.{role}_age_50" for role in absent}
    )
    prefix = f"fed.{year}.adjustments.ira"
    # No contribution, no deduction for an age to change.
    if not blank or not paid or prefix not in resolved:
        return
    watched = [prefix]
    if joint:
        # Each spouse has a worksheet: one can gain what the other loses.
        watched += [f"{prefix}_primary", f"{prefix}_spouse"]
    ask = "The IRA limit is higher from age 50: enter the age at year end"
    add = ""
    if absent:
        who = "spouse" if absent == [TaxpayerRole.SPOUSE] else "second person"
        add = f". This joint return has no {who} entered: add that person with their age"
    if with_inputs is None:
        # Nothing to compare with, so the blank cannot be shown to be harmless.
        raise UnsupportedScenarioError(ask + add)
    one = Decimal("1")
    amounts: dict[tuple[str, ...], list[Decimal | None]] = {
        (): [resolved.get(key) for key in watched]
    }
    for count in range(1, len(blank) + 1):
        for older in combinations(blank, count):
            other = with_inputs(dict.fromkeys(older, one))
            amounts[older] = [other.get(key) for key in watched]
    if all(found == amounts[()] for found in amounts.values()):
        return
    # The person who is not entered is named only where their age decides
    # something, whatever the people entered answer: the what-if page cannot
    # take that person, and an age of the person entered may be all it needs.
    not_entered = {f"input.ira.{role}_age_50" for role in absent}
    decides = any(
        found != amounts[tuple(flag for flag in older if flag not in not_entered)]
        for older, found in amounts.items()
        if not_entered.intersection(older)
    )
    raise UnsupportedScenarioError(ask + add if decides else ask)


def _filers(inputs: TaxReturnInput) -> int:
    return 2 if inputs.filing_status == FilingStatus.MFJ else 1


def _no_student_with_tin(inputs: TaxReturnInput) -> bool:
    """Every filer is marked 'None yet' and no dependent is entered.

    Form 8863 instructions, "Who Can Claim an Education Credit": the student is
    the filer, the spouse on a joint return or a dependent claimed on the return.
    A joint return entered with one person is not decided here.
    """
    return (
        len(inputs.taxpayers) >= _filers(inputs)
        and all(tp.tin_type == TinType.NONE for tp in inputs.taxpayers)
        and inputs.qualifying_children + inputs.other_dependents == 0
    )


def _check_education_students(
    inputs: TaxReturnInput, year: int, resolved: Mapping[str, Decimal]
) -> None:
    """Refuse more American opportunity students than people who can be one.

    Form 8863 Part III takes the student's name and number "as shown on page 1
    of your tax return": the filer, the spouse or a claimed dependent.
    """
    if resolved.get(f"fed.{year}.credits.edu.aotc", Decimal("0")) <= 0:
        return
    students = sum(s.qualified_expenses > 0 for s in inputs.education_students)
    people = _filers(inputs) + inputs.qualifying_children + inputs.other_dependents
    if students <= people:
        return
    source = "Form 8863 instructions, Who Can Claim an Education Credit"
    ticked = "You ticked 'Someone can claim me as a dependent'"
    if inputs.can_be_claimed_as_dependent and inputs.filing_status == FilingStatus.MFJ:
        # Pub. 501, Joint Return Test, Example 3 (2021-2025): a joint return filed
        # to claim an education credit means neither spouse can be claimed.
        raise UnsupportedScenarioError(
            f"{ticked} on a joint return and entered {students} American opportunity "
            "students. A joint return that claims an education credit is not filed only to "
            "get back withheld or estimated tax, so nobody can claim either of you (Pub. 501, "
            "Joint Return Test): clear the box and count each dependent student under "
            "Qualifying Children or Other Dependents. While the box is ticked, only you and "
            f"your spouse can be students ({source})."
        )
    if inputs.can_be_claimed_as_dependent:
        # Pub. 501, Dependent Taxpayer Test; the exception is in it from 2022.
        exception = (
            " If the person who can claim you is not required to file and either does not "
            "file or files only to get back withheld or estimated tax, clear the box instead."
            if year > 2021
            else ""
        )
        raise UnsupportedScenarioError(
            f"{ticked} and entered {students} American opportunity students. You cannot "
            "claim dependents, so the student can only be you: tuition for your child or for "
            f"anyone else brings no credit on this return. Remove the other students ({source}; "
            f"Pub. 501, Dependent Taxpayer Test).{exception}"
        )
    raise UnsupportedScenarioError(
        f"You entered {students} American opportunity students, but only {people} "
        f"{'person' if people == 1 else 'people'} on this return can be one: the student "
        "must be you, your spouse on a joint return, or a dependent you claim "
        f"({source}). Count each dependent student under Qualifying Children or Other "
        "Dependents, or remove the extra students. A dependent student who is not a US "
        "citizen, national or resident alien has no field here (Other Dependents would add "
        "the $500 credit): figure that return by hand."
    )


def _education_bar(inputs: TaxReturnInput) -> str | None:
    """Why no education credit at all is allowed on this return, if that is so."""
    # Form 8863 instructions, "Who cannot claim a credit", items 2 and 1 (2021-2025).
    source = "(Form 8863 instructions, Who cannot claim a credit)"
    if inputs.filing_status == FilingStatus.MFS:
        return f"your filing status is married filing separately {source}."
    if inputs.can_be_claimed_as_dependent and not inputs.dependency_not_claimed:
        return (
            f"you are claimed as a dependent on another person's return {source}. If nobody "
            "actually claims you, tick '...but nobody actually claims me' and calculate again."
        )
    return None


def _education_notices(inputs: TaxReturnInput) -> list[str]:
    expenses = inputs.llc_expenses > 0 or any(
        s.qualified_expenses > 0 for s in inputs.education_students
    )
    bar = _education_bar(inputs)
    if bar is not None:
        # The credit is zero whoever the student is, so the notices about the
        # student's number and about dependents would give advice that cannot help.
        if not expenses:
            return []
        return [f"No education credit on this return: {bar}"]
    notices: list[str] = []
    due = "by the due date of the return (including extensions)"
    if inputs.llc_expenses > 0 and _no_student_with_tin(inputs):
        # A filer who can be claimed cannot claim dependents, and entering one is refused.
        count_dependent = (
            ""
            if inputs.can_be_claimed_as_dependent
            else "If the student is a dependent you claim who has a number, count that "
            "dependent under Qualifying Children or Other Dependents. "
        )
        notices.append(
            "Lifetime learning credit: not allowed on this return. The student must have an "
            f"SSN or ITIN {due}, and can only be a filer or a dependent claimed on the return "
            "(Form 8863 instructions, Who Can Claim an Education Credit). Every filer here is "
            "marked 'None yet' and no dependents are entered, so the app gives no lifetime "
            f"learning credit. {count_dependent}A result saved before this check may still "
            "show a credit: calculate it again."
        )
    elif inputs.llc_expenses > 0 and any(
        tp.tin_type == TinType.NONE for tp in inputs.taxpayers
    ):
        # Form 8863 instructions, "Who cannot claim a credit", item 5, in every year
        # 2021-2025 (the 2021 Table 1 leaves the lifetime learning cell blank).
        notices.append(
            "Lifetime learning credit: it is allowed only if the student has an SSN or "
            f"ITIN {due}. Someone on this return is marked 'None yet' and the app does "
            "not ask who the student is, so check this yourself."
        )
    unclaimed = inputs.can_be_claimed_as_dependent and inputs.dependency_not_claimed
    if expenses and unclaimed and inputs.filing_status == FilingStatus.MFJ:
        # Pub. 501, Joint Return Test, Example 3 (2021-2025). The notice is worded
        # as a condition because only the inputs are known here: a lifetime learning
        # credit with no tax to reduce claims nothing, and then the box can be right.
        notices.append(
            "Education credits: you ticked 'Someone can claim me as a dependent' on a joint "
            "return. If this return takes an education credit, it is not filed only to get "
            "back withheld or estimated tax, so nobody can claim either of you (Pub. 501, "
            "Joint Return Test). Clear the box, enter your dependents if you have any, and "
            "calculate again: with the box ticked the result can be wrong. If it takes none "
            "(a lifetime learning credit with no tax to reduce), this does not apply."
        )
    elif expenses and unclaimed:
        notices.append(
            "Education credits: someone can claim you as a dependent, so you cannot claim "
            "dependents, and a credit is allowed only for your own education expenses. "
            "Tuition for your child or for anyone else brings no credit on this return (Form "
            "8863 instructions, Who Can Claim an Education Credit; Pub. 501, Dependent "
            "Taxpayer Test). The app does not ask who the student is, so check this yourself."
        )
    return notices


def result_notices(inputs: TaxReturnInput) -> list[str]:
    """What the filer must check by hand on a return that was computed."""
    notices = _education_notices(inputs)
    if any(
        tp.form_1099_necs and any(w.social_security_wages is None for w in tp.w2s)
        for tp in inputs.taxpayers
    ):
        notices.append(
            "Self-employment tax: Box 3 was left blank on a W-2 of someone with "
            "self-employment income, so Box 1 was used as their Social Security wages. The "
            "tax can be wrong when wages and self-employment income together are near or over "
            "the yearly Social Security limit. Enter boxes 3 and 7."
        )
    if (
        inputs.dependent_care_expenses > 0
        and inputs.can_be_claimed_as_dependent
        and inputs.dependent_care_disabled_persons + inputs.dependent_care_custodial_children
        < inputs.dependent_care_qualifying_persons
    ):
        # New calculations with these answers are refused, so this is a run saved
        # before the two counts existed.
        notices.append(
            "Dependent care credit: this run gave none because someone can claim you. It was "
            "calculated before the app asked which qualifying persons still count then: a "
            "disabled person, or your child under the rule for children of divorced or "
            "separated parents or parents who live apart (Form 2441 instructions, Qualifying "
            "Person(s)). Calculate the return again and fill in those two counts."
        )
    return notices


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

    # The age test of the earned income credit without a child is met when
    # either spouse meets it (IRC 32(c)(1)(A)(ii)(II)). A blank age counts as
    # met, and so does a spouse who is not entered on a joint return: the credit
    # is then figured as if the test were met, and check_computed_scenario
    # refuses the return whenever that leaves a credit (_childless_age_unknown).
    age_unasked = _spouse_not_entered(inputs) or not inputs.taxpayers
    childless_25_64 = age_unasked or any(
        not tp.is_65_or_older
        and (tp.age_at_year_end is None or 25 <= tp.age_at_year_end <= 64)
        for tp in inputs.taxpayers
    )
    # 2021: 19, or 24 for a specified student (Pub. 596 (2021)).
    childless_19_up = age_unasked or any(
        tp.age_at_year_end is None
        or tp.is_65_or_older
        or tp.age_at_year_end >= 24
        or (
            tp.age_at_year_end >= 19
            and tp.student_status in (None, StudentStatus.NOT_A_STUDENT)
        )
        for tp in inputs.taxpayers
    )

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

    savers = [
        zero if _savers_barred(tp) else tp.retirement_savings_contributions
        for tp in inputs.taxpayers
    ]
    # A spouse who is not entered on a joint return is taken as holding a Social
    # Security number. all_ssn says so by looking only at the people entered;
    # any_ssn has to say it too, or the 2025 child tax credit, which needs the
    # number of one spouse only, is denied to a joint return whose one person
    # entered holds an ITIN.
    all_ssn = all(tp.tin_type == TinType.SSN for tp in inputs.taxpayers)
    any_ssn = (
        not inputs.taxpayers
        or _spouse_not_entered(inputs)
        or any(tp.tin_type == TinType.SSN for tp in inputs.taxpayers)
    )
    # Schedule 8812, and Form 8863 for the American opportunity credit only: the
    # filer, and a spouse on a joint return, need a taxpayer identification
    # number. The lifetime learning credit asks only the student's, so it is
    # denied only when nobody on the return can be a student who has one.
    all_tin = all(tp.tin_type != TinType.NONE for tp in inputs.taxpayers)

    # 2021 recovery rebate (IRC 6428B): $1,400 per person with an SSN, plus
    # dependents. On a joint return with an active service member, one SSN
    # covers both spouses (IRC 6428B(e)(2)(C)).
    military = any(tp.is_active_duty_military for tp in inputs.taxpayers)
    ssn_count = sum(tp.tin_type == TinType.SSN for tp in inputs.taxpayers)
    if mfj and military and ssn_count >= 1:
        ssn_count = len(inputs.taxpayers)
    dependents = inputs.qualifying_children + inputs.other_dependents
    # Rebate worksheet line 1: a joint return skips the dependent question.
    no_rebate = inputs.can_be_claimed_as_dependent and not mfj
    rebate_persons = 0 if no_rebate else ssn_count + dependents

    # IRC 32(d) and 21(e): a nonresident spouse does not make a head of household
    # unmarried for these credits unless they lived apart with a qualifying person.
    married_hoh = inputs.filing_status == FilingStatus.HOH and inputs.nonresident_alien_spouse
    eic_children = inputs.qualifying_children + inputs.eic_only_children
    # IRC 7703(b)(3), 32(d)(2)(B), 21(e)(4)(C): the last 6 months are enough.
    apart = inputs.lived_apart_all_year or inputs.lived_apart_last_6_months
    eic_married_ok = not married_hoh or (apart and eic_children > 0)
    care_married_ok = not married_hoh or (
        apart and inputs.dependent_care_qualifying_persons > 0
    )
    # IRC 7703(b)(1): unmarried for joint-return rules only with a child at home.
    unmarried_ok = not married_hoh or (apart and eic_children > 0)
    combat = [tp.nontaxable_combat_pay for tp in inputs.taxpayers]
    claimed = inputs.can_be_claimed_as_dependent and not inputs.dependency_not_claimed

    return {
        "input.flag.joint_return": _flag(mfj),
        "input.flag.eic_married_ok": _flag(eic_married_ok),
        "input.flag.unmarried_ok": _flag(unmarried_ok),
        "input.flag.care_married_ok": _flag(care_married_ok),
        "input.eic.extra_children": Decimal(inputs.eic_only_children),
        "input.military.combat_pay_first": combat[0] if combat else zero,
        "input.military.combat_pay_second": sum(combat[1:], zero),
        "input.flag.spouse_itemizes": _flag(mfs and inputs.spouse_itemizes),
        "input.flag.dependent_filer": _flag(inputs.can_be_claimed_as_dependent),
        "input.flag.claimed_dependent": _flag(claimed),
        # IRC 32(c)(1)(B): a qualifying child of another is barred, claimable or
        # not (never on a joint return). Without a child, so is any dependent.
        "input.flag.eic_dependent_bar": _flag(
            (inputs.qualifying_child_of_another is True and not mfj)
            or (inputs.can_be_claimed_as_dependent and eic_children == 0)
        ),
        # Form 8863 line 7. Unanswered counts as not allowed; run() refuses that
        # case in check_computed_scenario whenever there is a credit.
        "input.flag.aotc_refundable_ok": _flag(_aotc_refundable_bar(inputs)[0] is False),
        "input.flag.lived_apart": _flag(mfs and inputs.lived_apart_all_year),
        "input.flag.us_home": _flag(inputs.us_main_home_over_half_year),
        "input.flag.all_ssn": _flag(all_ssn),
        "input.flag.any_ssn": _flag(any_ssn),
        "input.flag.all_tin": _flag(all_tin),
        "input.flag.llc_student_tin": _flag(not _no_student_with_tin(inputs)),
        "input.flag.childless_age_25_64": _flag(childless_25_64),
        "input.flag.childless_age_19_up": _flag(childless_19_up),
        "input.earned_income.total": earned,
        "input.ira.spouse_contributions": inputs.adjustments.spouse_ira_contributions,
        "input.ira.primary_covered": _flag(covered_p),
        "input.ira.spouse_covered": _flag(covered_s),
        "input.ira.primary_age_50": _flag(over_49(primary)),
        "input.ira.spouse_age_50": _flag(over_49(spouse)),
        # IRC 219(f)(7): nontaxable combat pay is compensation of the person paid it.
        "input.ira.primary_combat_pay": sum((tp.nontaxable_combat_pay for tp in primary), zero),
        "input.ira.spouse_combat_pay": sum((tp.nontaxable_combat_pay for tp in spouse), zero),
        "input.savers.first": savers[0] if savers else zero,
        "input.savers.second": savers[1] if len(savers) > 1 else zero,
        "input.ctc.children_under_6": Decimal(
            min(inputs.qualifying_children_under_6, inputs.qualifying_children)
        ),
        "input.ctc.advance": inputs.advance_child_tax_credit or zero,
        "input.rebate.persons": Decimal(rebate_persons),
        "input.rebate.received": inputs.economic_impact_payment_3 or zero,
        # Schedule 1-A: only a recipient with a Social Security number counts.
        "input.sched1a.tips": sum(
            (tp.qualified_tips for tp in inputs.taxpayers if tp.tin_type == TinType.SSN), zero
        ),
        "input.sched1a.overtime": sum(
            (tp.qualified_overtime for tp in inputs.taxpayers if tp.tin_type == TinType.SSN),
            zero,
        ),
        "input.sched1a.car_loan_interest": inputs.car_loan_interest,
        "input.sched1a.seniors_with_ssn": Decimal(
            sum(tp.is_65_or_older and tp.tin_type == TinType.SSN for tp in inputs.taxpayers)
        ),
    }
