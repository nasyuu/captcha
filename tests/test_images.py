"""图片校验与解码模块单元测试。"""

from io import BytesIO

import numpy as np
import pytest
from PIL import Image

from app.images import (
    SUPPORTED_MEDIA_TYPES,
    ImageError,
    decode_image,
    validate_media_type,
)
from tests.conftest import make_image_bytes


def _make_animated_gif() -> bytes:
    frame1 = Image.new("RGB", (40, 20), "white")
    frame2 = Image.new("RGB", (40, 20), "black")
    buf = BytesIO()
    frame1.save(buf, format="GIF", save_all=True, append_images=[frame2], duration=100, loop=0)
    return buf.getvalue()


def _make_truncated_png() -> bytes:
    raw = make_image_bytes(fmt="PNG", text="ABC", size=(100, 40))
    return raw[: len(raw) // 2]


@pytest.mark.parametrize(
    "media_type",
    [
        None,
        "",
        "application/octet-stream",
        "image/png",
        "image/png; charset=binary",
        "IMAGE/JPEG",
        "image/webp",
        "image/bmp",
        "image/gif",
    ],
)
def test_validate_media_type_allows_supported(media_type: str | None) -> None:
    validate_media_type(media_type)


@pytest.mark.parametrize(
    "media_type",
    [
        "application/json",
        "multipart/form-data",
        "text/plain",
        "image/svg+xml",
        "application/pdf",
    ],
)
def test_validate_media_type_rejects_unsupported(media_type: str) -> None:
    with pytest.raises(ImageError) as exc_info:
        validate_media_type(media_type)
    assert exc_info.value.code == 1002
    assert exc_info.value.status_code == 415


def test_supported_media_types_constant() -> None:
    assert SUPPORTED_MEDIA_TYPES == (
        "application/octet-stream",
        "image/png",
        "image/jpeg",
        "image/webp",
        "image/bmp",
        "image/gif",
    )


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP", "BMP", "GIF"])
def test_decode_supported_formats(fmt: str) -> None:
    data = make_image_bytes(fmt=fmt, text="Test1", size=(120, 60))
    arr = decode_image(data, max_bytes=1024 * 1024, max_pixels=100_000)
    assert isinstance(arr, np.ndarray)
    assert arr.shape == (60, 120, 3)
    assert arr.dtype == np.uint8


def test_decode_grayscale_converts_to_rgb() -> None:
    data = make_image_bytes(fmt="PNG", size=(80, 40), mode="L", color="white")
    arr = decode_image(data, max_bytes=1024 * 1024, max_pixels=100_000)
    assert arr.shape == (40, 80, 3)


def test_decode_empty_body_returns_1001() -> None:
    with pytest.raises(ImageError) as exc_info:
        decode_image(b"", max_bytes=1024, max_pixels=100_000)
    assert exc_info.value.code == 1001
    assert exc_info.value.status_code == 400


def test_decode_exact_and_over_byte_limit() -> None:
    data = make_image_bytes(fmt="PNG", size=(80, 40))
    arr = decode_image(data, max_bytes=len(data), max_pixels=100_000)
    assert arr.shape == (40, 80, 3)

    with pytest.raises(ImageError) as exc_info:
        decode_image(data, max_bytes=len(data) - 1, max_pixels=100_000)
    assert exc_info.value.code == 1003
    assert exc_info.value.status_code == 413


def test_decode_exact_and_over_pixel_limit() -> None:
    data = make_image_bytes(fmt="PNG", size=(100, 50))
    arr = decode_image(data, max_bytes=1024 * 1024, max_pixels=5000)
    assert arr.shape == (50, 100, 3)

    with pytest.raises(ImageError) as exc_info:
        decode_image(data, max_bytes=1024 * 1024, max_pixels=4999)
    assert exc_info.value.code == 1004
    assert exc_info.value.status_code == 413


def test_decode_side_length_over_4096_returns_1004() -> None:
    data = make_image_bytes(fmt="PNG", size=(4100, 10))
    with pytest.raises(ImageError) as exc_info:
        decode_image(data, max_bytes=1024 * 1024, max_pixels=4_000_000)
    assert exc_info.value.code == 1004
    assert exc_info.value.status_code == 413


def test_decode_animated_gif_returns_1002() -> None:
    data = _make_animated_gif()
    with pytest.raises(ImageError) as exc_info:
        decode_image(data, max_bytes=1024 * 1024, max_pixels=100_000)
    assert exc_info.value.code == 1002
    assert exc_info.value.status_code == 415


@pytest.mark.parametrize(
    "payload",
    [
        b"<svg xmlns='http://www.w3.org/2000/svg' width='10' height='10'></svg>",
        b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n",
        b"not an image at all",
    ],
)
def test_decode_non_image_or_unsupported_bytes_returns_1005(payload: bytes) -> None:
    with pytest.raises(ImageError) as exc_info:
        decode_image(payload, max_bytes=1024 * 1024, max_pixels=100_000)
    assert exc_info.value.code == 1005
    assert exc_info.value.status_code == 422


def test_decode_tiff_unsupported_format_returns_1002() -> None:
    buf = BytesIO()
    Image.new("RGB", (20, 20), "white").save(buf, format="TIFF")
    with pytest.raises(ImageError) as exc_info:
        decode_image(buf.getvalue(), max_bytes=1024 * 1024, max_pixels=100_000)
    assert exc_info.value.code == 1002
    assert exc_info.value.status_code == 415


def test_decode_truncated_png_returns_1005() -> None:
    with pytest.raises(ImageError) as exc_info:
        decode_image(_make_truncated_png(), max_bytes=1024 * 1024, max_pixels=100_000)
    assert exc_info.value.code == 1005
    assert exc_info.value.status_code == 422
