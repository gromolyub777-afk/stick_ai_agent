"""Рисует логотип «стик» (роза-звезда на тёмной плитке) в PNG разных размеров + favicon.ico."""
import math
from PIL import Image, ImageDraw

S = 1024                      # суперсэмплинг
GREEN = (47, 214, 138, 255)
DOT = (234, 255, 244, 255)
TILE = (11, 16, 14, 255)


def rrect_mask(size: int, radius: float) -> Image.Image:
    m = Image.new("L", (size, size), 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=255)
    return m


def draw(alpha_bg: bool = True) -> Image.Image:
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, S - 1, S - 1], radius=int(S * 58 / 256), fill=TILE)
    c = S / 2
    w = int(S * 1.35 / 24)                    # толщина луча
    r_in, r_out = S * 5.0 / 24, S * 9.4 / 24
    for k in range(8):
        a = math.radians(45 * k)
        x1, y1 = c + r_in * math.cos(a), c + r_in * math.sin(a)
        x2, y2 = c + r_out * math.cos(a), c + r_out * math.sin(a)
        d.line([x1, y1, x2, y2], fill=GREEN, width=w)
        for (x, y) in ((x1, y1), (x2, y2)):
            d.ellipse([x - w / 2, y - w / 2, x + w / 2, y + w / 2], fill=GREEN)
    r_dot = S * 2.2 / 24
    d.ellipse([c - r_dot, c - r_dot, c + r_dot, c + r_dot], fill=DOT)
    return img


def main(out_dir: str) -> None:
    big = draw()
    for size in (256, 128, 64, 48, 32, 16):
        big.resize((size, size), Image.LANCZOS).save(f"{out_dir}/logo-{size}.png")
    # иконка окна/ярлыка: 16..256 в одном .ico
    big.resize((256, 256), Image.LANCZOS).save(
        f"{out_dir}/favicon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print("готово:", out_dir)


if __name__ == "__main__":
    import sys
    main(sys.argv[1] if len(sys.argv) > 1 else ".")
