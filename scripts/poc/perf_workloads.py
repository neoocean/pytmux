#!/usr/bin/env python3
"""서버 성능 고정 워크로드 생성기(pytmux-897 · M0-a).

시나리오 문서 `pytmux/server-latency-throughput-scenario-2026-12-09` §5.1 의 W1~W3 를
**결정적인 바이트열**로 만든다 — 같은 인자면 언제나 같은 바이트다(난수·시각·환경을 안
읽는다). 측정 진입점은 `scripts/srvperf.py` 이고, 이 모듈은 그 밖에서도(프로파일러·
제거 실험) 같은 입력을 쓰도록 생성기만 둔다. 이웃한 `feed_profile.py` 의 claude_busy·
plain_cat 생성기를 그대로 재사용한다(종전 수치와 같은 입력).

워크로드(이름 → 무엇):
  plain            W1 — 80자 줄 스크롤(main 화면 · SGR 없음)
  color-ansi16     W2 — 빌드 로그 꼴(줄당 SGR 10개쯤 · 16색)
  color-256        W2 — 같은 꼴 · 256색(38;5;N)
  color-truecolor  W2 — 같은 꼴 · 트루컬러(38;2;R;G;B)
  color-dense      W2 — 글자마다 SGR(lolcat 류 최악)
  claude_busy      W3 — alt 화면 풀 리페인트(스피너·토큰 푸터)

크기는 `nbytes` 목표를 **넘는 첫 줄/프레임 경계**에서 끊는다 — 이스케이프 시퀀스를 반쯤
자르지 않는다(자르면 파서가 다른 길을 탄다).
"""
from __future__ import annotations

import hashlib
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import feed_profile as _fp  # noqa: E402  (scripts/poc/feed_profile.py)


def gen_plain(nbytes: int) -> bytes:
    """W1 — 80자 줄(행 번호 + x) 스크롤. 줄 끝은 CRLF(셸 출력과 같다)."""
    out = bytearray()
    i = 0
    while len(out) < nbytes:
        out += (f"{i:7d}  " + "x" * 71).encode() + b"\r\n"
        i += 1
    return bytes(out)


def _color_line(i: int, kind: str) -> str:
    if kind == "ansi16":
        return (f"\x1b[32mINFO\x1b[0m \x1b[36msrc/module_{i % 97}/file_{i % 13}.rs\x1b[0m:"
                f"\x1b[33m{i % 900}\x1b[0m \x1b[1;31merror\x1b[0m: mismatched types "
                f"\x1b[1mexpected\x1b[0m `u32` found `String` {i}\r\n")
    if kind == "256":
        return (f"\x1b[38;5;{i % 200 + 16}mINFO\x1b[0m \x1b[38;5;244msrc/module_{i % 97}/"
                f"file_{i % 13}.rs\x1b[0m:\x1b[38;5;220m{i % 900}\x1b[0m "
                f"\x1b[1;38;5;196merror\x1b[0m: mismatched types \x1b[1mexpected\x1b[0m "
                f"`u32` found `String` {i}\r\n")
    if kind == "truecolor":
        return (f"\x1b[38;2;{i % 255};120;40mINFO\x1b[0m \x1b[38;2;90;90;{i % 255}m"
                f"src/module_{i % 97}/file_{i % 13}.rs\x1b[0m:\x1b[33m{i % 900}\x1b[0m "
                f"\x1b[1;38;2;255;0;0merror\x1b[0m: mismatched types \x1b[1mexpected\x1b[0m "
                f"`u32` found `String` {i}\r\n")
    raise ValueError(kind)


def gen_color(nbytes: int, kind: str) -> bytes:
    """W2 — 빌드 로그 꼴 색 출력. kind = ansi16 · 256 · truecolor."""
    out = bytearray()
    i = 0
    while len(out) < nbytes:
        out += _color_line(i, kind).encode()
        i += 1
    return bytes(out)


def gen_dense(nbytes: int) -> bytes:
    """W2 — 글자마다 256색 SGR(100글자/줄)."""
    out = bytearray()
    i = 0
    while len(out) < nbytes:
        out += b"".join(b"\x1b[38;5;%dm%c" % (16 + (i + k) % 200, 65 + k % 26)
                        for k in range(100)) + b"\x1b[0m\r\n"
        i += 1
    return bytes(out)


def gen_claude_busy(nbytes: int, cols: int = 200, rows: int = 50) -> bytes:
    """W3 — alt 화면 풀 리페인트. 프레임 수를 목표 크기에 맞춘다(feed_profile 재사용)."""
    one = len(_fp.gen_claude_busy(cols, rows, 1))
    return _fp.gen_claude_busy(cols, rows, max(1, -(-nbytes // one)))


#: 이름 → (워크로드 번호, 설명, 생성기(nbytes, cols, rows)). 순서가 곧 리포트 순서다.
STREAMS = {
    "plain": ("W1", "80자 줄 스크롤", lambda n, c, r: gen_plain(n)),
    "color-ansi16": ("W2", "빌드 로그 꼴 · 16색", lambda n, c, r: gen_color(n, "ansi16")),
    "color-256": ("W2", "빌드 로그 꼴 · 256색", lambda n, c, r: gen_color(n, "256")),
    "color-truecolor": ("W2", "빌드 로그 꼴 · 트루컬러",
                        lambda n, c, r: gen_color(n, "truecolor")),
    "color-dense": ("W2", "글자마다 SGR", lambda n, c, r: gen_dense(n)),
    "claude_busy": ("W3", "alt 화면 풀 리페인트", lambda n, c, r: gen_claude_busy(n, c, r)),
}


def generate(name: str, nbytes: int, cols: int = 200, rows: int = 50) -> bytes:
    """이름으로 워크로드 바이트를 만든다(모르는 이름은 KeyError)."""
    return STREAMS[name][2](int(nbytes), cols, rows)


def digest(data: bytes) -> str:
    """워크로드 지문(sha256 앞 16자) — 리포트에 실어 «같은 입력을 쟀나»를 대조한다."""
    return hashlib.sha256(data).hexdigest()[:16]


#: 키 에코(W5 프로세스 안 대용)의 준비 화면: 색 이력 위에 셸 프롬프트 한 줄.
def echo_prelude(cols: int = 200, rows: int = 50) -> bytes:
    return (_fp.gen_claude_busy(cols, rows, 1) + b"\x1b[?1049l"
            + gen_color(20000, "256") + b"\x1b[32muser@box\x1b[0m:~$ ")


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")   # Windows cp1252 콘솔
    except (AttributeError, ValueError, OSError):
        pass
    for _name, (_w, _desc, _fn) in STREAMS.items():
        _d = generate(_name, 1_000_000)
        print(f"{_w} {_name:16s} {len(_d):>9d} B  {digest(_d)}  {_desc}")
