"""타이핑 찾기(speed search)의 **뛰기 규칙** 한 벌 — UI 무의존 순수 함수.

# 왜 코어에 있나 (pytmux-611·612)

정본 ncd(`ncd/screen.py:_NcdView._jump`)와 — pytmux-1057 에서 은퇴하기 전까지는 — 파일 관리자
mdir 이 같은 규칙을 각자 들고 있었다(두 플러그인은 서로를 import 못 했다). 그리고 GUI 클라(Rust)가
같은 규칙을 한 벌 더 든다(`base::screens::typeahead_jump`). 여러 벌이 조용히 갈리지 않게 규칙을
여기 한 곳에 두고, `client/scripts/gen_typeahead_fixture.py` 가 이 함수로 뽑은 사례를
Rust 쪽 자(`proto/tests/typeahead_conformance.rs`)가 맞댄다.
"""
from __future__ import annotations


def find_jump(names, start: int, query: str):
    """`query` 로 뛸 줄 번호 — 없으면 `None`.

    지금 줄(`start`)부터 감아 돌며 **접두 일치를 먼저**, 없으면 **포함 일치**(대소문자
    무시). 이름이 빈(`""`·`None`) 줄은 건너뛴다 — 찾기가 안 볼 줄(상위 `..` 같은 것)은
    빈 이름으로 실린다.
    """
    n = len(names)
    if not query or not n:
        return None
    q = query.lower()
    start = max(0, min(int(start), n - 1))
    for match_prefix in (True, False):
        for off in range(n):
            i = (start + off) % n
            name = names[i]
            if not name:
                continue
            name = name.lower()
            if (name.startswith(q) if match_prefix else q in name):
                return i
    return None
