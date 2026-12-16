"""pytmux-881 (토큰 은퇴 B2) — 리셋 카운트다운 화면(`usage-view` 기능 패키지)을 걷은 뒤.

시나리오 `pytmux/claude_token_tracking_retirement_scenario_2026-12-09` §7.2 B2 의 관문 중 정본
쪽을 이 파일이 잰다(GUI 쪽은 Rust — `base/src/cmdline.rs` · `gui/src/session_view_tests.rs`):

- `features.import_all()` 이 그 패키지 없이 뜬다 — 그리고 그 패키지는 정말 없다.
- 오버레이 셀 표(`CELLS` · `DIM`)에 죽은 이름이 없다. 시계·달력은 그대로다.
- 세 명령(`usage-view` · `token-viewer` · `usage-clock`)이 정본 클라 · 서버(옛 판 GUI 가 보내는
  `plugin_cmd`) · 헤드리스 CLI 에서 **같은 안내**로 답한다. 화면은 안 열린다.
- 사용자 config 의 `bind-key … usage-view` 가 시작을 깨지 않고, 누르면 같은 안내다.
- 옛 GUI 가 은퇴한 오버레이를 켜도 서버가 넘어지지 않고 아무것도 안 그린다.

(G1~G3 회귀 오라클은 B1 이 세운 `test_token_retire_b1.py` · `test_usage_api.py` 가 그대로 잰다.)
"""
import importlib.util
import os
import tempfile

import harness  # noqa: F401  (경로 설정)
from harness import running_server, wait_for

from pytmuxlib import clientfeatures, features, i18n
from pytmuxlib import featurecalls_screens as fs
from pytmuxlib import claude as CC
from pytmuxlib.claude import cmdmap

RETIRED_B2 = ("usage-view", "token-viewer", "usage-clock")
_GONE = "pytmuxlib.claude.usageview"


# ---- 패키지 · 등록 ------------------------------------------------------------
async def test_import_all_stands_without_the_package_and_the_package_is_gone():
    mods = features.import_all()
    names = [m.__name__ for m in mods]
    assert _GONE not in names and _GONE not in features.FEATURE_PACKAGES, names
    # ⚠ 빈 디렉터리(지운 뒤 남은 `__pycache__` 등)는 이름공간 패키지로 잡힌다 — 그것은 코드가
    #   아니다. 재는 것은 «실을 코드가 있나»(`origin` = `__init__.py`)다.
    spec = importlib.util.find_spec(_GONE)
    assert spec is None or spec.origin is None, ("패키지 코드가 아직 실린다", spec)
    # 대조군 — 이웃 기능은 그대로 실린다(목록이 통째로 비어 «없다» 가 공허해지지 않게).
    assert {"pytmuxlib.claude.resume", "pytmuxlib.overlays.clock"} <= set(names), names


async def test_overlay_cell_tables_have_no_dead_names_and_keep_clock_and_calendar():
    for table, hook in ((fs.CELLS, "plugin_cells"), (fs.DIM, "plugin_dim_panes")):
        for name in table:
            assert name in fs._MODULES, (name, "와이어 이름이 모듈 표에 없다")
            assert callable(getattr(fs._feature(name), hook, None)), (name, hook)
    assert "claude-token-usage-view" not in fs._MODULES
    assert {"calendar", "clock"} <= set(fs.CELLS) and {"calendar", "clock"} <= set(fs.DIM)


async def test_an_old_gui_turning_the_retired_overlay_on_draws_nothing():
    """옛 GUI(카운트다운 오버레이가 있던 판)가 그 이름으로 켜도 서버는 조용히 아무것도 안 그린다.
    (혼합 버전 전체는 B7 이 잰다 — 여기서는 셀 표가 그 이름에 넘어지지 않는 것까지.)"""
    req = {"panes": [{"id": 1, "x": 0, "y": 0, "w": 40, "h": 10}],
           "overlays": {"claude-token-usage-view": {1: {}}}, "facts": {}}
    assert fs.plugin_cells(None, None, req) == []
    assert fs.plugin_dim_panes(None, None, req) == []
    # 대조군 — 같은 요청에 시계를 켜면 런이 나온다(표가 통째로 죽어 [] 인 것이 아니다).
    req["overlays"]["clock"] = {1: {}}
    assert fs.plugin_cells(None, None, req)


# ---- 미등록 명령 ----------------------------------------------------------------
class _App:
    """정본 클라의 기능 디스패치가 만지는 것만 흉내 — 무엇이 «열렸나» 를 다 기록한다."""

    def __init__(self):
        self.msgs, self.sent, self.opened = [], [], []

    def display_message(self, text, *a, **k):
        self.msgs.append(text)

    def send_cmd(self, *a, **k):
        self.sent.append((a, k))

    def push_screen(self, *a, **k):
        self.opened.append(("push_screen", a))

    def open_token_log(self, *a, **k):
        self.opened.append(("open_token_log", a))

    def _composite(self):
        self.opened.append(("_composite", ()))


async def test_the_three_names_are_unregistered():
    for name in RETIRED_B2:
        assert cmdmap.retired(name) is None, name
    # 대조군 — 산 명령은 은퇴가 아니다.
    assert cmdmap.retired("capture-output") == "ccmsg.retired_rec"


async def test_the_canonical_client_leaves_each_name_unhandled_and_opens_nothing():
    for name in RETIRED_B2:
        for args in ([], ["pane"], ["tab"]):
            app = _App()
            assert clientfeatures.handle_command(app, name, args) is False, (name, args)
            assert not app.msgs, (name, app.msgs)
            assert not app.sent and not app.opened, (name, app.sent, app.opened)


async def test_the_server_and_the_cli_reject_unregistered_names():
    from pytmuxlib.model import ClientConn

    class _W:
        def write(self, b):
            pass

        def is_closing(self):
            return False
    async with running_server() as (srv, _task, _sock):
        sess = srv.ensure_default_session(80, 24)
        client = ClientConn(_W())
        client.session, client.cols, client.rows, client.remote_view = sess, 80, 24, None
        sent = []

        async def _to(c, obj):
            sent.append(obj)
            return True
        srv._send_to = _to
        for name in RETIRED_B2:
            sent.clear()
            await srv._handle_cmd(client, {"t": "cmd", "action": "plugin_cmd",
                                           "name": name, "args": ["pane"]})
            assert await wait_for(lambda: sent, 2.0), name
            assert sent == [{"t": "notice", "sev": "warn",
                             "key": "msg.plugin_screen_missing", "kw": {"name": name},
                             "text": f"{name}: 이 기능은 화면 스펙을 제공하지 않습니다"}], (name, sent)
            assert CC.server_control(srv, sess, name, []) is None, name
        # 은퇴 이름으로 연 화면 상태가 연결에 남지 않는다.
        assert not (client.plugin_state or {}).get("overlays"), client.plugin_state


async def test_a_user_bind_key_to_usage_view_loads_but_is_unhandled():
    from pytmuxlib import keymap
    fd, path = tempfile.mkstemp(prefix="pytmux-b2-cfg-")
    os.close(fd)
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write("bind u usage-view pane\n"
                    "bind -n M-u token-viewer\n"
                    "bind x usage-clock\n"
                    "bind c new-window\n")
        cfg = keymap.load_config(path)
    finally:
        os.unlink(path)
    bound = dict(cfg["bindings"])
    bound.update(cfg["root_bindings"])
    lines = [v for v in bound.values() if str(v).split()[0] in RETIRED_B2]
    assert len(lines) == 3, bound
    assert any(str(v).startswith("new-window") for v in bound.values()), "대조군 바인딩이 빠졌다"
    for line in lines:
        head, *rest = str(line).split()
        app = _App()
        assert clientfeatures.handle_command(app, head, rest) is False, line
        assert not app.msgs and not app.opened, (line, app.opened)
