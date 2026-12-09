"""콘텐츠 탭 kind 등록부(pytmux-742 · 시나리오 `pytmux/info-tab-scenario-2026-12-05` §3.3).

콘텐츠 탭 = 셸 PTY 없이 pytmux 가 스스로 내용을 그리는 탭. 이 모듈은 «어떤 kind 가
있고, 그 kind 의 제목·서버 자료·폴백 글을 누가 주는가» 만 안다.

provider 는 아래 셋을 가진 객체(모듈도 된다)다::

    title: str                                  # 탭 이름
    data(server) -> dict                        # JSON 가능한 서버 자료(`request_content` 회신)
    fallback_lines(server, cols) -> list[str]   # 옛 클라·capture-pane 이 읽는 평문 요약

내장 kind 는 **지연 import** 한다(`_BUILTIN`) — 그 모듈이 없어도 서버는 뜨고 그 kind 만
거절된다(`get` 이 None). 모듈은 import 되면서 `register(kind, provider)` 를 부른다.
"""

from __future__ import annotations

import importlib
import re

#: 내장 kind → 그 kind 를 등록하는 모듈. 모듈이 없으면 그 kind 만 없는 것이다.
_BUILTIN = {"about": "pytmuxlib.about", "release-note": "pytmuxlib.releasenotes"}

_PROVIDERS: dict = {}

_KIND_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


def valid_kind(kind) -> bool:
    """와이어에서 온 kind 문자열이 모양 규칙을 지키는가(신뢰 불가 입력 방어)."""
    return isinstance(kind, str) and bool(_KIND_RE.match(kind))


def register(kind: str, provider) -> None:
    """kind 에 provider 를 건다(같은 kind 를 다시 걸면 덮는다)."""
    if not valid_kind(kind):
        raise ValueError(f"잘못된 콘텐츠 kind: {kind!r}")
    _PROVIDERS[kind] = provider


def unregister(kind: str) -> None:
    _PROVIDERS.pop(kind, None)


def get(kind):
    """kind 의 provider. 모르는 kind·모듈 부재·import 실패면 None."""
    if not valid_kind(kind):
        return None
    prov = _PROVIDERS.get(kind)
    if prov is not None:
        return prov
    mod = _BUILTIN.get(kind)
    if mod:
        try:
            importlib.import_module(mod)
        except Exception:                       # noqa: BLE001 — 부재든 결함이든 그 kind 만 거절
            return None
        return _PROVIDERS.get(kind)
    return None


def kinds() -> list:
    """지금 등록된 kind(지연 import 를 일으키지 않는다)."""
    return sorted(_PROVIDERS)
