# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Claude also follows the repo's agent entry point (`.agent_tools/` routing and the session-log rule):

@AGENTS.md

## Project Overview

Tax Co-Pilot is a local-first, privacy-preserving personal tax software system. It uses a **rules-as-data** architecture where tax logic lives in versioned YAML rule packs, not in application code. Every calculation produces a full audit trace (rule ID, inputs, intermediates, rounding, explanation). Currently beta (0.9.x): federal 1040-style calculations for tax years 2023-2025 (LTCG rates, SE tax, EITC, education/care credits, NIIT, Additional Medicare Tax, Schedule 8812, capital-loss carryover), six income-tax state packs (GA, CA, NY, PA, IL, NC) plus nine no-tax stubs, and multi-state apportionment with the resident credit.

## Common Commands

```bash
# Run the app (FastAPI on localhost:8000)
./run.sh
# or: uvicorn main:app --host 127.0.0.1 --port 8000 --reload

# Lint
ruff check .

# Type check
mypy .

# Run all tests
pytest

# Run a single test file
pytest tests/test_golden.py

# Run a single test
pytest tests/test_golden.py::test_single_w2_mfj -v

# All three checks (definition of done for any task)
ruff check . && mypy . && pytest
```

## Architecture

### Layer Separation (strict rule)

- **`app/engine/`** — Tax computation logic only. No persistence, no I/O.
  - `calculator.py` — Deterministic CalculationEngine: normalizes inputs to `resolved[...]` namespace, evaluates rules in topological order using Decimal math, produces TraceNodes.
  - `rule_loader.py` — Loads YAML rule packs, validates expressions against an allowlist, computes SHA-256 checksums, topologically sorts rules. Five rule types: `sum`, `formula`, `lookup`, `bracket_table`, `matrix_lookup`.
  - `whatif.py` — WhatIfEngine for scenario comparison (e.g., MFJ vs MFS).

- **`app/services/`** — Persistence, encryption, adapters. No tax/business logic.
  - `database.py` — SQLite with WAL mode. Stores ReturnRun as immutable JSON blobs. Uses `hybrid_factory` for row access.
  - `encryption.py` — SQLCipher is the only runtime encryption backend (the Python-layer provider is disabled and raises). PBKDF2-HMAC-SHA256 key derivation.
  - `csv_import.py` — CSV parsing for W-2, 1099-INT, 1099-DIV, 1099-B.
  - `audit_export.py` — HTML and JSON audit export.

- **`app/models/domain.py`** — All Pydantic domain models (FilingStatus, W2Data, TaxReturnInput, ReturnRun, TraceNode, etc.).

- **`main.py`** — App factory, middleware, security headers, and router wiring only (under 100 lines). Routes live in **`app/routes/`** (calculate, runs, import/export, encryption, rule-pack editor) and shared web helpers in **`app/route_helpers/`** (CSRF, DB state, form parsing, pack cache).

- **`rule_packs/{jurisdiction}/{year}/`** — Versioned YAML rule definitions and manifests.

### Key Invariants

- **`hybrid_factory` row compatibility is mandatory.** DB rows must support both `row[0]` (index) and `row["field"]` (key) access. Never break this.
- **Deterministic math.** All tax calculations use `Decimal`, never `float`.
- **Immutable runs.** A `ReturnRun` is a sealed artifact — inputs, outputs, and trace are stored together and never mutated.

## Agent Governance (`.agent_tools/`)

These files contain strict, non-negotiable rules for AI agent work:

- **New Python files** must have: SPDX license header (`# SPDX-License-Identifier: AGPL-3.0-or-later`), module docstring, then imports (stdlib → third-party → local).
- **Imports:** Prefer `collections.abc` over `typing` aliases. Keep explicit, minimal, sorted. Never wrap in try/except.
- **Comments:** Explain *why*, not *what*. No ownerless TODOs.
- **Definition of done:** Every task must run `ruff check .`, `mypy .`, `pytest` and report results. Do not submit changes that introduce new lint, typing, or test failures.
- **Strict typing:** All new/modified code must satisfy mypy. Avoid `Any` types.

## Repository Documentation (Canonical)

**STRICT RULE: The directory tree in README.md ("Actual Current Repository Structure") is canonical and must be kept in sync with the actual repository structure WITHOUT EXCEPTION. The tree must include every single file and every single directory at every level of the repository — no file or folder may be omitted, collapsed, or summarized.**

When any of the following occur, you MUST update the tree in README.md:
- New directories or files are added to the repository
- Files or directories are deleted
- Directory structure is reorganized
- New top-level files (like AGENTS.md) are added
- Hidden files or directories (dotfiles, `.agent_tools/`, `.github/`, etc.) are added or removed

Update process:
1. Run: `find . -not -path '*/.git/*' -not -path '*/__pycache__/*' -not -path '*/.pytest_cache/*' -not -path '*/.mypy_cache/*' -not -path '*/.ruff_cache/*' | sort` to get the complete list of every file and directory at every level, including hidden files and folders.
2. Generate a full tree representation that includes **every file and every directory** — nothing collapsed, nothing omitted. Hidden files and directories (e.g., `.editorconfig`, `.agent_tools/`, `.github/`) must be included.
3. Update the tree section in README.md immediately with the complete tree.
4. Commit the change with message: "docs: update repository structure tree"

This is NOT optional. The tree is the source of truth for repository structure documentation. Failure to keep it fully updated (including all files at all levels, including hidden files and folders) will result in stale documentation and confusion for new contributors.

## Encryption Configuration

Controlled via environment variables:
- `TAX_COPILOT_ENCRYPTION_ENABLED` (true/false, default: false)
- `TAX_COPILOT_ENCRYPTION_PROVIDER` (sqlcipher/python/auto)
- `TAX_COPILOT_PASSWORD_SOURCE` (env/keyring/prompt/auto)
- `TAX_COPILOT_KEY_ITERATIONS` (default: 100000, minimum enforced)

## Testing Patterns

- **Golden tests** (`test_golden.py`, `test_golden2.py`): Hand-verified tax calculation scenarios. These are the primary correctness tests for the engine.
- **Route tests** (`test_milestone6_routes.py`): Integration tests covering all FastAPI endpoints using httpx TestClient.
- **Unit tests**: Encryption, reference resolution, name validation, encoding guards, CSV parsing.

## License

AGPL-3.0-or-later. All source files must include SPDX headers.
