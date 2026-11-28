# -*- coding: utf-8 -*-
"""
生成应用图标
============
运行时托盘图标是 draw 出来的（见 run.App._make_icon），
但 exe 的文件图标必须是磁盘上的 .ico，所以这里单独生成一份。

执行：python make_icon.py
产出：assets/app.ico
"""

from __future__ import annotations

import os

from PIL import Image, ImageDraw, ImageFont

BASE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(BASE, "assets")
ICO_PATH = os.path.join(OUT_DIR, "app.ico")

ACCENT = (47, 111, 235, 255)   # 和浮窗默认强调色一致


def _font(size: int):
    for path in (
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
    ):
        try:
            return ImageFont.truetype(path, int(size * 0.62))
        except Exception:
            continue
    return None


def make(size: int) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    d.rounded_rectangle(
        [1, 1, size - 2, size - 2],
        radius=int(size * 0.24),
        fill=ACCENT,
    )

    font = _font(size)
    if font is not None:
        d.text((size / 2, size / 2 - size * 0.02), "译", font=font,
               fill=(255, 255, 255, 255), anchor="mm")
    else:
        # 没有中文字体时退化成箭头，仍能认出来
        w = int(size * 0.09)
        d.line([(size * .26, size * .4), (size * .74, size * .4)], fill="white", width=w)
        d.line([(size * .26, size * .62), (size * .74, size * .62)], fill="white", width=w)

    return img


def main() -> None:
    os.makedirs(OUT_DIR, exist_ok=True)
    base = make(256)
    base.save(
        ICO_PATH,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print(f"已生成 {ICO_PATH}")


if __name__ == "__main__":
    main()
