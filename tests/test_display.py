from PIL import Image

from spinzero.display import to_rgb565


def test_rgb565_packing():
    img = Image.new("RGB", (2, 1))
    img.putpixel((0, 0), (255, 0, 0))
    img.putpixel((1, 0), (0, 0, 255))
    data = to_rgb565(img)
    assert data == bytes([0x00, 0xF8, 0x1F, 0x00])


def test_full_frame_size():
    assert len(to_rgb565(Image.new("RGB", (320, 170)))) == 320 * 170 * 2
