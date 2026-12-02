"""pytmux GUI 앱 아이콘(시안 C — 2×2 패널 격자 그라데이션) 을 굽는다 (pytmux-713).

사용자가 시안 넷 중 C 를 골랐다(2026-12-02). 1024px 에서 그려 줄인다:
  crates/gui/assets/pytmux-icon-1024.png   원본
  crates/gui/assets/pytmux.ico              Windows — 16·20·24·32·40·48·64·96·128·256
  crates/gui/assets/pytmux.icns             macOS 번들용(지금은 자산만 — 맨 이진은 독 아이콘이 없다)

Windows 이진에는 `crates/gui/build.rs` 가 .ico 를 리소스 0x101 로 박고, warpui 의 창 생성
(`windowing/winit/window.rs` 의 `Icon::from_resource(IDI_ICON)`)이 그것을 창·작업표시줄
아이콘으로 쓴다. 디자인을 바꾸면 이 스크립트만 고치고 다시 돌린다(Pillow 필요):
    python client/scripts/make_app_icon.py
⚠ 이름이 `gen_*` 가 아닌 것은 일부러다 — 픽스처 신선도 게이트가 생성기로 집지 않게.
"""
import os
from PIL import Image, ImageDraw, ImageFilter

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "crates", "gui", "assets")
S = 1024
PY_YELLOW = (255, 212, 59)
NAVY = (16, 22, 38)
WHITE = (236, 241, 250)
ICO_SIZES = [16, 20, 24, 32, 40, 48, 64, 96, 128, 256]


def _squircle_mask(size, margin, radius):
    m = Image.new("L", (size, size), 0)
    ImageDraw.Draw(m).rounded_rectangle(
        [margin, margin, size - margin, size - margin], radius=radius, fill=255)
    return m


def _dgrad(size, a, b):
    """대각선 그라데이션(왼쪽 위 → 오른쪽 아래)."""
    g = Image.new("RGB", (size, size))
    px = g.load()
    for y in range(size):
        for x in range(size):
            t = (x + y) / (2 * (size - 1))
            px[x, y] = tuple(int(p + (q - p) * t) for p, q in zip(a, b))
    return g


def _base(bg):
    """투명 바탕 위 둥근 사각형 타일 + 부드러운 그림자."""
    margin, radius = 92, 200
    canvas = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        [margin, margin + 18, S - margin, S - margin + 18], radius=radius, fill=(0, 0, 0, 110))
    canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(22)))
    tile = bg.convert("RGBA")
    tile.putalpha(_squircle_mask(S, margin, radius))
    canvas.alpha_composite(tile)
    return canvas, (margin, margin, S - margin, S - margin)


def _chevron(d, cx, cy, h, width, color):
    """프롬프트 꺾쇠(❯ 모양)."""
    w = h * 0.55
    pts = [(cx - w / 2, cy - h / 2), (cx + w / 2, cy), (cx - w / 2, cy + h / 2)]
    d.line(pts, fill=color, width=width, joint="curve")
    r = width / 2
    for x, y in (pts[0], pts[2]):
        d.ellipse([x - r, y - r, x + r, y + r], fill=color)


def draw():
    """시안 C: 보라→청록 그라데이션 위 패널 넷, 왼쪽 위 하나만 짙게 + 노랑 ❯_."""
    img, (l, t, r, b) = _base(_dgrad(S, (91, 76, 230), (35, 170, 220)))
    d = ImageDraw.Draw(img)
    pad, gap, rad = 92, 34, 40
    x0, y0, x1, y1 = l + pad, t + pad, r - pad, b - pad
    xm, ym = (x0 + x1) / 2, (y0 + y1) / 2
    cells = [(x0, y0, xm - gap / 2, ym - gap / 2), (xm + gap / 2, y0, x1, ym - gap / 2),
             (x0, ym + gap / 2, xm - gap / 2, y1), (xm + gap / 2, ym + gap / 2, x1, y1)]
    for i, c in enumerate(cells):
        if i == 0:
            d.rounded_rectangle(c, radius=rad, fill=NAVY)
        else:
            overlay = Image.new("RGBA", (S, S), (0, 0, 0, 0))
            ImageDraw.Draw(overlay).rounded_rectangle(c, radius=rad, fill=(255, 255, 255, 70))
            img.alpha_composite(overlay)
    a = cells[0]
    cx, cy = a[0] + 95, (a[1] + a[3]) / 2
    _chevron(d, cx, cy, 110, 26, PY_YELLOW)
    d.rounded_rectangle([cx + 55, cy + 30, cx + 125, cy + 56], radius=7, fill=WHITE)
    return img


def main():
    os.makedirs(OUT, exist_ok=True)
    big = draw()
    png = os.path.join(OUT, "pytmux-icon-1024.png")
    big.save(png, optimize=True)
    ico = os.path.join(OUT, "pytmux.ico")
    big.save(ico, format="ICO", sizes=[(n, n) for n in ICO_SIZES])
    icns = os.path.join(OUT, "pytmux.icns")
    big.save(icns, format="ICNS")
    for p in (png, ico, icns):
        print("wrote", os.path.normpath(p), os.path.getsize(p))


if __name__ == "__main__":
    main()
