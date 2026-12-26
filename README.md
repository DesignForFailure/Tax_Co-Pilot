<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->

<div align="center">

```
 ________                          ______                     _______   __  __              __     
╱        │                        ╱      ╲                   ╱       ╲ ╱  │╱  │            ╱  │    
$$$$$$$$╱______   __    __       ╱$$$$$$  │  ______          $$$$$$$  │$$╱ $$ │  ______   _$$ │_   
   $$ │ ╱      ╲ ╱  ╲  ╱  │      $$ │  $$╱  ╱      ╲  ______ $$ │__$$ │╱  │$$ │ ╱      ╲ ╱ $$   │  
   $$ │ $$$$$$  │$$  ╲╱$$╱       $$ │      ╱$$$$$$  │╱      │$$    $$╱ $$ │$$ │╱$$$$$$  │$$$$$$╱   
   $$ │ ╱    $$ │ $$  $$<        $$ │   __ $$ │  $$ │$$$$$$╱ $$$$$$$╱  $$ │$$ │$$ │  $$ │  $$ │ __ 
   $$ │╱$$$$$$$ │ ╱$$$$  ╲       $$ ╲__╱  │$$ ╲__$$ │        $$ │      $$ │$$ │$$ ╲__$$ │  $$ │╱  │
   $$ │$$    $$ │╱$$╱ $$  │______$$    $$╱ $$    $$╱         $$ │      $$ │$$ │$$    $$╱   $$  $$╱ 
   $$╱  $$$$$$$╱ $$╱   $$╱╱      │$$$$$$╱   $$$$$$╱          $$╱       $$╱ $$╱  $$$$$$╱     $$$$╱  
                          $$$$$$╱                                                                                        
```

**Local-first, privacy-preserving personal tax software**

[![CI](https://github.com/DesignForFailure/Tax_Co-Pilot/actions/workflows/ci.yml/badge.svg)](https://github.com/DesignForFailure/Tax_Co-Pilot/actions/workflows/ci.yml)
[![License: AGPL-3.0-or-later](https://img.shields.io/badge/License-AGPL--3.0--or--later-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](https://python.org)
[![Status: Stable](https://img.shields.io/badge/Status-Stable-brightgreen.svg)](#project-status)

An engineering-focused system for modeling tax rules, storing tax-relevant data, and deterministically calculating outcomes using transparent, verifiable logic.

**This is not tax advice software.**

[Getting Started](#getting-started) · [Architecture](#architecture) · [Documentation](#documentation) · [Contributing](CONTRIBUTING.md)

</div>

---

## Why Tax Co-Pilot?

Most consumer tax software hides its logic, can't reproduce historical results, and stores your data in the cloud. Tax Co-Pilot takes the opposite approach:

| | Traditional Tax Software | Tax Co-Pilot |
|---|---|---|
| **Calculation logic** | Hidden / proprietary | Open, versioned YAML rule packs |
| **Reproducibility** | Results change silently | Immutable runs with full audit trace |
| **Data storage** | Cloud-based, opaque | Local SQLite, optional AES-256 encryption |
| **Traceability** | Inputs and outputs blended | Every number traceable to its source |

---

## Key Features

- **Rules-as-Data** — Tax logic lives in versioned YAML rule packs, not application code. Past results never silently change.
- **Full Audit Trace** — Every calculation produces rule ID, inputs, intermediates, rounding policy, and human-readable explanation.
- **Adaptive Workspace UI** — Landing page navigation, latest-run dashboard, dedicated audit-trace review, and light/dark theme support keep long workflows easier to navigate.
- **Local-First & Private** — Runs entirely on local hardware. Optional AES-256 encryption at rest via SQLCipher.
- **Multi-Person & Multi-State** — Two-taxpayer filing support (MFJ/MFS) with multiple state jurisdiction modeling.
- **What-If Engine** — Scenario comparison (e.g., MFJ vs MFS) with compliance-first optimization.
- **Integrity Verification** — SHA-256 hash chain over immutable run artifacts with tamper detection.

---

## Getting Started

### Prerequisites

- Python 3.11+
- pip
- Optional, only for encryption at rest: system build dependencies to compile `pysqlcipher3`. Without them the app installs and runs with encryption off:

  | Distro | Command |
  |--------|---------|
  | **Fedora / RHEL** | `sudo dnf install gcc python3-devel sqlcipher-devel` |
  | **Debian / Ubuntu** | `sudo apt-get install build-essential python3-dev libsqlcipher-dev` |
  | **macOS (Homebrew)** | `brew install sqlcipher` |

  > **Windows note:** These build dependencies compile `pysqlcipher3` **from source**
  > on Linux/macOS. The **default install has encryption disabled**
  > (`TAX_COPILOT_ENCRYPTION_ENABLED=false`), so Tax Co-Pilot runs on native Windows
  > with no SQLCipher and no C compiler. There is **no prebuilt SQLCipher wheel on PyPI
  > for Windows**, so if you want encryption at rest on Windows, use **WSL** or **conda**,
  > or build `pysqlcipher3` from source — see
  > [docs/ENCRYPTION.md → Windows](docs/ENCRYPTION.md) for the full instructions.
  > Install a recent [Python for Windows](https://www.python.org/downloads/windows/) and
  > make sure you check **"Add python.exe to PATH"** in the installer.

### Install

**macOS / Linux / WSL**

```bash
python -m pip install --upgrade pip
python -m pip install -r requirements.txt

# Optional: encryption at rest (needs the build dependencies above)
python -m pip install -e ".[sqlcipher]"

# Needed to run the tests and linters (ruff, mypy, pytest, pip-audit)
python -m pip install -r requirements-dev.txt

# Optional: install the exact dependency versions the project is tested with
# python -m pip install -c constraints.txt -r requirements.txt
```

**Windows (PowerShell or Command Prompt)**

```bat
py -m pip install --upgrade pip
py -m pip install -r requirements.txt

REM Needed to run the tests and linters (ruff, mypy, pytest, pip-audit)
py -m pip install -r requirements-dev.txt
```

> Use the `py` launcher (bundled with the official Windows installer) or `python`,
> whichever resolves on your `PATH`. If you prefer an isolated environment, create a
> virtualenv first with `py -m venv .venv` and activate it via `.venv\Scripts\activate`.

Tax Co-Pilot is run from a source checkout and is not published to PyPI: rule packs, templates, static files and `data/` are located relative to the checkout, so a wheel or sdist built from `pyproject.toml` is not self-contained.

**No binary distribution yet.** Do not redistribute a wheel, installer or container image of Tax Co-Pilot: a built wheel does not run on its own (it lacks the rule packs, templates and static files), and a built package does not carry the full licence texts for every bundled component or the notices that SQLCipher, OpenSSL and `pysqlcipher3` would require. Source use from a checkout is the supported route.

### Run

**macOS / Linux / WSL**

```bash
./run.sh
# or: python -m uvicorn main:app --host 127.0.0.1 --port 8000 --reload
```

**Windows**

```bat
run.bat
REM or: py -m uvicorn main:app --host 127.0.0.1 --port 8000 --reload
```

You can also double-click `run.bat` from File Explorer.

Open **http://127.0.0.1:8000** in your browser to reach the landing page and dashboard workspace.

### Test

Install `requirements-dev.txt` first (see Install), then:

```bash
pytest -q
```

Without `pysqlcipher3` the encrypted-database tests are skipped; CI installs it so they run.

---

## Architecture

```
┌─────────────────────────────────────────────────┐
│  Browser (Server-rendered HTML / Jinja2)        │
└────────────────────┬────────────────────────────┘
                     │
┌────────────────────▼────────────────────────────┐
│  main.py — app factory, lifespan, middleware    │
└──────────────┬─────────────────┬────────────────┘
               │                 │
┌──────────────▼─────────────┐ ┌─▼─────────────────────────┐
│  app/routes/               │ │  app/route_helpers/       │
│  Request handlers          │ │  CSRF / form / DB state   │
└──────────────┬─────────────┘ └─┬─────────────────────────┘
               │                 │
┌──────────────▼─────────────┐ ┌─▼─────────────────────────┐
│  app/engine/              │ │  app/services/            │
│  Calculator / RuleLoader  │ │  Database / Encryption    │
│  WhatIfEngine             │ │  CSV / Audit / Pack CRUD  │
└──────────────┬─────────────┘ └───────────────────────────┘
               │
┌──────────────▼────────────────────────────────────────────┐
│  rule_packs/ — Versioned YAML (federal + state)          │
└───────────────────────────────────────────────────────────┘
```

### Layer Separation

| Layer | Path | Responsibility |
|---|---|---|
| **Engine** | `app/engine/` | Tax computation only. No persistence, no I/O. Decimal math throughout. |
| **Services** | `app/services/` | Persistence, encryption, adapters. No tax/business logic. |
| **Models** | `app/models/` | Pydantic domain models (FilingStatus, W2Data, ReturnRun, TraceNode, etc.) |
| **Route Helpers** | `app/route_helpers/` | Shared CSRF, form parsing, DB state, and rule-pack cache helpers for the web layer. |
| **Web** | `app/routes/` | FastAPI route handlers and response orchestration. |
| **App Wiring** | `main.py` | FastAPI app factory, lifespan, middleware, and router registration. |
| **Rule Packs** | `rule_packs/` | Versioned YAML rule definitions and manifests per jurisdiction/year. |

### Tech Stack

| Component | Technology |
|---|---|
| Language | Python 3.11+ |
| Backend | FastAPI + Uvicorn |
| Database | SQLite (WAL mode) + optional SQLCipher (AES-256) |
| UI | Server-rendered Jinja2 templates |
| Numeric Type | `Decimal` (never `float`) |
| Rule Packs | Versioned YAML |
| CI | GitHub Actions (ruff, mypy, pytest, pip-audit) |

---

## Project Status

Tax Co-Pilot is **stable** (1.0.x). The application compatibility promise described under Versioning is in effect.

### Current Scope

- Tax years 2021 through 2025 with federal 1040-style calculations
- W-2 (incl. Social Security Boxes 3, 4 and 7 and Medicare wages Box 5/6), 1099-INT, 1099-DIV, 1099-B and 1099-NEC income support
- Preferential LTCG/qualified-dividend rates, self-employment tax, and capital-loss carryover
- Social Security taxability (SSA-1099) in the engine only: the web pages and the CSV import have no field for benefits, so a return with benefits cannot be entered in the app yet
- Credits and surtaxes: EITC (with the combat pay election), CTC + refundable ACTC (incl. Schedule 8812 Part II-B for 2022-2025) + ODC, education credits, dependent care, NIIT, Additional Medicare Tax (Form 8959 incl. Part IV withholding), age-65+/blind deductions, military provisions
- Withholding and estimated payments
- Two-person filing (MFJ / MFS / Single / HoH / QSS)
- 15 state packs: GA, CA, NY, PA, IL, NC (with dependent exemptions, state credits, NYC/Yonkers city tax, and the NY recapture) plus 9 no-income-tax stubs
- Multi-state W-2 returns: nonresident wage apportionment and the resident credit for taxes paid to other states
- What-if scenario comparison engine (filing-status and combat-pay-election scenarios)
- Local web UI with landing page, light/dark theme support, and full calculation trace
- JSON and HTML audit export, IRS form-line mapping, encrypted-at-rest storage (SQLCipher)

### Versioning

This project follows [Semantic Versioning](https://semver.org/) for application releases. Before `1.0.0`, application releases use numeric `0.y.z` versions while lifecycle labels such as `Beta` remain separate status markers. Rule pack manifests use their own independent SemVer line, while editor variant IDs such as `custom_v1` are workspace labels that sit alongside the manifest version. For backward compatibility, legacy custom packs with shorthand manifest versions such as `1` continue to load as `1.0.0` and are rewritten to canonical SemVer when edited, cloned, or re-imported. The SQLite schema uses its own integer generation via `PRAGMA user_version`, independent of both application and rule-pack versions. A stable application compatibility promise begins at `1.0.0`.

---

## Documentation

### Guides

| | Document | Description |
|---|---|---|
| :lock: | [Encryption Guide](docs/ENCRYPTION.md) | Setup, configuration, and password management for AES-256 database encryption |
| :book: | [Rule Pack Authoring](docs/RULE_PACK_AUTHORING.md) | How to write rule packs — rule types, expressions, constants, and worked examples |
| :us: | [State Authoring Guide](docs/STATE_AUTHORING_GUIDE.md) | Adding a new state tax jurisdiction from template to tests |

### Project

| | Document | Description |
|---|---|---|
| :dart: | [Roadmap](ROADMAP.md) | Milestones, planned features, and implementation prompts |
| :scroll: | [Changelog](CHANGELOG.md) | Release notes and change history |
| :handshake: | [Contributing](CONTRIBUTING.md) | Development setup, quality checks, and PR expectations |
| :shield: | [Security Policy](SECURITY.md) | Vulnerability reporting and disclosure process |

### Legal

| | Document | Description |
|---|---|---|
| :page_facing_up: | [Notice (Third-Party)](docs/NOTICE.md) | Full attribution for all third-party dependencies |
| :globe_with_meridians: | [Export Control](docs/EXPORT_CONTROL.md) | Cryptographic export control notice (EAR/TSU) |
| :warning: | [Disclaimer](docs/DISCLAIMER.md) | Warranty disclaimer and user responsibilities |

---

## Actual Current Repository Structure

```text
Tax_Co-Pilot/
├── .agent_tools/
│   ├── 00_master_directives.md
│   ├── 01_style_guide.md
│   ├── 02_architecture.md
│   ├── 03_testing_rules.md
│   ├── 04_doc_updater.md
│   └── 05_session_log.md
├── .claude/
│   └── settings.json
├── .editorconfig
├── .github/
│   ├── ISSUE_TEMPLATE/
│   │   ├── bug_report.md
│   │   ├── config.yml
│   │   ├── feature_request.md
│   │   ├── new_state.md
│   │   └── tax_calculation_error.yml
│   ├── PULL_REQUEST_TEMPLATE.md
│   ├── dependabot.yml
│   └── workflows/
│       ├── ci.yml
│       └── reuse.yml
├── .gitignore
├── .pre-commit-config.yaml
├── AGENTS.md
├── app/
│   ├── __init__.py
│   ├── config.py
│   ├── engine/
│   │   ├── __init__.py
│   │   ├── calculator.py
│   │   ├── rule_loader.py
│   │   ├── scenario_checks.py
│   │   └── whatif.py
│   ├── log.py
│   ├── models/
│   │   ├── __init__.py
│   │   ├── domain.py
│   │   └── forms.py
│   ├── route_helpers/
│   │   ├── __init__.py
│   │   ├── csrf.py
│   │   ├── db_state.py
│   │   ├── errors.py
│   │   ├── form_parsing.py
│   │   └── pack_cache.py
│   ├── routes/
│   │   ├── __init__.py
│   │   ├── calculate.py
│   │   ├── encryption.py
│   │   ├── import_export.py
│   │   ├── navigation.py
│   │   ├── rule_packs.py
│   │   └── runs.py
│   ├── services/
│   │   ├── __init__.py
│   │   ├── ai_prompt.py
│   │   ├── audit_export.py
│   │   ├── csv_import.py
│   │   ├── database.py
│   │   ├── encryption.py
│   │   ├── error_text.py
│   │   ├── form_mapper.py
│   │   ├── ref_catalog.py
│   │   └── rule_pack_editor.py
│   ├── static/
│   │   ├── css/
│   │   │   └── main.css
│   │   └── js/
│   │       ├── ai-assist.js
│   │       ├── compare.js
│   │       ├── constant-editor.js
│   │       ├── forms.js
│   │       ├── rule-editor.js
│   │       ├── submit-guard.js
│   │       └── theme.js
│   └── templates/
│       ├── layouts/
│       │   └── base.html
│       └── pages/
│           ├── audit_trace.html
│           ├── calculate.html
│           ├── constant_editor.html
│           ├── dashboard.html
│           ├── forms_view.html
│           ├── home.html
│           ├── import_csv.html
│           ├── _legal_transitive.html
│           ├── legal.html
│           ├── rotate_key.html
│           ├── rule_editor.html
│           ├── rule_pack_ai_assist.html
│           ├── rule_pack_detail.html
│           ├── rule_pack_import.html
│           ├── rule_packs.html
│           ├── run_compare.html
│           ├── runs.html
│           ├── unlock.html
│           └── whatif.html
├── CHANGELOG.md
├── CITATION.cff
├── CLAUDE.md
├── CODE_OF_CONDUCT.md
├── CONTRIBUTING.md
├── docs/
│   ├── DISCLAIMER.md
│   ├── ENCRYPTION.md
│   ├── EXPORT_CONTROL.md
│   ├── NOTICE.md
│   ├── ROADMAP_ARCHIVE_v1.md
│   ├── RULE_PACK_AUTHORING.md
│   ├── STATE_AUTHORING_GUIDE.md
│   └── superpowers/
│       ├── plans/
│       │   ├── 2026-03-15-federal-completeness.md
│       │   ├── 2026-03-16-state-expansion.md
│       │   ├── 2026-03-18-forms-support.md
│       │   ├── 2026-03-18-multi-year-support.md
│       │   ├── 2026-03-18-qa-remediation.md
│       │   ├── 2026-03-21-ca-ny-state-packs.md
│       │   ├── 2026-03-21-itemized-deductions-credits.md
│       │   ├── 2026-03-22-data-mgmt-dx.md
│       │   ├── 2026-03-22-hardening-qa.md
│       │   ├── 2026-03-22-rule-pack-editor.md
│       │   ├── 2026-03-24-ui-ux-beta-hardening.md
│       │   └── 2026-03-29-phase1-structural-hardening.md
│       └── specs/
│           ├── 2026-03-15-federal-completeness-design.md
│           ├── 2026-03-16-state-expansion-design.md
│           ├── 2026-03-22-hardening-qa-design.md
│           ├── 2026-03-22-rule-pack-editor-design.md
│           └── 2026-07-03-authoring-for-non-coders-design.md
├── LICENSE
├── LICENSES/
│   └── AGPL-3.0-or-later.txt
├── main.py
├── pyproject.toml
├── README.md
├── README.txt
├── constraints.txt
├── requirements-dev.txt
├── requirements.txt
├── REUSE.toml
├── ROADMAP.md
├── rule_packs/
│   ├── federal/
│   │   ├── 2021/
│   │   │   ├── federal_2021_manifest.yaml
│   │   │   └── federal_2021_rules.yaml
│   │   ├── 2022/
│   │   │   ├── federal_2022_manifest.yaml
│   │   │   └── federal_2022_rules.yaml
│   │   ├── 2023/
│   │   │   ├── federal_2023_manifest.yaml
│   │   │   └── federal_2023_rules.yaml
│   │   ├── 2024/
│   │   │   ├── federal_2024_manifest.yaml
│   │   │   └── federal_2024_rules.yaml
│   │   └── 2025/
│   │       ├── federal_2025_manifest.yaml
│   │       └── federal_2025_rules.yaml
│   └── state/
│       ├── _template/
│       │   └── 2024/
│       │       ├── state_TEMPLATE_2024_manifest.yaml
│       │       └── state_TEMPLATE_2024_rules.yaml
│       ├── AK/
│       │   └── 2024/
│       │       ├── state_AK_2024_manifest.yaml
│       │       └── state_AK_2024_rules.yaml
│       ├── CA/
│       │   └── 2024/
│       │       ├── state_CA_2024_manifest.yaml
│       │       └── state_CA_2024_rules.yaml
│       ├── FL/
│       │   └── 2024/
│       │       ├── state_FL_2024_manifest.yaml
│       │       └── state_FL_2024_rules.yaml
│       ├── GA/
│       │   ├── 2023/
│       │   │   ├── state_GA_2023_manifest.yaml
│       │   │   └── state_GA_2023_rules.yaml
│       │   ├── 2024/
│       │   │   ├── state_GA_2024_manifest.yaml
│       │   │   └── state_GA_2024_rules.yaml
│       │   └── 2025/
│       │       ├── state_GA_2025_manifest.yaml
│       │       └── state_GA_2025_rules.yaml
│       ├── IL/
│       │   └── 2024/
│       │       ├── state_IL_2024_manifest.yaml
│       │       └── state_IL_2024_rules.yaml
│       ├── NC/
│       │   └── 2024/
│       │       ├── state_NC_2024_manifest.yaml
│       │       └── state_NC_2024_rules.yaml
│       ├── NH/
│       │   └── 2024/
│       │       ├── state_NH_2024_manifest.yaml
│       │       └── state_NH_2024_rules.yaml
│       ├── NV/
│       │   └── 2024/
│       │       ├── state_NV_2024_manifest.yaml
│       │       └── state_NV_2024_rules.yaml
│       ├── NY/
│       │   └── 2024/
│       │       ├── state_NY_2024_manifest.yaml
│       │       └── state_NY_2024_rules.yaml
│       ├── PA/
│       │   └── 2024/
│       │       ├── state_PA_2024_manifest.yaml
│       │       └── state_PA_2024_rules.yaml
│       ├── SD/
│       │   └── 2024/
│       │       ├── state_SD_2024_manifest.yaml
│       │       └── state_SD_2024_rules.yaml
│       ├── TN/
│       │   └── 2024/
│       │       ├── state_TN_2024_manifest.yaml
│       │       └── state_TN_2024_rules.yaml
│       ├── TX/
│       │   └── 2024/
│       │       ├── state_TX_2024_manifest.yaml
│       │       └── state_TX_2024_rules.yaml
│       ├── WA/
│       │   └── 2024/
│       │       ├── state_WA_2024_manifest.yaml
│       │       └── state_WA_2024_rules.yaml
│       └── WY/
│           └── 2024/
│               ├── state_WY_2024_manifest.yaml
│               └── state_WY_2024_rules.yaml
├── run.bat
├── run.sh
├── scripts/
│   ├── crosscheck_tax_tables.py
│   ├── gen_legal_packages.py
│   └── validate_rule_pack.py
├── SECURITY.md
└── tests/
    ├── __init__.py
    ├── conftest.py
    ├── irs_table_values.py
    ├── test_additional_medicare.py
    ├── test_additional_standard_deduction.py
    ├── test_ai_prompt.py
    ├── test_aotc_under_24.py
    ├── test_authoring_e2e.py
    ├── test_calculate_name_validation.py
    ├── test_calculator_resolve_ref.py
    ├── test_capital_loss_carryover.py
    ├── test_care_claimable_filer.py
    ├── test_chain_integrity.py
    ├── test_childless_eic_missing_spouse.py
    ├── test_constants_editor.py
    ├── test_data_mgmt.py
    ├── test_deep_review_fixes.py
    ├── test_crosscheck_script.py
    ├── test_dependent_care.py
    ├── test_earned_income_after_se_deduction.py
    ├── test_edge_cases.py
    ├── test_education_credits.py
    ├── test_encoding_guard.py
    ├── test_encrypted_database.py
    ├── test_eitc.py
    ├── test_encryption.py
    ├── test_encryption_fail_closed.py
    ├── test_engine_hardening.py
    ├── test_error_paths.py
    ├── test_error_text_leaks.py
    ├── test_federal_corrections.py
    ├── test_final_review.py
    ├── test_forms.py
    ├── test_golden.py
    ├── test_golden2.py
    ├── test_golden_m1.py
    ├── test_hash_versioning.py
    ├── test_itemized_credits.py
    ├── test_legal_notice.py
    ├── test_historical_federal.py
    ├── test_independent_check.py
    ├── test_ira_appendix_b.py
    ├── test_logging.py
    ├── test_ltcg_rates.py
    ├── test_matrix_lookup.py
    ├── test_medicare_wages.py
    ├── test_military.py
    ├── test_milestone12_structure.py
    ├── test_milestone14_csp.py
    ├── test_milestone15_pagination.py
    ├── test_milestone6_routes.py
    ├── test_missing_spouse_ssn.py
    ├── test_multi_year.py
    ├── test_multistate.py
    ├── test_niit.py
    ├── test_ny_recapture.py
    ├── test_parse_money.py
    ├── test_paste_import.py
    ├── test_posted_form_echo.py
    ├── test_rotate_key_atomic.py
    ├── test_rotate_key_indeterminate.py
    ├── test_rotate_key_refused_key.py
    ├── test_route_coverage.py
    ├── test_security_hardening.py
    ├── test_rule_pack_editor.py
    ├── test_rule_pack_routes.py
    ├── test_schedule_8812.py
    ├── test_schedule_8812_part_iib.py
    ├── test_schedule_se_per_person.py
    ├── test_se_tax.py
    ├── test_services_hardening.py
    ├── test_social_security_worksheet.py
    ├── test_stale_custom_pack.py
    ├── test_state_ca_ny.py
    ├── test_state_corrections.py
    ├── test_state_credits.py
    ├── test_state_dependents.py
    ├── test_state_expansion.py
    ├── test_state_pa_il_nc.py
    ├── test_unlock_page.py
    ├── test_web_hardening.py
    └── test_whatif_household_fields.py
```

---

## Legal & Acknowledgments

Copyright (C) 2026 Tax_Co-Pilot Contributors. "Tax_Co-Pilot Contributors" means DesignForFailure, who wrote and directs the project, and anyone whose contribution is recorded in the git history.

Tax Co-Pilot is licensed under the **GNU Affero General Public License, version 3 or (at your option) any later version** (SPDX identifier `AGPL-3.0-or-later`). The full text is in [LICENSE](LICENSE) and [LICENSES/AGPL-3.0-or-later.txt](LICENSES/AGPL-3.0-or-later.txt). Each source file states its license in its own first lines; [REUSE.toml](REUSE.toml) supplies the copyright and license for files that cannot carry a comment (such as `.claude/settings.json`) and the copyright for files that carry only a license tag. Third-party attribution is in [docs/NOTICE.md](docs/NOTICE.md). Check compliance with `uvx reuse lint`.

The repository has been licensed AGPL-3.0-or-later since 2026-02-16 (commit 351a4b9). Before that it had no license, except that an MIT license file was present on 2026-02-15 and 2026-02-16. By mistake, some files carried the identifier `GPL-3.0-or-later` instead: several source and test files between 2026-03-15 and 2026-07-02, `AGENTS.md` until this change, and code snippets in `docs/superpowers/plans/`. They are corrected from this version on, except the quoted before-text in `docs/superpowers/plans/2026-03-18-qa-remediation.md`. Copies obtained earlier keep the terms they were published under.

### Authors

Built by [DesignForFailure](https://github.com/DesignForFailure), Claude (Anthropic), Codex (OpenAI) and Gemini (Google) as co-authors.

### Encryption Engine

Database encryption at rest is powered by **[SQLCipher](https://www.zetetic.net/sqlcipher/)** (AES-256), Copyright 2008-2024 Zetetic LLC, licensed under BSD-3-Clause. SQLCipher is built on [SQLite](https://www.sqlite.org/) (public domain).

SQLCipher links **[OpenSSL](https://www.openssl.org/)** (Apache-2.0) for its cryptographic primitives. The **[cryptography](https://github.com/pyca/cryptography)** library (Apache-2.0 OR BSD-3-Clause, bundling OpenSSL) is not a direct dependency; on Linux it is installed as a dependency of `keyring` (through SecretStorage) and is not used by this application's own code.

### Key Dependencies

| Library | License | Use |
|---|---|---|
| FastAPI | MIT | Web framework |
| Uvicorn | BSD-3-Clause | ASGI server |
| Pydantic | MIT | Data validation |
| Jinja2 | BSD-3-Clause | Template engine |
| PyYAML | MIT | YAML rule pack parsing |
| python-multipart | Apache-2.0 | Form data parsing |
| pysqlcipher3 | zlib/libpng | SQLCipher Python binding |
| keyring | MIT | OS credential storage |

All third-party licenses are permissive and compatible with AGPL-3.0. Full attribution in [docs/NOTICE.md](docs/NOTICE.md).

### Rule Pack Sources

Rule-pack parameters are drawn from the IRS (Revenue Procedures, form instructions, publications) and each state's revenue department. The packs do not yet carry a structured per-parameter citation, and the rule-pack checksum covers pack file bytes, so adding citations changes the checksum. Where a figure matters to you, check it against the authority for that tax year; a parameter that is wrong is exactly what the `tax_calculation_error` issue form is for. Adding per-parameter source fields to the pack manifests is tracked as future work.

### Export Control

This software contains cryptographic functionality (AES-256 via SQLCipher, PBKDF2-HMAC-SHA256). Distributed under the TSU exception (EAR 740.13(e)). See [docs/EXPORT_CONTROL.md](docs/EXPORT_CONTROL.md).

### Disclaimer

**This software is provided "as is", without warranty of any kind.** Tax Co-Pilot is not tax advice software. All data is stored locally on your device. You are solely responsible for your data, backups, and encryption passwords. See the [AGPL-3.0 license](LICENSE) sections 15-16 for the full warranty disclaimer.
