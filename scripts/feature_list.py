"""기능 패키지 목록을 **소스에서(AST)** 읽는 한 자리 — 보조 도구용(플러그인 제거 S16 · pytmux-815).

도구들(문서 빌드·런타임 자산 시험 …)은 정본을 import 하지 않고 목록만 읽는다 — Textual 없는
상자에서도 돌아야 하고, 기능 객체(`PLUGIN`)는 S13 에서 사라진다. 모듈 경로(`pytmuxlib.ncd`)만 쓴다.

목록의 자리는 앞에서부터 본다:
  1. `pytmuxlib/features.py` 의 `FEATURE_PACKAGES` — 정본(플러그인 제거 S13a).
  2. `pytmuxlib/plugins/__init__.py` 의 `PLUGIN_MODULES` — 그것이 아직 없는 트리.
⛔ S13b(레지스트리 삭제)가 2 를 지운다 — 그때 `plugins/__init__.py` 도 사라진다.
"""
from __future__ import annotations

import ast
import os

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

FEATURE_LIST_SOURCES = (
    (("pytmuxlib", "features.py"), "FEATURE_PACKAGES"),
    (("pytmuxlib", "plugins", "__init__.py"), "PLUGIN_MODULES"),   # S13b 가 지운다
)


def feature_modules(repo: str = REPO) -> tuple[str, ...]:
    """기능 패키지 모듈 경로들(정본 차례 그대로). 못 읽으면 빈 튜플 — 부르는 쪽이 비었음을 본다."""
    for parts, name in FEATURE_LIST_SOURCES:
        try:
            with open(os.path.join(repo, *parts), encoding="utf-8") as fp:
                tree = ast.parse(fp.read())
        except (OSError, SyntaxError):
            continue
        for node in tree.body:
            targets = (node.targets if isinstance(node, ast.Assign)
                       else [node.target] if isinstance(node, ast.AnnAssign) else [])
            if any(isinstance(t, ast.Name) and t.id == name for t in targets) and node.value:
                try:
                    mods = ast.literal_eval(node.value)
                except ValueError:
                    continue
                return tuple(m for m in mods if isinstance(m, str))
    return ()


def feature_dirs(repo: str = REPO) -> list[str]:
    """기능 패키지의 저장소 상대 디렉터리(`pytmuxlib/claude/usageview` …)."""
    return [m.replace(".", "/") for m in feature_modules(repo)]


if __name__ == "__main__":
    for m in feature_modules():
        print(m)
