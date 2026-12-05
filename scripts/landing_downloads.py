#!/usr/bin/env python3
"""웹사이트에 싣는 GUI 내려받기 파일을 OS 별로 묶는다 (pytmux-769).

`client/build/` 의 선빌드 이진을 OS 마다 따로 zip 으로 묶어 ``<out>/`` 에 둔다:

    pytmux-gui-windows-x64.zip   pytmux-gui-windows-x64/{pytmux-gui-windows-x64.exe, THIRD-PARTY-NOTICES.md, LICENSE}
    pytmux-gui-macos-arm64.zip   pytmux-gui-macos-arm64/{pytmux-gui-macos-arm64, THIRD-PARTY-NOTICES.md, LICENSE}
    SHA256SUMS.txt               zip 과 그 안의 이진의 sha256

Pages 배포(`.github/workflows/pages.yml`)가 사이트를 올리기 직전에 부른다 — 이진은 이미 git 에
있으니 사본을 더 커밋하지 않는다. 로컬 미리보기는 ``docs/landing/build.sh`` 가 같은 것을 부른다.

- **고지를 이진 옆에 둔다** — 이진 재배포는 서드파티 고지 재현을 요구한다(`build_release.sh` 머리말).
- **실행 권한을 zip 안에 적는다** — 맨 Mach-O 를 브라우저로 받으면 +x 가 사라진다. zip 의 유닉스
  모드는 macOS 의 압축 해제(Finder · unzip)가 되살린다.
- 같은 입력이면 **같은 바이트** — 항목 시각을 고정하고 차례를 정한다(재배포마다 해시가 안 흔들린다).

    python3 scripts/landing_downloads.py docs/landing/_dist/download
"""

from __future__ import annotations

import hashlib
import os
import sys
import zipfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(REPO, "client", "build")

# 사이트에 싣는 것 = 이 표. 선빌드가 늘거나 줄면 여기와 웹의 내려받기 버튼을 같이 고친다.
TARGETS = (
    ("pytmux-gui-windows-x64", "pytmux-gui-windows-x64.exe"),
    ("pytmux-gui-macos-arm64", "pytmux-gui-macos-arm64"),
)
EXTRAS = (
    (os.path.join(BUILD, "THIRD-PARTY-NOTICES.md"), "THIRD-PARTY-NOTICES.md"),
    (os.path.join(REPO, "LICENSE"), "LICENSE"),
)
FIXED_TIME = (2026, 1, 1, 0, 0, 0)


def die(msg: str) -> None:
    print(f"landing_downloads: {msg}", file=sys.stderr)
    sys.exit(1)


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def add(z: zipfile.ZipFile, src: str, arcname: str, mode: int) -> None:
    info = zipfile.ZipInfo(arcname, FIXED_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3                       # 유닉스 — external_attr 의 모드를 읽게 한다
    info.external_attr = (0o100000 | mode) << 16
    with open(src, "rb") as f:
        z.writestr(info, f.read(), compresslevel=9)


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        die("쓰는 법: landing_downloads.py <출력 디렉터리>")
    out = argv[0]
    os.makedirs(out, exist_ok=True)
    sums = []
    for stem, binary in TARGETS:
        src = os.path.join(BUILD, binary)
        if not os.path.isfile(src):
            die(f"선빌드가 없다: {src} — 표(TARGETS)와 client/build/ 가 어긋났다")
        for path, _ in EXTRAS:
            if not os.path.isfile(path):
                die(f"같이 싣는 파일이 없다: {path}")
        dest = os.path.join(out, f"{stem}.zip")
        with zipfile.ZipFile(dest + ".part", "w") as z:
            add(z, src, f"{stem}/{binary}", 0o755)
            for path, name in EXTRAS:
                add(z, path, f"{stem}/{name}", 0o644)
        os.replace(dest + ".part", dest)
        sums.append((sha256(dest), f"{stem}.zip"))
        sums.append((sha256(src), f"{stem}/{binary}"))
        print(f"landing_downloads: {dest} ({os.path.getsize(dest)} bytes)")
    with open(os.path.join(out, "SHA256SUMS.txt"), "w", encoding="ascii", newline="\n") as f:
        for digest, name in sums:
            f.write(f"{digest}  {name}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
