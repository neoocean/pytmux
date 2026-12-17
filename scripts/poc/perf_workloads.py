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
  wide             W2 — 한글 문장 줄(넓은 글자 · 단어 사이 공백 · 줄마다 색 하나 · pytmux-925)
  claude_busy      W3 — alt 화면 풀 리페인트(스피너·토큰 푸터)

크기는 `nbytes` 목표를 **넘는 첫 줄/프레임 경계**에서 끊는다 — 이스케이프 시퀀스를 반쯤
자르지 않는다(자르면 파서가 다른 길을 탄다).
"""
from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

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


#: `wide` 의 낱말(한글 음절만 — 폭 2). 단어 사이는 ASCII 공백이라 넓은 글자 구간과 ASCII 구간이
#: 번갈아 든다(실제 한글 출력의 꼴).
_KO_WORDS = ("빌드", "결과를", "확인했습니다", "경고", "오류", "파일", "모듈을", "불러오는",
             "중입니다", "테스트", "통과", "실패", "건너뜀", "서버가", "응답했습니다", "설정")


def gen_wide(nbytes: int) -> bytes:
    """W2 — 한글 문장 줄(행 번호 + 낱말 14개쯤 · 200칸 안). 다섯 줄에 한 줄은 낱말 하나를
    색으로 칠한다(빌드 로그의 강조 꼴). pytmux-925: 이 칸이 없어 넓은 글자 피드 회귀를
    관문이 못 잡았다."""
    out = bytearray()
    i = 0
    n = len(_KO_WORDS)
    while len(out) < nbytes:
        words = [_KO_WORDS[(i * 7 + k * 3) % n] for k in range(14)]
        if i % 5 == 0:
            words[3] = f"\x1b[33m{words[3]}\x1b[0m"
        out += (f"{i:7d}  " + " ".join(words)).encode() + b"\r\n"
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
    "wide": ("W2", "한글 문장 줄 · 넓은 글자", lambda n, c, r: gen_wide(n)),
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


CLAUDE_FIXTURES = Path(_HERE).parents[1] / "tests" / "fixtures" / "claude"
SEARCH_NEEDLE = "pytmux-perf-needle"


def claude_update_frames(cols: int, rows: int) -> tuple[bytes, bytes]:
    """실제 busy 화면과 같은 화면에서 스피너 한 줄이 바뀐 프레임."""
    fixture = CLAUDE_FIXTURES / "busy.txt"
    if not fixture.is_file():
        both = _fp.gen_claude_busy(cols, rows, 2)
        first, second = both.removesuffix(b"\x1b[?1049l").rsplit(b"\x1b[H\x1b[2J", 1)
        return first, b"\x1b[H\x1b[2J" + second

    lines = fixture.read_text(encoding="utf-8").splitlines()[:rows]

    def repaint(lines):
        return b"\x1b[H\x1b[2J" + "\r\n".join(line[:cols - 2] for line in lines).encode()

    changed = [line.replace("✻", "✽").replace("15s", "16s") for line in lines]
    return b"\x1b[?1049h" + repaint(lines), repaint(changed)


def parser_stream(name: str, nbytes: int) -> bytes:
    """파서 비교는 같은 줄/화면을 목표 크기까지 완전한 단위로 반복한다."""
    units = {
        "parser-box": ("╔═╦═╗│╠═╬═╣│╚═╩═╝─┌┬┐└┴┘" * 4 + "\r\n").encode(),
        "parser-korean": (" ".join(_KO_WORDS) + "\r\n").encode(),
        "parser-mixed": ("INFO build 결과를 확인했습니다 · test 통과 · module 파일 설정 " * 2
                         + "\r\n").encode(),
    }
    if name == "parser-claude":
        first, second = claude_update_frames(200, 50)
        unit = first + second + b"\x1b[?1049l"
    else:
        unit = units[name]
    return unit * (-(-nbytes // len(unit)))


def history_stream(lines: int, rows: int) -> bytes:
    """번호가 다른 짧은 로그를 채우고 마지막 이력 행에만 검색어를 넣는다."""
    history = [f"{i:06d}  build complete" for i in range(lines - 1)]
    history.append(SEARCH_NEEDLE)
    return "\r\n".join(history + ["prompt"] * rows).encode()


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")   # Windows cp1252 콘솔
    except (AttributeError, ValueError, OSError):
        pass
    for _name, (_w, _desc, _fn) in STREAMS.items():
        _d = generate(_name, 1_000_000)
        print(f"{_w} {_name:16s} {len(_d):>9d} B  {digest(_d)}  {_desc}")
