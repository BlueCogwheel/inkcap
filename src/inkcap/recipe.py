"""Declarative build recipe schema and strict validation rules."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

_SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$"
)
_KF_COUPLED_FLAG_RE = re.compile(r"(?:^|_)kf(?:_|$)", re.IGNORECASE)

ALLOWED_OUTPUT_FORMATS: frozenset[str] = frozenset({"ttf_static", "ttf_variable", "cpfont_v4"})
ALLOWED_GASP_POLICIES: frozenset[str] = frozenset({"minimal_v1", "strip_all"})
DEFAULT_STYLES: tuple[str, ...] = ("Regular", "Bold", "Italic", "Bold Italic")


@dataclass(frozen=True)
class FamilySpec:
    """Declarative specification for one typeface family."""

    family_id: str
    display_name: str
    upstream_source: str = ""
    styles: tuple[str, ...] = DEFAULT_STYLES
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DeviceProfile:
    """Per-target optical weight, line-spacing, and hinting policy definition."""

    profile_id: str
    regular_weight: int
    bold_weight: int
    line_gap_percent: int
    output_format: str
    gasp_policy: str
    apply_svtca_y: bool
    strip_cpsp: bool
    static_only: bool


@dataclass(frozen=True)
class BuildRecipe:
    """Root declarative YAML recipe object loaded by the CLI."""

    schema_version: str
    brand_name: str
    families: dict[str, FamilySpec]
    device_profiles: dict[str, DeviceProfile]
    flags: dict[str, bool]
    harness: dict[str, Any] = field(default_factory=dict)


def validate_family_name_length(name: str, max_len: int = 16) -> None:
    """Validate that a family or brand name is non-empty and within max_len."""
    if not isinstance(max_len, int) or isinstance(max_len, bool) or max_len <= 0:
        raise ValueError(f"max_len must be a positive integer, got {max_len!r}")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Family or brand name must be a non-empty string")
    if len(name) > max_len:
        raise ValueError(
            f"Name {name!r} exceeds maximum length of {max_len} characters (got {len(name)})"
        )


def _require_int(data: dict[str, Any], key: str, context: str) -> int:
    if key not in data:
        raise ValueError(f"{context}: missing required integer field {key!r}")
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{context}: field {key!r} must be an integer, got {value!r}")
    return value


def _require_bool(data: dict[str, Any], key: str, context: str) -> bool:
    if key not in data:
        raise ValueError(f"{context}: missing required boolean field {key!r}")
    value = data[key]
    if not isinstance(value, bool):
        raise ValueError(f"{context}: field {key!r} must be a boolean, got {value!r}")
    return value


def _parse_family(family_id: str, raw_family: Any) -> FamilySpec:
    if not isinstance(family_id, str) or not family_id.strip():
        raise ValueError(f"Family key must be a non-empty string, got {family_id!r}")
    if not isinstance(raw_family, dict):
        raise ValueError(f"families.{family_id}: expected mapping, got {type(raw_family).__name__}")

    display_name = raw_family.get("display_name", family_id)
    validate_family_name_length(display_name)

    upstream_source = raw_family.get("upstream_source", "")
    if not isinstance(upstream_source, str):
        raise ValueError(f"families.{family_id}: upstream_source must be a string")

    raw_styles = raw_family.get("styles", DEFAULT_STYLES)
    if not isinstance(raw_styles, (list, tuple)) or not all(
        isinstance(item, str) and item.strip() for item in raw_styles
    ):
        raise ValueError(f"families.{family_id}: styles must be a sequence of non-empty strings")

    raw_options = raw_family.get("options", {})
    if not isinstance(raw_options, dict):
        raise ValueError(f"families.{family_id}: options must be a mapping")

    return FamilySpec(
        family_id=family_id,
        display_name=display_name,
        upstream_source=upstream_source,
        styles=tuple(raw_styles),
        options=dict(raw_options),
    )


def _parse_device_profile(profile_key: str, raw_profile: Any) -> DeviceProfile:
    context = f"device_profiles.{profile_key}"
    if not isinstance(profile_key, str) or not profile_key.strip():
        raise ValueError(f"Device profile key must be a non-empty string, got {profile_key!r}")
    if not isinstance(raw_profile, dict):
        raise ValueError(f"{context}: expected mapping, got {type(raw_profile).__name__}")

    profile_id = raw_profile.get("profile_id", profile_key)
    if not isinstance(profile_id, str) or not profile_id.strip():
        raise ValueError(f"{context}: profile_id must be a non-empty string")
    if profile_id != profile_key:
        raise ValueError(
            f"{context}: profile_id {profile_id!r} does not match mapping key {profile_key!r}"
        )

    regular_weight = _require_int(raw_profile, "regular_weight", context)
    bold_weight = _require_int(raw_profile, "bold_weight", context)
    if regular_weight >= bold_weight:
        raise ValueError(
            f"{context}: regular_weight ({regular_weight}) must be strictly less than "
            f"bold_weight ({bold_weight})"
        )

    line_gap_percent = _require_int(raw_profile, "line_gap_percent", context)
    if line_gap_percent < 0:
        raise ValueError(f"{context}: line_gap_percent must be >= 0, got {line_gap_percent}")

    output_format = raw_profile.get("output_format")
    if output_format not in ALLOWED_OUTPUT_FORMATS:
        raise ValueError(
            f"{context}: output_format {output_format!r} not in {sorted(ALLOWED_OUTPUT_FORMATS)}"
        )

    gasp_policy = raw_profile.get("gasp_policy")
    if gasp_policy not in ALLOWED_GASP_POLICIES:
        raise ValueError(
            f"{context}: gasp_policy {gasp_policy!r} not in {sorted(ALLOWED_GASP_POLICIES)}"
        )

    return DeviceProfile(
        profile_id=profile_id,
        regular_weight=regular_weight,
        bold_weight=bold_weight,
        line_gap_percent=line_gap_percent,
        output_format=output_format,
        gasp_policy=gasp_policy,
        apply_svtca_y=_require_bool(raw_profile, "apply_svtca_y", context),
        strip_cpsp=_require_bool(raw_profile, "strip_cpsp", context),
        static_only=_require_bool(raw_profile, "static_only", context),
    )


def _parse_flags(raw_flags: Any) -> dict[str, bool]:
    if not isinstance(raw_flags, dict):
        raise ValueError(f"flags must be a mapping, got {type(raw_flags).__name__}")
    flags: dict[str, bool] = {}
    for key, value in raw_flags.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError(f"flags: key must be a non-empty string, got {key!r}")
        if _KF_COUPLED_FLAG_RE.search(key):
            raise ValueError(
                f"flags.{key}: recipe flags must be decoupled from KF filename prefixes"
            )
        if not isinstance(value, bool):
            raise ValueError(f"flags.{key}: value must be a boolean, got {value!r}")
        flags[key] = value
    return flags


def load_and_validate_recipe(raw: dict[str, Any]) -> BuildRecipe:
    """Parse and strictly validate a raw recipe dictionary."""
    if not isinstance(raw, dict):
        raise ValueError(f"Recipe root must be a mapping, got {type(raw).__name__}")

    schema_version = raw.get("schema_version")
    if not isinstance(schema_version, str) or not _SEMVER_RE.match(schema_version):
        raise ValueError(
            f"schema_version must be a non-empty semver string, got {schema_version!r}"
        )

    brand_name = raw.get("brand_name")
    if not isinstance(brand_name, str):
        raise ValueError(f"brand_name must be a string, got {brand_name!r}")
    validate_family_name_length(brand_name)

    raw_families = raw.get("families")
    if not isinstance(raw_families, dict) or not raw_families:
        raise ValueError("families must be a non-empty mapping")
    families = {key: _parse_family(key, value) for key, value in raw_families.items()}

    raw_profiles = raw.get("device_profiles")
    if not isinstance(raw_profiles, dict) or not raw_profiles:
        raise ValueError("device_profiles must be a non-empty mapping")
    device_profiles = {
        key: _parse_device_profile(key, value) for key, value in raw_profiles.items()
    }

    flags = _parse_flags(raw.get("flags", {}))
    raw_harness = raw.get("harness", {})
    if not isinstance(raw_harness, dict):
        raise ValueError(f"harness must be a mapping, got {type(raw_harness).__name__}")

    return BuildRecipe(
        schema_version=schema_version,
        brand_name=brand_name,
        families=families,
        device_profiles=device_profiles,
        flags=flags,
        harness=dict(raw_harness),
    )
