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

"""Rule pack editor service — CRUD operations for rule packs.

All file I/O for rule pack management goes through this module.
The engine's rule_loader.py stays purely for loading/validation.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from app.engine.rule_loader import RulePack, RulePackError, _read_yaml, normalize_rule_pack_version
from app.log import get_logger

logger = get_logger(__name__)

_BASE_DIR = Path(__file__).resolve().parent.parent.parent / "rule_packs"

# Validation patterns for path parameters
_JURISDICTION_RE = re.compile(r"^[a-zA-Z]{2,10}$")
_VARIANT_RE = re.compile(r"^(standard|custom_v\d+)$")
_RULE_ID_RE = re.compile(r"^[a-z]{2,10}\.\d{4}\.[a-z0-9_.]+$")
# Constant names and table keys must stay dot-free: the loader resolves
# lookup `table:` paths by splitting on dots, so a dotted key would be
# unreachable.
_CONSTANT_KEY_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_FEDERAL_JURISDICTIONS = {"federal", "fed"}
_DEFAULT_CUSTOM_PACK_VERSION = "1.0.0"

# Sentinels used by the export route's single-file download; the paste-import
# path accepts the same combined format so packs round-trip.
_MANIFEST_SENTINEL = "# === MANIFEST ==="
_RULES_SENTINEL = "# === RULES ==="


def _validate_custom_name(name: str) -> None:
    """Reject empty or control-character-containing custom names."""
    stripped = name.strip()
    if not stripped:
        raise ValueError("Custom name must not be empty")
    if any(ord(c) < 32 for c in stripped):
        raise ValueError("Custom name must not contain control characters")
    if len(stripped) > 100:
        raise ValueError("Custom name too long (max 100 characters)")


def _validate_path_param(value: str, name: str) -> None:
    """Reject path traversal and invalid characters."""
    if ".." in value or "/" in value or "\\" in value:
        raise ValueError(f"Invalid {name}: {value!r}")
    if not value or not re.match(r"^[a-zA-Z0-9_]+$", value):
        raise ValueError(f"Invalid {name}: {value!r}")


def _validate_year(year: int) -> None:
    if not (2000 <= year <= 2099):
        raise ValueError(f"Invalid year: {year}")


def _pack_path(
    jurisdiction: str, year: int, variant: str, *, base_dir: Path | None = None
) -> Path:
    """Resolve the directory path for a pack variant.

    Federal: base/federal/{year}/ or base/federal/{year}/custom_vN/
    State:   base/state/{ST}/{year}/ or base/state/{ST}/{year}/custom_vN/
    """
    base = base_dir or _BASE_DIR
    _validate_path_param(jurisdiction, "jurisdiction")
    _validate_path_param(variant, "variant")
    _validate_year(year)

    if not _JURISDICTION_RE.match(jurisdiction):
        raise ValueError(f"Invalid jurisdiction: {jurisdiction!r}")
    if variant != "standard" and not _VARIANT_RE.match(variant):
        raise ValueError(f"Invalid variant: {variant!r}")

    j = jurisdiction.lower()
    if j in _FEDERAL_JURISDICTIONS:
        pack_dir = base / "federal" / str(year)
    else:
        pack_dir = base / "state" / jurisdiction.upper() / str(year)

    if variant != "standard":
        pack_dir = pack_dir / variant

    # Defense in depth behind the segment validators above: normalize away
    # any ".." and confirm the path stays under the pack root before a
    # caller opens it. String-based (no filesystem access), which is also
    # the containment check static path-traversal analysis recognizes.
    # The *normalized* path is what was validated, so it is what we return
    # (identical to pack_dir for valid inputs, which contain no "..").
    base_root = os.path.normpath(base)
    normalized = os.path.normpath(pack_dir)
    if normalized != base_root and not normalized.startswith(base_root + os.sep):
        logger.warning("Pack path escapes the pack root: %s", pack_dir)
        raise ValueError("Resolved pack path escapes the pack root")
    return Path(normalized)


@dataclass
class PackInfo:
    """Metadata about a discovered rule pack."""

    jurisdiction: str
    year: int
    variant: str
    is_custom: bool
    version: str = ""
    custom_name: str = ""
    rule_count: int = 0


def _scan_year_dir(jurisdiction: str, year_dir: Path) -> list[PackInfo]:
    """Scan a year directory for standard + custom packs."""
    packs: list[PackInfo] = []
    year = int(year_dir.name)

    # Standard pack (the year directory itself)
    # Use same resolution logic as _resolve_pack_file: canonical first, then *_manifest.yaml
    manifest_path: Path | None = year_dir / "manifest.yaml"
    if not manifest_path.exists():  # type: ignore[union-attr]
        candidates = sorted(year_dir.glob("*_manifest.yaml"), key=lambda p: p.name)
        manifest_path = candidates[0] if len(candidates) == 1 else None

    if manifest_path is not None and manifest_path.exists():
        try:
            manifest = _read_yaml(manifest_path)
            rules_path: Path | None = year_dir / "rules.yaml"
            if not rules_path.exists():  # type: ignore[union-attr]
                candidates2 = [
                    c
                    for c in sorted(year_dir.glob("*_rules.yaml"), key=lambda p: p.name)
                    if "manifest" not in c.name
                ]
                rules_path = candidates2[0] if len(candidates2) == 1 else None
            rule_count = 0
            if rules_path:
                try:
                    rd = _read_yaml(rules_path)
                    rule_count = len(rd.get("rules", []) or [])
                except Exception:
                    logger.debug("Failed to count rules in %s", rules_path, exc_info=True)
            packs.append(
                PackInfo(
                    jurisdiction=jurisdiction,
                    year=year,
                    variant="standard",
                    is_custom=False,
                    version=normalize_rule_pack_version(manifest.get("version", "")),
                    rule_count=rule_count,
                )
            )
        except Exception:
            logger.warning("Skipping unreadable pack manifest in %s", year_dir, exc_info=True)

    # Custom packs (custom_v* subdirectories)
    for sub in sorted(year_dir.iterdir()):
        if not sub.is_dir() or not sub.name.startswith("custom_v"):
            continue
        m_path = sub / "manifest.yaml"
        r_path = sub / "rules.yaml"
        if not m_path.exists():
            continue
        try:
            m = _read_yaml(m_path)
            rule_count = 0
            if r_path.exists():
                try:
                    rd = _read_yaml(r_path)
                    rule_count = len(rd.get("rules", []) or [])
                except Exception:
                    logger.debug("Failed to count rules in %s", r_path, exc_info=True)
            packs.append(
                PackInfo(
                    jurisdiction=jurisdiction,
                    year=year,
                    variant=sub.name,
                    is_custom=True,
                    version=normalize_rule_pack_version(m.get("version", "")),
                    custom_name=str(m.get("custom_name", "")),
                    rule_count=rule_count,
                )
            )
        except Exception:
            logger.warning("Skipping unreadable custom pack in %s", sub, exc_info=True)
    return packs


def list_all_packs(*, base_dir: Path | None = None) -> list[PackInfo]:
    """Scan rule_packs/ and return metadata for all discovered packs."""
    base = base_dir or _BASE_DIR
    packs: list[PackInfo] = []

    # Federal packs
    fed_dir = base / "federal"
    if fed_dir.exists():
        for year_dir in sorted(fed_dir.iterdir()):
            if year_dir.is_dir() and year_dir.name.isdigit():
                packs.extend(_scan_year_dir("federal", year_dir))

    # State packs
    state_dir = base / "state"
    if state_dir.exists():
        for st_dir in sorted(state_dir.iterdir()):
            if not st_dir.is_dir() or st_dir.name.startswith("_"):
                continue
            for year_dir in sorted(st_dir.iterdir()):
                if year_dir.is_dir() and year_dir.name.isdigit():
                    packs.extend(_scan_year_dir(st_dir.name.upper(), year_dir))

    return packs


def load_pack_detail(
    jurisdiction: str, year: int, variant: str, *, base_dir: Path | None = None
) -> dict[str, Any]:
    """Load a pack and return structured detail for the UI."""
    pack_dir = _pack_path(jurisdiction, year, variant, base_dir=base_dir)
    pack = RulePack.load(pack_dir)
    manifest_path = pack_dir / "manifest.yaml"
    if not manifest_path.exists():
        # Legacy naming — find the manifest
        candidates = list(pack_dir.glob("*manifest*.yaml"))
        manifest_path = candidates[0] if candidates else pack_dir / "manifest.yaml"
    manifest = _read_yaml(manifest_path) if manifest_path.exists() else {}

    rules_list = [pack.rules[rid] for rid in pack.rule_order]
    return {
        "jurisdiction": jurisdiction,
        "year": year,
        "variant": variant,
        "is_custom": variant != "standard",
        "version": pack.version,
        "checksum": pack.checksum,
        "custom_name": str(manifest.get("custom_name", "")),
        "rule_count": len(rules_list),
        "rules": rules_list,
        "rule_order": pack.rule_order,
        "constants": pack.constants,
    }


def _public_load_error(exc: Exception) -> str:
    """Text for a pack that failed to load or validate, safe to show on a page.

    Pack-format errors (``RulePackError``, pydantic, YAML) describe the user's
    own YAML and are what they need to correct it; the loader already names
    files without directories (see ``rule_loader._read_yaml``). Anything else (for example an ``OSError`` with
    a filesystem path) is reduced to a fixed sentence; the log has the detail.
    """
    if isinstance(exc, (RulePackError, ValidationError, yaml.YAMLError)):
        return str(exc)
    return "the pack could not be read (see the application log)"


def validate_pack(
    jurisdiction: str, year: int, variant: str, *, base_dir: Path | None = None
) -> list[str]:
    """Validate a pack via RulePack.load(). Returns list of error strings (empty = valid)."""
    pack_dir = _pack_path(jurisdiction, year, variant, base_dir=base_dir)
    try:
        RulePack.load(pack_dir)
        return []
    except (RulePackError, Exception) as exc:
        logger.debug("Pack validation failed for %s: %s", pack_dir, exc)
        return [_public_load_error(exc)]


def export_yaml(
    jurisdiction: str, year: int, variant: str, *, base_dir: Path | None = None
) -> tuple[bytes, bytes]:
    """Return raw manifest and rules YAML bytes for download."""
    pack_dir = _pack_path(jurisdiction, year, variant, base_dir=base_dir)
    # Find manifest file
    manifest_path = pack_dir / "manifest.yaml"
    if not manifest_path.exists():
        candidates = list(pack_dir.glob("*manifest*.yaml"))
        if candidates:
            manifest_path = candidates[0]
    # Find rules file
    rules_path = pack_dir / "rules.yaml"
    if not rules_path.exists():
        candidates2 = [c for c in pack_dir.glob("*rules*.yaml") if "manifest" not in c.name]
        if candidates2:
            rules_path = candidates2[0]
    if not manifest_path.exists():
        logger.warning("Manifest file not found in %s", pack_dir)
        raise ValueError("Manifest file not found in the pack")
    if not rules_path.exists():
        logger.warning("Rules file not found in %s", pack_dir)
        raise ValueError("Rules file not found in the pack")
    return manifest_path.read_bytes(), rules_path.read_bytes()


def _next_custom_variant_number(pack_parent_dir: Path) -> int:
    """Find the next available custom_vN suffix in a year directory."""
    existing = [
        int(d.name.split("_v")[1])
        for d in pack_parent_dir.iterdir()
        if d.is_dir() and d.name.startswith("custom_v") and d.name.split("_v")[1].isdigit()
    ]
    return max(existing, default=0) + 1


def _atomic_write_yaml(path: Path, data: dict[str, Any]) -> None:
    """Write YAML atomically: write to .tmp, fsync, then replace."""
    tmp_fd, tmp_path_str = tempfile.mkstemp(
        dir=str(path.parent), suffix=".tmp", prefix=path.name
    )
    tmp_path = Path(tmp_path_str)
    try:
        with open(tmp_fd, "w", encoding="utf-8") as f:
            yaml.safe_dump(data, f, default_flow_style=False, sort_keys=False, allow_unicode=True)
            f.flush()
            os.fsync(f.fileno())
        # os.replace overwrites atomically on POSIX and Windows;
        # Path.rename raises FileExistsError on Windows when the target exists.
        os.replace(tmp_path, path)
    except Exception:
        logger.error("Atomic YAML write failed for %s", path, exc_info=True)
        tmp_path.unlink(missing_ok=True)
        raise


def _canonicalize_manifest_version(manifest: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of manifest data with a canonical semantic version string."""
    normalized = dict(manifest)
    normalized["version"] = normalize_rule_pack_version(normalized.get("version", ""))
    return normalized


def _validate_candidate_rules(pack_dir: Path, rules_yaml: dict[str, Any]) -> dict[str, Any]:
    """Validate a candidate rules.yaml before it touches the real pack.

    Copies the pack's manifest (version-canonicalized) plus the candidate
    rules into a temp directory and runs RulePack.load() there, so the
    on-disk pack is only rewritten once the edit is known to be loadable.
    Returns the canonicalized manifest data; raises ValueError on failure.
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        manifest_src = pack_dir / "manifest.yaml"
        if not manifest_src.exists():
            candidates = list(pack_dir.glob("*_manifest*.yaml"))
            manifest_src = candidates[0] if candidates else manifest_src
        manifest_data = _canonicalize_manifest_version(_read_yaml(manifest_src))
        _atomic_write_yaml(tmp / "manifest.yaml", manifest_data)
        _atomic_write_yaml(tmp / "rules.yaml", rules_yaml)
        try:
            RulePack.load(tmp)
        except Exception as exc:
            logger.warning("Pack edit rejected: validation failed: %s", exc)
            raise ValueError(f"Validation failed: {_public_load_error(exc)}") from exc
    return manifest_data


def clone_pack(
    jurisdiction: str,
    year: int,
    source_variant: str,
    custom_name: str,
    *,
    base_dir: Path | None = None,
) -> PackInfo:
    """Clone a pack into a new custom variant with auto-incremented version."""
    _validate_custom_name(custom_name)
    source_dir = _pack_path(jurisdiction, year, source_variant, base_dir=base_dir)
    if not source_dir.exists():
        logger.warning("Source pack not found: %s", source_dir)
        raise ValueError("Source pack not found")
    source_pack = RulePack.load(source_dir)

    # Determine parent dir (the year directory) for variant scanning.
    parent_dir = source_dir if source_variant == "standard" else source_dir.parent
    variant_number = _next_custom_variant_number(parent_dir)
    variant = f"custom_v{variant_number}"

    target_dir = parent_dir / variant
    try:
        target_dir.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        raise ValueError(
            "A custom pack is being created concurrently; please try again."
        ) from None

    # Copy rules file
    source_rules = None
    for candidate in [source_dir / "rules.yaml"] + sorted(source_dir.glob("*rules*.yaml")):
        if candidate.exists() and "manifest" not in candidate.name:
            source_rules = candidate
            break
    if source_rules:
        shutil.copy2(source_rules, target_dir / "rules.yaml")

    # Read source manifest, add custom metadata, write
    source_manifest = source_dir / "manifest.yaml"
    if not source_manifest.exists():
        candidates = list(source_dir.glob("*manifest*.yaml"))
        source_manifest = candidates[0] if candidates else source_dir / "manifest.yaml"
    manifest_data = _canonicalize_manifest_version(_read_yaml(source_manifest))
    manifest_data["custom"] = True
    manifest_data["custom_name"] = custom_name
    _atomic_write_yaml(target_dir / "manifest.yaml", manifest_data)

    # Count rules
    rule_count = 0
    r_path = target_dir / "rules.yaml"
    if r_path.exists():
        try:
            rd = _read_yaml(r_path)
            rule_count = len(rd.get("rules", []) or [])
        except Exception:
            logger.debug("Failed to count rules in %s", r_path, exc_info=True)

    return PackInfo(
        jurisdiction=jurisdiction,
        year=year,
        variant=variant,
        is_custom=True,
        version=source_pack.version,
        custom_name=custom_name,
        rule_count=rule_count,
    )


def create_empty_pack(
    jurisdiction: str, year: int, custom_name: str, *, base_dir: Path | None = None
) -> PackInfo:
    """Create a new custom pack with an empty rule list."""
    _validate_custom_name(custom_name)
    parent_dir = _pack_path(jurisdiction, year, "standard", base_dir=base_dir)
    if not parent_dir.exists():
        parent_dir.mkdir(parents=True, exist_ok=True)

    variant_number = _next_custom_variant_number(parent_dir)
    variant = f"custom_v{variant_number}"
    target_dir = parent_dir / variant
    try:
        target_dir.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        raise ValueError(
            "A custom pack is being created concurrently; please try again."
        ) from None

    j_lower = jurisdiction.lower()
    manifest: dict[str, Any] = {
        "version": _DEFAULT_CUSTOM_PACK_VERSION,
        "tax_year": year,
        "jurisdiction": "federal" if j_lower in _FEDERAL_JURISDICTIONS else jurisdiction.upper(),
        "custom": True,
        "custom_name": custom_name,
    }
    rules: dict[str, Any] = {"constants": {}, "rules": []}

    _atomic_write_yaml(target_dir / "manifest.yaml", manifest)
    _atomic_write_yaml(target_dir / "rules.yaml", rules)

    return PackInfo(
        jurisdiction=jurisdiction,
        year=year,
        variant=variant,
        is_custom=True,
        version=_DEFAULT_CUSTOM_PACK_VERSION,
        custom_name=custom_name,
        rule_count=0,
    )


def save_rule(
    jurisdiction: str,
    year: int,
    variant: str,
    rule_id: str,
    rule_data: dict[str, Any],
    *,
    base_dir: Path | None = None,
) -> None:
    """Add or update a single rule in a custom pack.

    ``rule_data`` is the rule as the editor form posted it; for a rule that
    already exists, the settings the form has no control for are carried over
    from the stored rule (see ``_keep_unedited_settings``).

    Validates BEFORE writing: builds the candidate rules YAML in a temp
    directory, runs RulePack.load() on it, and only overwrites the real
    file if validation passes.
    """
    if variant == "standard":
        raise ValueError("Cannot modify a standard pack — clone it as custom first")
    if not _RULE_ID_RE.fullmatch(rule_id):
        raise ValueError(
            "Rule id must look like '<jurisdiction>.<year>.<name>' using "
            "lowercase letters, digits, dots, and underscores"
        )

    pack_dir = _pack_path(jurisdiction, year, variant, base_dir=base_dir)
    rules_path = pack_dir / "rules.yaml"
    rules_yaml = _read_yaml(rules_path)
    rule_list: list[dict[str, Any]] = rules_yaml.get("rules", []) or []

    # Update existing or append
    found = False
    for i, r in enumerate(rule_list):
        if r.get("id") == rule_id:
            rule_list[i] = _keep_unedited_settings(r, rule_data)
            found = True
            break
    if not found:
        rule_list.append(rule_data)

    rules_yaml["rules"] = rule_list

    manifest_data = _validate_candidate_rules(pack_dir, rules_yaml)

    # Validation passed — write for real
    manifest_path = pack_dir / "manifest.yaml"
    if not manifest_path.exists():
        candidates = list(pack_dir.glob("*_manifest*.yaml"))
        manifest_path = candidates[0] if candidates else manifest_path
    _atomic_write_yaml(manifest_path, manifest_data)
    _atomic_write_yaml(rules_path, rules_yaml)


# What the editor form writes, per rule type it has a section for
# (parse_rule_form). Any other key of a stored rule has no control on the
# page, so a save from the form cannot have meant to remove it.
_FORM_COMMON_KEYS = frozenset({"id", "type", "description", "form_line"})
_FORM_TYPE_KEYS: dict[str, frozenset[str]] = {
    "sum": frozenset({"inputs"}),
    "formula": frozenset({"expression", "inputs"}),
    "lookup": frozenset({"table", "key"}),
    "bracket_table": frozenset({"input", "key", "tables"}),
    "matrix_lookup": frozenset({"keys", "table"}),
}
_ROUNDING_KEYS = ("rounding", "rounding_precision")
# The types whose result the engine rounds; lookups return the table value.
_ROUNDED_TYPES = frozenset({"sum", "formula", "bracket_table"})


def _keep_unedited_settings(
    existing: dict[str, Any], updated: dict[str, Any]
) -> dict[str, Any]:
    """Protect rule settings the form editor has no controls for.

    The form posts a rule's identity and the fields of its type's section and
    nothing else. Storing only that would drop ``rounding`` and
    ``rounding_precision`` (the engine then rounds to cents, half up, and the
    return changes), a bracket table's ``tax_table`` option, and any key a
    hand-written pack carries. So while the type is unchanged every key the
    form does not write for that type is kept as stored.

    When the type is changed in the form, only the rounding settings follow
    the rule, and only into a type that rounds: they say how the line is
    written (whole dollars, a three-place ratio), which the new computation
    still has to honour and the form gives no way to re-enter. Every other
    unposted key belonged to the old type and is left behind.

    An ``eic_table`` rule has no section in the form, so replacing one with
    another type is refused.
    """
    old_type = existing.get("type")
    new_type = updated.get("type")
    if old_type == "eic_table" and new_type != "eic_table":
        raise ValueError(
            "This is an eic_table rule, which the form editor cannot edit; "
            "change the pack's rules.yaml instead"
        )
    if old_type == new_type:
        written = _FORM_COMMON_KEYS | _FORM_TYPE_KEYS.get(str(new_type), frozenset())
        kept = {key for key in existing if key not in written}
    elif new_type in _ROUNDED_TYPES:
        kept = {key for key in _ROUNDING_KEYS if key in existing}
    else:
        kept = set()

    # Stored key order first, so a save does not shuffle the rule's keys in
    # rules.yaml; keys the form adds (a new form line) go last.
    merged: dict[str, Any] = {}
    for key, value in existing.items():
        if key in updated:
            merged[key] = updated[key]
        elif key in kept:
            merged[key] = value
    for key, value in updated.items():
        merged.setdefault(key, value)
    return merged


def delete_rule(
    jurisdiction: str,
    year: int,
    variant: str,
    rule_id: str,
    *,
    base_dir: Path | None = None,
) -> None:
    """Remove a rule from a custom pack."""
    if variant == "standard":
        raise ValueError("Cannot modify a standard pack — clone it as custom first")

    pack_dir = _pack_path(jurisdiction, year, variant, base_dir=base_dir)
    rules_path = pack_dir / "rules.yaml"
    rules_yaml = _read_yaml(rules_path)
    rule_list: list[dict[str, Any]] = rules_yaml.get("rules", []) or []

    filtered = [r for r in rule_list if r.get("id") != rule_id]
    if len(filtered) == len(rule_list):
        raise ValueError(f"Rule {rule_id!r} not found in pack")
    rules_yaml["rules"] = filtered

    # Validate before writing (mirrors save_rule): deleting a rule that
    # others reference would otherwise leave the pack unloadable on disk.
    _validate_candidate_rules(pack_dir, rules_yaml)

    _atomic_write_yaml(rules_path, rules_yaml)


def _validate_constant_value(name: str, value: Any, *, _depth: int = 0) -> None:
    """Constants are mappings of dot-free keys to decimal strings.

    At most two levels deep — the shapes lookup `table:` dotted paths can
    address (`constants.name` or `constants.name.group`), and the only
    shapes that exist across the shipped packs.
    """
    if not isinstance(value, dict) or not value:
        raise ValueError(f"Constant {name!r} must be a non-empty mapping of keys to values")
    for key, child in value.items():
        if not isinstance(key, str) or not _CONSTANT_KEY_RE.fullmatch(key):
            raise ValueError(
                f"Constant {name!r} has invalid key {key!r}: keys must use lowercase "
                "letters, digits, and underscores, starting with a letter"
            )
        if isinstance(child, dict):
            if _depth >= 1:
                raise ValueError(f"Constant {name!r} nests deeper than two levels")
            _validate_constant_value(name, child, _depth=_depth + 1)
        else:
            try:
                amount = Decimal(str(child))
            except InvalidOperation as exc:
                raise ValueError(
                    f"Constant {name!r} value for key {key!r} must be a decimal "
                    f"number, got {child!r}"
                ) from exc
            # NaN/Infinity construct fine but would silently corrupt every
            # calculation that touches them (NaN comparisons are False).
            if not amount.is_finite():
                raise ValueError(
                    f"Constant {name!r} value for key {key!r} must be a finite "
                    f"number, got {child!r}"
                )


def save_constant(
    jurisdiction: str,
    year: int,
    variant: str,
    name: str,
    value: dict[str, Any],
    *,
    base_dir: Path | None = None,
) -> None:
    """Add or update one entry in a custom pack's constants mapping.

    Same validate-before-write discipline as save_rule: the candidate
    rules.yaml must load cleanly before the real file is rewritten.
    """
    if variant == "standard":
        raise ValueError("Cannot modify a standard pack — clone it as custom first")
    if not _CONSTANT_KEY_RE.fullmatch(name):
        raise ValueError(
            "Constant name must use lowercase letters, digits, and underscores, "
            "starting with a letter"
        )
    if name == "add":
        # /constants/add is the create-form route; a constant named "add"
        # would render an edit link that opens the blank add form instead.
        raise ValueError("The constant name 'add' is reserved by the editor")
    _validate_constant_value(name, value)

    pack_dir = _pack_path(jurisdiction, year, variant, base_dir=base_dir)
    rules_path = pack_dir / "rules.yaml"
    rules_yaml = _read_yaml(rules_path)
    constants = rules_yaml.get("constants") or {}
    if not isinstance(constants, dict):
        raise ValueError("rules.yaml 'constants' must be a mapping")
    constants[name] = value
    rules_yaml["constants"] = constants

    _validate_candidate_rules(pack_dir, rules_yaml)
    _atomic_write_yaml(rules_path, rules_yaml)


def delete_constant(
    jurisdiction: str,
    year: int,
    variant: str,
    name: str,
    *,
    base_dir: Path | None = None,
) -> None:
    """Remove a constant from a custom pack.

    The loader does not verify lookup `table:` paths at load time, so a
    dangling constants reference would only surface as a calculation-time
    failure — refuse the delete here instead when any rule still points at
    the constant.
    """
    if variant == "standard":
        raise ValueError("Cannot modify a standard pack — clone it as custom first")
    if not _CONSTANT_KEY_RE.fullmatch(name):
        raise ValueError(f"Invalid constant name: {name!r}")

    pack_dir = _pack_path(jurisdiction, year, variant, base_dir=base_dir)
    rules_path = pack_dir / "rules.yaml"
    rules_yaml = _read_yaml(rules_path)
    constants = rules_yaml.get("constants") or {}
    if not isinstance(constants, dict) or name not in constants:
        raise ValueError(f"Constant {name!r} not found in pack")

    for rule in rules_yaml.get("rules", []) or []:
        table = rule.get("table") if isinstance(rule, dict) else None
        if not isinstance(table, str):
            continue
        # get_constant strips an optional "constants." head, so bare table
        # paths reference constants too — normalize before comparing.
        table_path = table.removeprefix("constants.")
        if table_path == name or table_path.startswith(name + "."):
            raise ValueError(
                f"Constant {name!r} is referenced by rule {rule.get('id')!r} — "
                "edit or delete that rule first"
            )

    del constants[name]
    rules_yaml["constants"] = constants

    _validate_candidate_rules(pack_dir, rules_yaml)
    _atomic_write_yaml(rules_path, rules_yaml)


def _strip_chat_wrapping(text: str) -> str:
    """Reduce an AI chat answer to the pack document inside it.

    Prefer the LAST fenced code block that contains both sentinels — AI
    replies often quote the broken version before the corrected one, and
    the fence drops surrounding prose entirely (including trailing "let me
    know" lines that would otherwise corrupt the rules YAML). Fall back to
    joining all fenced blocks (sentinels split across blocks), then to
    just dropping stray fence lines from a paste with no usable fences.
    """
    segments = re.split(r"^[ \t]*```[^\n]*$", text, flags=re.MULTILINE)
    fenced_blocks = segments[1::2]
    for block in reversed(fenced_blocks):
        if _MANIFEST_SENTINEL in block and _RULES_SENTINEL in block:
            return block
    if any(_MANIFEST_SENTINEL in block for block in fenced_blocks):
        return "\n".join(fenced_blocks)
    return "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("```")
    )


def split_combined_yaml(text: str) -> tuple[bytes, bytes]:
    """Split the combined export format back into manifest and rules bytes.

    Inverse of the export route's single-file download. Tolerates AI chat
    wrapping — prose before/after the document and Markdown code fences —
    so an assistant's answer pastes straight in.
    """
    cleaned = _strip_chat_wrapping(text)

    manifest_idx = cleaned.find(_MANIFEST_SENTINEL)
    rules_idx = cleaned.find(_RULES_SENTINEL)
    if manifest_idx == -1 or rules_idx == -1 or rules_idx < manifest_idx:
        raise ValueError(
            f"Combined YAML must contain the marker '{_MANIFEST_SENTINEL}' followed "
            f"by '{_RULES_SENTINEL}'"
        )

    manifest_str = cleaned[manifest_idx + len(_MANIFEST_SENTINEL) : rules_idx].strip()
    rules_str = cleaned[rules_idx + len(_RULES_SENTINEL) :].strip()
    if not manifest_str or not rules_str:
        raise ValueError("Combined YAML has an empty manifest or rules section")
    return manifest_str.encode("utf-8"), rules_str.encode("utf-8")


def delete_pack(
    jurisdiction: str, year: int, variant: str, *, base_dir: Path | None = None
) -> None:
    """Delete a custom pack's directory (refuses standard packs)."""
    if variant == "standard":
        raise ValueError("Cannot delete a standard pack")

    pack_dir = _pack_path(jurisdiction, year, variant, base_dir=base_dir)
    if pack_dir.exists():
        shutil.rmtree(pack_dir)


def import_yaml(
    manifest_bytes: bytes,
    rules_bytes: bytes,
    custom_name: str,
    *,
    base_dir: Path | None = None,
) -> PackInfo:
    """Import uploaded YAML files as a new custom pack.

    Validates via RulePack.load() before committing. Raises ValueError on failure.
    """
    _validate_custom_name(custom_name)
    try:
        manifest: Any = yaml.safe_load(manifest_bytes)
    except yaml.YAMLError as exc:
        raise ValueError(f"Manifest file is not valid YAML: {_public_load_error(exc)}") from exc
    if not isinstance(manifest, dict):
        raise ValueError("Manifest must be a YAML mapping")

    jurisdiction = str(manifest.get("jurisdiction", "")).strip()
    try:
        tax_year = int(manifest.get("tax_year", 0))
    except (TypeError, ValueError) as exc:
        raise ValueError("Manifest tax_year must be an integer") from exc
    if not jurisdiction or tax_year <= 0:
        raise ValueError("Manifest must include jurisdiction and positive tax_year")

    # Determine target directory
    parent_dir = _pack_path(jurisdiction, tax_year, "standard", base_dir=base_dir)
    if not parent_dir.exists():
        parent_dir.mkdir(parents=True, exist_ok=True)

    variant_number = _next_custom_variant_number(parent_dir)
    variant = f"custom_v{variant_number}"
    target_dir = parent_dir / variant
    try:
        target_dir.mkdir(parents=True, exist_ok=False)
    except FileExistsError as exc:
        raise ValueError(f"Pack variant {variant!r} already exists") from exc

    # Write files
    manifest = _canonicalize_manifest_version(manifest)
    manifest["custom"] = True
    manifest["custom_name"] = custom_name
    _atomic_write_yaml(target_dir / "manifest.yaml", manifest)
    (target_dir / "rules.yaml").write_bytes(rules_bytes)

    # Validate — if invalid, clean up
    try:
        pack = RulePack.load(target_dir)
    except Exception as exc:
        logger.warning("Pack import rejected: validation failed: %s", exc)
        shutil.rmtree(target_dir, ignore_errors=True)
        raise ValueError(f"Validation failed: {_public_load_error(exc)}") from exc

    rule_count = 0
    try:
        try:
            rd = yaml.safe_load(rules_bytes)
        except yaml.YAMLError as exc:
            raise ValueError(f"Rules file is not valid YAML: {_public_load_error(exc)}") from exc
        rule_count = len(rd.get("rules", []) or []) if isinstance(rd, dict) else 0
    except Exception:
        logger.debug("Failed to count rules in imported pack", exc_info=True)

    return PackInfo(
        jurisdiction=jurisdiction,
        year=tax_year,
        variant=variant,
        is_custom=True,
        version=pack.version,
        custom_name=custom_name,
        rule_count=rule_count,
    )


__all__ = [
    "PackInfo",
    "list_all_packs",
    "load_pack_detail",
    "validate_pack",
    "export_yaml",
    "clone_pack",
    "create_empty_pack",
    "save_rule",
    "delete_rule",
    "save_constant",
    "delete_constant",
    "split_combined_yaml",
    "delete_pack",
    "import_yaml",
    "_pack_path",
    "_validate_path_param",
]
