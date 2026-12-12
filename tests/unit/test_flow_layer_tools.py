import base64
import struct

import pytest

from aistudio._flow.layer_tools import decode_image_url, image_size, largest_svg


def png(width: int, height: int) -> bytes:
    return (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + struct.pack(">II", width, height)
            + b"\x08\x06\x00\x00\x00")


def jpeg(width: int, height: int, *, progressive: bool = False) -> bytes:
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof = (b"\xff" + (b"\xc2" if progressive else b"\xc0") + struct.pack(">H", 11)
           + b"\x08" + struct.pack(">HH", height, width) + b"\x01\x01\x11\x00")
    return b"\xff\xd8" + app0 + sof + b"\xff\xda\x00\x02" + b"\xff\xd9"


def data_url(mime: str, data: bytes) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode()}"


def test_decode_image_url_reads_png_and_jpeg():
    assert decode_image_url(data_url("image/png", png(3, 4))) == ("image/png", png(3, 4))
    assert decode_image_url(data_url("image/jpeg", b"\xff\xd8x")) == ("image/jpeg", b"\xff\xd8x")


@pytest.mark.parametrize("url", [
    "https://example.com/a.png",
    "data:image/gif;base64,R0lGOD",
    "data:image/png,rawbytes",
    "data:image/png;base64,",
    "data:image/png;base64,not base64!",
    "image/png;base64,AAAA",
])
def test_decode_image_url_refuses_anything_else(url):
    with pytest.raises(ValueError):
        decode_image_url(url)


def test_largest_svg_skips_small_icons():
    assert largest_svg([]) is None
    assert largest_svg([300, 1200, 2000]) is None
    assert largest_svg([300, 50_000, 2500]) == 1


def test_image_size_reads_png_and_jpeg_headers():
    assert image_size(png(1024, 768), "image/png") == (1024, 768)
    assert image_size(jpeg(640, 480), "image/jpeg") == (640, 480)
    assert image_size(jpeg(320, 200, progressive=True), "image/jpeg") == (320, 200)


@pytest.mark.parametrize(("data", "mime"), [
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (png(0, 10), "image/png"),
    (jpeg(10, 10), "image/png"),
    (png(10, 10), "image/jpeg"),
    (b"\xff\xd8\xff\xd9", "image/jpeg"),
    (b"\xff\xd8\xff\xe0\x00\x40short", "image/jpeg"),
])
def test_image_size_refuses_bad_headers(data, mime):
    with pytest.raises(ValueError):
        image_size(data, mime)
