#!/usr/bin/env python3
"""내장 서버 런타임 덩어리를 굽는다 (pytmux-739).

pytmux-gui 가 **pytmux·파이썬이 없는 상자에서도** 서버를 띄우도록, 릴리스 이진에 싣는
한 덩어리를 만든다:

    python/   파이썬 런타임 (Windows = python.org 의 embeddable 패키지 ·
              macOS = python-build-standalone + 정적 링크 고지 ``python/licenses/``)
    pytmux/   pytmux.py · pytmuxlib/ · LICENSE · docs/landing/changes.html(`EXTRA_ASSETS`)
              + 서버 의존(wcwidth · Windows 는 pywinpty)

서버 의존을 ``pytmux/`` 안에 함께 두는 이유: 그 자리가 곧 ``pytmuxlib`` 의 부모라 서버도
pty-host(``ptyhostmgr.host_argv`` 가 그 자리를 ``sys.path`` 앞에 얹는다)도 따로 경로를
안 세우고 찾는다. 서버는 Textual 없이 뜬다(실측 2026-12-05: wcwidth 만 있는 venv 에서
start-server · ls · kill-server).

덩어리 모양은 ``client/crates/proto/src/bundle.rs`` 머리말이 정본이다(머리 네 줄 + raw
deflate 항목 열). 내려받는 것은 전부 **해시를 박아 둔다** — 받은 바이트가 다르면 굽지 않는다.

    python3 client/scripts/build_runtime.py --target windows-x64 --out client/target/runtime/windows-x64.bin
    python3 client/scripts/build_runtime.py --target macos-arm64 --out client/target/runtime/macos-arm64.bin

내려받은 것은 ``client/target/runtime-cache/`` 에 남겨 다시 쓴다.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import os
import re
import shutil
import struct
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
import zlib

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # client/
REPO = os.path.dirname(HERE)
CACHE = os.path.join(HERE, "target", "runtime-cache")
LICENSES = os.path.join(HERE, "runtime", "licenses")

MAGIC = b"PYTMUXRT1\n"
KIND_FILE, KIND_DIR, KIND_SYMLINK = 0, 1, 2

# ── 박아 둔 재료 ─────────────────────────────────────────────────────────────
# 판을 올릴 때는 url·sha256 을 같이 바꾸고, 라이선스 글이 달라졌으면 `--write-licenses` 로
# client/runtime/licenses/ 를 갱신한 뒤 `third_party_notices.py --write` 를 다시 돌린다.
WCWIDTH = {
    "url": "https://files.pythonhosted.org/packages/d0/fa/11b9b721d6e4026b4552b5f344e1c115b08684bfb42824d790c060434799/wcwidth-0.9.6-py3-none-any.whl",
    "sha256": "a1e564ff7fc57c735e8d798048c2be7ccad6f6e8caa5e2e44979ec56b98aa85c",
}
TARGETS = {
    "windows-x64": {
        "python": {
            "url": "https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip",
            "sha256": "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3",
        },
        "wheels": [
            WCWIDTH,
            {   # office1 의 라이브 서버가 3.12 + pywinpty 3.0.3 으로 돈다 — 같은 판을 싣는다.
                "url": "https://files.pythonhosted.org/packages/7c/d4/aeb5e1784d2c5bff6e189138a9ca91a090117459cea0c30378e1f2db3d54/pywinpty-3.0.3-cp312-cp312-win_amd64.whl",
                "sha256": "c9081df0e49ffa86d15db4a6ba61530630e48707f987df42c9d3313537e81fc0",
            },
        ],
        "interpreter": "python/python.exe",
    },
    "macos-arm64": {
        "python": {
            "url": "https://github.com/astral-sh/python-build-standalone/releases/download/20261201/cpython-3.12.16%2B20261201-aarch64-apple-darwin-install_only_stripped.tar.gz",
            "sha256": "36a3944fac60849b70a557f7b3ae6bbe71ffd8776a903b836e9517067de83f65",
        },
        "wheels": [WCWIDTH],
        "interpreter": "python/bin/python3",
    },
}
SCRIPT = "pytmux/pytmux.py"

# 라이선스 글 — 덩어리에 든 것과 저장소의 사본(client/runtime/licenses/)이 같아야 한다.
# 고지 생성기(third_party_notices.py)는 저장소 사본을 읽는다.
LICENSE_SOURCES = {
    "windows-x64": {
        "python-LICENSE.txt": "python/LICENSE.txt",
        "wcwidth-LICENSE.txt": "pytmux/wcwidth-0.9.6.dist-info/licenses/LICENSE",
        "pywinpty-LICENSE.txt": "pytmux/pywinpty-3.0.3.dist-info/licenses/LICENSE.txt",
    },
    "macos-arm64": {
        # Windows 판(python-LICENSE.txt)과 글이 다르다 — 그쪽은 «Windows 이진 빌드의 추가 조건»을 싣는다.
        "python-macos-LICENSE.txt": "python/lib/python3.12/LICENSE.txt",
        "wcwidth-LICENSE.txt": "pytmux/wcwidth-0.9.6.dist-info/licenses/LICENSE",
    },
}

# python-build-standalone 이 libpython 에 **정적으로** 링크한 서드파티(pytmux-741). install_only
# 타르볼에는 CPython LICENSE 하나뿐이라 이 글들이 덩어리에 없다 — 같은 릴리스의 full 아카이브
# (`cpython-3.12.16+20261201-aarch64-apple-darwin-pgo+lto-full.tar.zst` · sha256 9ad8dd66…61a6)의
# `python/licenses/` 에서 옮겨 저장소에 두고(CR 제거), 굽을 때 덩어리의 `python/licenses/` 로 싣는다.
# 고르는 법(2026-12-06 실측): 그 아카이브 `PYTHON.json` 의 확장별 `links` 중 `otool -L
# libpython3.12.dylib` 에 **안 나오는** 것 = 정적. zlib·libedit·ncurses/panel 은 OS 의 `/usr/lib`
# 것을 동적으로 쓰므로 재배포하지 않는다. tcl/tk(·X11·tix)는 가지치기로 빠진다(PRUNE_PREFIXES).
# GPL 없음 — readline 모듈은 GNU readline 이 아니라 libedit(BSD-3) 이다.
# ⚠ 판을 올리면 위 실측을 다시 하고 이 목록과 `third_party_notices.py` BUNDLED 를 같이 고친다.
PBS_STATIC_NOTICES = {
    "macos-arm64": (
        "pbs-bzip2-LICENSE.txt", "pbs-expat-LICENSE.txt", "pbs-libffi-LICENSE.txt",
        "pbs-liblzma-LICENSE.txt", "pbs-libuuid-LICENSE.txt", "pbs-mpdecimal-LICENSE.txt",
        "pbs-openssl-3-LICENSE.txt", "pbs-sqlite-LICENSE.txt",
    ),
}

# 서버가 안 쓰는 **개발 도구** stdlib — 두 OS 공통 데이터(pytmux-778).
# 고른 법: 두 OS 의 실측 한 바퀴(`sys.modules`)에 안 나오고 · 서버 소스가 import 하지 않고 ·
# 서버가 쓰는 stdlib 의 **모듈 수준** import 닫힘에도 안 닿는 것(셋 다 `tests/test_runtime_prune.py`
# 가 잰다 — 앞의 둘은 소스로, 닫힘은 시험을 돌리는 파이썬의 stdlib 으로). 지연 import 로만 닿는
# 자리는 전부 개발용이다: `help()`→pydoc · `pickle._test`→doctest · `multiprocessing.util._cleanup_tests`→test.
# ⚠ 한 바퀴 기록이 못 잡는 드문 경로가 있을 수 있으니 «안 쓰일 것 같은» 일반 모듈(xml · email ·
#   multiprocessing …)은 여기 넣지 않는다 — 몫이 크지 않다(macOS 1.2M · Windows 1.9M 중 일부).
STDLIB_DROP = (
    "lib2to3", "pydoc_data", "pydoc", "unittest", "doctest", "pdb", "msilib",
    "turtle", "turtledemo", "venv", "ensurepip", "idlelib", "tkinter", "test",
)
# Windows embeddable 의 확장 중 위 모듈만 쓰는 것.
WIN_NATIVE_DROP = ("_msi.pyd",)

# python-build-standalone 에서 서버가 안 쓰는 덩어리(크기의 절반 가까이).
PRUNE_PREFIXES = (
    "python/include/", "python/share/",
    "python/lib/python3.12/test/", "python/lib/python3.12/idlelib/",
    "python/lib/python3.12/tkinter/", "python/lib/python3.12/turtledemo/",
    "python/lib/python3.12/ensurepip/", "python/lib/python3.12/lib2to3/",
    "python/lib/python3.12/site-packages/", "python/lib/python3.12/config-3.12-darwin/",
    "python/lib/tcl", "python/lib/tk", "python/lib/itcl", "python/lib/thread",
    "python/lib/libtcl", "python/lib/libtk",
    "python/lib/python3.12/lib-dynload/_tkinter",
    "python/bin/idle", "python/bin/pip", "python/bin/2to3", "python/bin/pydoc",
    # 임베딩용 공유 라이브러리 — 덩어리의 39 %(압축 몫 7.5MB · pytmux-778 실측). `bin/python3.12`
    # 는 libpython 을 **정적으로** 품고(`otool -L` 에 없음) 남은 lib-dynload 셋도 이것을 링크하지
    # 않는다. 이것 없이 푼 런타임에서 start-server · split · new-tab · kill-server 한 바퀴 실측.
    "python/lib/libpython3.12.dylib",
) + tuple(f"python/lib/python3.12/{n}{suf}" for n in STDLIB_DROP for suf in ("/", ".py"))
# 항목별 크기 표는 `client/scripts/runtime_inventory.py <덩어리>` 가 낸다. 여기 하나를 더하면
# `tests/test_runtime_prune.py` 가 «서버가 import 하는 모듈이 안 걸렸나» 를 잰다.


def die(msg: str) -> None:
    print(f"build_runtime: {msg}", file=sys.stderr)
    sys.exit(1)


def fetch(item: dict) -> bytes:
    """해시가 맞는 바이트만 돌려준다(캐시 우선)."""
    os.makedirs(CACHE, exist_ok=True)
    name = item["url"].rsplit("/", 1)[1]
    path = os.path.join(CACHE, name)
    if not os.path.isfile(path):
        print(f"build_runtime: 내려받기 {item['url']}")
        with urllib.request.urlopen(item["url"]) as r:   # noqa: S310 — 고정 https URL
            data = r.read()
        with open(path + ".part", "wb") as f:
            f.write(data)
        os.replace(path + ".part", path)
    with open(path, "rb") as f:
        data = f.read()
    got = hashlib.sha256(data).hexdigest()
    if got != item["sha256"]:
        die(f"{name} 의 sha256 이 다르다 ({got} != {item['sha256']}) — 굽지 않는다")
    return data


def stage_windows_python(blob: bytes, root: str) -> None:
    dest = os.path.join(root, "python")
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        z.extractall(dest)
    pth = [n for n in os.listdir(dest) if n.endswith("._pth")]
    if len(pth) != 1:
        die(f"embeddable 패키지의 ._pth 가 하나가 아니다: {pth}")
    stdlib_zip = [n for n in os.listdir(dest) if n.startswith("python") and n.endswith(".zip")]
    # ._pth 가 있으면 sys.path 는 **이 파일이 전부**다(스크립트 자리도 안 들어간다). 그래서
    # pytmux.py·pytmuxlib·서버 의존이 사는 ..\pytmux 를 여기 적는다. site 는 안 켠다(쓸 일 없다).
    with open(os.path.join(dest, pth[0]), "w", newline="\r\n") as f:
        f.write(f"{stdlib_zip[0]}\n.\n..\\pytmux\n")
    repack_stdlib_zip(os.path.join(dest, stdlib_zip[0]))
    for name in WIN_NATIVE_DROP:
        os.remove(os.path.join(dest, name))


def _zip_top(name: str) -> str:
    top = name.split("/", 1)[0]
    return top[:-4] if top.endswith(".pyc") else top


def repack_stdlib_zip(path: str) -> None:
    """embeddable 의 stdlib 압축본에서 STDLIB_DROP 을 뺀다 — 항목 정보(시각·압축 방식)를 그대로
    옮겨 같은 입력이면 같은 바이트다."""
    with zipfile.ZipFile(path) as src:
        keep = [(i, src.read(i)) for i in src.infolist() if _zip_top(i.filename) not in STDLIB_DROP]
        dropped = len(src.infolist()) - len(keep)
    if not dropped:
        die(f"{os.path.basename(path)} 에서 뺀 것이 없다 — 판이 바뀌어 이름이 달라졌나")
    with zipfile.ZipFile(path + ".part", "w") as out:
        for info, data in keep:
            out.writestr(info, data, compress_type=info.compress_type)
    os.replace(path + ".part", path)


def stage_pbs_python(blob: bytes, root: str) -> None:
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as t:
        members = [m for m in t.getmembers()
                   if not any(m.name.startswith(p) for p in PRUNE_PREFIXES)]
        t.extractall(root, members=members, filter="tar")


def stage_static_notices(target: str, root: str) -> None:
    """정적 링크 고지를 덩어리 안에도 둔다 — 풀린 런타임만 보는 사람에게도 글이 닿게."""
    names = PBS_STATIC_NOTICES.get(target, ())
    if not names:
        return
    dest = os.path.join(root, "python", "licenses")
    os.makedirs(dest, exist_ok=True)
    for name in names:
        src = os.path.join(LICENSES, name)
        if not os.path.isfile(src):
            die(f"정적 링크 고지가 저장소에 없다: {src}")
        with open(src, "rb") as f:
            body = _lf(f.read())
        with open(os.path.join(dest, name), "wb") as f:
            f.write(body)


# Rust 서버 동봉(E1 · pytmux-1080). `--server-bin`/`--conpty-dir` 을 주면 **`pytmux/server/`** 에 둔다 —
# `pytmux/` 가 곧 `pytmuxlib/` 의 부모라, 서버 이진이 «제 조상 중 pytmuxlib/ 를 가진 첫 자리»
# (`content::project_dir` · `blocks::Assets::locate`)로 블록 셸 통합과 `docs/landing/changes.html` 을
# 환경 변수 없이 찾는다. ConPTY 는 이진 옆 `conpty/` 다(`pty::win::host`). 안 주면 덩어리는 종전과 **같은 바이트**.
SERVER_DIR = "pytmux/server"
SERVER_CONPTY_FILES = ("conpty.dll", "OpenConsole.exe")


def stage_server(root: str, target: str, server_bin: str | None, conpty_dir: str | None) -> None:
    if not server_bin and not conpty_dir:
        return
    if not server_bin or not os.path.isfile(server_bin):
        die(f"--server-bin 이 없거나 파일이 아니다: {server_bin}")
    win = target.startswith("windows")
    dest = os.path.join(root, *SERVER_DIR.split("/"))
    os.makedirs(dest, exist_ok=True)
    shutil.copyfile(server_bin, os.path.join(dest, "pytmux-server.exe" if win else "pytmux-server"))
    os.chmod(os.path.join(dest, "pytmux-server.exe" if win else "pytmux-server"), 0o755)
    if win:
        if not conpty_dir:
            die("Windows 서버 동봉에는 --conpty-dir 이 필요하다(서버가 시스템 conhost 로 떨어진다)")
        os.makedirs(os.path.join(dest, "conpty"), exist_ok=True)
        for name in SERVER_CONPTY_FILES:
            src = os.path.join(conpty_dir, name)
            if not os.path.isfile(src):
                die(f"번들 ConPTY 파일이 없다: {src}")
            shutil.copyfile(src, os.path.join(dest, "conpty", name))


def stage_pytmux(root: str, wheels: list[bytes]) -> None:
    dest = os.path.join(root, "pytmux")
    os.makedirs(dest)
    shutil.copy2(os.path.join(REPO, "pytmux.py"), dest)
    shutil.copy2(os.path.join(REPO, "LICENSE"), dest)
    copy_source_tree(os.path.join(REPO, "pytmuxlib"), os.path.join(dest, "pytmuxlib"))
    copy_extra_assets(dest)
    for blob in wheels:
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            z.extractall(dest)


# ⛔ pytmuxlib 은 **허용 목록**으로만 옮긴다(2026-12-05 실측). 기능 패키지 옆에는 그 상자의 실
# 데이터가 산다 — 옛 `plugins/claude-code/db/`(지금도 이사 전 상자에는 남아 있다)와 `claude/db/` 에
# 이 상자의 토큰 DB 145MB(claude-tokens-*.db)가 있었고, 통째 복사로 첫 덩어리에 실렸다. 배포 이진은
# 공개 미러에도 올라간다. 그래서 «무엇을 뺄까»가 아니라 «무엇만 넣나»로 고른다: 소스 확장자만, 그리고
# 데이터 디렉터리 이름은 아예 안 들어간다.
SOURCE_EXT = (".py", ".ps1", ".sh", ".fish")   # .fish = 블록 셸 통합(pytmux-896)
# 확장자로는 안 잡히는 런타임 자산 — **이름으로** 싣는다. `.zshenv` 는 블록 셸 통합의 zsh shim
# (`pytmuxlib/blocks/shellinteg/zsh/.zshenv` · `blocks/launch.py` 가 ZDOTDIR 로 돌린다)인데, 확장자가
# 없어 2026-12-07 까지 덩어리에서 **조용히 빠졌다**(launch 는 그 파일이 없으면 주입을 건너뛴다 —
# 오류 없이 zsh 에서만 블록이 안 생긴다). 재는 것은 `tests/test_runtime_assets.py`.
SOURCE_NAMES = {".zshenv"}
NEVER_DIRS = {"__pycache__", "db", "captures", "reports"}
# 기능 문서 — 패키지 옆에 살지만(`README.md`·`screenshot.svg`) 서버가 안 읽는다. 안 싣는다.
DOC_ONLY_EXT = (".md", ".svg")
# 언어 중립 스펙(pytmux-779): `.json` 은 **`spec/` 디렉터리 안에서만** 싣는다 — 다른 자리의
# json(기능 데이터·설정 사본)은 여전히 안 들어간다. 정본이 import 때 읽으므로 빠지면 기동이 죽는다.
SPEC_DIR = "spec"
SPEC_EXT = (".json",)
# 한/영 자동 전환 판정 데이터(pytmux-866): `ime/data/` 의 `.txt` 만 — 정본 `ime/autoswitch.py` 가
# 첫 판정 때 읽는다. 디렉터리를 **경로째로** 고정한다(이름이 `data` 인 다른 자리는 여전히 안 싣는다).
DATA_ASSET_DIRS = {os.path.join("ime", "data"): (".txt",)}
MAX_SOURCE_BYTES = 1 << 20   # 1MB 넘는 «소스»는 소스가 아니다 — 멈춘다


# pytmuxlib 밖이지만 서버가 **읽는** 저장소 파일 — 저장소 뿌리와 같은 상대 경로로 싣는다(`pytmux/` 가
# 곧 `PROJECT_DIR` 이다). `release-note` 콘텐츠 탭(pytmux-843 · `pytmuxlib/releasenotes.py`)은 공개 변경
# 피드를 읽어 판별 노트를 짓는다 — 빠지면 그 탭이 «찾지 못했습니다» 로만 뜬다. 재는 것은
# `tests/test_runtime_assets.py`.
EXTRA_ASSETS = (("docs", "landing", "changes.html"),)


def copy_extra_assets(dest: str) -> None:
    for parts in EXTRA_ASSETS:
        src = os.path.join(REPO, *parts)
        if not os.path.isfile(src):
            die(f"런타임 자산이 없다: {os.path.relpath(src, REPO)}")
        if os.path.getsize(src) > MAX_SOURCE_BYTES * 4:
            die(f"런타임 자산이 너무 크다: {os.path.relpath(src, REPO)}")
        out = os.path.join(dest, *parts)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        shutil.copy2(src, out)


def copy_source_tree(src: str, dest: str) -> None:
    for base, dirs, files in os.walk(src):
        dirs[:] = sorted(d for d in dirs if d not in NEVER_DIRS and not d.startswith("."))
        for name in sorted(files):
            in_spec = os.path.basename(base) == SPEC_DIR and name.endswith(SPEC_EXT)
            in_data = name.endswith(DATA_ASSET_DIRS.get(os.path.relpath(base, src), ()))
            if not (name.endswith(SOURCE_EXT) or name in SOURCE_NAMES or in_spec or in_data):
                continue
            full = os.path.join(base, name)
            if os.path.getsize(full) > MAX_SOURCE_BYTES:
                die(f"소스라기엔 너무 크다: {os.path.relpath(full, REPO)} — 데이터가 섞였나")
            out = os.path.join(dest, os.path.relpath(full, src))
            os.makedirs(os.path.dirname(out), exist_ok=True)
            shutil.copy2(full, out)


def walk(root: str):
    """덩어리에 넣을 항목 — **정렬된 차례**라 같은 입력이면 같은 바이트다."""
    out = []
    for base, dirs, files in os.walk(root):
        dirs.sort()
        rel_base = os.path.relpath(base, root).replace(os.sep, "/")
        for d in dirs:
            full = os.path.join(base, d)
            rel = d if rel_base == "." else f"{rel_base}/{d}"
            if os.path.islink(full):
                out.append((KIND_SYMLINK, 0o777, rel, os.readlink(full).encode()))
            elif d == "__pycache__":
                continue
            else:
                out.append((KIND_DIR, 0o755, rel, b""))
        dirs[:] = [d for d in dirs
                   if d != "__pycache__" and not os.path.islink(os.path.join(base, d))]
        for name in sorted(files):
            full = os.path.join(base, name)
            rel = name if rel_base == "." else f"{rel_base}/{name}"
            if os.path.islink(full):
                out.append((KIND_SYMLINK, 0o777, rel, os.readlink(full).encode()))
                continue
            if name.endswith((".pyc", ".pyo")):
                continue
            mode = 0o755 if os.stat(full).st_mode & 0o111 else 0o644
            with open(full, "rb") as f:
                out.append((KIND_FILE, mode, rel, f.read()))
    return out


def pack(entries, interpreter: str) -> bytes:
    raw = io.BytesIO()
    for kind, mode, rel, data in entries:
        path = rel.encode("utf-8")
        raw.write(struct.pack("<BIH", kind, mode, len(path)))
        raw.write(path)
        raw.write(struct.pack("<Q", len(data)))
        raw.write(data)
    stream = raw.getvalue()
    ident = hashlib.sha256(interpreter.encode() + b"\0" + stream).hexdigest()[:16]
    comp = zlib.compressobj(9, zlib.DEFLATED, -15)
    body = comp.compress(stream) + comp.flush()
    return MAGIC + f"{ident}\n{interpreter}\n{SCRIPT}\n".encode() + body


def _lf(data: bytes) -> bytes:
    """줄 끝을 LF 로 — 저장소 사본은 p4 text 파일이라 Windows 워크스페이스에서는 CRLF 로 풀린다
    (2026-12-05 office1 실측: 같은 글인데 바이트가 달라 굽기가 멈췄다). 비교하는 것은 «글»이다."""
    # ⚠ 원본(CPython LICENSE.txt)은 CRLF 와 LF 가 섞여 있다. p4 는 Windows 에서 LF 를 CRLF 로
    #   바꾸므로 원래 CRLF 였던 줄은 CR CR LF 가 된다(실측 36874 → 37576 바이트) — CR 이 몇이든 접는다.
    return re.sub(rb"\r+\n", b"\n", data)


def check_licenses(target: str, root: str, write: bool) -> None:
    """덩어리 안의 라이선스 글 == 저장소 사본(고지가 읽는 것)."""
    for repo_name, inside in LICENSE_SOURCES.get(target, {}).items():
        src = os.path.join(root, *inside.split("/"))
        if not os.path.isfile(src):
            die(f"라이선스 글이 덩어리에 없다: {inside} — 판을 올렸다면 LICENSE_SOURCES 를 고칠 것")
        repo_copy = os.path.join(LICENSES, repo_name)
        with open(src, "rb") as f:
            body = _lf(f.read())
        if write:
            os.makedirs(LICENSES, exist_ok=True)
            with open(repo_copy, "wb") as f:
                f.write(body)
            continue
        if not os.path.isfile(repo_copy) or _lf(open(repo_copy, "rb").read()) != body:
            die(f"{repo_copy} 가 덩어리의 {inside} 와 다르다 — `--write-licenses` 후 "
                "third_party_notices.py --write 를 다시 돌릴 것")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--target", required=True, choices=sorted(TARGETS))
    ap.add_argument("--out", required=True)
    ap.add_argument("--write-licenses", action="store_true",
                    help="덩어리의 라이선스 글로 client/runtime/licenses/ 를 갱신한다")
    ap.add_argument("--server-bin", help="덩어리에 실을 Rust 서버 이진(pytmux-server) — pytmux/server/ 에 놓는다")
    ap.add_argument("--conpty-dir", help="번들 ConPTY(conpty.dll · OpenConsole.exe)가 든 폴더(Windows 서버 동봉에 필요)")
    args = ap.parse_args()
    spec = TARGETS[args.target]
    python_blob = fetch(spec["python"])
    wheels = [fetch(w) for w in spec["wheels"]]
    with tempfile.TemporaryDirectory(prefix="pytmux-runtime-") as root:
        if args.target.startswith("windows"):
            stage_windows_python(python_blob, root)
        else:
            stage_pbs_python(python_blob, root)
            stage_static_notices(args.target, root)
        stage_pytmux(root, wheels)
        stage_server(root, args.target, args.server_bin, args.conpty_dir)
        if not os.path.exists(os.path.join(root, *spec["interpreter"].split("/"))):
            die(f"인터프리터가 없다: {spec['interpreter']}")
        check_licenses(args.target, root, args.write_licenses)
        blob = pack(walk(root), spec["interpreter"])
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out + ".part", "wb") as f:
        f.write(blob)
    os.replace(args.out + ".part", args.out)
    ident = blob[len(MAGIC):].split(b"\n", 1)[0].decode()
    print(f"build_runtime: {args.out} ({len(blob)} bytes · id {ident})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
