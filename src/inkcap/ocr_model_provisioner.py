"""Deterministic provisioning and SHA-256 verification for en_PP-OCRv5_mobile_rec."""

from __future__ import annotations

import hashlib
import json
import urllib.request
from pathlib import Path
from typing import Any

import yaml

MODEL_NAME = "en_PP-OCRv5_mobile_rec"
MODEL_FILENAME = "en_PP-OCRv5_mobile_rec.onnx"
DICT_FILENAME = "en_dict_v5.txt"
YML_FILENAME = "inference.yml"
MANIFEST_FILENAME = "manifest.json"
EXPECTED_DICT_LINES = 436
EXPECTED_NUM_CLASSES = 438

PINNED_MODEL_SHA256 = "b5f833dfc5d0eb71da397b4efa06ebeee9b431b690a47d6af40d77d8eabc557f"
PINNED_DICT_SHA256 = "8459e5659185f87d62195cb495f2677493bade134182bfb8c54bf21757b28cdf"

OFFICIAL_MODEL_URL = (
    "https://huggingface.co/PaddlePaddle/en_PP-OCRv5_mobile_rec_onnx/resolve/main/inference.onnx"
)
OFFICIAL_YML_URL = (
    "https://huggingface.co/PaddlePaddle/en_PP-OCRv5_mobile_rec_onnx/resolve/main/inference.yml"
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().lower()


def _is_hex64(value: Any) -> bool:
    if not isinstance(value, str) or len(value) != 64:
        return False
    return all(ch in "0123456789abcdef" for ch in value)


def _model_dir_from_cache(cache_dir: Path) -> Path:
    root = Path(cache_dir)
    if root.name == MODEL_NAME:
        return root
    return root / MODEL_NAME


def _count_dict_lines(dict_path: Path) -> int:
    return len(dict_path.read_text(encoding="utf-8").splitlines())


def _verify_model_dir(model_dir: Path) -> dict[str, Any]:
    """Strictly verify cached model, dict line count (436), and SHA-256 hashes."""
    model_path = model_dir / MODEL_FILENAME
    dict_path = model_dir / DICT_FILENAME
    manifest_path = model_dir / MANIFEST_FILENAME

    if not model_path.is_file() or not dict_path.is_file():
        raise FileNotFoundError(
            f"Missing OCR model assets under {model_dir} "
            f"(expected {MODEL_FILENAME} and {DICT_FILENAME})"
        )

    line_count = _count_dict_lines(dict_path)
    if line_count != EXPECTED_DICT_LINES:
        raise ValueError(
            f"Expected {EXPECTED_DICT_LINES} dictionary lines "
            f"({EXPECTED_NUM_CLASSES} CTC classes) in {dict_path}, got {line_count}"
        )

    actual_model_sha = _sha256_file(model_path)
    actual_dict_sha = _sha256_file(dict_path)

    if manifest_path.is_file():
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        if raw.get("model_name") != MODEL_NAME:
            raise ValueError(f"Manifest model_name mismatch: {raw.get('model_name')!r}")
        if raw.get("num_classes") != EXPECTED_NUM_CLASSES:
            raise ValueError(f"Manifest num_classes mismatch: {raw.get('num_classes')!r}")
        if not raw.get("verified", False):
            raise ValueError("Manifest marked verified=False")
        expected_model_sha = raw.get("model_sha256")
        expected_dict_sha = raw.get("dict_sha256")
        if not _is_hex64(expected_model_sha) or expected_model_sha != actual_model_sha:
            raise ValueError("OCR model SHA-256 mismatch against manifest.json")
        if not _is_hex64(expected_dict_sha) or expected_dict_sha != actual_dict_sha:
            raise ValueError("OCR dict SHA-256 mismatch against manifest.json")
    else:
        if actual_model_sha != PINNED_MODEL_SHA256:
            raise ValueError(
                f"OCR model SHA-256 mismatch: expected {PINNED_MODEL_SHA256}, "
                f"got {actual_model_sha}"
            )
        if actual_dict_sha != PINNED_DICT_SHA256:
            raise ValueError(
                f"OCR dict SHA-256 mismatch: expected {PINNED_DICT_SHA256}, "
                f"got {actual_dict_sha}"
            )

    return {
        "model_name": MODEL_NAME,
        "model_path": str(model_path),
        "model_sha256": actual_model_sha,
        "dict_path": str(dict_path),
        "dict_sha256": actual_dict_sha,
        "num_classes": EXPECTED_NUM_CLASSES,
        "verified": True,
    }


def resolve_cached_ocr_assets(cache_dir: Path) -> tuple[Path | None, Path | None]:
    """Return verified (model_path, dict_path) from cache_dir, else (None, None)."""
    model_dir = _model_dir_from_cache(Path(cache_dir))
    if not model_dir.is_dir():
        return (None, None)
    try:
        manifest = _verify_model_dir(model_dir)
    except (FileNotFoundError, ValueError, OSError, json.JSONDecodeError):
        return (None, None)
    return (Path(manifest["model_path"]), Path(manifest["dict_path"]))


def provision_ocr_model_and_dict(
    cache_dir: Path,
    verify_only: bool = False,
) -> dict[str, Any]:
    """Provision and SHA-256 verify en_PP-OCRv5_mobile_rec ONNX model and CTC dict."""
    model_dir = _model_dir_from_cache(Path(cache_dir))
    if verify_only:
        manifest = _verify_model_dir(model_dir)
        manifest_path = model_dir / MANIFEST_FILENAME
        if not manifest_path.is_file():
            manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        return manifest

    model_dir.mkdir(parents=True, exist_ok=True)
    model_path = model_dir / MODEL_FILENAME
    dict_path = model_dir / DICT_FILENAME
    yml_path = model_dir / YML_FILENAME

    if not model_path.is_file():
        urllib.request.urlretrieve(OFFICIAL_MODEL_URL, model_path)  # noqa: S310
    if not dict_path.is_file():
        if not yml_path.is_file():
            urllib.request.urlretrieve(OFFICIAL_YML_URL, yml_path)  # noqa: S310
        meta = yaml.safe_load(yml_path.read_text(encoding="utf-8"))
        chars = meta.get("PostProcess", {}).get("character_dict", [])
        if len(chars) != EXPECTED_DICT_LINES:
            raise ValueError(
                f"Official {YML_FILENAME} yielded {len(chars)} chars, "
                f"expected {EXPECTED_DICT_LINES}"
            )
        dict_path.write_text("\n".join(str(ch) for ch in chars) + "\n", encoding="utf-8")

    manifest = _verify_model_dir(model_dir)
    (model_dir / MANIFEST_FILENAME).write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    return manifest
