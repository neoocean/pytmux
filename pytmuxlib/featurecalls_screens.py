"""서버가 **지어 보내는** 화면·셀·배지 기제의 라우팅 표 (pytmux-810 S11).

GUI 가 기능을 받는 길 — 서버가 화면 스펙(`plugin_screen`)·셀 런(`plugin_cells`)·딤(`plugin_dim_panes`)·
네이티브 상태(`plugin_native`)·클릭존과 키(`plugin_triggers`)·오버레이 동작(`plugin_overlay_action`)·
상태줄 배지(`plugin_badges`)를 **한 번 지어 두 클라가 같은 것을 그리게 하는** 기제 — 는 남는다.
걷은 것은 그 기제가 «누가 응답할지 기능 열넷을 돌며 묻던» 레지스트리 순회뿐이다(종전
`plugins.Registry.plugin_*`). 여기서는 담당을 **적어 둔다**.

# 이름

함수 이름은 와이어 훅 이름 그대로다(`plugin_screen` …). 와이어 메시지·액션 이름·스펙 모양은
바꾸지 않는다(사용자 결정 D1 — 이름 정리는 S19). 그래서 코어의 호출 자리를 재는 시험
(`test_plugin_screen` 의 «닫혔다를 흘리는 자리가 하나») 과 GUI 대장의 다리 이름
(`client/scripts/gen_feature_surface.py` 가 이 파일의 최상위 `def plugin_*` 를 AST 로 읽는다)이 그대로 산다.

# 화면 — «이름/id → 담당» 표

`plugin_screen` 의 요청은 두 모양뿐이다 — 열기(`do == "open"` · `name`)와 화면 안 동작(`id`).
담당마다 여는 이름과 화면 id 를 [`SCREEN_OWNERS`] 에 적고, 둘을 각각 «키 → 담당» dict 로 편다.
⛔ **키가 두 담당에 걸리면 import 가 넘어진다**(`_index`). 종전 순회는 «첫 non-None» 이었다 —
표가 서로 겹치지 않고 각 담당이 제 표 밖 키에는 `None` 을 돌려주므로(시험이 둘 다 잰다) 표를
보는 것과 순회가 **같은 답**을 낸다.

종전 순회에서 걷은 것 둘:

- `plugin_reopen`(«남의 화면으로 넘긴다» · `Registry._reopen`) — 그 응답을 내는 기능이 0 이었다
  (죽은 길). mdir 의 `F10`(트리 → ncd)은 ncd 를 직접 부른다(`mdir/__init__.py` `do == "tree"`).
- 비담당 기능의 곁일 — mdir·ncd 는 이름을 보기 **전에** `state.setdefault(...)` 를 해서, 남의 화면
  요청이 지나가기만 해도 그 클라 보관함에 빈 칸이 생겼다. 와이어에는 안 나가는 칸이다.

# 오버레이·배지 — 와이어 이름 + 차례 튜플

셀·딤·네이티브·트리거·오버레이 동작·배지는 **실린 것 전부**를 차례대로 부른다(첫 처리자 채택이
아니다 — 오버레이 동작만 «처음 참» 에서 멈춘다). 차례는 종전 순회 차례
(`features.FEATURE_PACKAGES`) 그대로이고, `plugin_native`·`plugin_triggers`·`plugin_badges` 가 찍는
이름(종전 `p.name`)은 튜플의 글자다 — 그 글자가 와이어에 실리므로 기능의 `name` 과 같아야 한다
(시험이 잰다).

예외는 종전처럼 **삼키지 않는다** — 가드는 부르는 쪽(serverio `plugin_triggers`·`plugin_cells`
자리)에 있고 그대로다. 배지에는 가드가 없었고 여기서도 새로 넣지 않는다.

차례·표를 재는 시험: `tests/test_featurecalls_screens.py`.

# 무게

⛔ 모듈 머리에서 아무것도 import 하지 않는다(`featurecalls_life` 와 같은 규율) — 서버 프로세스가
읽는다. 기능 모듈은 부를 때 지연 import 한다.
"""
from __future__ import annotations

#: 와이어 이름(기능 모듈의 `NAME` · 옛 `PLUGIN.name`) → 모듈 경로. 부를 때만 import 한다.
_MODULES = {
    "calendar": "pytmuxlib.overlays.calendar",
    "claude-code": "pytmuxlib.claude",
    "claude-name-sync": "pytmuxlib.claude.namesync",
    "claude-prompt-history": "pytmuxlib.claude.prompthistory",
    "claude-resume": "pytmuxlib.claude.resume",
    "claude-token-usage-view": "pytmuxlib.claude.usageview",
    "clock": "pytmuxlib.overlays.clock",
    "ime-indicator": "pytmuxlib.ime",
    "mdir": "pytmuxlib.mdir",
    "ncd": "pytmuxlib.ncd",
    "p4-show-submitted-changelists": "pytmuxlib.p4changes",
    "rec": "pytmuxlib.rec",
}


def _feature(name):
    """와이어 이름 → 그 기능 **모듈**(훅은 모듈 최상위 함수다 · pytmux-812 S13)."""
    import importlib
    return importlib.import_module(_MODULES[name])


# ---- 화면(Tier C) ----

#: (담당, 여는 이름들, 화면 id 들) — 차례는 종전 순회 차례. 글자는 각 기능의 표와 같아야 한다
#: (claude: `turnspanel.NAMES`·`_USAGE_PANEL`·`screenspec` 이름 표 / `turnspanel.IDS`·`screenspec.IDS` ·
#: namesync: `screenspec.NAMES` / `SID`·`FORM_ID` · prompt-history `_OPEN_ALIASES` · resume `_ALIASES` ·
#: mdir `ARC_ID`·`OW_ID` · p4changes `_ALIASES`) — 시험이 대조한다.
SCREEN_OWNERS = (
    ("claude-code",
     ("claude-turns", "turns",
      "prompt-clear-queue", "pc-queue", "claude-settings", "claude-detail", "plan-detail",
      "model", "model-config", "claude-model", "claude-token-log", "token-usage",
      "claude-token-machines", "token-machines", "usage-panel", "usage-limits", "limits",
      "claude-warn-history", "claude-warns", "warn-history",
      "claude-token-period", "token-period", "claude-token-sessions", "token-sessions",
      "claude-perm-mode", "claude-remote-control"),
     ("claude-turns", "claude-turn-detail",
      "pc-queue", "claude-settings", "model", "claude-token-log", "claude-token-machines",
      "claude-usage-panel", "claude-warn-history", "claude-token-period",
      "claude-token-sessions", "claude-perm-mode", "claude-remote-control")),
    ("claude-name-sync", ("namesync", "nsync"), ("namesync", "namesync-form")),
    ("claude-prompt-history", ("prompt-history", "prompts", "ph"), ("prompt-history",)),
    ("claude-resume", ("claude-resume", "claude-sessions", "cr"), ("claude-resume",)),
    ("mdir", ("mdir", "m"), ("mdir", "mdir-arc", "mdir-ow")),
    ("ncd", ("ncd", "nc"), ("ncd",)),
    ("p4-show-submitted-changelists", ("p4changes", "submitted", "p4-changes"),
     ("p4changes",)),
)


def _index(col):
    """`SCREEN_OWNERS` 의 한 칸(1 = 여는 이름 · 2 = 화면 id)을 «키 → 담당» 으로 편다.
    ⛔ 키가 두 담당에 걸리면 넘어진다 — 그때 표는 순회와 다른 답을 낸다."""
    out = {}
    for row in SCREEN_OWNERS:
        for key in row[col]:
            if key in out:
                raise ValueError(f"화면 키 {key!r} 가 {out[key]} 와 {row[0]} 둘에 걸린다")
            out[key] = row[0]
    return out


#: 여는 이름 → 담당 · 화면 id → 담당.
SCREEN_BY_NAME = _index(1)
SCREEN_BY_ID = _index(2)

#: 화면이 값을 남기고 닫혔을 때 듣는 기능(ncd 트리 → mdir 이동 · pytmux-207).
SCREEN_CLOSED = ("mdir",)


def _owner(table, key):
    # 와이어 값이다 — 목록 같은 해시 불가 값이 와도 넘어지지 않게(종전 `in 튜플` 비교와 같은 답).
    return table.get(key) if isinstance(key, str) else None


def plugin_screen(server, sess, req):
    """화면 요청(열기 `{"do":"open","name",…}` · 동작 `{"id","do",…}`)을 담당 하나에 넘긴다.

    돌려주는 것은 담당의 값 그대로다(스펙 dict · 목록 · awaitable · `None`). 담당이 없으면
    `None` — 부르는 쪽(servercmd `_plugin_screen_reply`)이 «화면 스펙 없음» 알림을 낸다."""
    if req.get("do") == "open":
        owner = _owner(SCREEN_BY_NAME, req.get("name"))
    else:
        owner = _owner(SCREEN_BY_ID, req.get("id"))
    if owner is None:
        return None
    return _feature(owner).plugin_screen(server, sess, req)


def plugin_screen_closed(server, sess, req, closed) -> list:
    """한 화면이 값을 남기고 닫혔다(`closed` = 나가는 `plugin_screen_close`) — 듣는 기능이 낸
    새 스펙(또는 awaitable)의 목록. 아무도 안 집으면 빈 목록."""
    out = []
    for name in SCREEN_CLOSED:
        got = _feature(name).plugin_screen_closed(server, sess, req, closed)
        if got is not None:
            out.append(got)
    return out


# ---- 오버레이(Tier B/D) ----

#: 셀 런을 내는 기능과 그 차례(런 목록을 이어 붙인다).
CELLS = ("calendar", "claude-token-usage-view", "clock", "ime-indicator")
#: 뒤를 흐리게 할 패널을 내는 기능.
DIM = ("calendar", "claude-token-usage-view", "clock")
#: 네이티브 상태를 내는 기능 — 값은 이 이름을 키로 실린다.
NATIVE = ("calendar", "clock")
#: 클릭존·키를 내는 기능 — 항목마다 이 이름이 찍힌다.
TRIGGERS = ("calendar", "claude-code")
#: 클라가 돌려보낸 동작 이름을 해석하는 기능(처음 참에서 멈춘다).
OVERLAY_ACTION = ("calendar",)
#: 상태줄 배지를 내는 기능 — 배지마다 이 이름이 찍힌다.
BADGES = ("claude-code", "rec")


def plugin_cells(server, sess, req) -> list:
    """이 클라의 화면 사정(`req`)에 얹을 셀 런 — 기능 차례대로 이어 붙인다."""
    runs = []
    for name in CELLS:
        got = _feature(name).plugin_cells(server, sess, req)
        if got:
            runs.extend(got)
    return runs


def plugin_dim_panes(server, sess, req) -> list:
    """오버레이가 뒤를 흐리게 할 패널 id 들."""
    out = []
    for name in DIM:
        got = _feature(name).plugin_dim_panes(server, sess, req)
        if got:
            out.extend(got)
    return out


def plugin_native(server, sess, req) -> dict:
    """스스로 그리는 클라에 줄 상태 — `{기능 이름: {패널 id: 상태}}`(빈 것은 안 싣는다)."""
    out = {}
    for name in NATIVE:
        got = _feature(name).plugin_native(server, sess, req)
        if got:
            out[name] = got
    return out


def plugin_triggers(server, sess, req) -> dict:
    """클릭존·키 — 항목마다 그것을 낸 기능의 이름(`name`)을 찍는다."""
    zones, keys = [], []
    for name in TRIGGERS:
        got = _feature(name).plugin_triggers(server, sess, req) or {}
        for item in (got.get("zones") or []):
            zones.append({**item, "name": name})
        for item in (got.get("keys") or []):
            keys.append({**item, "name": name})
    return {"zones": zones, "keys": keys}


def plugin_overlay_action(server, sess, req) -> bool:
    """클라가 돌려보낸 이름(`do`)을 그 오버레이 상태에 적용한다 — 누가 집었으면 True."""
    for name in OVERLAY_ACTION:
        if _feature(name).plugin_overlay_action(server, sess, req):
            return True
    return False


# ---- 상태줄(Tier B ③) ----

def plugin_badges(server, sess, msg) -> list:
    """status 메시지(`msg`, 읽기 전용)로 지은 배지 목록 — 배지마다 낸 기능의 이름을 찍는다."""
    out = []
    for name in BADGES:
        got = _feature(name).plugin_badges(server, sess, msg)
        for item in (got or []):
            out.append({**item, "name": name})
    return out
