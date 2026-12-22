"""生成应用图标 assets/icon.png + assets/icon.ico（深色圆角底 + 渐变闪电）。"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
ASSETS.mkdir(exist_ok=True)

S = 1024
SS = 4  # 超采样
W = S * SS


def lerp(a, b, t):
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def make() -> Image.Image:
    img = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    pad = int(W * 0.06)
    r = int(W * 0.22)
    # 对角渐变圆角方块
    grad = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    gd = ImageDraw.Draw(grad)
    c1, c2 = (99, 230, 255), (124, 140, 255)
    for y in range(0, W, 8):
        t = y / W
        gd.rectangle([0, y, W, y + 8], fill=lerp(c1, c2, t) + (255,))
    mask = Image.new("L", (W, W), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle([pad, pad, W - pad, W - pad], radius=r, fill=255)
    img.paste(grad, (0, 0), mask)

    # 高光
    hl = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    hd = ImageDraw.Draw(hl)
    hd.ellipse([pad + W * 0.05, pad + W * 0.02, W - pad, W * 0.55], fill=(255, 255, 255, 38))
    img.alpha_composite(Image.composite(hl, Image.new("RGBA", (W, W), (0, 0, 0, 0)), mask))

    # 闪电
    pts = [(14.3, 1.8), (5.2, 13.4), (10.6, 13.4), (9.5, 22.4), (18.8, 9.6), (13.0, 9.6), (15.1, 1.8)]
    k = W / 24.0
    poly = [(x * k, y * k) for x, y in pts]
    d = ImageDraw.Draw(img)
    d.polygon(poly, fill=(5, 20, 33, 255))

    img = img.resize((256, 256), Image.LANCZOS)
    return img


def main() -> None:
    img = make()
    img.save(ASSETS / "icon.png")
    sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (24, 24), (16, 16)]
    img.save(ASSETS / "icon.ico", format="ICO", sizes=sizes)
    print("icon written:", ASSETS / "icon.ico", ASSETS / "icon.png")


if __name__ == "__main__":
    main()
