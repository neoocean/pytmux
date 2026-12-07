"""실리는 기능 패키지의 **정적 목록**과 기동 시 import (pytmux-812 S13).

# 무엇인가

기능(블록·달력·Claude·시계·IME·mdir·ncd·p4·REC …)은 코어 패키지다 — 늘 실리고, 코어는
각 기능의 **모듈 함수**를 직접 부른다(`featurecalls_life`·`featurecalls_io`·
`featurecalls_screens`·`clientfeatures`). 종전의 `PLUGIN` 싱글턴 객체(S13a)와 그것을 훑던
레지스트리(`pytmuxlib/plugins/__init__.py` 의 `Registry` · S13b)는 지워졌다 — 되살아나면
`tests/test_plugins_retired.py` 가 운다.

그래서 이 모듈이 하는 일은 둘뿐이다.

- `FEATURE_PACKAGES` — 기능 패키지의 모듈 경로. 차례는 옛 `PLUGIN_MODULES` 그대로다(옛
  디렉터리 이름 정렬). 차례표(`featurecalls_*`·`clientfeatures`·`tooltable`)와 생성기가
  이 차례 위에 서 있고, 시험이 그 둘을 대조한다.
- `import_all()` — 목록을 차례대로 **정적으로** import 한다. 서버(`Server.__init__`)와 정본
  클라(`PytmuxClient.__init__`)가 기동에서 부른다.

# 깨진 기능은 기동에서 크게 넘어진다 (SC9)

⛔ import 실패를 **삼키지 않는다.** 종전 레지스트리 이전의 `pkgutil.iter_modules` 훑기는
import 가 깨진 기능을 조용히 건너뛰었다 — 깨진 기능이 오류가 아니라 침묵으로 빠졌다.
코어의 호출 자리가 기능을 **필요할 때 지연 import** 하므로(무게 규율), 기동에서 한 번
전부 읽어 두지 않으면 문법 오류가 첫 호출(30Hz 스캔 한복판 등)까지 숨는다.

# 무게

⛔ 이 모듈과 각 기능 패키지의 `__init__` 은 textual·rich 를 import 하지 않는다 — 서버
프로세스가 읽는다(시험이 잰다). 무거운 의존은 기능 안에서 실제로 필요할 때 지연 import 한다.
"""
from __future__ import annotations

import importlib

#: 기능 패키지의 모듈 경로 — **차례가 뜻이다**(옛 `pytmuxlib.plugins.PLUGIN_MODULES` 그대로).
#: 이름을 더하거나 빼는 것은 이 줄과 그 기능을 부르는 차례표를 함께 고치는 것이다.
FEATURE_PACKAGES = (
    "pytmuxlib.blocks", "pytmuxlib.overlays.calendar",
    "pytmuxlib.claude", "pytmuxlib.claude.exitbang",
    "pytmuxlib.claude.namesync", "pytmuxlib.claude.prompthistory",
    "pytmuxlib.claude.resume", "pytmuxlib.claude.usageview",
    "pytmuxlib.overlays.clock", "pytmuxlib.ime", "pytmuxlib.mdir", "pytmuxlib.ncd",
    "pytmuxlib.p4changes", "pytmuxlib.rec",
)


def import_all():
    """`FEATURE_PACKAGES` 를 차례대로 import 해 모듈 목록을 돌려준다.

    ⛔ 실패를 삼키지 않는다 — 문법 오류·빠진 의존은 그대로 올라가 기동을 넘어뜨린다."""
    return [importlib.import_module(name) for name in FEATURE_PACKAGES]
