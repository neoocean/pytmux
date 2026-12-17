"""상태줄 Claude 모델 배지는 **탭(= 그 탭의 활성 패널)마다 그 패널의 모델**이다 (pytmux-910).

# 무엇이 틀렸나

사용량(한도 %)은 계정 단위라 모든 탭에서 같은 값이 맞다. 모델은 아니다 — 탭마다 다른
Claude 가 다른 모델로 돈다. 그런데 화면에 모델 서명(배너·`/model` 확인·`/status`)을 못 본
패널은 **그림자 /usage 프로브의 모델**(`server._usage["model"]`)을 자기 모델로 받았다.
그 프로브는 패널이 아니라 **별도 숨은 세션**이라 그 값은 «사용자의 기본 모델» 이고,
Claude Code 의 `/model` 은 고른 모델을 기본값으로 **저장**한다 — 곧 그 값은 «어느 탭에서든
가장 최근에 고른 모델» 이다. 그래서 근거 없는 패널들이 전부 남의 탭의 모델을 달고 다녔다.

# 무엇을 재나

- 서버: 탭을 옮길 때마다 status 의 `claude_model` 과 GUI 가 그리는 `plugin_badges` 의
  모델 칩이 **그 탭 패널의 모델**이고, 근거 없는 Claude 패널·셸 패널에는 **아무 모델도**
  없다(프로브 값을 끌어오지 않는다).
- 정본 클라: 서버가 준 값을 그대로 쓴다 — 같은 패널에서 서버가 «모름» 이라 하면 직전
  모델을 들고 있지 않는다(GUI 는 매 status 의 칩을 통째로 갈아 끼우므로 같은 결과다).
"""
from test_claude_scan_cost import scan_tick
import harness  # noqa: F401  (경로 설정)
from harness import server_only, teardown

from types import SimpleNamespace


def _scan(srv, sess, p, text):
    """그 패널의 화면을 `text` 로 바꾸고 그 탭 창을 스캔한다(실 PTY 는 CR+LF)."""
    p.feed(b"\x1b[2J\x1b[H" + text.replace("\n", "\r\n").encode("utf-8"))
    for t in sess.tabs:
        if p in t.window.panes():
            scan_tick(srv, sess, t.window)
            return
    raise AssertionError("패널이 어느 탭에도 없다")


def _model_chip(st):
    """GUI 가 그리는 것 — 서버가 실은 `plugin_badges` 의 모델 칩 글(없으면 None)."""
    for b in st.get("plugin_badges") or ():
        if b.get("kind") == "model":
            return b.get("text")
    return None


_BANNER_OPUS = ("Claude Code v2.1.220\n Opus 4.8 · Claude Max\n ~/work/a\n\n"
                "? for shortcuts")
_SET_SONNET = ("> /model sonnet\n  └ Set model to Sonnet 5 and saved as your default "
               "for new sessions\n? for shortcuts")
_SET_HAIKU = ("> /model haiku\n  └ Set model to Haiku 4.5 and saved as your default "
              "for new sessions\n? for shortcuts")
_IDLE_NO_EVIDENCE = " Done.\n? for shortcuts"


async def _four_tabs(srv):
    sess = srv.ensure_default_session(80, 24)
    pa = sess.active_window.active_pane
    srv.new_window(sess)
    pb = sess.active_window.active_pane
    srv.new_window(sess)
    pc = sess.active_window.active_pane
    srv.new_window(sess)
    pd = sess.active_window.active_pane
    return sess, pa, pb, pc, pd


def _status_of_tab(srv, sess, i):
    srv.select_window(sess, i)
    st = srv._status_msg(sess)
    return st, st.get("claude_model"), _model_chip(st)


async def test_each_tab_shows_its_own_pane_model_and_no_one_elses():
    """탭0 = opus(배너) · 탭1 = sonnet(`/model`) · 탭2 = 셸 · 탭3 = 근거 없는 Claude.

    프로브(별도 세션)는 «가장 최근에 고른 기본 모델» sonnet-5 를 안다. 탭3 이 그 값을 끌어오면
    결함이다 — 그 패널의 모델은 모르는 것이지 sonnet 이 아니다."""
    srv, task, sock = await server_only()
    try:
        sess, pa, pb, pc, pd = await _four_tabs(srv)
        srv._usage = {"session": {"pct": 5, "reset": "2pm"}, "model": "sonnet-5"}
        _scan(srv, sess, pa, _BANNER_OPUS)
        _scan(srv, sess, pb, _SET_SONNET)
        _scan(srv, sess, pc, "$ ")
        _scan(srv, sess, pd, _IDLE_NO_EVIDENCE)
        assert pa._claude and pb._claude and pd._claude and not pc._claude, \
            (pa._claude, pb._claude, pc._claude, pd._claude)

        want = {0: "opus-4.8", 1: "sonnet-5", 2: None, 3: None}
        got = {i: _status_of_tab(srv, sess, i)[1:] for i in range(4)}
        for i, m in want.items():
            assert got[i] == (m, m), (
                f"탭{i}: status claude_model/GUI 칩 = {got[i]!r}, 기대 {m!r} "
                f"(전체 {got!r})")

        # 탭1 에서 `/model haiku` — 그 탭만 바뀐다. 강한 값 위 변경이라 디바운스를 채운다.
        import importlib
        sm = importlib.import_module("pytmuxlib.claude.servermixin")
        for _ in range(sm._MODEL_DEBOUNCE + 1):
            _scan(srv, sess, pb, _SET_HAIKU)
        srv._usage = dict(srv._usage, model="haiku-4.5")   # 프로브가 새 기본값을 본다
        _scan(srv, sess, pa, _IDLE_NO_EVIDENCE)            # 배너가 밀려난 opus 탭
        _scan(srv, sess, pd, _IDLE_NO_EVIDENCE)
        want = {0: "opus-4.8", 1: "haiku-4.5", 2: None, 3: None}
        got = {i: _status_of_tab(srv, sess, i)[1:] for i in range(4)}
        for i, m in want.items():
            assert got[i] == (m, m), (
                f"/model 뒤 탭{i}: {got[i]!r}, 기대 {m!r} (전체 {got!r})")
    finally:
        await teardown(srv, task, sock)


async def test_canonical_client_follows_the_server_on_every_tab_switch():
    """정본 상태줄이 서버 status 를 탭마다 흡수한 결과 — 칩과 같은 모델이어야 한다.

    실 서버의 status 를 탭 차례대로(0→1→2→3→0→3) `clientstatus.absorb` 에 먹이고, 정본
    `render_segs` 가 실제로 그리는 모델 칸을 읽는다(값만 재면 호출 제거가 공허 통과한다)."""
    from pytmuxlib.claude import clientstatus

    srv, task, sock = await server_only()
    try:
        sess, pa, pb, pc, pd = await _four_tabs(srv)
        srv._usage = {"session": {"pct": 5, "reset": "2pm"}, "model": "sonnet-5"}
        _scan(srv, sess, pa, _BANNER_OPUS)
        _scan(srv, sess, pb, _SET_SONNET)
        _scan(srv, sess, pc, "$ ")
        _scan(srv, sess, pd, _IDLE_NO_EVIDENCE)

        status = _fake_statusbar()
        seen = []
        for i in (0, 1, 2, 3, 0, 3, 1):
            st, _m, chip = _status_of_tab(srv, sess, i)
            clientstatus.absorb(status, st)
            seen.append((i, _drawn_model(status), chip))
        want = {0: "opus-4.8", 1: "sonnet-5", 2: None, 3: None}
        for i, drawn, chip in seen:
            assert drawn == chip == want[i], (
                f"탭{i} 로 옮긴 뒤 정본이 그린 모델 {drawn!r} · GUI 칩 {chip!r}, "
                f"기대 {want[i]!r} (차례 {seen!r})")
    finally:
        await teardown(srv, task, sock)


def test_same_pane_unknown_model_is_not_kept_from_before():
    """같은 패널에서 새 Claude 세션이 떠 서버가 모델을 «모름»(None)으로 풀면 정본도 비운다.

    GUI 는 `plugin_badges` 를 매 status 통째로 갈아 끼워 이미 비운다 — 정본만 «같은 패널이면
    직전 비-빈 값을 지킨다» 로 옛 세션의 모델을 달고 있었다(두 클라 갈림 · pytmux-185)."""
    from pytmuxlib.claude import clientstatus
    from pytmuxlib.claude.statusbadges import badges

    status = _fake_statusbar()
    base = {"t": "status", "active_pane": 7, "claude_active": True}
    clientstatus.absorb(status, dict(base, claude_model="opus-4.8"))
    assert _drawn_model(status) == "opus-4.8"
    msg = dict(base, claude_model=None)
    clientstatus.absorb(status, msg)
    gui = [b["text"] for b in badges(msg) if b["kind"] == "model"]
    assert _drawn_model(status) is None and gui == [], (
        f"정본 {_drawn_model(status)!r} · GUI {gui!r} — 서버가 모른다는데 옛 모델이 남았다")
    # 모델 칸이 아예 없는 조각 status(다른 기능이 낸 것)는 값을 건드리지 않는다.
    clientstatus.absorb(status, dict(base, claude_model="haiku-4.5"))
    clientstatus.absorb(status, {"t": "status", "active_pane": 7, "claude_active": True})
    assert status.claude_model == "haiku-4.5"


# ---- 정본 상태줄 대역 ----
def _fake_statusbar():
    s = SimpleNamespace(focus_btn=None, theme_vars={})
    from pytmuxlib.claude import clientstatus
    clientstatus.init_defaults(s)
    return s


def _drawn_model(status):
    """정본 `render_segs` 가 실제로 그린 모델 칸 — 없으면 None.

    종전에는 모델 클릭존(`_model_zone`)의 글을 읽었다. pytmux-884 에서 모델 글은 누르는 자리가
    아니게 돼(열던 모델 고르개를 걷었다 · §13 Q3) 클릭존이 없어졌다 — 이제 모델 글은 **제 조각**
    (Segment)으로 그려지므로 그 조각을 찾는다."""
    from pytmuxlib.claude import clientstatus
    segs = []
    try:
        clientstatus.render_segs(status, segs, 200, 0)
    except Exception as e:   # 대역이 모자라면 시험이 그 사실을 말하게
        raise AssertionError(f"render_segs 대역 실패: {e!r}")
    model = status.claude_model
    if model and any(s.text == model for s in segs):
        return model
    return None
