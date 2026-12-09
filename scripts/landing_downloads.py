#!/usr/bin/env python3
"""웹사이트에 싣는 GUI 내려받기 파일을 OS 별로 묶는다 (pytmux-769).

`client/build/` 의 선빌드 이진을 OS 마다 따로 zip 으로 묶어 ``<out>/`` 에 둔다(맥 선빌드는 `.app`
번들이라 낱 이진 zip 에는 번들 안 실행 파일을 그 이름으로 담는다 — 터미널에서 쓰는 사람의 몫):

    pytmux-gui-windows-x64.zip   pytmux-gui-windows-x64/{pytmux-gui-windows-x64.exe, THIRD-PARTY-NOTICES.md, LICENSE}
    pytmux-gui-macos-arm64.zip   pytmux-gui-macos-arm64/{pytmux-gui-macos-arm64, THIRD-PARTY-NOTICES.md, LICENSE}
    SHA256SUMS.txt               zip 과 그 안의 이진의 sha256

macOS 는 낱 이진 zip 말고 **실행 가능한 앱 번들** zip 도 싣는다(pytmux-836):

    pytmux-gui-macos-arm64.app.zip   pytmux-gui-macos-arm64.app (ad-hoc 서명 · 고지·라이선스는 Contents/Resources)

번들은 client/build 에 서명된 채 있다(pytmux-849) — 검증과 ditto zip 은 맥에서만 되므로 이 스크립트가
만들지 않는다. Pages 배포의 macOS 잡이 `client/scripts/make_app_bundle.sh zip` 으로 묶어
``--app-zip <경로>`` 로 건네면 이름 그대로 옮겨 싣고
SHA256SUMS 에 담는다. 웹의 1순위 macOS 링크가 이 파일이라 **배포에서 빠지면 실패한다**
(`--app-zip` 없이 부르면 그 줄만 안 생긴다 — 로컬 미리보기용).

Pages 배포(`.github/workflows/pages.yml`)가 사이트를 올리기 직전에 부른다 — 이진은 이미 git 에
있으니 사본을 더 커밋하지 않는다. 로컬 미리보기는 ``docs/landing/build.sh`` 가 같은 것을 부른다.

- **고지를 이진 옆에 둔다** — 이진 재배포는 서드파티 고지 재현을 요구한다(`build_release.sh` 머리말).
- **실행 권한을 zip 안에 적는다** — 맨 Mach-O 를 브라우저로 받으면 +x 가 사라진다. zip 의 유닉스
  모드는 macOS 의 압축 해제(Finder · unzip)가 되살린다.
- 같은 입력이면 **같은 바이트** — 항목 시각을 고정하고 차례를 정한다(재배포마다 해시가 안 흔들린다).

    python3 scripts/landing_downloads.py docs/landing/_dist/download
    python3 scripts/landing_downloads.py _site/download --app-zip _app/pytmux-gui-macos-arm64.app.zip
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sys
import zipfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(REPO, "client", "build")

# 맥 선빌드 번들(pytmux-849) — client/build 에 서명된 채 있다.
APP = "pytmux-gui-macos-arm64.app"
APP_EXE = f"{APP}/Contents/MacOS/pytmux-gui"
# 사이트에 싣는 것 = 이 표 `(zip 이름, client/build 안 원본, zip 안 이진 이름)`.
# 선빌드가 늘거나 줄면 여기와 웹의 내려받기 버튼을 같이 고친다.
TARGETS = (
    ("pytmux-gui-windows-x64", "pytmux-gui-windows-x64.exe", "pytmux-gui-windows-x64.exe"),
    ("pytmux-gui-macos-arm64", APP_EXE, "pytmux-gui-macos-arm64"),
)
EXTRAS = (
    (os.path.join(BUILD, "THIRD-PARTY-NOTICES.md"), "THIRD-PARTY-NOTICES.md"),
    (os.path.join(REPO, "LICENSE"), "LICENSE"),
)
FIXED_TIME = (2026, 1, 1, 0, 0, 0)
# 맥 번들 zip 의 이름 — make_app_bundle.sh 가 내는 이름 · pages.yml · 웹 링크와 한 글자도 같아야 한다
# (tests/test_mac_app_bundle.py 가 넷을 맞춰 본다).
APP_ZIP = "pytmux-gui-macos-arm64.app.zip"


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


def stage_app_zip(src: str, out: str) -> list[tuple[str, str]]:
    """맥에서 구운 번들 zip 을 ``out`` 에 옮겨 싣고 SHA256SUMS 줄을 돌려준다.

    zip 인지·번들을 품었는지만 본다 — 서명 검증은 굽는 쪽(`codesign --verify --deep --strict`)의
    몫이고 여기(리눅스)서는 할 수 없다.
    """
    if os.path.basename(src) != APP_ZIP:
        die(f"번들 zip 의 이름이 {APP_ZIP} 가 아니다: {src}")
    if not os.path.isfile(src):
        die(f"번들 zip 이 없다: {src} — Pages 의 macOS 잡(make_app_bundle.sh)이 실패했나")
    with zipfile.ZipFile(src) as z:
        names = z.namelist()
    for need in (APP_EXE, f"{APP}/Contents/Info.plist", f"{APP}/Contents/_CodeSignature/CodeResources"):
        if need not in names:
            die(f"번들 zip 에 {need} 가 없다: {src}")
    dest = os.path.join(out, APP_ZIP)
    if os.path.abspath(src) != os.path.abspath(dest):
        shutil.copyfile(src, dest + ".part")
        os.replace(dest + ".part", dest)
    print(f"landing_downloads: {dest} ({os.path.getsize(dest)} bytes)")
    return [(sha256(dest), APP_ZIP)]


def main(argv: list[str]) -> int:
    app_zip = None
    args = list(argv)
    if "--app-zip" in args:
        i = args.index("--app-zip")
        if i + 1 >= len(args):
            die("--app-zip 뒤에 경로가 없다")
        app_zip = args[i + 1]
        del args[i:i + 2]
    if len(args) != 1:
        die("쓰는 법: landing_downloads.py <출력 디렉터리> [--app-zip <번들 zip>]")
    out = args[0]
    os.makedirs(out, exist_ok=True)
    sums = []
    for stem, rel, binary in TARGETS:
        src = os.path.join(BUILD, *rel.split("/"))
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
    if app_zip is not None:
        sums.extend(stage_app_zip(app_zip, out))
    with open(os.path.join(out, "SHA256SUMS.txt"), "w", encoding="ascii", newline="\n") as f:
        for digest, name in sums:
            f.write(f"{digest}  {name}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
