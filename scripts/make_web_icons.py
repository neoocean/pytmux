#!/usr/bin/env python3
"""랜딩 사이트용 아이콘을 GUI 앱 아이콘 원본에서 굽는다 (pytmux-728).

원본은 GUI 앱 아이콘 하나다 — `client/crates/gui/assets/pytmux-icon-1024.png`
(생성기 `client/scripts/make_app_icon.py` · pytmux-713). 디자인을 바꾸면 그쪽을 먼저
다시 굽고 이 스크립트를 돌린다(Pillow 필요):

    python3 scripts/make_web_icons.py

나오는 것(전부 `docs/landing/` 아래):
  favicon.ico                    16·32·48 — 브라우저 탭
  image/pytmux-icon-32.png       <link rel="icon" sizes="32x32">
  image/pytmux-icon-64.png       네비 브랜드(22px 로 그리고 고밀도 화면을 위해 64px)
  image/pytmux-icon-180.png      apple-touch-icon — 사이트 바탕색 위에 얹는다(iOS 는 투명을 검정으로 채운다)
  image/pytmux-icon-192.png      일반 고해상도 아이콘
  image/pytmux-icon-512.png      GUI 소개 페이지 머리 그림 원천

원본은 그림자를 위해 가장자리에 여백이 있다. 16·32px 에서 그 여백은 아이콘을 절반 크기로
만드니, 작은 판은 둥근 사각형 테두리에 맞춰 잘라서 줄인다.
"""
import os

from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SRC = os.path.join(ROOT, "client", "crates", "gui", "assets", "pytmux-icon-1024.png")
OUT = os.path.join(ROOT, "docs", "landing")
SITE_BG = (30, 30, 44)  # styles.css --bg #1e1e2c


def _tight(src):
    """그림자 여백을 걷고 둥근 사각형에 맞춰 자른 정사각형."""
    a = src.getchannel("A").point(lambda v: 255 if v > 200 else 0)
    l, t, r, b = a.getbbox()
    pad = 4
    return src.crop((l - pad, t - pad, r + pad, b + pad))


def main():
    src = Image.open(SRC).convert("RGBA")
    tight = _tight(src)
    img = os.path.join(OUT, "image")

    def save(im, size, name):
        im.resize((size, size), Image.LANCZOS).save(os.path.join(img, name), optimize=True)

    save(tight, 32, "pytmux-icon-32.png")
    save(tight, 64, "pytmux-icon-64.png")
    save(tight, 192, "pytmux-icon-192.png")
    save(src, 512, "pytmux-icon-512.png")
    touch = Image.new("RGBA", tight.size, SITE_BG + (255,))
    touch.alpha_composite(tight)
    touch.convert("RGB").resize((180, 180), Image.LANCZOS).save(
        os.path.join(img, "pytmux-icon-180.png"), optimize=True)
    tight.save(os.path.join(OUT, "favicon.ico"), sizes=[(16, 16), (32, 32), (48, 48)])
    print("web icons →", OUT)


if __name__ == "__main__":
    main()
