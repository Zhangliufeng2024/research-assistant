"""生成应用桌面图标：packaging/app_icon.ico（多分辨率）+ 预览 PNG。

设计语言与 Research Assistant Studio（Stitch Design System）完全同源：
- 矿物青绿（Mineral Teal #14B8A6 → #0F766E）对角渐变圆角方块 + 左上柔光
- 居中对称冷象牙白（#F7F8FA）几何钢笔尖 + 底座饰条
- 负空间精密竖缝与中心圆孔（象征学术写作、论文交付与引文溯源）

用法：python scripts/make_icon.py
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "packaging"

# ---- 调色板（与 frontend/src/styles/global.css 的 Stitch Design System 保持同源）----
GRAD_TOP = (20, 184, 166)      # #14B8A6
GRAD_BOTTOM = (15, 118, 110)   # #0F766E
INK_LIGHT = (247, 248, 250)    # #F7F8FA 冷象牙白
SHADOW = (9, 28, 27, 85)       # 深青投影

SS = 2048  # 超采样画布，缩小抗锯齿


def lerp(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return (
        round(a[0] + (b[0] - a[0]) * t),
        round(a[1] + (b[1] - a[1]) * t),
        round(a[2] + (b[2] - a[2]) * t),
    )


def _quad(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    n: int = 48,
) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for i in range(n + 1):
        t = i / n
        u = 1.0 - t
        pts.append(
            (
                u * u * p0[0] + 2 * u * t * p1[0] + t * t * p2[0],
                u * u * p0[1] + 2 * u * t * p1[1] + t * t * p2[1],
            )
        )
    return pts


def gradient_tile(size: int, radius: int) -> Image.Image:
    """对角矿物青绿渐变 + 左上柔光的圆角方块底板。"""
    tile = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    grad = Image.new("RGB", (size, size))
    px = grad.load()
    denom = float(size - 1)
    for y in range(size):
        yf = y * 0.72
        for x in range(size):
            t = min(1.0, max(0.0, (yf + x * 0.28) / denom))
            px[x, y] = lerp(GRAD_TOP, GRAD_BOTTOM, t)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [0, 0, size - 1, size - 1], radius=radius, fill=255
    )
    tile.paste(grad, (0, 0), mask)

    # 左上柔光
    glow = Image.new("L", (size, size), 0)
    gd = ImageDraw.Draw(glow)
    cx, cy, r = int(size * 0.26), int(size * 0.16), int(size * 0.72)
    for i in range(r, 0, -4):
        alpha = int(26 * (i / r) ** 2)
        gd.ellipse([cx - i, cy - i, cx + i, cy + i], fill=alpha)
    glow = glow.filter(ImageFilter.GaussianBlur(size // 55))
    sheen = Image.new("RGBA", (size, size), (240, 253, 250, 255))
    tile.paste(sheen, (0, 0), Image.composite(glow, Image.new("L", (size, size), 0), mask))
    return tile


def glyph_layer(size: int) -> Image.Image:
    """对称几何钢笔尖 + 底座饰条 + 负空间精密圆孔。"""
    k = size / 1024.0
    glyph = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(glyph)
    cx = 512.0 * k

    tip = (cx, 178.0 * k)
    r_shoulder = (712.0 * k, 492.0 * k)
    r_ctrl = (668.0 * k, 326.0 * k)
    r_base = (624.0 * k, 692.0 * k)
    l_base = (400.0 * k, 692.0 * k)
    l_shoulder = (312.0 * k, 492.0 * k)
    l_ctrl = (356.0 * k, 326.0 * k)

    nib_pts = (
        _quad(tip, r_ctrl, r_shoulder, 48)
        + _quad(r_shoulder, (692.0 * k, 580.0 * k), r_base, 24)
        + [l_base]
        + _quad(l_base, (332.0 * k, 580.0 * k), l_shoulder, 24)
        + _quad(l_shoulder, l_ctrl, tip, 48)
    )
    d.polygon(nib_pts, fill=(*INK_LIGHT, 255))

    # 底座饰条
    collar = [round(376 * k), round(736 * k), round(648 * k), round(822 * k)]
    d.rounded_rectangle(collar, radius=round(30 * k), fill=(*INK_LIGHT, 255))

    # 负空间竖缝 + 精密圆孔
    hole_y = 486.0 * k
    hole_r = 46.0 * k
    slit_w = 18.0 * k
    d.rectangle([cx - slit_w / 2, 172.0 * k, cx + slit_w / 2, hole_y], fill=(0, 0, 0, 0))
    d.ellipse([cx - hole_r, hole_y - hole_r, cx + hole_r, hole_y + hole_r], fill=(0, 0, 0, 0))
    return glyph


def render(master_size: int = SS) -> Image.Image:
    k = master_size / 1024.0
    radius = round(master_size * 0.226)
    icon = gradient_tile(master_size, radius)
    glyph = glyph_layer(master_size)

    # 柔和投影
    sh_alpha = glyph.split()[3]
    sh = Image.new("RGBA", (master_size, master_size), SHADOW)
    sh.putalpha(sh_alpha.point(lambda a: int(a * 0.34)).filter(ImageFilter.GaussianBlur(14 * k)))
    icon.alpha_composite(sh, (0, round(16 * k)))
    icon.alpha_composite(glyph)
    return icon.resize((1024, 1024), Image.LANCZOS)


def main() -> None:
    OUT_DIR.mkdir(exist_ok=True)
    master = render()

    sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (24, 24), (16, 16)]
    frames = [master.resize(s, Image.LANCZOS) for s in sizes]
    master.resize((256, 256), Image.LANCZOS).save(
        OUT_DIR / "app_icon.ico",
        format="ICO",
        sizes=sizes,
        append_images=frames,
    )
    master.resize((512, 512), Image.LANCZOS).save(OUT_DIR / "icon_preview.png")
    print(f"[OK] {OUT_DIR / 'app_icon.ico'}")
    print(f"[OK] {OUT_DIR / 'icon_preview.png'}")


if __name__ == "__main__":
    main()
