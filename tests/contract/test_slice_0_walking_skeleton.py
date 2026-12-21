from __future__ import annotations

import copy
import dataclasses
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import inkcap.config_io
from inkcap.cli import main
from inkcap.config_io import read_recipe_file, write_json_report
from inkcap.recipe import (
    BuildRecipe,
    DeviceProfile,
    FamilySpec,
    load_and_validate_recipe,
    validate_family_name_length,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_valid_recipe(**overrides: object) -> dict[str, object]:
    """Return a fresh, minimal valid recipe dict matching Slice 0 invariants."""
    recipe: dict[str, object] = {
        "schema_version": "1.0.0",
        "brand_name": "Inkcap",
        "families": {
            "sans": {},
            "serif": {},
            "mono": {},
        },
        "device_profiles": {
            "xteink_vector": {
                "profile_id": "xteink_vector",
                "regular_weight": 460,
                "bold_weight": 660,
                "line_gap_percent": 20,
                "output_format": "ttf_static",
                "gasp_policy": "minimal_v1",
                "apply_svtca_y": True,
                "strip_cpsp": True,
                "static_only": True,
            },
            "xteink_bitmap": {
                "profile_id": "xteink_bitmap",
                "regular_weight": 450,
                "bold_weight": 650,
                "line_gap_percent": 20,
                "output_format": "cpfont_v4",
                "gasp_policy": "strip_all",
                "apply_svtca_y": False,
                "strip_cpsp": True,
                "static_only": True,
            },
            "koreader_var": {
                "profile_id": "koreader_var",
                "regular_weight": 420,
                "bold_weight": 640,
                "line_gap_percent": 35,
                "output_format": "ttf_variable",
                "gasp_policy": "minimal_v1",
                "apply_svtca_y": True,
                "strip_cpsp": True,
                "static_only": False,
            },
        },
        "flags": {
            "enable_ligatures": True,
            "patch_mono_backtick": True,
            "tight_vertical_metrics": True,
        },
    }
    recipe.update(copy.deepcopy(overrides))
    return recipe


def _write_yaml(path: Path, data: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return path


def test_recipe_dataclasses_exist() -> None:
    """Slice 0 contract: BuildRecipe, FamilySpec, and DeviceProfile are dataclasses."""
    assert dataclasses.is_dataclass(BuildRecipe)
    assert dataclasses.is_dataclass(FamilySpec)
    assert dataclasses.is_dataclass(DeviceProfile)


def test_load_and_validate_recipe_accepts_valid_minimal_recipe() -> None:
    """Valid minimal recipe parses into BuildRecipe with expected DeviceProfile fields."""
    raw = _make_valid_recipe()
    recipe = load_and_validate_recipe(raw)

    assert isinstance(recipe, BuildRecipe)
    assert recipe.schema_version == "1.0.0"
    assert recipe.brand_name == "Inkcap"
    assert isinstance(recipe.families, dict)
    assert set(recipe.families.keys()) == {"sans", "serif", "mono"}
    assert set(recipe.device_profiles.keys()) == {
        "xteink_vector",
        "xteink_bitmap",
        "koreader_var",
    }
    assert recipe.flags == {
        "enable_ligatures": True,
        "patch_mono_backtick": True,
        "tight_vertical_metrics": True,
    }

    vec = recipe.device_profiles["xteink_vector"]
    assert isinstance(vec, DeviceProfile)
    assert vec.profile_id == "xteink_vector"
    assert vec.regular_weight == 460
    assert vec.bold_weight == 660
    assert vec.line_gap_percent == 20
    assert vec.output_format == "ttf_static"
    assert vec.gasp_policy == "minimal_v1"
    assert vec.apply_svtca_y is True
    assert vec.strip_cpsp is True
    assert vec.static_only is True


@pytest.mark.parametrize(
    ("output_format", "gasp_policy"),
    [
        ("ttf_static", "minimal_v1"),
        ("ttf_static", "strip_all"),
        ("ttf_variable", "minimal_v1"),
        ("cpfont_v4", "strip_all"),
    ],
)
def test_recipe_formats_and_gasp_policies(output_format: str, gasp_policy: str) -> None:
    """Allowed output_format and gasp_policy enumerations validate cleanly."""
    raw = _make_valid_recipe(
        device_profiles={
            "target": {
                "profile_id": "target",
                "regular_weight": 410,
                "bold_weight": 640,
                "line_gap_percent": 20,
                "output_format": output_format,
                "gasp_policy": gasp_policy,
                "apply_svtca_y": True,
                "strip_cpsp": True,
                "static_only": output_format != "ttf_variable",
            }
        }
    )
    recipe = load_and_validate_recipe(raw)
    profile = recipe.device_profiles["target"]

    assert profile.output_format == output_format
    assert profile.gasp_policy == gasp_policy


@pytest.mark.parametrize(
    "schema_version",
    ["", "   ", "1", "1.0", "v1.0.0", "abc", "1.0.0.0"],
)
def test_recipe_rejects_invalid_schema_version(schema_version: str) -> None:
    """Non-empty semver invariant rejects blank and non-semver schema_version values."""
    raw = _make_valid_recipe(schema_version=schema_version)
    with pytest.raises(ValueError, match=r".+"):
        load_and_validate_recipe(raw)


def test_load_and_validate_recipe_accepts_exact_16_char_brand_name() -> None:
    """Boundary check: brand_name of exact length 16 is allowed."""
    brand = "A" * 16
    recipe = load_and_validate_recipe(_make_valid_recipe(brand_name=brand))
    assert recipe.brand_name == brand


@pytest.mark.parametrize(
    "brand_name",
    ["A" * 17, "Microcap Superlegible"],
)
def test_recipe_rejects_brand_name_over_16(brand_name: str) -> None:
    """Scenario AS-4 / brand invariant: brand_name longer than 16 chars raises ValueError."""
    raw = _make_valid_recipe(brand_name=brand_name)
    with pytest.raises(ValueError, match=r".+"):
        load_and_validate_recipe(raw)


@pytest.mark.parametrize(
    "flag_name",
    ["KF_bold", "prefix_KF", "kf_hinting", "enable_KF_mode"],
)
def test_recipe_rejects_kf_coupled_flags(flag_name: str) -> None:
    """Decoupling invariant: recipe flags must never be coupled to KF filename prefixes."""
    raw = _make_valid_recipe(flags={flag_name: True})
    with pytest.raises(ValueError, match=r".+"):
        load_and_validate_recipe(raw)


@pytest.mark.parametrize(
    ("regular_weight", "bold_weight"),
    [(400, 400), (650, 450), (700, 699)],
)
def test_recipe_rejects_non_monotonic_weights(regular_weight: int, bold_weight: int) -> None:
    """DeviceProfile invariant: regular_weight must be strictly less than bold_weight."""
    raw = _make_valid_recipe(
        device_profiles={
            "bad_weight": {
                "profile_id": "bad_weight",
                "regular_weight": regular_weight,
                "bold_weight": bold_weight,
                "line_gap_percent": 20,
                "output_format": "ttf_static",
                "gasp_policy": "minimal_v1",
                "apply_svtca_y": True,
                "strip_cpsp": True,
                "static_only": True,
            }
        }
    )
    with pytest.raises(ValueError, match=r".+"):
        load_and_validate_recipe(raw)


@pytest.mark.parametrize(
    "output_format",
    ["otf", "woff2", "cpfont_v3", ""],
)
def test_recipe_rejects_invalid_output_format(output_format: str) -> None:
    """DeviceProfile invariant: output_format must be in {ttf_static, ttf_variable, cpfont_v4}."""
    raw = _make_valid_recipe(
        device_profiles={
            "bad_fmt": {
                "profile_id": "bad_fmt",
                "regular_weight": 450,
                "bold_weight": 650,
                "line_gap_percent": 20,
                "output_format": output_format,
                "gasp_policy": "minimal_v1",
                "apply_svtca_y": True,
                "strip_cpsp": True,
                "static_only": True,
            }
        }
    )
    with pytest.raises(ValueError, match=r".+"):
        load_and_validate_recipe(raw)


@pytest.mark.parametrize(
    "gasp_policy",
    ["delete_all", "unknown", "v2", ""],
)
def test_recipe_rejects_invalid_gasp_policy(gasp_policy: str) -> None:
    """DeviceProfile invariant: gasp_policy must be in {minimal_v1, strip_all}."""
    raw = _make_valid_recipe(
        device_profiles={
            "bad_gasp": {
                "profile_id": "bad_gasp",
                "regular_weight": 450,
                "bold_weight": 650,
                "line_gap_percent": 20,
                "output_format": "ttf_static",
                "gasp_policy": gasp_policy,
                "apply_svtca_y": True,
                "strip_cpsp": True,
                "static_only": True,
            }
        }
    )
    with pytest.raises(ValueError, match=r".+"):
        load_and_validate_recipe(raw)


@pytest.mark.parametrize(
    "family_name",
    ["Inkcap", "Inkcap Sans", "Inkcap Serif", "Inkcap Mono", "A" * 16, "café-mono-123456"],
)
def test_family_name_accepts_valid_boundaries(family_name: str) -> None:
    """Scenario AS-4: family names up to 16 characters (including Unicode) are accepted."""
    result = validate_family_name_length(family_name)
    assert result is None


@pytest.mark.parametrize(
    "family_name",
    ["", "   ", "A" * 17, "Microcap Superlegible"],
)
def test_family_name_rejects_over_limit_and_blank(family_name: str) -> None:
    """Scenario AS-4: blank, whitespace-only, and >16 char family names raise ValueError."""
    with pytest.raises(ValueError, match=r".+"):
        validate_family_name_length(family_name)


def test_validate_family_name_length_respects_custom_max_len() -> None:
    """Custom max_len boundary behaves identically for exact limit vs limit + 1."""
    assert validate_family_name_length("ABCDEF", max_len=6) is None
    with pytest.raises(ValueError, match=r".+"):
        validate_family_name_length("ABCDEFG", max_len=6)


def test_read_recipe_loads_unicode_spaced_path(tmp_path: Path) -> None:
    """Wiring seam #1 (config_io -> recipe_schema): loads YAML from Windows-safe Unicode path."""
    recipe_path = tmp_path / "My Recipes (2026)" / "café.yaml"
    _write_yaml(recipe_path, _make_valid_recipe())

    recipe = read_recipe_file(recipe_path)

    assert isinstance(recipe, BuildRecipe)
    assert recipe.schema_version == "1.0.0"
    assert recipe.brand_name == "Inkcap"
    assert "xteink_vector" in recipe.device_profiles


def test_read_recipe_file_missing_path_raises(tmp_path: Path) -> None:
    """Negative IO test: missing recipe file raises FileNotFoundError."""
    missing = tmp_path / "My Recipes (2026)" / "does_not_exist.yaml"
    with pytest.raises(FileNotFoundError, match=r".+"):
        read_recipe_file(missing)


def test_read_recipe_file_malformed_yaml_raises(tmp_path: Path) -> None:
    """Negative IO test: malformed YAML raises ValueError or yaml.YAMLError."""
    bad_yaml = tmp_path / "broken.yaml"
    bad_yaml.write_text("schema_version: [unclosed\nbrand_name: : :\n", encoding="utf-8")
    with pytest.raises((ValueError, yaml.YAMLError), match=r".+"):
        read_recipe_file(bad_yaml)


def test_read_recipe_propagates_validation_errors(tmp_path: Path) -> None:
    """Wiring seam #1: config_io rejects schema-invalid YAML via recipe_schema validation."""
    invalid_path = tmp_path / "invalid_brand.yaml"
    _write_yaml(invalid_path, _make_valid_recipe(brand_name="A" * 17))
    with pytest.raises(ValueError, match=r".+"):
        read_recipe_file(invalid_path)


def test_write_json_report_roundtrips_and_idempotent(tmp_path: Path) -> None:
    """Deterministic JSON serialization: parent dirs, sorted keys, UTF-8, idempotent."""
    report_path = tmp_path / "Out Dir (2026)" / "nested" / "café_report.json"
    payload = {
        "zeta": 3,
        "alpha": "café",
        "middle": {"b": True, "a": 1},
    }

    first_returned = write_json_report(report_path, payload)
    first_bytes = report_path.read_bytes()
    first_text = first_bytes.decode("utf-8")

    assert first_returned == report_path
    assert report_path.exists()
    assert json.loads(first_text) == payload
    assert first_text.index('"alpha"') < first_text.index('"middle"') < first_text.index('"zeta"')

    second_returned = write_json_report(report_path, payload)
    second_bytes = report_path.read_bytes()

    assert second_returned == report_path
    assert second_bytes == first_bytes


def test_cli_recipe_validate_accepts_valid_recipe(tmp_path: Path) -> None:
    """Wiring seam #2 (cli_main -> config_io): valid recipe returns exit code 0."""
    recipe_path = tmp_path / "My Recipes (2026)" / "café.yaml"
    _write_yaml(recipe_path, _make_valid_recipe())

    exit_code = main(["recipe-validate", "--recipe", str(recipe_path)])

    assert exit_code == 0


def test_cli_rejects_bad_input(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """State transition Loading -> Error: invalid/missing recipe returns non-zero + diagnostic."""
    invalid_path = tmp_path / "invalid.yaml"
    _write_yaml(invalid_path, _make_valid_recipe(brand_name="A" * 17))

    invalid_code = main(["recipe-validate", "--recipe", str(invalid_path)])
    invalid_io = capsys.readouterr()

    assert invalid_code != 0
    assert (invalid_io.err + invalid_io.out).strip() != ""

    missing_path = tmp_path / "missing.yaml"
    missing_code = main(["recipe-validate", "--recipe", str(missing_path)])
    missing_io = capsys.readouterr()

    assert missing_code != 0
    assert (missing_io.err + missing_io.out).strip() != ""


def test_cli_error_then_retry_with_fixed_recipe(tmp_path: Path) -> None:
    """State machine: Empty -> Loading -> Error -> retry_with_fixed_recipe -> Loading -> Active."""
    recipe_path = tmp_path / "retry_recipe.yaml"
    _write_yaml(recipe_path, _make_valid_recipe(schema_version="not-semver"))

    failed_code = main(["recipe-validate", "--recipe", str(recipe_path)])
    assert failed_code != 0

    _write_yaml(recipe_path, _make_valid_recipe())
    ok_code = main(["recipe-validate", "--recipe", str(recipe_path)])
    assert ok_code == 0


def test_cli_subprocess_default_recipe_validate() -> None:
    """End-to-end CLI entrypoint: python -m inkcap recipe-validate --recipe recipes/default.yaml."""
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "inkcap",
            "recipe-validate",
            "--recipe",
            "recipes/default.yaml",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )

    recipe = inkcap.config_io.read_recipe_file(REPO_ROOT / "recipes" / "default.yaml")
    assert completed.returncode == 0
    assert recipe.brand_name in (completed.stdout + completed.stderr)
    assert len(recipe.device_profiles) >= 1
