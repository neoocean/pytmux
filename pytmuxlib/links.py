"""패널 글의 링크를 **여는** 자리 — 정본 TUI 쪽 한 벌(pytmux-783 · 허용 목록 pytmux-22).

# 왜 따로 모듈인가

허용 목록은 «찾는 자리»와 «여는 자리»가 **같은 표**를 봐야 한다(틈이 곧 통로다 — 패널 출력은
남이 만든 글이다). 네이티브 클라의 그 표는 `client/crates/base/src/spans.rs` `is_openable` 이고
여기 `is_openable` 이 그 동형이다. 두 구현은 `client/scripts/gen_links_fixture.py` →
`crates/proto/tests/links_conformance.rs` 가 같은 표본으로 대조한다(갈리면 게이트가 운다).

# 서버는 좁히지 않는다

서버(`vtparse.osc8_uri`)는 모양(길이·제어 문자·스킴 유무)만 거르고 스킴은 그대로 싣는다.
어느 스킴을 여나는 **여는 쪽 한 곳**의 결정이다 — 서버까지 목록을 들면 두 벌이 된다.
그래서 클라는 와이어의 `ln` 을 **믿지 않는다**(페더레이션 상류는 신뢰 경계 밖이다).
"""
from __future__ import annotations

import re

#: 여는 스킴 — **허용 목록**이다(막는 목록은 늘 다음 것이 새로 생긴다). `spans.rs` `SCHEMES` 와 같다.
SCHEMES = ("https://", "http://")

# 오프너에 넘길 수 없는 글자 — 공백·제어 문자·따옴표(`proto::info::url_for_opener` 와 같은 판정).
_BAD = re.compile(r'[\x00-\x20\x7f-\x9f"]')


def is_openable(url) -> bool:
    """이 주소를 **열어도 되나**. 스킴만 있고 대상이 없으면 거짓."""
    if not isinstance(url, str):
        return False
    for s in SCHEMES:
        if url.startswith(s):
            return len(url) > len(s)
    return False


def safe_link(url):
    """셀에 링크로 **얹어도 되는** 값이면 그 값, 아니면 ``None``.

    얹는 값은 바깥 단말로 OSC 8 이 되어 나간다(Textual `Strip.render`) — 제어 문자가 남으면
    패널 앱이 바깥 단말에 임의 시퀀스를 밀어 넣는 통로가 된다. 열 수 없는 주소도 안 얹는다
    (밑줄을 그어 놓고 눌러도 안 열리면 그 밑줄이 거짓말이다)."""
    if not is_openable(url) or _BAD.search(url):
        return None
    return url


def _system_open(url: str) -> bool:
    """OS 기본 브라우저로 연다. 시험은 이 이름을 갈아 끼워 «OS 호출 대역»으로 잰다."""
    import webbrowser
    try:
        return bool(webbrowser.open(url, new=2))
    except Exception:
        return False


def open_link(url) -> bool:
    """링크를 연다 — 여는 자리에서 **허용 목록을 다시 본다**. 열었으면 참."""
    if safe_link(url) is None:
        return False
    return _system_open(url)
