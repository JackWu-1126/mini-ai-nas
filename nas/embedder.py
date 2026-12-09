"""Embedder interface, a torch-free FakeEmbedder for tests, and the real ClipEmbedder.

torch / transformers are imported only inside ClipEmbedder.load().
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Protocol

import numpy as np
from PIL import Image

log = logging.getLogger("nas.embedder")

MODEL_REPO = "OFA-Sys/chinese-clip-vit-base-patch16"
MODEL_REVISION = "36e679e65c2a2fead755ae21162091293ad37834"


class Embedder(Protocol):
    model_id: str
    dim: int
    device: str

    def embed_images(self, images: list[Image.Image]) -> np.ndarray: ...

    def embed_text(self, text: str) -> np.ndarray: ...


def choose_device(setting: str, cuda_available: bool) -> str:
    if setting == "auto":
        return "cuda" if cuda_available else "cpu"
    if setting == "cpu":
        return "cpu"
    if setting == "cuda":
        return "cuda"  # forced; a failure falls back to CPU at load / first inference
    raise ValueError(f"未知的 NAS_DEVICE：{setting!r}")


def l2_normalize(arr) -> np.ndarray:
    arr = np.asarray(arr, dtype=np.float32)
    norm = np.linalg.norm(arr, axis=-1, keepdims=True)
    return arr / np.where(norm == 0, 1.0, norm)


def features_to_numpy(out) -> np.ndarray:
    """transformers 5.x returns BaseModelOutputWithPooling (vector in .pooler_output);
    older versions return the tensor itself."""
    feats = getattr(out, "pooler_output", out)
    if hasattr(feats, "detach"):
        feats = feats.detach().cpu().float().numpy()
    return l2_normalize(feats)


class FakeEmbedder:
    """3-dim embedder: image = normalized mean RGB, text = lookup of 紅/綠/藍."""

    dim = 3
    _TEXT = (("紅", (1.0, 0.0, 0.0)), ("綠", (0.0, 1.0, 0.0)), ("藍", (0.0, 0.0, 1.0)))
    _DEFAULT = (1.0, 1.0, 1.0)

    def __init__(self, model_id: str = "fake-rgb", permute=None, delay: float = 0.0, device: str = "cpu"):
        self.model_id = model_id
        self.device = device
        self.permute = None if permute is None else list(permute)
        self.delay = delay
        self.images_embedded = 0
        self.text_calls = 0
        self.max_concurrent = 0
        self._active = 0
        self._lock = threading.Lock()
        self._counter_lock = threading.Lock()

    def _enter(self):
        with self._counter_lock:
            self._active += 1
            self.max_concurrent = max(self.max_concurrent, self._active)
        if self.delay:
            time.sleep(self.delay)

    def _exit(self):
        with self._counter_lock:
            self._active -= 1

    def _finish(self, vec) -> np.ndarray:
        vec = np.asarray(vec, dtype=np.float32)
        if self.permute is not None:
            vec = vec[self.permute]
        return l2_normalize(vec)

    def embed_images(self, images):
        with self._lock:
            self._enter()
            try:
                self.images_embedded += len(images)
                rows = []
                for img in images:
                    mean = np.asarray(img.convert("RGB"), dtype=np.float32).reshape(-1, 3).mean(axis=0)
                    rows.append(self._finish(mean if mean.any() else self._DEFAULT))
                return np.stack(rows) if rows else np.zeros((0, self.dim), dtype=np.float32)
            finally:
                self._exit()

    def embed_text(self, text: str):
        with self._lock:
            self._enter()
            try:
                self.text_calls += 1
                for key, vec in self._TEXT:
                    if key in text:
                        return self._finish(vec)
                return self._finish(self._DEFAULT)
            finally:
                self._exit()


class ClipEmbedder:
    dim = 512

    def __init__(self, model_dir, device_setting: str = "auto", repo: str = MODEL_REPO, revision: str = MODEL_REVISION):
        self.model_id = f"{repo}@{revision}"
        self.device = "cpu"
        self._model_dir = str(model_dir)
        self._setting = device_setting
        self._lock = threading.Lock()
        self._model = None
        self._processor = None
        self._torch = None

    def load(self) -> None:
        """Slow; run in a background thread. Raises if even CPU loading fails."""
        import torch
        from transformers import ChineseCLIPModel, ChineseCLIPProcessor

        self._torch = torch
        self._processor = ChineseCLIPProcessor.from_pretrained(self._model_dir)
        model = ChineseCLIPModel.from_pretrained(self._model_dir).eval()
        device = choose_device(self._setting, torch.cuda.is_available())
        if device == "cuda":
            try:
                model.to("cuda")
            except Exception as exc:
                log.warning("GPU 載入失敗，改用 CPU：%s", exc)
                device = "cpu"
                model.to("cpu")
        self._model = model
        self.device = device
        if device == "cuda":
            log.info("inference device: cuda (%s)", torch.cuda.get_device_name(0))
        else:
            log.info("inference device: cpu")

    def _run(self, fn):
        try:
            return fn()
        except Exception as exc:
            if self.device != "cuda":
                raise
            log.warning("GPU 推論失敗，改用 CPU 重試：%s", exc)
            self._model.to("cpu")
            self.device = "cpu"
            try:
                self._torch.cuda.empty_cache()
            except Exception:
                pass
            log.info("inference device: cpu")
            return fn()

    def _to_device(self, inputs):
        return {k: v.to(self.device) for k, v in inputs.items()}

    def embed_images(self, images):
        with self._lock:
            def fn():
                inputs = self._to_device(self._processor(images=images, return_tensors="pt"))
                with self._torch.inference_mode():
                    return features_to_numpy(self._model.get_image_features(**inputs))
            return self._run(fn)

    def embed_text(self, text: str):
        with self._lock:
            def fn():
                inputs = self._to_device(
                    self._processor(text=[text], padding=True, truncation=True, max_length=52, return_tensors="pt")
                )
                with self._torch.inference_mode():
                    return features_to_numpy(self._model.get_text_features(**inputs))[0]
            return self._run(fn)
