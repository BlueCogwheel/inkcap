"""YAML recipe loading and deterministic JSON report serialization."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from inkcap.recipe import BuildRecipe, load_and_validate_recipe


def read_recipe_file(path: Path) -> BuildRecipe:
    """Read a YAML recipe file from disk and return a validated BuildRecipe."""
    recipe_path = Path(path)
    text = recipe_path.read_text(encoding="utf-8")
    raw = yaml.safe_load(text)
    if not isinstance(raw, dict):
        raise ValueError(
            f"Recipe file {recipe_path} must contain a top-level YAML mapping"
        )
    return load_and_validate_recipe(raw)


def write_json_report(path: Path, payload: dict[str, Any]) -> Path:
    """Write a deterministic UTF-8 JSON report to path and return the path."""
    report_path = Path(path)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    report_path.write_text(serialized, encoding="utf-8")
    return report_path
