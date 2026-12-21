"""Regression tests for en_PP-OCRv5_mobile_rec 438-class guards in ocr_margin_probe."""

from __future__ import annotations

import importlib
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from inkcap.ocr_margin_probe import NUM_CLASSES, run_ctc_margin_probe


class _FakeSession:
    def __init__(self, num_classes: int) -> None:
        self._num_classes = num_classes

    def get_inputs(self) -> list[SimpleNamespace]:
        return [SimpleNamespace(name="x")]

    def run(self, _outputs: object, _feed: dict[str, object]) -> list[np.ndarray]:
        probs = np.full((1, 8, self._num_classes), 1e-6, dtype=np.float32)
        probs[0, :, 0] = 0.90
        probs[0, 2, 1] = 0.80
        return [probs]


def _patch_fake_ort(monkeypatch: pytest.MonkeyPatch, num_classes: int) -> None:
    real_import = importlib.import_module

    def fake_import(name: str, package: str | None = None):
        if name == "onnxruntime":
            return SimpleNamespace(
                InferenceSession=lambda *_args, **_kwargs: _FakeSession(num_classes)
            )
        return real_import(name, package)

    monkeypatch.setattr(importlib, "import_module", fake_import)


def _write_dummy_inputs(tmp_path: Path, dict_lines: int) -> tuple[Path, Path, Path]:
    model_path = tmp_path / "en_PP-OCRv5_mobile_rec.onnx"
    model_path.write_bytes(b"fake-onnx")
    strip_path = tmp_path / "strip.png"
    Image.new("RGB", (80, 48), color=(255, 255, 255)).save(strip_path)
    dict_path = tmp_path / "en_dict.txt"
    dict_path.write_text("\n".join(f"c{i}" for i in range(dict_lines)) + "\n", encoding="utf-8")
    return model_path, strip_path, dict_path


def test_run_ctc_margin_probe_rejects_wrong_vocab_length(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_path, strip_path, dict_path = _write_dummy_inputs(tmp_path, dict_lines=10)
    _patch_fake_ort(monkeypatch, NUM_CLASSES)

    with pytest.raises(ValueError, match="438"):
        run_ctc_margin_probe(
            [("Il1O0", strip_path)],
            model_path=model_path,
            dict_path=dict_path,
        )


def test_run_ctc_margin_probe_rejects_wrong_onnx_class_axis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_path, strip_path, dict_path = _write_dummy_inputs(
        tmp_path, dict_lines=NUM_CLASSES - 2
    )
    _patch_fake_ort(monkeypatch, 97)

    with pytest.raises(ValueError, match="438"):
        run_ctc_margin_probe(
            [("Il1O0", strip_path)],
            model_path=model_path,
            dict_path=dict_path,
        )


def test_run_ctc_margin_probe_accepts_exact_438_vocab_and_class_axis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_path, strip_path, dict_path = _write_dummy_inputs(
        tmp_path, dict_lines=NUM_CLASSES - 2
    )
    _patch_fake_ort(monkeypatch, NUM_CLASSES)

    report = run_ctc_margin_probe(
        [("Il1O0", strip_path)],
        model_path=model_path,
        dict_path=dict_path,
    )
    assert report["status"] == "ok"
    assert report["num_classes"] == NUM_CLASSES
    assert len(report["strip_results"]) == 1
    assert report["strip_results"][0]["class_count"] == NUM_CLASSES
