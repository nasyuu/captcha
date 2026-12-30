"""图片格式校验与解码模块。"""

from io import BytesIO

import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

SUPPORTED_MEDIA_TYPES: tuple[str, ...] = (
    "application/octet-stream",
    "image/png",
    "image/jpeg",
    "image/webp",
    "image/bmp",
    "image/gif",
)
SUPPORTED_FORMATS: tuple[str, ...] = ("PNG", "JPEG", "WEBP", "BMP", "GIF")
MAX_IMAGE_SIDE = 4096


class ImageError(Exception):
    """图片校验或解码失败异常。"""

    def __init__(self, code: int, message: str, status_code: int) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def validate_media_type(content_type: str | None) -> None:
    """校验 HTTP Content-Type 声明是否属于支持的媒体类型。"""
    if not content_type:
        return
    mime = content_type.split(";", 1)[0].strip().lower()
    if not mime or mime in SUPPORTED_MEDIA_TYPES:
        return
    raise ImageError(code=1002, message="Unsupported media type", status_code=415)


def decode_image(
    data: bytes | bytearray,
    *,
    max_bytes: int,
    max_pixels: int,
) -> np.ndarray:
    """按实际文件内容校验并解码为 RGB uint8 NumPy 数组。"""
    if not data:
        raise ImageError(code=1001, message="Request body is empty", status_code=400)
    if len(data) > max_bytes:
        raise ImageError(code=1003, message="Image exceeds the size limit", status_code=413)

    try:
        with Image.open(BytesIO(data)) as image:
            fmt = (image.format or "").upper()
            if fmt not in SUPPORTED_FORMATS:
                raise ImageError(code=1002, message="Unsupported image format", status_code=415)
            if fmt == "GIF" and (
                getattr(image, "is_animated", False) or getattr(image, "n_frames", 1) > 1
            ):
                raise ImageError(
                    code=1002,
                    message="Animated GIF images are not supported",
                    status_code=415,
                )
            width, height = image.size
            if width * height > max_pixels or max(width, height) > MAX_IMAGE_SIDE:
                raise ImageError(
                    code=1004,
                    message="Image exceeds the pixel limit",
                    status_code=413,
                )
            image.load()
            rgb = ImageOps.exif_transpose(image).convert("RGB")
            return np.asarray(rgb, dtype=np.uint8)
    except ImageError:
        raise
    except Image.DecompressionBombError as exc:
        raise ImageError(
            code=1004,
            message="Image exceeds the pixel limit",
            status_code=413,
        ) from exc
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        raise ImageError(
            code=1005,
            message="Invalid or corrupted image data",
            status_code=422,
        ) from exc
