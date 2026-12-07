"""서버 주도 화면·셀·배지 기제의 라우팅 표(pytmux-810 S11 · `pytmuxlib/featurecalls_screens.py`).

재는 것:

1. **차등 오라클** — 화면 요청마다 «표가 고른 담당» 이 «종전 레지스트리 순회(첫 non-None)» 가
   고르던 기능과 같고 같은 모양을 낸다. 순회의 참조 구현은 이 파일에 따로 적어 둔다(S13 이
   레지스트리를 지워도 대조가 산다).
2. **표** — 화면 키가 각 기능의 이름 표와 글자까지 같고, 두 담당에 걸리는 키가 없다. 튜플의 이름이
   기능의 `name`(와이어에 찍히는 글자)과 같고, 훅을 가진 기능 집합·차례가 종전 순회와 같다.
3. **차례·합치기·예외** — 셀·딤·네이티브·트리거·오버레이 동작·배지를 부르는 차례와 합치는 법,
   예외를 삼키지 않는다는 것(가드는 부르는 쪽 몫이다).
4. **호출 자리(AST 정적 게이트)** — 코어(servercmd·serverio)가 이 여덟 훅을 레지스트리가 아니라
   이 모듈로 부르고, 그 자리가 실제로 있다(값 만드는 함수만 재면 호출을 지워도 통과한다).
"""
import ast
import asyncio
import contextlib
import inspect
import os
import tempfile
from unittest.mock import MagicMock

from harness import patched
from pytmuxlib import featurecalls_screens as fs

#: 종전 순회 차례(옛 `plugins.PLUGIN_MODULES`) — 레지스트리를 안 거치고 이 표로 기능을 싣는다.
_OLD_ORDER = (
    "pytmuxlib.blocks", "pytmuxlib.overlays.calendar",
    "pytmuxlib.claude", "pytmuxlib.claude.exitbang",
    "pytmuxlib.claude.namesync", "pytmuxlib.claude.prompthistory",
    "pytmuxlib.claude.resume", "pytmuxlib.claude.usageview",
    "pytmuxlib.overlays.clock", "pytmuxlib.ime", "pytmuxlib.mdir", "pytmuxlib.ncd",
    "pytmuxlib.p4changes", "pytmuxlib.rec",
)

#: 이 단계가 레지스트리에서 걷은 훅 여덟.
_HOOKS = ("plugin_screen", "plugin_screen_closed", "plugin_cells", "plugin_dim_panes",
          "plugin_native", "plugin_triggers", "plugin_overlay_action", "plugin_badges")


def _features():
    import importlib
    return [importlib.import_module(m).PLUGIN for m in _OLD_ORDER]


# ---- 종전 순회의 참조 구현 (옛 `Registry.plugin_screen` — `_reopen` 은 내는 이가 없어 뺐다) ----

def _old_screen(feats, server, sess, req):
    for p in feats:
        fn = getattr(p, "plugin_screen", None)
        if fn is not None:
            resp = fn(server, sess, req)
            if resp is not None:
                assert not (isinstance(resp, dict) and resp.get("t") == "plugin_reopen"), \
                    "plugin_reopen 을 내는 기능이 생겼다 — 걷은 `_reopen` 길이 다시 필요하다"
                return resp
    return None


class _Offloaded:
    """`run_in_executor` 자리 — 일을 안 시킨다(파일시스템·p4 를 안 탄다)."""

    def __init__(self, fn):
        self.fn = fn

    def __await__(self):          # pragma: no cover — 아무도 안 기다린다
        raise AssertionError("기다리지 않는다")
        yield


class _NoLoop:
    def run_in_executor(self, _executor, fn, *_a):
        return _Offloaded(fn)


def _shape(call):
    """부른 결과를 비교할 모양으로 접는다(예외 · None · awaitable · dict 의 t/id · 목록)."""
    try:
        r = call()
    except Exception as e:                                   # 예외도 결과다(종전과 같아야 한다)
        return ("raise", type(e).__name__)
    return _fold(r)


def _fold(r):
    if r is None:
        return None
    if inspect.iscoroutine(r):
        r.close()
        return ("await",)
    if isinstance(r, _Offloaded):
        return ("await",)
    if isinstance(r, dict):
        return ("dict", r.get("t"), r.get("id"), r.get("kind"))
    if isinstance(r, list):
        return ("list",) + tuple(_fold(x) for x in r)
    return ("other", type(r).__name__)


@contextlib.contextmanager
def _spied(feats, log):
    """기능마다 `plugin_screen` 을 «불렸고 무엇을 냈나» 를 적는 기록기로 감싼다."""
    saved = []
    for p in feats:
        cls = type(p)
        if "plugin_screen" not in cls.__dict__:
            continue
        orig = cls.__dict__["plugin_screen"]

        def spy(self, server, sess, req, _orig=orig):
            log.append((self.name, False))               # 넘어져도 «불렸다» 는 남는다
            r = _orig(self, server, sess, req)
            log[-1] = (self.name, r is not None)
            return r
        saved.append((cls, orig))
        cls.plugin_screen = spy
    try:
        yield
    finally:
        for cls, orig in saved:
            cls.plugin_screen = orig


def _requests():
    """열기(표의 모든 이름 + 모르는 이름 + 와이어 쓰레기) · 동작(표의 모든 id + 모르는 id)."""
    out = [{"do": "open", "name": n, "args": []} for n in sorted(fs.SCREEN_BY_NAME)]
    out += [{"do": "open", "name": n, "args": []}
            for n in ("no-such-screen", "", None, ["mdir"], 7)]
    out += [{"id": i, "do": "close", "row": 0, "input": ""} for i in sorted(fs.SCREEN_BY_ID)]
    out += [{"id": i, "do": "close"} for i in ("no-such-id", "", None, ["ncd"])]
    out += [{"do": "open"}, {}, {"id": "mdir"}]              # do 없음 = 동작
    return out


async def test_routing_matches_the_old_first_answer_loop():
    """★ 차등 오라클 — 요청마다 표가 고른 담당 = 종전 순회가 «처음 non-None» 으로 고른 기능,
    낸 모양도 같다. 그리고 표 길에서는 **담당 하나만** 불린다(남의 기능은 요청을 안 본다)."""
    feats = _features()
    server, sess = MagicMock(), MagicMock()
    checked = 0
    with patched(asyncio, get_event_loop=lambda: _NoLoop()):
        for base in _requests():
            old_log, new_log = [], []
            with _spied(feats, old_log):
                old = _shape(lambda: _old_screen(feats, server, sess, dict(base, state={})))
            with _spied(feats, new_log):
                new = _shape(lambda: fs.plugin_screen(server, sess, dict(base, state={})))
            old_owner = next((n for n, hit in old_log if hit), None)
            new_owner = next((n for n, hit in new_log if hit), None)
            assert new == old, (base, old, new)
            assert new_owner == old_owner, (base, old_log, new_log)
            assert len(new_log) <= 1, ("표 길이 담당 밖 기능을 불렀다", base, new_log)
            key = base.get("name") if base.get("do") == "open" else base.get("id")
            want = fs._owner(fs.SCREEN_BY_NAME if base.get("do") == "open" else fs.SCREEN_BY_ID, key)
            assert [n for n, _hit in new_log] == ([want] if want else []), (base, new_log)
            if want and old is not None and old[0] != "raise":
                checked += 1
    # 공허 통과 방지 — 담당이 실제로 값을 낸 요청이 표의 대부분이어야 한다.
    assert checked >= (len(fs.SCREEN_BY_NAME) + len(fs.SCREEN_BY_ID)) * 2 // 3, checked


async def test_old_loop_side_slots_are_the_only_difference():
    """종전 순회는 mdir·ncd 가 이름을 보기 **전에** 보관함에 빈 칸을 만들었다(남의 화면 요청이
    지나가기만 해도). 표 길에서는 안 생긴다 — 와이어에 안 나가는 칸이라 이것이 유일한 차이다."""
    feats = _features()
    old_state, new_state = {}, {}
    req = {"do": "open", "name": "p4changes", "args": []}
    with patched(asyncio, get_event_loop=lambda: _NoLoop()):
        _fold(_old_screen(feats, MagicMock(), MagicMock(), dict(req, state=old_state)))
        _fold(fs.plugin_screen(MagicMock(), MagicMock(), dict(req, state=new_state)))
    assert old_state == {"mdir": {}, "ncd": {}}, old_state
    assert new_state == {}, new_state


# ---- 표 ----

async def test_screen_tables_match_each_features_own_name_tables():
    """`SCREEN_OWNERS` 의 글자 = 각 기능이 «내 이름인가» 를 가르는 표. 기능이 이름을 더했는데 여기
    안 적으면(그 이름이 «화면 스펙 없음» 으로 죽는다) 운다."""
    from pytmuxlib import claude, mdir, p4changes
    from pytmuxlib.claude import namesync, prompthistory, resume, screenspec, turnspanel
    from pytmuxlib.claude.namesync import screenspec as ns_spec
    cc_open = (set(turnspanel.NAMES) | set(claude.PLUGIN._USAGE_PANEL)
               | set(screenspec.PC_QUEUE + screenspec.SETTINGS + screenspec.DETAIL
                     + screenspec.MODEL + screenspec.TOKEN_LOG + screenspec.MACHINES
                     + screenspec.LIMITS + screenspec.WARNS + screenspec.PERIOD
                     + screenspec.SESSIONS + screenspec.PERM + screenspec.RC))
    want = {
        "claude-code": (cc_open, set(turnspanel.IDS) | set(screenspec.IDS)),
        "claude-name-sync": (set(ns_spec.NAMES), {ns_spec.SID, ns_spec.FORM_ID}),
        "claude-prompt-history": (set(prompthistory._OPEN_ALIASES), {"prompt-history"}),
        "claude-resume": (set(resume._ALIASES), {"claude-resume"}),
        "mdir": ({"mdir", "m"}, {"mdir", mdir.ARC_ID, mdir.OW_ID}),
        "ncd": ({"ncd", "nc"}, {"ncd"}),
        "p4-show-submitted-changelists": (set(p4changes._ALIASES), {"p4changes"}),
    }
    got = {owner: (set(opens), set(ids)) for owner, opens, ids in fs.SCREEN_OWNERS}
    assert got == want, {k: (got.get(k), want.get(k)) for k in set(got) | set(want)
                         if got.get(k) != want.get(k)}
    assert namesync.PLUGIN.name == "claude-name-sync"


async def test_no_screen_key_belongs_to_two_owners():
    """키가 두 담당에 걸리면 표는 순회와 다른 답을 낸다 — 펴는 함수가 넘어져야 한다."""
    for col, table in ((1, fs.SCREEN_BY_NAME), (2, fs.SCREEN_BY_ID)):
        assert len(table) == sum(len(row[col]) for row in fs.SCREEN_OWNERS), col
    dup = fs.SCREEN_OWNERS + (("rogue", ("mdir",), ()),)
    with patched(fs, SCREEN_OWNERS=dup):
        try:
            fs._index(1)
        except ValueError as e:
            assert "mdir" in str(e) and "rogue" in str(e), e
        else:
            raise AssertionError("겹친 키를 조용히 덮었다")


async def test_wire_names_are_the_features_names():
    """튜플의 글자는 와이어에 찍힌다(`plugin_native` 키 · 트리거·배지의 `name`) — 기능의 `name` 과 같아야
    GUI 가 받던 글자가 안 바뀐다."""
    for name in fs._MODULES:
        assert fs._feature(name).name == name, name


async def test_hook_tuples_match_the_old_loop_membership_and_order():
    """훅마다 «그 훅을 가진 기능» 과 그 차례 = 종전 순회 결과. 기능이 훅을 새로 달았는데 튜플에 안
    적으면(그 기여가 조용히 사라진다) 운다."""
    feats = _features()
    has = {h: [p.name for p in feats if getattr(p, h, None) is not None] for h in _HOOKS}
    assert has["plugin_cells"] == list(fs.CELLS)
    assert has["plugin_dim_panes"] == list(fs.DIM)
    assert has["plugin_native"] == list(fs.NATIVE)
    assert has["plugin_triggers"] == list(fs.TRIGGERS)
    assert has["plugin_overlay_action"] == list(fs.OVERLAY_ACTION)
    assert has["plugin_badges"] == list(fs.BADGES)
    assert has["plugin_screen_closed"] == list(fs.SCREEN_CLOSED)
    assert has["plugin_screen"] == [row[0] for row in fs.SCREEN_OWNERS]
    # 그리고 이 차례는 바꾸지 않는다(골든) — 셀은 이어 붙이는 차례가 곧 그리는 차례다.
    assert fs.CELLS == ("calendar", "claude-token-usage-view", "clock", "ime-indicator")
    assert fs.DIM == ("calendar", "claude-token-usage-view", "clock")
    assert fs.NATIVE == ("calendar", "clock")
    assert fs.TRIGGERS == ("calendar", "claude-code")
    assert fs.OVERLAY_ACTION == ("calendar",)
    assert fs.BADGES == ("claude-code", "rec")


# ---- 차례 · 합치기 · 예외 ----

@contextlib.contextmanager
def _recording(hook, log, reply):
    """`hook` 을 가진 기능마다 그 메서드를 기록기로 갈아끼운다 — reply(이름) 을 돌려준다."""
    saved = []
    for p in _features():
        cls = type(p)
        if hook not in cls.__dict__:
            continue
        saved.append((cls, cls.__dict__[hook]))

        def rec(self, *a, _hook=hook):
            log.append(self.name)
            return reply(self.name)
        setattr(cls, hook, rec)
    try:
        yield
    finally:
        for cls, orig in saved:
            setattr(cls, hook, orig)


async def test_overlay_and_badge_calls_run_in_order_and_merge_like_the_old_loop():
    log = []
    with _recording("plugin_cells", log, lambda n: [{"from": n}] if n != "clock" else []):
        runs = fs.plugin_cells(None, None, {})
    assert log == list(fs.CELLS), log
    assert runs == [{"from": n} for n in fs.CELLS if n != "clock"], runs

    log = []
    with _recording("plugin_dim_panes", log, lambda n: [n]):
        assert fs.plugin_dim_panes(None, None, {}) == list(fs.DIM)
    assert log == list(fs.DIM)

    log = []
    with _recording("plugin_native", log, lambda n: {1: n} if n == "clock" else {}):
        assert fs.plugin_native(None, None, {}) == {"clock": {1: "clock"}}   # 빈 것은 안 싣는다
    assert log == list(fs.NATIVE)

    log = []
    with _recording("plugin_triggers", log,
                    lambda n: {"zones": [{"x": n}], "keys": [{"key": n}]} if n == "calendar"
                    else None):
        got = fs.plugin_triggers(None, None, {})
    assert log == list(fs.TRIGGERS)
    assert got == {"zones": [{"x": "calendar", "name": "calendar"}],
                   "keys": [{"key": "calendar", "name": "calendar"}]}, got

    log = []
    with _recording("plugin_badges", log, lambda n: [{"text": n}]):
        got = fs.plugin_badges(None, None, {})
    assert log == list(fs.BADGES)
    assert got == [{"text": n, "name": n} for n in fs.BADGES], got   # 이름은 표가 찍는다

    log = []
    with _recording("plugin_overlay_action", log, lambda n: True):
        assert fs.plugin_overlay_action(None, None, {}) is True
    assert log == ["calendar"]
    with _recording("plugin_overlay_action", [], lambda n: 0):
        assert fs.plugin_overlay_action(None, None, {}) is False

    log = []
    with _recording("plugin_screen_closed", log, lambda n: None):
        assert fs.plugin_screen_closed(None, None, {}, {}) == []
    assert log == ["mdir"]


async def test_exceptions_are_not_swallowed_here():
    """가드는 부르는 쪽(serverio 의 flush 자리) 몫이다 — 종전 순회도 안 삼켰고, 배지에는 가드가
    아예 없었다(새로 넣지 않는다)."""
    def boom(_n):
        raise RuntimeError("simulated")
    for hook, call in (("plugin_cells", lambda: fs.plugin_cells(None, None, {})),
                       ("plugin_badges", lambda: fs.plugin_badges(None, None, {})),
                       ("plugin_triggers", lambda: fs.plugin_triggers(None, None, {})),
                       ("plugin_screen", lambda: fs.plugin_screen(
                           None, None, {"do": "open", "name": "mdir", "state": {}}))):
        with _recording(hook, [], boom):
            try:
                call()
            except RuntimeError:
                pass
            else:
                raise AssertionError(f"{hook}: 예외를 삼켰다")


# ---- mdir F10 → ncd (레지스트리 목록 훑기 → 직접) ----

async def test_mdir_tree_opens_the_ncd_tree_without_a_registry():
    """mdir 의 `tree`(F10)는 ncd 의 트리 스펙을 **직접** 받는다 — server 가 없어도(레지스트리를
    안 본다) 나온다. 트리에서 고른 자리는 mdir 만 옮긴다(`pick_only`)."""
    from pytmuxlib.mdir import PLUGIN as mdir
    with tempfile.TemporaryDirectory() as tmp:
        state = {"mdir": {"path": tmp, "tags": [], "items": []}}
        spec = mdir.plugin_screen(None, None, {"id": "mdir", "do": "tree", "state": state})
        assert isinstance(spec, dict) and spec.get("id") == "ncd", spec
        assert state["ncd"]["pick_only"] is True and state["ncd"]["path"] == tmp, state["ncd"]
    src = inspect.getsource(type(mdir).plugin_screen)
    assert ".plugins" not in src, "mdir 이 다시 레지스트리 목록을 훑는다"


# ---- 무게 · 호출 자리 ----

async def test_module_head_imports_nothing():
    """서버가 읽는 모듈이다 — 머리에서 기능·textual·rich 를 읽지 않는다(기능은 지연 import)."""
    src = open(fs.__file__, encoding="utf-8").read()
    tops = [n for n in ast.parse(src).body if isinstance(n, (ast.Import, ast.ImportFrom))]
    assert all(getattr(n, "module", None) == "__future__" for n in tops), \
        [ast.dump(n) for n in tops]
    names = {n.name for n in ast.parse(src).body if isinstance(n, ast.FunctionDef)}
    assert set(_HOOKS) <= names, set(_HOOKS) - names   # 이름 = 와이어 훅(gen_plugin_hooks 다리)


#: 훅 → 그것을 부르는 코어 파일(호출부 오라클 — 이 자리를 지우면 그 기능이 GUI 에서 사라진다).
_CALL_SITES = {
    "plugin_screen": "servercmd.py", "plugin_screen_closed": "servercmd.py",
    "plugin_overlay_action": "servercmd.py",
    "plugin_badges": "serverio.py", "plugin_triggers": "serverio.py",
    "plugin_cells": "serverio.py", "plugin_dim_panes": "serverio.py",
    "plugin_native": "serverio.py",
}


async def test_core_reaches_these_hooks_through_this_module_only():
    """AST 정적 게이트 — servercmd·serverio 가 여덟 훅을 `featurecalls_screens.<훅>` 으로만 부르고
    (레지스트리로 되살아나면 운다), 그 자리가 실제로 있다."""
    lib = os.path.dirname(fs.__file__)
    bad, seen = [], set()
    for name in sorted(set(_CALL_SITES.values())):
        tree = ast.parse(open(os.path.join(lib, name), encoding="utf-8").read())
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Attribute) and node.attr in _HOOKS):
                continue
            base = ast.unparse(node.value)
            if base == "featurecalls_screens":
                seen.add((name, node.attr))
            else:
                bad.append(f"{name}:{node.lineno} {base}.{node.attr}")
    assert not bad, bad
    missing = sorted(h for h, f in _CALL_SITES.items() if (f, h) not in seen)
    assert not missing, f"코어가 이 훅을 안 부른다(지운 호출): {missing}"
