#!/usr/bin/env python3
"""Windows 배포물에 실을 **번들 ConPTY**(`conpty.dll` · `OpenConsole.exe`)를 `client/build/conpty/` 에 모은다.

    python client/scripts/bundle_conpty.py              # 모은다(이미 맞게 있으면 그대로 둔다)
    python client/scripts/bundle_conpty.py --check      # 놓인 것이 고정한 바이트인지만 본다
    python client/scripts/bundle_conpty.py --from DIR   # 그 폴더의 두 파일에서 모은다

# 왜 있나 (pytmux-1044)

Windows 의 Rust 서버(`pytmux-server`)는 **번들 ConPTY** 가 있어야 제 동작·성능이 난다. 시스템
conhost 로 띄우면 에코가 15.7 ms 이고 처리량이 5 MB/s 로 떨어지며, 대체 화면 진입(`?1049h`)을
삼키고 중첩 승격 신호(DCS)를 넘기지 않는다(pytmux-1026 계열의 실측). 서버는 그 두 파일을
`PYTMUX_CONPTY_DIR` → **이진 옆** → 이진 옆의 `conpty/` 차례로 찾는다(`crates/pty/src/win/host.rs`
`ConptyHost::from_env` · `crates/server/src/core/hub.rs` `conpty_host`). 그래서 배포물에서는 서버
이진 옆의 `conpty/` 에 두 파일이 놓여 있어야 한다 — 이 스크립트가 그 자리를 채운다.

# 어디서 가져오나 — 결정

**pywinpty 휠이 싣고 오는 것**을 쓴다(Microsoft Terminal 의 재배포본 `Microsoft.Windows.Console.ConPTY` ·
MIT · 둘 다 Microsoft 의 Authenticode 서명이 붙어 있다). 시스템 conhost 는 위의 까닭으로 고르지
않았고, Windows Terminal 설치본의 것은 판이 상자마다 달라 배포물의 바이트가 굽는 상자를 탄다.

⛔ **바이트를 해시로 고정한다**(`PINNED`). 어느 상자의 어느 pywinpty 에서 모으든 배포물에 들어가는
것은 같은 두 파일이고, 다른 판이 깔린 상자에서는 **조용히 다른 것을 싣는 대신 멈춘다**. 판을 올릴
때는 `PINNED` 와 `VERSION` 을 같이 고치고 Rust 서버의 ConPTY 시험(`PYTMUX_TEST_CONPTY_DIR`)을 다시
돌린다.

찾는 차례: ① 이미 놓인 `client/build/conpty/`(맞으면 할 일이 없다 — 러너와 사람이 같은 바이트를
다시 쓰지 않는다) → ② `--from DIR` → ③ 이 스크립트를 돌리는 파이썬에 깔린 pywinpty(`winpty` 패키지
폴더). 내려받지 않는다 — 굽는 자리가 네트워크에 매달리지 않게.

# 고지

두 파일의 저작권 고지는 `client/runtime/licenses/microsoft-terminal-LICENSE.txt` 이고
`third_party_notices.py` 의 `BUNDLED`(`ships`)가 `THIRD-PARTY-NOTICES.md` 에 싣는다. 그쪽의
`--check` 는 `client/build/` 에 신고 안 된 남의 파일이 놓이면 운다.
"""

import argparse
import hashlib
import importlib.util
import os
import shutil
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # client/
OUT = os.path.join(HERE, "build", "conpty")

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="backslashreplace")
    except (AttributeError, ValueError):
        pass

# 고정한 판. Microsoft Terminal 1.24 의 ConPTY 재배포본 — pywinpty 3.0.5(win_amd64) 휠의
# `winpty/` 에 든 것이다(두 파일의 FileVersion = 1.24.2605.12001).
VERSION = "Windows Terminal 1.24.2605.12001 (pywinpty 3.0.5 win_amd64 휠에 동봉)"
PINNED = {
    "conpty.dll": "c46dcd04f52b97f6a8cf53e8f547c85a821660bed18de2b3344afcd4a8389ad6",
    "OpenConsole.exe": "47828c3fe080212f69dfdb39ab3673170fcc7445924c76fe003cefd18247dd5d",
}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verdict(folder, pinned=None):
    """`folder` 의 두 파일이 고정한 바이트인가 → 어긋난 것의 `[(이름, 사유)]`(비면 맞다)."""
    bad = []
    for name, want in sorted((pinned or PINNED).items()):
        path = os.path.join(folder, name)
        if not os.path.isfile(path):
            bad.append((name, "없다"))
            continue
        got = sha256(path)
        if got != want:
            bad.append((name, f"sha256 이 다르다({got[:16]}… != {want[:16]}…)"))
    return bad


def installed_pywinpty():
    """이 파이썬에 깔린 pywinpty 의 `winpty` 패키지 폴더. 없으면 `None`(import 하지 않는다)."""
    try:
        spec = importlib.util.find_spec("winpty")
    except (ImportError, ValueError):
        return None
    if spec is None or not spec.origin:
        return None
    return os.path.dirname(spec.origin)


def pick_source(candidates, pinned=None):
    """후보 폴더를 차례로 보고 **두 파일이 다 맞는** 첫 폴더를 고른다 → `(폴더|None, 거절 사유들)`."""
    refused = []
    for label, folder in candidates:
        if not folder:
            continue
        bad = verdict(folder, pinned)
        if not bad:
            return folder, refused
        refused.append(f"{label}({folder}): " + ", ".join(f"{n} {why}" for n, why in bad))
    return None, refused


def bundle(out=OUT, given=None, pinned=None, installed=installed_pywinpty):
    """두 파일을 `out` 에 놓는다 → `(rc, 사람이 읽을 줄들)`."""
    if not verdict(out, pinned):
        return 0, [f"OK: {out} 이 이미 고정한 바이트다 — 그대로 둔다"]
    source, refused = pick_source(
        [("--from", given), ("깔린 pywinpty", None if given else installed())], pinned)
    if source is None:
        lines = ["FAIL: 고정한 판의 conpty.dll · OpenConsole.exe 를 못 찾았다 — 싣지 않는다",
                 f"  고정한 판: {VERSION}"]
        lines += [f"  · {r}" for r in refused] or ["  · 볼 자리가 없다(pywinpty 가 안 깔려 있다)"]
        lines += ["  → `pip install pywinpty==3.0.5` 뒤 다시 돌리거나 `--from <두 파일이 든 폴더>`",
                  "  → 판을 올리는 것이면 이 파일의 PINNED · VERSION 을 같이 고친다"]
        return 1, lines
    os.makedirs(out, exist_ok=True)
    for name in sorted(pinned or PINNED):
        shutil.copyfile(os.path.join(source, name), os.path.join(out, name))
    bad = verdict(out, pinned)                       # 놓은 것을 같은 자로 다시 잰다
    if bad:
        return 1, ["FAIL: 놓은 파일이 고정한 바이트가 아니다: "
                   + ", ".join(f"{n} {why}" for n, why in bad)]
    return 0, [f"OK: {out} ← {source}", f"  {VERSION}"]


def main():
    ap = argparse.ArgumentParser(description="Windows 배포물의 번들 ConPTY 를 모은다")
    ap.add_argument("--out", default=OUT, help="놓을 폴더(기본 client/build/conpty)")
    ap.add_argument("--from", dest="given", default=None,
                    help="두 파일이 든 폴더(없으면 이 파이썬에 깔린 pywinpty)")
    ap.add_argument("--check", action="store_true", help="놓인 것이 고정한 바이트인지만 본다")
    args = ap.parse_args()

    if args.check:
        bad = verdict(args.out)
        if bad:
            print(f"FAIL: {args.out} 이 고정한 번들 ConPTY 가 아니다: "
                  + ", ".join(f"{n} {why}" for n, why in bad), file=sys.stderr)
            return 1
        print(f"OK: {args.out} — {VERSION}")
        return 0
    rc, lines = bundle(args.out, args.given)
    for line in lines:
        print(line, file=sys.stderr if rc else sys.stdout)
    return rc


if __name__ == "__main__":
    sys.exit(main())
