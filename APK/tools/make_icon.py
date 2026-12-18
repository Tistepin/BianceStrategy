# -*- coding: utf-8 -*-
"""
生成 App 图标：APK/android/res/drawable/ic_launcher.png
用 Pillow 画 432×432 的深色圆角图标（三根红/绿/蓝蜡烛），与网页顶栏 SVG logo 一致。
只在重新生成图标时需要运行；生成后的 PNG 已随 APK/android/res 提供。
"""
from pathlib import Path
from PIL import Image, ImageDraw


def main():
    root = Path(__file__).resolve().parents[1]
    out = root / "android" / "res" / "drawable" / "ic_launcher.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    S = 4                       # 超采样抗锯齿
    size = 432 * S
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))

    # 对角渐变底：左上偏蓝，右下深色
    small = Image.new("RGB", (432, 432))
    px = small.load()
    for y in range(432):
        for x in range(432):
            t = (x + y) / 864.0
            r0, g0, b0 = (30, 53, 88)
            r1, g1, b1 = (11, 17, 27)
            px[x, y] = (int(r0 + (r1 - r0) * t), int(g0 + (g1 - g0) * t), int(b0 + (b1 - b0) * t))
    small = small.resize((size, size), Image.Resampling.BICUBIC).convert("RGBA")
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, size - 1, size - 1], radius=int(size * 0.225), fill=255)
    small.putalpha(mask)
    img.alpha_composite(small)

    d = ImageDraw.Draw(img)
    u = size / 40.0        # 与 SVG viewBox 40×40 对应的缩放

    def rect(x, y, w, h, color, r=1.4):
        d.rounded_rectangle([x * u, y * u, (x + w) * u, (y + h) * u], radius=r * u, fill=color)
    def line(x1, y1, x2, y2, color, w=1.6):
        d.line([x1 * u, y1 * u, x2 * u, y2 * u], fill=color, width=max(1, int(w * u)))

    green = (34, 197, 94, 255)
    red = (239, 68, 68, 255)
    blue = (59, 130, 246, 255)
    # 三个蜡烛（线 + 实体），沿用网页顶栏 logo 的坐标
    line(10.5, 11, 10.5, 31, green); rect(8.5, 15, 4, 12, green)
    line(20, 7, 20, 29, red); rect(18, 10, 4, 13, red)
    line(29.5, 10, 29.5, 31, blue); rect(27.5, 13, 4, 15, blue)

    img = img.resize((432, 432), Image.Resampling.LANCZOS)
    img.save(out, "PNG")
    print("wrote", out, out.stat().st_size)


if __name__ == "__main__":
    main()
