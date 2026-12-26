# SPDX-License-Identifier: AGPL-3.0-or-later
"""A custom federal pack copied before packs 1.2.0 / 2.2.0 keeps its old rules.

The notices and the calculate page describe the standard pack. Where an older
copy would answer with the old amount for the dependent care credit of a filer
who can be claimed, the lifetime learning credit without a student who can
have a number, or Schedule 8812 Part II-B, the return is refused instead. The
old pack is rebuilt here from the 2024 pack by putting those rules back the way
they were. All people are made up.
"""

import shutil
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from app.engine.calculator import CalculationEngine
from app.engine.rule_loader import RulePack
from app.engine.scenario_checks import UnsupportedScenarioError, check_computed_scenario
from app.models.domain import TaxReturnInput, TinType, W2Data
from tests.test_historical_federal import make, values

YEAR = 2024
PREFIX = f"fed.{YEAR}."
NEW_RULES = {
    "credits.care.earned_primary",
    "credits.care.earned_spouse",
    "credits.actc.three_children",
    "credits.actc.payroll_taxes",
    "credits.actc.part_iib",
    "credits.actc.blank_box_effect",
}
OLD_RULES: dict[str, dict[str, object]] = {
    "credits.care.earned_cap": {
        "expression": "primary * (one - mfj) + min(primary, spouse) * mfj",
        "inputs": {
            "primary": {"ref": "input.earned_income.primary"},
            "spouse": {"ref": "input.earned_income.spouse"},
            "mfj": {"ref": f"{PREFIX}credits.care.spouse_required"},
            "one": {"literal": "1"},
        },
    },
    "credits.care.final": {
        "expression": "expenses * rate * eligible * (one - dep)",
        "inputs": {
            "expenses": {"ref": f"{PREFIX}credits.care.eligible_expenses"},
            "rate": {"ref": f"{PREFIX}credits.care.rate"},
            "eligible": {"ref": f"{PREFIX}credits.care.eligible"},
            "dep": {"ref": "input.flag.dependent_filer"},
            "one": {"literal": "1"},
        },
    },
    "credits.edu.llc": {"expression": "tentative * ratio"},
    "credits.actc.final": {
        "expression": "min(min(unused, cap), phase_in)",
        "inputs": {
            "unused": {"ref": f"{PREFIX}credits.actc.unused"},
            "cap": {"ref": f"{PREFIX}credits.actc.cap"},
            "phase_in": {"ref": f"{PREFIX}credits.actc.phase_in"},
        },
    },
}


@pytest.fixture(scope="module")
def old_pack(tmp_path_factory: pytest.TempPathFactory) -> RulePack:
    source = Path(f"rule_packs/federal/{YEAR}")
    target = tmp_path_factory.mktemp("federal") / "custom_v1"
    shutil.copytree(source, target)
    rules_file = target / f"federal_{YEAR}_rules.yaml"
    data = yaml.safe_load(rules_file.read_text())
    kept = []
    for rule in data["rules"]:
        name = rule["id"].removeprefix(PREFIX)
        if name in NEW_RULES:
            continue
        old = OLD_RULES.get(name, {})
        rule.update(old)
        if name == "credits.edu.llc":
            del rule["inputs"]["tin"]
        kept.append(rule)
    data["rules"] = kept
    rules_file.write_text(yaml.safe_dump(data, sort_keys=False))
    return RulePack.load(target)


def _run(pack: RulePack, inputs: TaxReturnInput) -> dict[str, Decimal]:
    engine = CalculationEngine(pack, inputs)
    engine.run()
    return {k.removeprefix(PREFIX): v for k, v in engine.resolved.items()}


def test_the_rebuilt_pack_lacks_the_new_rules(old_pack: RulePack) -> None:
    assert not {PREFIX + name for name in NEW_RULES} & set(old_pack.rules)
    # An ordinary return still computes on it: wages 60,000, Tax Table 5,219.
    got = _run(old_pack, make(YEAR, wages=60000))
    assert got["tax.brackets"] == 5219


# Single, wages 60,000, can be claimed, 3,000 paid for one disabled person.
# Standard deduction min(60,000 + 450, 14,600); taxable 45,400; Tax Table row
# 45,400-45,450: 1,160 + 12% x (45,425 - 11,600) = 5,219. Form 2441: line 3
# 3,000; AGI over 43,000, so 20%: 600. Owed 5,219 - 600 = 4,619. The old rule
# multiplied the credit by zero for every filer who can be claimed.
def test_care_credit_of_a_claimable_filer(old_pack: RulePack) -> None:
    inputs = make(
        YEAR,
        wages=60000,
        can_be_claimed_as_dependent=True,
        dependent_care_expenses=Decimal("3000"),
        dependent_care_qualifying_persons=1,
        dependent_care_disabled_persons=1,
    )
    got = values(inputs)
    assert got["credits.care.final"] == 600
    assert got["refund_or_owed"] == -4619
    with pytest.raises(UnsupportedScenarioError, match="dependent care credit for a filer"):
        _run(old_pack, inputs)
    # Nobody can claim this filer: the old rules were right, 600 either way.
    inputs.can_be_claimed_as_dependent = False
    inputs.qualifying_children = 1
    assert _run(old_pack, inputs)["credits.care.final"] == 600


# Single, 'None yet', wages 60,000, 9,000 withheld, 5,000 of lifetime learning
# expenses. Tax 5,219; no student can have a number, so no credit: refund
# 9,000 - 5,219 = 3,781. The old rule gave 20% x 5,000 = 1,000 (refund 4,781)
# under a notice saying the app gives none.
def test_lifetime_learning_credit_without_a_possible_student(old_pack: RulePack) -> None:
    w2 = W2Data(wages=Decimal("60000"), federal_withheld=Decimal("9000"))
    inputs = make(
        YEAR,
        primary={"w2s": [w2], "tin_type": TinType.NONE},
        llc_expenses=Decimal("5000"),
    )
    got = values(inputs)
    assert got["credits.edu.llc"] == 0
    assert got["refund_or_owed"] == 3781
    with pytest.raises(UnsupportedScenarioError, match="lifetime learning credit although"):
        _run(old_pack, inputs)
    # With a number the credit is allowed and both packs give 1,000.
    inputs.taxpayers[0].tin_type = TinType.SSN
    assert _run(old_pack, inputs)["credits.edu.llc"] == 1000
    assert values(inputs)["credits.edu.llc"] == 1000


# Married filing separately, three children, wages 2,500, box 4 155.00, box 6
# 36.25: line 20 is zero and line 21 is 191.25, so the credit is 191. The old
# rule stopped at line 20.
def test_part_ii_b_with_three_children(old_pack: RulePack) -> None:
    w2 = W2Data(
        wages=Decimal("2500"),
        social_security_tax=Decimal("155.00"),
        medicare_tax=Decimal("36.25"),
    )
    inputs = make(YEAR, "mfs", qualifying_children=3, primary={"w2s": [w2]})
    assert values(inputs)["credits.actc.final"] == 191
    with pytest.raises(UnsupportedScenarioError, match="does not figure Schedule 8812 Part II-B"):
        _run(old_pack, inputs)
    # Two children: the part is closed, and the old rules were right.
    inputs.qualifying_children = 2
    assert _run(old_pack, inputs)["credits.actc.final"] == 0


# Single, three children, wages 60,000: tax 5,219 uses that much of the 6,000
# credit, and the 781 left is under both 3 x 1,700 and 15% of 57,500. The credit
# is at line 17 already, so Part II-B could not add anything.
def test_part_ii_b_is_not_missed_at_line_17(old_pack: RulePack) -> None:
    inputs = make(YEAR, wages=60000, qualifying_children=3)
    assert _run(old_pack, inputs)["credits.actc.final"] == 781
    assert values(inputs)["credits.actc.final"] == 781


# A custom pack that leaves a credit out altogether is not an old copy of it.
def test_a_pack_without_these_credits_is_left_alone() -> None:
    claimable = make(
        YEAR,
        wages=60000,
        can_be_claimed_as_dependent=True,
        dependent_care_expenses=Decimal("3000"),
        dependent_care_qualifying_persons=1,
        dependent_care_disabled_persons=1,
    )
    check_computed_scenario(claimable, YEAR, {})
    family = make(YEAR, "mfs", wages=2500, qualifying_children=3)
    check_computed_scenario(family, YEAR, {})
    # 2021 has no Part II-B for a filer with a US home.
    partial = {
        "fed.2021.credits.actc.final": Decimal("0"),
        "fed.2021.credits.actc.unused": Decimal("9000"),
        "fed.2021.credits.actc.cap": Decimal("9000"),
    }
    check_computed_scenario(make(2021, "mfs", wages=2500, qualifying_children=3), 2021, partial)
