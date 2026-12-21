"""Opt-in en_PP-OCRv5_mobile_rec ONNX CTC confusable margin probe."""

from __future__ import annotations

import importlib
import math
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

MODEL_NAME = "en_PP-OCRv5_mobile_rec"
NUM_CLASSES = 438
INPUT_HEIGHT = 48
MIN_TARGET_WIDTH = 320
MAX_TARGET_WIDTH = 3200
DEFAULT_EPS = 1e-30
DEFAULT_CONFUSABLE_STRIPS: tuple[str, ...] = ("Il1O0", "rn/m", "cl/d", "bdpq", "fi/fl/ff")


def _to_bgr_uint8(image_bgr: object) -> np.ndarray:
    """Coerce an image-like object to an HxWx3 uint8 BGR numpy array."""
    if isinstance(image_bgr, Image.Image):
        rgb = np.asarray(image_bgr.convert("RGB"), dtype=np.uint8)
        return np.ascontiguousarray(rgb[:, :, ::-1])
    arr = np.asarray(image_bgr)
    if arr.ndim == 2:
        arr = np.stack([arr, arr, arr], axis=-1)
    if arr.ndim != 3 or arr.shape[2] < 3:
        raise ValueError(f"Expected HxWx3 BGR strip image, got shape {arr.shape}")
    if arr.shape[2] > 3:
        arr = arr[:, :, :3]
    if arr.dtype != np.uint8:
        arr = np.clip(arr, 0, 255).astype(np.uint8)
    return arr


def preprocess_ctc_strip(image_bgr: object, target_width: int = MIN_TARGET_WIDTH) -> np.ndarray:
    """Preprocess a BGR strip image to H=48 NCHW float32 tensor with mid-gray 0.0 right pad.

    Normalization: x_norm = x / 127.5 - 1.0 (white 255 -> +1.0, black 0 -> -1.0).
    Right padding: strictly 0.0 in normalized space (127.5 uint8 mid-gray).
    """
    if target_width < MIN_TARGET_WIDTH or target_width > MAX_TARGET_WIDTH:
        raise ValueError(
            f"target_width must be within [{MIN_TARGET_WIDTH}, {MAX_TARGET_WIDTH}], "
            f"got {target_width}"
        )
    bgr = _to_bgr_uint8(image_bgr)
    height, width = bgr.shape[:2]
    if height <= 0 or width <= 0:
        raise ValueError(f"Strip image must have positive dimensions, got {bgr.shape[:2]}")

    w_resized = min(target_width, max(1, math.ceil(INPUT_HEIGHT * (width / height))))
    if (height, width) != (INPUT_HEIGHT, w_resized):
        pil_img = Image.fromarray(bgr, mode="RGB")
        resized = pil_img.resize((w_resized, INPUT_HEIGHT), Image.Resampling.BILINEAR)
        bgr_resized = np.asarray(resized, dtype=np.float32)
    else:
        bgr_resized = bgr.astype(np.float32)

    norm = bgr_resized / 127.5 - 1.0
    chw = np.transpose(norm, (2, 0, 1))
    canvas = np.zeros((1, 3, INPUT_HEIGHT, target_width), dtype=np.float32)
    canvas[0, :, :, :w_resized] = chw
    return canvas


def compute_ctc_logit_margins(
    probs: object,
    eps: float = DEFAULT_EPS,
) -> dict[str, Any]:
    """Compute greedy CTC decode and per-step logit margins from post-softmax probabilities.

    Emits both:
    - delta_z_t: ln(p_(1),t) - ln(p_(2),t) over all classes
    - delta_z_char_t: ln(p_(1),t) - ln(p_(2,non_blank),t) excluding blank index 0
    """
    if eps <= 0.0 or not math.isfinite(eps):
        raise ValueError(f"eps must be a positive finite float, got {eps}")
    arr = np.asarray(probs, dtype=np.float64)
    if arr.ndim == 3 and arr.shape[0] == 1:
        arr = arr[0]
    if arr.ndim != 2 or arr.shape[0] == 0 or arr.shape[1] < 2:
        raise ValueError(f"Expected (T, C>=2) probability matrix, got shape {arr.shape}")

    p_safe = np.clip(arr, eps, 1.0)
    logp = np.log(p_safe)
    k_star = np.argmax(p_safe, axis=1)

    decoded_indices: list[int] = []
    frame_margins: list[dict[str, Any]] = []
    prev_cls = 0

    for t in range(arr.shape[0]):
        cls_id = int(k_star[t])
        if cls_id != prev_cls and cls_id != 0:
            top1_logp = float(logp[t, cls_id])
            row_logp = logp[t].copy()
            row_logp[cls_id] = -math.inf
            top2_logp = float(np.max(row_logp))
            delta_z_t = top1_logp - top2_logp

            if arr.shape[1] > 2:
                row_nb_logp = row_logp.copy()
                row_nb_logp[0] = -math.inf
                top2_nb_logp = float(np.max(row_nb_logp))
                delta_z_char_t = top1_logp - top2_nb_logp
            else:
                delta_z_char_t = delta_z_t

            decoded_indices.append(cls_id)
            frame_margins.append(
                {
                    "frame": int(t),
                    "class_id": cls_id,
                    "prob": float(p_safe[t, cls_id]),
                    "delta_z_t": float(delta_z_t),
                    "delta_z_char_t": float(delta_z_char_t),
                }
            )
        prev_cls = cls_id

    min_logit_margin = (
        min(item["delta_z_t"] for item in frame_margins) if frame_margins else None
    )
    min_char_margin = (
        min(item["delta_z_char_t"] for item in frame_margins) if frame_margins else None
    )
    return {
        "decoded_indices": decoded_indices,
        "frame_margins": frame_margins,
        "min_logit_margin": min_logit_margin,
        "min_char_logit_margin": min_char_margin,
        "timestep_count": int(arr.shape[0]),
        "class_count": int(arr.shape[1]),
        "eps": float(eps),
    }


def _load_v5_vocab(dict_path: Path | None) -> list[str]:
    if dict_path is None or not Path(dict_path).is_file():
        return []
    lines = Path(dict_path).read_text(encoding="utf-8").splitlines()
    return ["blank", *lines, " "]


def _decode_text(indices: list[int], vocab: list[str]) -> str:
    if not vocab:
        return ""
    return "".join(vocab[idx] for idx in indices if 0 < idx < len(vocab))


def _load_bgr_from_path(image_path: Path) -> np.ndarray:
    with Image.open(image_path) as img:
        return _to_bgr_uint8(img)


def _compute_batch_target_width(images: list[np.ndarray]) -> int:
    if not images:
        return MIN_TARGET_WIDTH
    max_ratio = max(img.shape[1] / max(1, img.shape[0]) for img in images)
    width = int(INPUT_HEIGHT * max(MIN_TARGET_WIDTH / INPUT_HEIGHT, max_ratio))
    return max(MIN_TARGET_WIDTH, min(MAX_TARGET_WIDTH, width))


def run_ctc_margin_probe(
    strip_images: list[tuple[str, Path]],
    model_path: Path | None,
    dict_path: Path | None = None,
) -> dict[str, Any]:
    """Run local onnxruntime en_PP-OCRv5_mobile_rec CTC margin stress-test on strips.

    Returns ``{"status": "unavailable_missing_model", "model_name": "en_PP-OCRv5_mobile_rec"}``
    gracefully when ``model_path`` is ``None``, missing on disk, or onnxruntime is unavailable.
    """
    if model_path is None or not Path(model_path).is_file():
        return {
            "status": "unavailable_missing_model",
            "model_name": MODEL_NAME,
            "provider": "onnxruntime",
            "num_classes": NUM_CLASSES,
            "strip_results": [],
            "min_logit_margin": None,
        }

    try:
        ort = importlib.import_module("onnxruntime")
    except ImportError:
        return {
            "status": "unavailable_missing_model",
            "model_name": MODEL_NAME,
            "provider": "onnxruntime",
            "reason": "onnxruntime package not installed",
            "num_classes": NUM_CLASSES,
            "strip_results": [],
            "min_logit_margin": None,
        }

    session = ort.InferenceSession(
        str(Path(model_path)),
        providers=["CPUExecutionProvider"],
    )
    input_name = session.get_inputs()[0].name
    vocab = _load_v5_vocab(dict_path)
    if dict_path is not None and len(vocab) != NUM_CLASSES:
        raise ValueError(
            f"Expected {NUM_CLASSES} vocab classes (436 dict lines + blank + space) "
            f"from {dict_path}, got {len(vocab)}"
        )

    loaded_strips: list[tuple[str, Path, np.ndarray]] = []
    for label, path in strip_images:
        bgr = _load_bgr_from_path(Path(path))
        loaded_strips.append((label, Path(path), bgr))

    target_width = _compute_batch_target_width([item[2] for item in loaded_strips])
    strip_results: list[dict[str, Any]] = []
    all_min_margins: list[float] = []

    for label, path, bgr in loaded_strips:
        tensor = preprocess_ctc_strip(bgr, target_width=target_width)
        outputs = session.run(None, {input_name: tensor})
        probs = np.asarray(outputs[0], dtype=np.float64)
        if probs.ndim < 2 or probs.shape[-1] != NUM_CLASSES:
            raise ValueError(
                f"Expected ONNX output class axis {NUM_CLASSES} for {MODEL_NAME}, "
                f"got shape {probs.shape}"
            )
        margins = compute_ctc_logit_margins(probs, eps=DEFAULT_EPS)
        min_margin = margins["min_logit_margin"]
        if min_margin is not None:
            all_min_margins.append(float(min_margin))
        strip_results.append(
            {
                "label": label,
                "path": str(path),
                "decoded_text": _decode_text(margins["decoded_indices"], vocab),
                "decoded_indices": margins["decoded_indices"],
                "min_logit_margin": min_margin,
                "min_char_logit_margin": margins["min_char_logit_margin"],
                "frame_margins": margins["frame_margins"],
                "timestep_count": margins["timestep_count"],
                "class_count": margins["class_count"],
            }
        )

    return {
        "status": "ok",
        "model_name": MODEL_NAME,
        "provider": "onnxruntime:CPUExecutionProvider",
        "num_classes": NUM_CLASSES,
        "target_width": target_width,
        "strip_results": strip_results,
        "min_logit_margin": min(all_min_margins) if all_min_margins else None,
    }
