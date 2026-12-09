"""Filename filtering, safe image decoding and thumbnails."""

from __future__ import annotations

import io
import warnings
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps

SUPPORTED_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")
ALLOWED_FORMATS = ("JPEG", "PNG", "WEBP")
THUMB_SIZE = 320
ZONE_MARKER = ":Zone.Identifier"


class ImageRejected(Exception):
    """The file is not a usable photo; str(exc) is the reason for the log."""


def is_hidden(name: str) -> bool:
    return name.startswith(".")


def is_zone_identifier(name: str) -> bool:
    return ZONE_MARKER in name


def has_supported_extension(name: str) -> bool:
    return name.lower().endswith(SUPPORTED_EXTENSIONS)


@dataclass
class LoadedImage:
    image: Image.Image  # RGB, EXIF-rotated
    format: str
    width: int
    height: int


def load_image(path, max_pixels: int) -> LoadedImage:
    """Validate by real content (not extension), enforce the pixel limit before decoding."""
    Image.MAX_IMAGE_PIXELS = max_pixels
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            with Image.open(path) as img:
                fmt = img.format
                if fmt not in ALLOWED_FORMATS:
                    raise ImageRejected(f"不支援的圖片格式：{fmt}")
                width, height = img.size
                if width * height > max_pixels:
                    raise ImageRejected(f"像素 {width}x{height} 超過上限 {max_pixels}")
                img.load()
                rgb = ImageOps.exif_transpose(img).convert("RGB")
    except ImageRejected:
        raise
    except Image.DecompressionBombError:
        raise ImageRejected(f"像素超過上限 {max_pixels}") from None
    except Exception as exc:
        raise ImageRejected(f"無法解碼為圖片（{type(exc).__name__}）") from exc
    return LoadedImage(rgb, fmt, rgb.width, rgb.height)


def make_thumbnail(image: Image.Image, size: int = THUMB_SIZE) -> bytes:
    thumb = image.copy()
    thumb.thumbnail((size, size))
    buf = io.BytesIO()
    thumb.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def thumb_path(thumbs_dir: Path, sha256: str) -> Path:
    return Path(thumbs_dir) / sha256[:2] / f"{sha256}.jpg"
