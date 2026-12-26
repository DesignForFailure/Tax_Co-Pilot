<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->

# Rule Pack Authoring Guide

> **[← Back to README](../README.md)** | [Encryption](ENCRYPTION.md) · **Rule Pack Authoring** · [State Authoring](STATE_AUTHORING_GUIDE.md) · [Export Control](EXPORT_CONTROL.md) · [Disclaimer](DISCLAIMER.md) · [Notice](NOTICE.md)

A practical reference for writing new Tax Co-Pilot rule packs from scratch.

---

## 1. Overview

Tax Co-Pilot separates tax law from application code. Each jurisdiction's rules live in a **YAML rule pack** — a pair of files (manifest + rules) that the generic `CalculationEngine` evaluates without any Python changes.

When a calculation runs, the engine:

1. Loads one or more rule packs (federal first, then each requested state).
2. Builds a dependency graph from explicit `{ ref: "..." }` links between rules.
3. Topologically sorts the rules so every dependency is satisfied before a rule runs.
4. Evaluates each rule using `Decimal` arithmetic (no floating-point rounding errors).
5. Records every rule's inputs, output, and rounding in an **audit trace** — a `TraceNode` per rule.

The SHA-256 checksum of the pack's YAML files is stored in every `ReturnRun`, so you can prove exactly which rules produced a result.

---

## 2. Directory Structure

```
rule_packs/
  federal/
    2024/
      manifest.yaml            # (or federal_2024_manifest.yaml — legacy naming supported)
      rules.yaml               # (or federal_2024_rules.yaml)
  state/
    GA/
      2024/
        state_GA_2024_manifest.yaml
        state_GA_2024_rules.yaml
    CA/
      2024/
        state_CA_2024_manifest.yaml
        state_CA_2024_rules.yaml
```

Each pack lives in `rule_packs/{jurisdiction}/{year}/` and contains exactly two YAML files:

- **manifest** — version, tax year, and jurisdiction identifier
- **rules** — constants block and the list of rules

The loader accepts either the canonical names (`manifest.yaml` / `rules.yaml`) or the legacy `*_manifest.yaml` / `*_rules.yaml` pattern. If more than one `*_manifest.yaml` or `*_rules.yaml` file exists in the directory, the loader will error to avoid ambiguity.

---

## 3. Manifest Format

The manifest is intentionally minimal — three required fields (plus an optional `sources` mapping of parameter group to the official document it came from; keys and values are strings):

```yaml
version: "1.0.0"
tax_year: 2024
jurisdiction: "GA"
```

| Field          | Type   | Description                                               |
|----------------|--------|-----------------------------------------------------------|
| `version`      | string | Semantic version of this rule pack                        |
| `tax_year`     | int    | The tax year these rules apply to (must be > 0)           |
| `jurisdiction` | string | Jurisdiction identifier: `"federal"` or a two-letter state code |

For new or edited packs, always write the full `MAJOR.MINOR.PATCH` form. The loader still accepts legacy shorthand numeric versions such as `1` or `1.2` from older custom packs and normalizes them to `1.0.0` or `1.2.0` when those packs are rewritten.

The `jurisdiction` value controls the required **prefix** for all rule IDs in the pack. The mapping is:

| `jurisdiction` value                   | Required rule ID prefix |
|----------------------------------------|-------------------------|
| `"federal"`, `"fed"`, `"us"`, `"usa"` | `fed.`                  |
| Two-letter code (e.g. `"GA"`)          | `ga.` (lowercased)      |

The loader enforces this at load time — a rule whose ID does not start with the correct prefix will fail validation.

---

## 4. The Rule Types

### 4.1 `formula` — Arithmetic over named inputs

Evaluates an expression string over a set of named variables. Each variable is bound to either another rule's output (`ref`) or a hard-coded decimal string (`literal`).

```yaml
- id: "ga.2024.taxable_income"
  description: "Georgia taxable income"
  type: "formula"
  expression: "max(agi - deduction - exemption, 0)"
  inputs:
    agi:       { ref: "ga.2024.agi" }
    deduction: { ref: "ga.2024.standard_deduction" }
    exemption: { ref: "ga.2024.personal_exemption" }
  rounding: "ROUND_HALF_UP"
  rounding_precision: 0
```

Every identifier in `expression` must appear as a key under `inputs`. Undeclared identifiers cause a load-time error.

### 4.2 `lookup` — Constant table keyed by filing status

Resolves a value from the `constants` block using a dynamic key (almost always `input.filing_status`).

```yaml
constants:
  standard_deduction:
    single: "14600"
    mfj:    "29200"
    mfs:    "14600"
    hoh:    "21900"
    qss:    "29200"

rules:
  - id: "fed.2024.standard_deduction"
    description: "Standard deduction for 2024"
    type: "lookup"
    table: "constants.standard_deduction"
    key: { ref: "input.filing_status" }
```

The `table` field is a dotted path into the `constants` block (see Section 6). The `key` field resolves at runtime to a string used to index the table.

`lookup` rules do not need `rounding` or `inputs` fields — they return the raw constant value.

### 4.3 `sum` — Add a list of values

Adds all items in a list reference. The typical use is summing a collection of income items or withholding entries across multiple W-2s.

```yaml
- id: "fed.2024.gross_income.total"
  description: "Total income (all sources)"
  type: "sum"
  inputs:
    items:
      - { ref: "fed.2024.gross_income.wages" }
      - { ref: "fed.2024.gross_income.interest" }
      - { ref: "fed.2024.gross_income.dividends" }
      - { ref: "fed.2024.gross_income.capital_gains_limited" }
      - { ref: "fed.2024.gross_income.self_employment" }
  rounding: "ROUND_HALF_UP"
  rounding_precision: 2
```

`items` can also be a single ref (not a list) when the input itself is already a collection (e.g., all W-2 wages):

```yaml
- id: "ga.2024.withholding"
  description: "Total Georgia tax withheld"
  type: "sum"
  inputs:
    items: { ref: "input.withholding.state.GA" }
  rounding: "ROUND_HALF_UP"
  rounding_precision: 2
```

### 4.4 `bracket_table` — Progressive tax brackets

Computes tax by applying graduated bracket rates to successive slices of income. The `input` field is the taxable income amount, and `key` selects the correct bracket schedule by filing status.

```yaml
- id: "ca.2024.tax.base"
  description: "California income tax using 2024 bracket tables"
  type: "bracket_table"
  input: { ref: "ca.2024.taxable_income" }
  key: { ref: "input.filing_status" }
  rounding: "ROUND_HALF_UP"
  rounding_precision: 2
  tables:
    single:
      - { lower: "0",      upper: "10412",  rate: "0.01" }
      - { lower: "10412",  upper: "24684",  rate: "0.02" }
      - { lower: "24684",  upper: "38959",  rate: "0.04" }
      - { lower: "38959",  upper: null,     rate: "0.06" }
    mfj:
      - { lower: "0",      upper: "20824",  rate: "0.01" }
      - { lower: "20824",  upper: "49368",  rate: "0.02" }
      - { lower: "49368",  upper: "77918",  rate: "0.04" }
      - { lower: "77918",  upper: null,     rate: "0.06" }
```

Bracket rules:
- `lower` and `upper` are decimal strings. `upper: null` marks the top bracket (unbounded).
- Each filing status must be a non-empty list.
- Required fields per bracket entry: `lower`, `rate`. (`upper` is optional only for the final bracket.)
- The `tables` mapping must include every filing status your users may file under.
- Optional `tax_table: { below: "100000" }` applies the rates to the midpoint of the IRS Tax Table row whenever the input is below that amount.

### 4.5 `matrix_lookup` — Multi-dimensional constant lookup

Indexes a nested table by two or more keys at once — for example filing status × number of children, the shape the Earned Income Credit parameter tables need. Each entry in `keys` is resolved in order and selects the next level of the `table` mapping.

```yaml
- id: "fed.2024.credits.eic.max_credit"
  description: "EIC maximum credit by filing status and children"
  type: "matrix_lookup"
  keys:
    - "input.filing_status"
    - { ref: "fed.2024.credits.eic.num_children" }
  table:
    single:
      "0": "632"
      "1": "4213"
      "2": "6960"
      "3": "7830"
    mfj:
      "0": "632"
      "1": "4213"
      "2": "6960"
      "3": "7830"
```

Matrix lookup rules:
- `keys` must list **at least two** entries. Each entry is a reference string (`"input.filing_status"`, a rule id) or a `{ ref: ... }` mapping.
- `table` must nest exactly as deep as `keys` is long: one mapping level per key, with numeric string leaves.
- Table keys must be **strings** — quote numeric keys in YAML (`"2":` not `2:`). Numeric key values are canonicalized before lookup, so a rule result of `2.00` indexes key `"2"`.
- Like `lookup`, matrix rules return the raw table value and do not need `rounding` or `inputs` fields.
- An unknown key value fails the calculation with an error naming the dimension, the failing key, and the available keys — clamp open-ended inputs (e.g. `min(children, 3)`) with an upstream `formula` rule.

---

### 4.6 `eic_table` — IRS earned income credit table

Reproduces the printed EIC Table: $50 rows computed at their midpoint, with the phaseout looked up on AGI as well when it differs from earned income. It requires `earned_income`, `agi`, `phase_in_rate`, `earned_amount`, `max_credit`, `phase_out_start`, `phase_out_rate` and `phase_out_base`, each a `ref` or `literal`. The web editor cannot edit this type; change `rules.yaml`.

```yaml
- id: "fed.2024.credits.eic.tentative"
  type: "eic_table"
  description: "EIC from the EIC Table"
  earned_income: { ref: "fed.2024.credits.eic.earned_income" }
  agi: { ref: "fed.2024.agi.total" }
  phase_in_rate: { ref: "fed.2024.credits.eic.phase_in_rate" }
  earned_amount: { ref: "fed.2024.credits.eic.earned_amount" }
  max_credit: { ref: "fed.2024.credits.eic.max_credit" }
  phase_out_start: { ref: "fed.2024.credits.eic.phase_out_start" }
  phase_out_rate: { ref: "fed.2024.credits.eic.phase_out_rate" }
  phase_out_base: { ref: "fed.2024.credits.eic.phase_out_base" }
```

---

## 5. Expression Mini-Language

Formula expressions are validated against a strict allowlist before the pack loads. The engine does **not** use `eval` — expressions are parsed and executed by the `CalculationEngine` using `Decimal` arithmetic.

### Allowed characters

```
a-z  A-Z  0-9  _  +  -  *  /  (  )  ,  .  (space)
```

Any character outside this set causes a load-time `RulePackError`.

### Operators

| Operator | Meaning          |
|----------|------------------|
| `+`      | Addition         |
| `-`      | Subtraction      |
| `*`      | Multiplication   |
| `/`      | Division         |

Standard operator precedence applies. Use parentheses to control evaluation order.

### Functions

| Function    | Meaning                                      |
|-------------|----------------------------------------------|
| `max(a, b)` | Returns the larger of two values             |
| `min(a, b)` | Returns the smaller of two values            |

Only `max` and `min` are in the allowlist. No other function names are permitted.

### Variable references

Every non-function identifier in an expression must be declared in the `inputs` block:

```yaml
expression: "max(agi - deduction, 0)"
inputs:
  agi:       { ref: "ga.2024.agi" }
  deduction: { ref: "ga.2024.standard_deduction" }
```

The literal `0` above is a numeric literal embedded directly in the expression, not a named input. Named literals are declared with `{ literal: "..." }`:

```yaml
expression: "taxable_income * rate"
inputs:
  taxable_income: { ref: "ga.2024.taxable_income" }
  rate: { literal: "0.0539" }
```

Literal values must be valid decimal strings (e.g., `"0.0539"`, `"-3000"`, `"0"`).

---

## 6. The Constants System

The `constants:` block at the top of `rules.yaml` stores named tables of values that do not depend on runtime inputs. Constants are typically used for filing-status-keyed amounts.

```yaml
constants:
  standard_deduction:
    single: "5400"
    mfj:    "7100"
    mfs:    "3550"
    hoh:    "5400"
  personal_exemption:
    single: "2700"
    mfj:    "7400"
    mfs:    "2700"
    hoh:    "2700"
```

Reference a constant in a `lookup` rule using a dotted path starting with `"constants."`:

```yaml
- id: "ga.2024.standard_deduction"
  type: "lookup"
  table: "constants.standard_deduction"
  key: { ref: "input.filing_status" }
```

For nested constants (e.g., `constants.ss_taxability.base_threshold`), the full dotted path resolves level by level:

```yaml
constants:
  ss_taxability:
    base_threshold:
      single: "25000"
      mfj:    "32000"

rules:
  - id: "fed.2024.gross_income.ss_base_threshold"
    type: "lookup"
    table: "constants.ss_taxability.base_threshold"
    key: { ref: "input.filing_status" }
```

Constants are pack-local. You cannot reference another pack's constants directly; cross-pack data flows through rule references instead.

---

## 7. Namespace Conventions

Rule IDs follow the pattern `{prefix}.{year}.{category}.{name}`:

| Jurisdiction | Prefix | Example ID                         |
|--------------|--------|------------------------------------|
| Federal      | `fed`  | `fed.2024.agi.total`               |
| State (GA)   | `ga`   | `ga.2024.taxable_income`           |
| State (CA)   | `ca`   | `ca.2024.tax.base`                 |
| State (NY)   | `ny`   | `ny.2024.tax`                      |

The prefix is derived from the manifest `jurisdiction` field at load time. The loader enforces that every rule ID starts with the correct prefix for the pack — this prevents one pack from accidentally overwriting another's values in the `resolved[...]` namespace at runtime.

Use lowercase for the entire ID. Categories like `gross_income`, `adjustments`, `agi`, `deductions`, `tax`, `credits`, `withholding`, and `refund_or_owed` are conventional but not enforced by the loader.

---

## 8. Input References

The `input.*` namespace exposes the user's `TaxReturnInput` data to rules. These are resolved by the engine, not by any rule in a pack.

### Common input references

| Reference                          | What it provides                                       |
|------------------------------------|--------------------------------------------------------|
| `input.filing_status`              | Filing status string: `"single"`, `"mfj"`, `"mfs"`, `"hoh"`, `"qss"` |
| `input.w2.wages`                   | List of W-2 Box 1 wage amounts                         |
| `input.withholding.federal`        | List of federal tax withheld amounts from W-2s         |
| `input.withholding.state.{ST}`     | List of state tax withheld amounts for state `{ST}`    |
| `input.1099int.amount`             | List of taxable interest amounts from 1099-INTs        |
| `input.1099div.ordinary`           | List of ordinary dividend amounts from 1099-DIVs       |
| `input.1099b.net_gain`             | List of net capital gains from 1099-Bs                 |
| `input.1099nec.compensation`       | List of self-employment income from 1099-NECs          |
| `input.ssa.total_benefits`         | Total Social Security benefits received                |
| `input.qualifying_children`        | Number of qualifying children for CTC                  |
| `input.adjustments.student_loan_interest` | Student loan interest paid                      |
| `input.adjustments.hsa_contributions`     | HSA contributions made                          |
| `input.itemized.mortgage_interest` | Home mortgage interest paid                            |
| `input.estimated_payments`         | List of estimated tax payments                         |

### Cross-pack references

State rules commonly reference federal results using `{ ref: "fed.{year}.{rule_id}" }`. The engine runs the federal pack first, so federal results are available when state rules execute.

```yaml
- id: "ga.2024.agi"
  description: "Georgia AGI (starts from federal AGI)"
  type: "formula"
  expression: "federal_agi"
  inputs:
    federal_agi: { ref: "fed.2024.agi.total" }
```

Cross-pack references bypass the intra-pack dependency graph (they are not topologically sorted within the pack), but the engine guarantees the federal pack is fully evaluated first.

---

## 9. Rounding

Every rule that produces a numeric result should declare a rounding mode and precision.

| Field                | Value             | Meaning                                      |
|----------------------|-------------------|----------------------------------------------|
| `rounding`           | `"ROUND_HALF_UP"` | Standard round-half-up (the default and most common) |
| `rounding`           | `"ROUND_UP"`      | Away from zero — for step counts like "per $1,000 or fraction thereof" (e.g. CTC phaseout units) |
| `rounding`           | `"ROUND_DOWN"`    | Truncate toward zero — for floor semantics (e.g. 0/1 eligibility gates) |
| `rounding_precision` | `0`               | Round to whole dollars                       |
| `rounding_precision` | `2`               | Round to cents                               |

Intermediate rules (e.g., computing a floor or a rate-scaled amount) often use `rounding_precision: 2`. Final output rules (total tax, taxable income, refund) typically use `rounding_precision: 0` to match IRS/state form instructions.

```yaml
rounding: "ROUND_HALF_UP"
rounding_precision: 0
```

`lookup` rules do not perform arithmetic and do not need rounding fields.

---

## 10. Worked Example — Flat-Rate State Pack

This is a complete, minimal rule pack for a hypothetical state "XY" with a 4% flat income tax, two deductions, and state withholding.

**`rule_packs/state/XY/2024/state_XY_2024_manifest.yaml`**

```yaml
version: "1.0.0"
tax_year: 2024
jurisdiction: "XY"
```

**`rule_packs/state/XY/2024/state_XY_2024_rules.yaml`**

```yaml
constants:
  standard_deduction:
    single: "4000"
    mfj:    "8000"
    mfs:    "4000"
    hoh:    "6000"
    qss:    "8000"

rules:
  # Step 1: Start from federal AGI (cross-pack reference)
  - id: "xy.2024.agi"
    description: "XY AGI (starts from federal AGI)"
    type: "formula"
    expression: "federal_agi"
    inputs:
      federal_agi: { ref: "fed.2024.agi.total" }
    rounding: "ROUND_HALF_UP"
    rounding_precision: 2

  # Step 2: Look up the standard deduction for filing status
  - id: "xy.2024.standard_deduction"
    description: "XY standard deduction"
    type: "lookup"
    table: "constants.standard_deduction"
    key: { ref: "input.filing_status" }

  # Step 3: Subtract the deduction from AGI
  - id: "xy.2024.taxable_income"
    description: "XY taxable income = max(AGI - deduction, 0)"
    type: "formula"
    expression: "max(agi - deduction, 0)"
    inputs:
      agi:       { ref: "xy.2024.agi" }
      deduction: { ref: "xy.2024.standard_deduction" }
    rounding: "ROUND_HALF_UP"
    rounding_precision: 0

  # Step 4: Apply flat 4% rate
  - id: "xy.2024.tax"
    description: "XY income tax at 4% flat rate"
    type: "formula"
    expression: "taxable_income * rate"
    inputs:
      taxable_income: { ref: "xy.2024.taxable_income" }
      rate: { literal: "0.04" }
    rounding: "ROUND_HALF_UP"
    rounding_precision: 0

  # Step 5: Sum withholding from all W-2s
  - id: "xy.2024.withholding"
    description: "Total XY tax withheld"
    type: "sum"
    inputs:
      items: { ref: "input.withholding.state.XY" }
    rounding: "ROUND_HALF_UP"
    rounding_precision: 2

  # Step 6: Compute refund or balance due
  - id: "xy.2024.refund_or_owed"
    description: "XY refund (positive) or amount owed (negative)"
    type: "formula"
    expression: "withholding - tax"
    inputs:
      withholding: { ref: "xy.2024.withholding" }
      tax:         { ref: "xy.2024.tax" }
    rounding: "ROUND_HALF_UP"
    rounding_precision: 0
```

The engine reads state output from three conventional rule IDs: `{st}.{year}.tax`, `{st}.{year}.withholding`, and `{st}.{year}.refund_or_owed`. These must exist in every state pack.

---

## 11. Validation

Use `scripts/validate_rule_pack.py` to check a pack before committing:

```bash
python scripts/validate_rule_pack.py rule_packs/state/XY/2024
```

On success:
```
OK: XY 2024 v1.0.0
    Rules: 6
    Checksum: a3f8...
```

On failure, the error message includes the rule ID and the specific problem:

```
VALIDATION FAIL: Rule xy.2024.taxable_income (formula) references unknown identifiers ['deductin']. Declare them under inputs: ['agi', 'deduction']
```

Common validation errors and their causes:

| Error message                              | Cause                                                        |
|--------------------------------------------|--------------------------------------------------------------|
| `Rule id ... does not match jurisdiction prefix` | Rule ID uses the wrong prefix for this pack           |
| `references unknown identifiers [...]`     | Expression uses a name not declared in `inputs`              |
| `references unknown rule id: ...`          | A `{ ref: "..." }` points to a rule that does not exist in the pack |
| `Rule dependency cycle detected`           | Two rules reference each other (directly or indirectly)      |
| `(lookup) must include non-empty 'table'`  | The `table` field is missing or empty                        |
| `(bracket_table) bracket missing 'lower'`  | A bracket entry is missing a required field                  |

The validator runs the same `RulePack.load()` call the engine uses, so a pack that passes validation is guaranteed to load at runtime.

---

## 12. Reference Implementations

| Pack                              | Tax structure                            | Notable features                           |
|-----------------------------------|------------------------------------------|--------------------------------------------|
| `rule_packs/federal/2024/`        | Full 1040-style federal return           | All five rule types, SS taxability worksheet, CTC phaseout, QDCGT worksheet, Schedule 8812 |
| `rule_packs/state/GA/2024/`       | Flat rate (5.39%) with deductions        | Simplest state pack with constants         |
| `rule_packs/state/CA/2024/`       | Progressive brackets + surtax            | `bracket_table` + supplemental `formula` for the 1% MHS surtax |
| `rule_packs/state/TX/2024/`       | No income tax                            | Minimal stub: zero tax, withholding sum, refund of over-withheld amounts |

For adding a new state specifically, see `docs/STATE_AUTHORING_GUIDE.md`, which covers required rule IDs, the state template, and integration testing patterns.

---

## Authoring Without Writing YAML

Two paths exist for authors who prefer not to hand-edit YAML:

### The web editor

**Rule Packs** in the web UI covers the full authoring surface:

- **Constants editor** (pack detail page → Constants): create and edit the
  filing-status amount tables lookup rules read, including grouped
  sub-tables (`constants.name.group`). Deleting a constant that a lookup
  rule still references is refused, because the loader would not catch the
  dangling path until calculation time.
- **Rule editor**: structured forms for all five rule types, including a
  grid editor for two-dimensional `matrix_lookup` tables. Reference fields
  autocomplete from the pack's own rule IDs, its `constants.*` paths, the
  engine `input.*` namespace, and (for state packs) the federal rule IDs
  for that year. Every save is validated with `RulePack.load()` before it
  touches disk. Matrices with more than two dimensions remain
  export-edit-reimport territory. The forms have no fields for `rounding`,
  `rounding_precision` or a bracket table's `tax_table` option: a save keeps
  them, and every other key the form does not write, as the rule already
  has them, and a rule added in the form rounds to cents (whole dollars for
  a bracket table) until they are set in the YAML. Changing a rule's type
  in the form keeps its rounding settings when the new type rounds (`sum`,
  `formula`, `bracket_table`) and drops the other unposted keys.

### The AI Authoring Assistant

**Rule Packs → AI Assistant** generates a complete authoring prompt from a
plain-language description: it embeds this document's contract (rule
types, expression allowlist, manifest fields), the live reference catalog
for the chosen jurisdiction/year, and the required rule IDs. Paste the
prompt into any AI assistant you already use; the app never contacts an AI
service itself, keeping the local-first privacy posture intact.

The AI is instructed to answer in the **combined document format**:

```
# === MANIFEST ===
<manifest.yaml content>
# === RULES ===
<rules.yaml content>
```

Paste that answer into **Rule Packs → Import YAML → Paste combined YAML**
(chat prose and Markdown code fences are stripped automatically). The
import validates the pack with `RulePack.load()` and rolls back on any
failure; if it is rejected, copy the error message back to the AI and
paste its corrected answer. The Export button produces the same combined
format, so existing packs round-trip through the paste box too.

**Always verify AI-drafted logic against the official forms and
instructions.** Validation proves the pack is well-formed and loadable —
not that the rates and thresholds are correct. Review every number, run a
test calculation, and read the audit trace before relying on it.

---

## Importing Rule Packs from GitHub

To manually import rule packs from the Tax Co-Pilot GitHub repository:

1. Clone or download the repository:
   ```bash
   git clone https://github.com/your-org/Tax_Co-Pilot.git /tmp/tax-co-pilot
   ```

2. Copy the desired rule pack directory into your local installation:
   ```bash
   cp -r /tmp/tax-co-pilot/rule_packs/federal/2024/ ./rule_packs/federal/2024/
   ```

3. Restart the application to pick up the new packs.

Alternatively, use the web UI's **Import** feature (Rule Packs > Import YAML) to upload individual manifest + rules YAML files.

**Future enhancement:** A CLI helper script for automated GitHub import.
