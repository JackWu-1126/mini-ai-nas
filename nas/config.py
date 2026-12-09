"""Settings read from environment variables (see the design's 設定項 table)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

DEVICE_CHOICES = ("auto", "cpu", "cuda")


@dataclass(frozen=True)
class Settings:
    photo_dir: Path
    port: int
    device: str
    data_dir: Path
    credits_file: Path
    model_dir: Path
    low_score_threshold: float
    max_file_mb: int
    max_pixels: int
    poll_seconds: float

    @property
    def db_path(self) -> Path:
        return self.data_dir / "index.sqlite3"

    @property
    def thumbs_dir(self) -> Path:
        return self.data_dir / "thumbs"

    @property
    def max_file_bytes(self) -> int:
        return self.max_file_mb * 1024 * 1024

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, home: Path | None = None) -> "Settings":
        env = os.environ if env is None else env
        home = Path.home() if home is None else Path(home)

        def get(name: str) -> str | None:
            value = env.get(name)
            if value is None or value.strip() == "":
                return None
            return value.strip()

        def path(name: str, default: Path) -> Path:
            value = get(name)
            if value is None:
                return default
            if value == "~" or value.startswith("~/"):
                return home / value[2:]
            return Path(value)

        def number(name: str, default, kind, minimum):
            value = get(name)
            if value is None:
                return default
            try:
                parsed = kind(value)
            except ValueError:
                raise ValueError(f"{name} 不是有效的數字：{value!r}") from None
            if parsed < minimum:
                raise ValueError(f"{name} 不可小於 {minimum}：{value!r}")
            return parsed

        data_dir = path("NAS_DATA_DIR", home / ".local/share/mini-ai-nas")
        device = (get("NAS_DEVICE") or "auto").lower()
        if device not in DEVICE_CHOICES:
            raise ValueError(f"NAS_DEVICE 必須是 {'／'.join(DEVICE_CHOICES)}：{device!r}")
        port = number("NAS_PORT", 18650, int, 1)
        if port > 65535:
            raise ValueError(f"NAS_PORT 超出範圍：{port}")
        return cls(
            photo_dir=path("NAS_PHOTO_DIR", home / "nas/photos"),
            port=port,
            device=device,
            data_dir=data_dir,
            credits_file=path("NAS_CREDITS_FILE", home / "nas/credits.csv"),
            model_dir=path("NAS_MODEL_DIR", data_dir / "models/chinese-clip-vit-base-patch16"),
            low_score_threshold=number("NAS_LOW_SCORE_THRESHOLD", 0.40, float, 0.0),
            max_file_mb=number("NAS_MAX_FILE_MB", 50, int, 1),
            max_pixels=number("NAS_MAX_PIXELS", 50_000_000, int, 1),
            poll_seconds=number("NAS_POLL_SECONDS", 1.0, float, 0.01),
        )
