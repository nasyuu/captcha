"""共享测试配置。"""

from io import BytesIO

from PIL import Image, ImageDraw, ImageFont


def make_image_bytes(
    fmt: str = "PNG",
    text: str = "",
    size: tuple[int, int] = (500, 100),
    font_size: int = 44,
    mode: str = "RGB",
    color: str = "white",
) -> bytes:
    """合成普通印刷文字测试图片并编码为原始字节。"""
    image = Image.new(mode, size, color)
    if text:
        draw = ImageDraw.Draw(image)
        font = ImageFont.load_default(size=font_size)
        fill = 0 if mode == "L" else "black"
        draw.text((30, 20), text, font=font, fill=fill)
    buf = BytesIO()
    save_kwargs = {}
    if fmt.upper() == "GIF":
        save_kwargs["save_all"] = False
    image.save(buf, fmt, **save_kwargs)
    return buf.getvalue()
