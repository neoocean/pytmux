"""claude-name-sync 플러그인 테스트 — 디렉토리별 이름 동기화.

서버 측: 규칙 매칭(정확 일치·host/os 와일드카드·하위 디렉토리 제외)·정제·opts 왕복·
server_scan 전이 감지(Claude None→비None 에 탭/패널·_pending_rename 동기화)·요청 처리
(namesync_get/set). 클라 측: `:namesync` 명령→요청, config 회신→편집기, 규칙 추가/저장을
Textual headless(run_test)로 검증.

delete-to-disable: 이 플러그인은 claude-code 를 import 하지 않고, Claude 감지는 코어
Pane 안전기본값 `_claude`, Claude 리네임은 코어 안전기본값 `_pending_rename` 만 쓴다."""
import importlib

import harness  # noqa: F401  (sys.path 주입)
from harness import make_app, server_only, teardown, wait_mounted

# 하이픈 디렉토리라 import_module 로 불러온다(패키지명에 '-' 포함).
ns = importlib.import_module("pytmuxlib.plugins.claude-name-sync")
P = ns.PLUGIN


# ---- 서버: 매칭/정제/신원 ----
async def test_match_exact_only_no_subdir():
    rules = [{"host": "hostA", "os": "darwin", "path": "/p/proj", "keyword": "proj"}]
    assert ns._match_keyword(rules, "/p/proj", "hostA", "darwin") == "proj"
    # 하위 디렉토리는 제외(사용자 결정: 정확히 그 디렉토리만).
    assert ns._match_keyword(rules, "/p/proj/src", "hostA", "darwin") is None
    # host/os 불일치는 제외.
    assert ns._match_keyword(rules, "/p/proj", "hostB", "darwin") is None
    assert ns._match_keyword(rules, "/p/proj", "hostA", "linux") is None


async def test_match_wildcard_host_os_and_tilde():
    import os
    rules = [{"host": "", "os": "", "path": "~/blog", "keyword": "blog"}]
    # host/os 빈 규칙 = 아무 머신/OS. ~ 는 확장 후 비교.
    got = ns._match_keyword(rules, os.path.expanduser("~/blog"), "anyhost", "linux")
    assert got == "blog"


async def test_match_symlink_realpath_fallback():
    import os
    import tempfile
    with tempfile.TemporaryDirectory() as root:
        real = os.path.join(root, "real_proj")
        os.makedirs(real)
        link = os.path.join(root, "link_proj")
        try:
            os.symlink(real, link)
        except (OSError, NotImplementedError):
            return   # 심링크 미지원(권한 없는 Windows) → 스킵
        # 규칙은 링크 경로, 실제 cwd(lsof)는 해소된 실경로 — realpath 폴백으로 매칭.
        rules = [{"host": "", "os": "", "path": link, "keyword": "proj"}]
        assert ns._match_keyword(rules, real, "h", "darwin") == "proj"
        # 반대 방향(규칙=실경로, cwd=링크)도 매칭.
        rules2 = [{"host": "", "os": "", "path": real, "keyword": "proj"}]
        assert ns._match_keyword(rules2, link, "h", "darwin") == "proj"


async def test_match_first_rule_wins_and_empty_cwd():
    rules = [{"host": "", "os": "", "path": "/x", "keyword": "first"},
             {"host": "", "os": "", "path": "/x", "keyword": "second"}]
    assert ns._match_keyword(rules, "/x", "h", "darwin") == "first"
    assert ns._match_keyword(rules, None, "h", "darwin") is None
    assert ns._match_keyword([], "/x", "h", "darwin") is None


async def test_sanitize_drops_incomplete_and_stringifies():
    out = ns._sanitize_rules([
        {"path": "/a", "keyword": "k", "host": "h"},   # 유지
        {"path": "", "keyword": "x"},                  # path 비어 버림
        {"path": "/b", "keyword": ""},                 # keyword 비어 버림
        "not a dict",                                  # 무시
    ])
    assert out == [{"host": "h", "os": "", "path": "/a", "keyword": "k"}]
    assert ns._sanitize_rules("nope") == []


async def test_sanitize_strips_control_chars_from_keyword():
    """keyword 는 최종적으로 `/rename <keyword>` 로 Claude 패널 입력에 주입될 수 있어,
    내장 CR/LF·ESC·NUL 이 다중 줄 제출(프롬프트 주입)이 되지 않게 제거한다(코드검수
    2026-07-10 Low 심층방어). 세정 후 빈 keyword 는 규칙 자체가 버려진다."""
    out = ns._sanitize_rules([
        {"path": "/a", "keyword": "proj\rmalicious"},     # CR 제거 → "projmalicious"
        {"path": "/b", "keyword": "x\ny\x1b[31mz"},       # LF/ESC 제거
        {"path": "/c", "keyword": "\r\n\x00"},            # 세정 후 빈 → 버림
        {"path": "/d", "keyword": "  ok  "},              # 공백만 다듬음
    ])
    kws = [r["keyword"] for r in out]
    assert kws == ["projmalicious", "xy[31mz", "ok"], kws
    assert all("\r" not in k and "\n" not in k and "\x1b" not in k
               and "\x00" not in k for k in kws)
    assert ns._clean_name("a\r\nb\x7f") == "ab"


async def test_identity_os_code():
    assert ns._this_os() in ("darwin", "linux", "windows")
    assert isinstance(ns._this_host(), str)


async def test_opts_roundtrip_and_legacy_fallback():
    class S:
        pass
    # plugin_opts 네임스페이스 우선 + 정제.
    s = S()
    P.server_opts_init(s, {"plugin_opts": {ns._OPT_KEY: [
        {"host": "h", "os": "darwin", "path": "/a", "keyword": "k"},
        {"path": "", "keyword": "bad"}]}})
    assert s._namesync_rules == [
        {"host": "h", "os": "darwin", "path": "/a", "keyword": "k"}]
    assert P.server_opts_serialize(s) == {ns._OPT_KEY: [
        {"host": "h", "os": "darwin", "path": "/a", "keyword": "k"}]}
    # 구 top-level 키 폴백(업그레이드 무중단).
    s2 = S()
    P.server_opts_init(s2, {ns._OPT_KEY: [{"path": "/z", "keyword": "zz"}]})
    assert s2._namesync_rules == [
        {"host": "", "os": "", "path": "/z", "keyword": "zz"}]


# ---- 서버: server_scan 전이 감지 + 적용 ----
class _Pane:
    def __init__(self):
        self.title = None
        self._claude = None
        self._pending_rename = None


class _Win:
    def __init__(self, pane):
        self._p = [pane]
        self.auto_rename = True
        self.active_pane = pane

    def panes(self):
        return self._p


class _Tab:
    def __init__(self, win):
        self.window = win
        self.name = "win"


class _Sess:
    def __init__(self, tab, win):
        self.tabs = [tab]
        self._win = win

    @property
    def active_tab(self):
        return self.tabs[0]

    @property
    def active_window(self):
        return self._win


class _Srv:
    def __init__(self, rules, cwd):
        self._namesync_rules = ns._sanitize_rules(rules)
        self._cwd = cwd
        self.bcast = 0

    def _pane_cwd(self, pane):
        return self._cwd

    def _broadcast_status(self, sess):
        self.bcast += 1


def _fixture(cwd="/tmp/projX", keyword="projX"):
    pane = _Pane()
    win = _Win(pane)
    tab = _Tab(win)
    sess = _Sess(tab, win)
    srv = _Srv([{"host": ns._this_host(), "os": ns._this_os(),
                 "path": "/tmp/projX", "keyword": keyword}], cwd)
    return srv, sess, win, tab, pane


async def test_scan_fires_on_claude_appear_and_syncs_names():
    import asyncio
    srv, sess, win, tab, pane = _fixture()
    # Claude 미실행 → 아무 것도 안 함.
    assert P.server_scan(srv, sess, win) is False
    assert getattr(pane, "_ns_synced", False) is False
    # Claude 등장 → 지연 태스크가 이름 동기화.
    pane._claude = "idle"
    P.server_scan(srv, sess, win)
    assert pane._ns_synced is True          # 즉시 1회 처리 표시(재-probe 방지)
    await asyncio.sleep(0.1)                 # executor cwd 조회 + 적용
    assert tab.name == "projX"
    assert pane.title == "projX"
    assert pane._pending_rename == "projX"   # 코어 필드 — claude-code 가 idle 에 /rename
    assert win.auto_rename is False
    assert srv.bcast == 1


async def test_scan_respects_namesync_auto_off():
    """호출부 단언(pytmux-801): `namesync-auto off` 면 Claude 가 떠도 이름을 안 건드리고
    가드도 안 세운다 — 다시 켜면 그때 떠 있는 패널부터 처리한다."""
    from harness import wait_for
    srv, sess, win, tab, pane = _fixture()
    srv.namesync_auto = False
    pane._claude = "idle"
    # 꺼져 있으면 지연 태스크를 아예 안 띄운다 — 그래서 기다릴 것 없이 바로 단언한다.
    assert P.server_scan(srv, sess, win) is False
    assert getattr(pane, "_ns_synced", False) is False
    assert tab.name == "win" and pane.title is None and pane._pending_rename is None
    srv.namesync_auto = True
    P.server_scan(srv, sess, win)
    assert pane._ns_synced is True
    await wait_for(lambda: tab.name == "projX")
    assert tab.name == "projX" and pane._pending_rename == "projX"


async def test_scan_syncs_once_no_rearm_on_claude_exit():
    """패널당 딱 1회 동기화 — Claude 가 사라졌다 다시 떠도(같은 셸) 재동기화하지
    않는다(사용자 요청 2026-07-13: 한 번 맞춘 뒤엔 수동 이름 영구 존중). 예전엔
    _NS_ABSENT_FRAMES 연속 부재에 가드를 재무장했으나 그게 수동 이름 되돌림의 원인."""
    import asyncio
    srv, sess, win, tab, pane = _fixture()
    pane._claude = "idle"
    P.server_scan(srv, sess, win)
    await asyncio.sleep(0.1)
    assert pane._ns_synced is True
    assert pane._ns_last_kw == "projX"       # 리네임 이력 기록
    # 이미 동기화됨 — 재스캔은 재발동 안 함.
    pane._pending_rename = None
    P.server_scan(srv, sess, win)
    await asyncio.sleep(0.05)
    assert pane._pending_rename is None
    # Claude 가 오래 사라져도(세션 종료) 가드를 풀지 않는다 — 부재 재무장 폐지.
    pane._claude = None
    for _ in range(50):
        assert P.server_scan(srv, sess, win) is False
    assert pane._ns_synced is True           # 영구 유지(수동 이름 존중)
    # 같은 셸에서 Claude 재등장 → 이름 변경/`/rename` 재주입/방송 전혀 없음.
    srv.bcast = 0
    pane._claude = "idle"
    P.server_scan(srv, sess, win)
    await asyncio.sleep(0.1)
    assert pane._pending_rename is None
    assert srv.bcast == 0
    assert pane._ns_last_kw == "projX"


async def test_reappear_without_respawn_respects_manual_rename():
    """한 번 동기화한 뒤 사용자가 탭/패널 이름을 수동 변경하면, Claude 가 사라졌다
    같은 셸에서 다시 떠도 그 수동 이름을 되돌리지 않는다."""
    import asyncio
    srv, sess, win, tab, pane = _fixture()
    pane._claude = "idle"
    P.server_scan(srv, sess, win)
    await asyncio.sleep(0.1)
    assert pane._pending_rename == "projX"
    # 사용자가 수동으로 탭/패널 이름 변경.
    tab.name = "custom"
    pane.title = "custom"
    # 같은 셸에서 Claude 종료→재등장(respawn 아님).
    pane._claude = None
    for _ in range(50):
        P.server_scan(srv, sess, win)
    pane._pending_rename = None
    srv.bcast = 0
    pane._claude = "idle"
    P.server_scan(srv, sess, win)
    await asyncio.sleep(0.1)
    # 수동 이름 불변 — /rename 재주입도 방송도 없다.
    assert tab.name == "custom"
    assert pane.title == "custom"
    assert pane._pending_rename is None
    assert srv.bcast == 0


async def test_serialize_restore_preserves_guard_across_restart():
    """세션유지 재시작(re-exec) 후에도 이미 동기화한 패널을 다시 동기화하지 않는다 —
    _ns_synced/_ns_last_kw 를 plugin_state 로 보존해 수동 이름 되돌림·/rename 재주입을
    막는다(2026-07-13 보고 근본 원인: 직렬화 부재 → 재시작마다 재동기화)."""
    import asyncio
    srv, sess, win, tab, pane = _fixture()
    pane._claude = "idle"
    P.server_scan(srv, sess, win)
    await asyncio.sleep(0.1)
    assert pane._ns_synced is True and pane._ns_last_kw == "projX"
    # 직렬화 → 재시작 후 새 패널에 복원.
    data = P.pane_serialize(pane)
    assert data == {"_ns_synced": True, "_ns_last_kw": "projX"}
    pane2 = _Pane()
    pane2._claude = "idle"                    # 재시작 후에도 Claude 는 여전히 떠 있음
    P.pane_restore(pane2, data)
    assert pane2._ns_synced is True and pane2._ns_last_kw == "projX"
    win2 = _Win(pane2)
    tab2 = _Tab(win2)
    sess2 = _Sess(tab2, win2)
    srv.bcast = 0
    P.server_scan(srv, sess2, win2)
    await asyncio.sleep(0.1)
    # 복원된 가드 덕에 재동기화 안 함 — 리네임/방송 없음.
    assert pane2._pending_rename is None
    assert srv.bcast == 0
    # 빈 데이터 복원은 no-op(방어).
    pane3 = _Pane()
    P.pane_restore(pane3, {})
    assert getattr(pane3, "_ns_synced", "unset") == "unset"


async def test_pane_reset_rearms_full_sync():
    import asyncio
    srv, sess, win, tab, pane = _fixture()
    pane._claude = "idle"
    P.server_scan(srv, sess, win)
    await asyncio.sleep(0.1)
    assert pane._ns_last_kw == "projX"
    # 새 셸(respawn) → per-pane 상태 리셋 → 다음 등장에 세션 리네임까지 다시 무장.
    P.pane_reset(pane)
    assert pane._ns_synced is False and pane._ns_last_kw is None
    pane._pending_rename = None
    pane._claude = "idle"
    P.server_scan(srv, sess, win)
    await asyncio.sleep(0.1)
    assert pane._pending_rename == "projX"


async def test_scan_no_match_marks_synced_no_change():
    import asyncio
    srv, sess, win, tab, pane = _fixture(cwd="/tmp/unmatched")
    pane._claude = "idle"
    P.server_scan(srv, sess, win)
    await asyncio.sleep(0.1)
    assert pane._ns_synced is True           # 처리는 됨(재-probe 방지)
    assert tab.name == "win"                 # 매칭 실패 → 이름 불변
    assert pane.title is None
    assert pane._pending_rename is None
    assert srv.bcast == 0


# ---- 서버: 이미 이름이 정해진 세션은 건드리지 않는다(제보 2026-07-29) ----
def _write_session(root, pid, cwd, name, source=None):
    """Claude 세션 pid 파일(`<config>/sessions/<pid>.json`) 픽스처 1건."""
    import json
    import os
    obj = {"pid": pid, "cwd": cwd, "name": name}
    if source is not None:
        obj["nameSource"] = source
    os.makedirs(root, exist_ok=True)
    with open(os.path.join(root, f"{pid}.json"), "w", encoding="utf-8") as f:
        json.dump(obj, f)


async def test_session_named_reads_claude_pid_files():
    """`nameSource: derived` = Claude 가 기동 시 자동으로 지은 이름(아직 아무도 안 정함),
    그 표시가 없는 name = `/rename`·resume 으로 **의도적으로 정해진** 이름."""
    import os
    import tempfile
    with tempfile.TemporaryDirectory() as root:
        live = os.getpid()
        # 자동 파생 이름 → 아직 정해진 게 아니다.
        _write_session(root, live, "/tmp/projX", "projX-a1", source="derived")
        assert ns._session_named("/tmp/projX", root=root) is False
        # 같은 세션이 리네임되면 nameSource 가 사라진다 → 정해진 이름.
        _write_session(root, live, "/tmp/projX", "그로기")
        assert ns._session_named("/tmp/projX", root=root) is True
        # 다른 디렉토리 세션은 무관.
        assert ns._session_named("/tmp/other", root=root) is False
        # 근거 없음(디렉토리 부재·빈 cwd)은 False = 종전 동작으로 저하.
        assert ns._session_named("/tmp/projX", root=os.path.join(root, "nope")) is False
        assert ns._session_named(None, root=root) is False


async def test_session_named_ignores_dead_and_corrupt_files():
    """강제 종료로 남은 잔여 pid 파일이 그 디렉토리의 자동 이름 동기화를 영구히 잠그면
    안 된다 — pid 생존을 확인한다. 손상 JSON 도 조용히 건너뛴다."""
    import os
    import tempfile
    with tempfile.TemporaryDirectory() as root:
        _write_session(root, 424242, "/tmp/projX", "그로기")     # 죽은 pid
        assert ns._session_named("/tmp/projX", root=root,
                                 alive=lambda pid: False) is False
        # 같은 파일이라도 살아 있으면 True(가드가 pid 생존에만 달렸음을 못박는다).
        assert ns._session_named("/tmp/projX", root=root,
                                 alive=lambda pid: True) is True
        with open(os.path.join(root, "bad.json"), "w", encoding="utf-8") as f:
            f.write("{ not json")
        with open(os.path.join(root, "skip.txt"), "w", encoding="utf-8") as f:
            f.write("무시됨")
        assert ns._session_named("/tmp/projX", root=root,
                                 alive=lambda pid: False) is False


async def _scan_and_settle(scan, srv, sess, win):
    """server_scan 을 돌리고 그것이 만든 **지연 태스크(_schedule_sync)가 끝날 때까지**
    기다린다(고정 sleep 금지 규약 — test_wait_convention 래칫).

    부정 단언("`/rename` 을 무장하지 않았다")은 태스크가 아직 안 끝났으면 공허하게
    통과한다. 그래서 조건을 '새로 생긴 태스크가 전부 done' 으로 잡아 **끝났음**을 본
    뒤 단언한다. 스캔 전 태스크 집합과의 차집합이라 러너 자신의 태스크는 안 센다."""
    import asyncio
    from harness import wait_for
    before = asyncio.all_tasks()
    scan(srv, sess, win)
    spawned = [t for t in asyncio.all_tasks() if t not in before]
    assert spawned, "server_scan 이 동기화 태스크를 안 만들었다"
    ok = await wait_for(lambda: all(t.done() for t in spawned))
    assert ok, "namesync 동기화 태스크가 끝나지 않았다"


def _sessions_under(cfg_root):
    """임시 설정 디렉토리 아래 `sessions/` 를 만들고 경로를 돌려준다 —
    CLAUDE_CONFIG_DIR 를 이 cfg_root 로 돌리면 _session_named 가 여기를 본다."""
    import os
    os.makedirs(os.path.join(cfg_root, "sessions"), exist_ok=True)
    return os.path.join(cfg_root, "sessions")


async def test_scan_skips_session_rename_when_already_named():
    """제보 2026-07-29: 사용자가 `/rename` 으로 정한 세션 이름을 namesync 가 규칙
    키워드로 되돌렸다. respawn/resume 으로 패널 가드(_ns_synced)가 풀려도, 세션 이름이
    이미 정해져 있으면 `/rename` 을 무장하지 않는다. 탭/패널 이름(pytmux 로컬)은 그대로
    동기화한다 — 사용자가 막은 건 세션 이름 수정이다."""
    import os
    import tempfile
    with tempfile.TemporaryDirectory() as cfg:
        sd = _sessions_under(cfg)
        _write_session(sd, os.getpid(), "/tmp/projX", "그로기")   # 이미 정해진 이름
        old = os.environ.get("CLAUDE_CONFIG_DIR")
        os.environ["CLAUDE_CONFIG_DIR"] = cfg
        try:
            srv, sess, win, tab, pane = _fixture()
            pane._claude = "idle"
            await _scan_and_settle(P.server_scan, srv, sess, win)
            assert pane._pending_rename is None, "이미 정해진 세션 이름을 되돌렸다"
            assert getattr(pane, "_ns_last_kw", None) is None
            # pytmux 쪽 이름은 정상 동기화(가드는 세션 이름에만 적용).
            assert tab.name == "projX" and pane.title == "projX"
            assert srv.bcast == 1
            # 자동 파생 이름이면 종전대로 리네임을 무장한다(대조군).
            _write_session(sd, os.getpid(), "/tmp/projX", "projX-a1",
                           source="derived")
            srv2, sess2, win2, tab2, pane2 = _fixture()
            pane2._claude = "idle"
            await _scan_and_settle(P.server_scan, srv2, sess2, win2)
            assert pane2._pending_rename == "projX"
            assert pane2._ns_last_kw == "projX"
        finally:
            if old is None:
                os.environ.pop("CLAUDE_CONFIG_DIR", None)
            else:
                os.environ["CLAUDE_CONFIG_DIR"] = old


# ---- 서버: 요청 처리(get/set) ----
async def test_request_get_and_set():
    srv, sess, win, tab, pane = _fixture()
    # S-3(코드검수 2026-07-10): namesync_get 은 이제 blocking _pane_cwd(macOS lsof)를
    # 동기 핸들러에서 부르지 않고 **캐시된** pane._ns_cwd 만 읽는다(이벤트 루프 프리즈
    # 방지). _pane_cwd 를 부르면 실패로 표시해 그 회귀를 못박는다.
    srv._pane_cwd = lambda pane: (_ for _ in ()).throw(
        AssertionError("namesync_get 이 blocking _pane_cwd 를 부르면 안 됨(S-3)"))
    # 스캔 이력 없음 → 캐시 없음 → cwd 는 빈 문자열(안전한 저하).
    resp0 = P.handle_server_request(srv, sess, "namesync_get", {})
    assert resp0["cwd"] == "", resp0["cwd"]
    # 스캔이 채운 캐시가 있으면 그 값을 그대로 돌려준다.
    pane._ns_cwd = "/tmp/projX"
    resp = P.handle_server_request(srv, sess, "namesync_get", {})
    assert resp["t"] == "namesync_config"
    assert resp["host"] == ns._this_host() and resp["os"] == ns._this_os()
    assert resp["cwd"] == "/tmp/projX"
    assert len(resp["rules"]) == 1
    saved = {"n": 0}
    srv._save_opts = lambda: saved.__setitem__("n", saved["n"] + 1)
    r2 = P.handle_server_request(
        srv, sess, "namesync_set",
        {"rules": [{"path": "/new", "keyword": "nn"}, {"path": "", "keyword": "x"}]})
    assert r2 == {"t": "namesync_saved", "count": 1}
    assert saved["n"] == 1
    assert srv._namesync_rules == [
        {"host": "", "os": "", "path": "/new", "keyword": "nn"}]
    # 알 수 없는 action 은 None(코어가 다른 경로로).
    assert P.handle_server_request(srv, sess, "nope", {}) is None


# ---- 클라이언트(Textual headless) ----
async def _with_app(coro, size=(100, 30)):
    srv, task, sock = await server_only()
    app = make_app(sock)
    try:
        async with app.run_test(size=size) as pilot:
            await pilot.pause(0.4)
            await coro(app, pilot, srv)
    finally:
        await teardown(srv, task, sock)


_CONFIG_MSG = {"t": "namesync_config", "host": "hostA", "os": "darwin",
               "cwd": "/here/now",
               "rules": [{"host": "", "os": "", "path": "/a", "keyword": "aa"}]}


async def test_namesync_command_requests_config():
    async def body(app, pilot, srv):
        for name in ("namesync", "nsync"):
            sent = []
            app.send_cmd = lambda action, **kw: sent.append((action, kw))
            app._run_command(name)
            assert app._want_namesync is True
            assert sent == [("namesync_get", {})], name
    await _with_app(body)


async def test_config_opens_editor_and_add_rule_saves():
    from textual.widgets import Input

    async def body(app, pilot, srv):
        scr_mod = importlib.import_module("pytmuxlib.plugins.claude-name-sync.screen")
        sent = []
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        app._run_command("namesync")
        app._dispatch(dict(_CONFIG_MSG))
        await pilot.pause(0.1)
        scr = app.screen
        assert isinstance(scr, scr_mod.NameSyncScreen)
        # 'a' → 규칙 추가 폼.
        await pilot.press("a")
        await pilot.pause(0.1)
        form = app.screen
        assert isinstance(form, scr_mod.RuleFormScreen)
        form.query_one("#rf_keyword", Input).value = "web"
        form.query_one("#rf_path", Input).value = "/srv/web"
        form.query_one("#rf_host", Input).value = ""
        form.query_one("#rf_os", Input).value = ""
        await pilot.press("ctrl+s")            # 폼 저장 → 목록으로
        await wait_mounted(pilot, scr_mod.NameSyncScreen)
        assert isinstance(app.screen, scr_mod.NameSyncScreen)
        # Esc → 목록 저장·닫기 → namesync_set 전송(원본 1 + 추가 1 = 2건).
        await pilot.press("escape")
        await pilot.pause(0.1)
        setcmds = [kw for (a, kw) in sent if a == "namesync_set"]
        assert len(setcmds) == 1
        rules = setcmds[0]["rules"]
        assert {r["keyword"] for r in rules} == {"aa", "web"}
        assert any(r["path"] == "/srv/web" for r in rules)
    await _with_app(body)


async def test_form_rejects_empty_path_or_keyword():
    from textual.widgets import Input

    async def body(app, pilot, srv):
        scr_mod = importlib.import_module("pytmuxlib.plugins.claude-name-sync.screen")
        app.send_cmd = lambda *a, **k: None
        app._run_command("namesync")
        app._dispatch(dict(_CONFIG_MSG))
        await pilot.pause(0.1)
        await pilot.press("a")
        await pilot.pause(0.1)
        form = app.screen
        # keyword 만 채우고 path 비움 → 저장 거부(폼 유지).
        form.query_one("#rf_keyword", Input).value = "x"
        form.query_one("#rf_path", Input).value = ""
        await pilot.press("ctrl+s")
        await wait_mounted(pilot, scr_mod.RuleFormScreen)
        assert isinstance(app.screen, scr_mod.RuleFormScreen), "빈 경로인데 저장됨"
    await _with_app(body)


async def test_nsmsg_saved_key_registered_by_init_alone():
    """§1-1(코드검수 2026-07-10): 저장 완료 알림 키 nsmsg.saved 는 소비처가 상시
    로드 모듈(__init__.handle_message)이므로 등록도 __init__ 에서 해야 한다 — 종전엔
    지연 import 모듈(screen.py)에서 등록해, 팝업을 한 번도 안 연 채 저장 회신이 오면
    미등록 키였다. **서브프로세스**에서 __init__ 만 import 하고 screen.py 는 import
    되지 않았음을 확인해, 키가 __init__ 단독으로 등록됨을 결정적으로 못박는다."""
    import os
    import subprocess
    import sys
    R = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = (
        "import importlib, sys;"
        "m=importlib.import_module('pytmuxlib.plugins.claude-name-sync');"
        "from pytmuxlib import i18n;"
        "scr='pytmuxlib.plugins.claude-name-sync.screen';"
        "assert scr not in sys.modules, 'screen.py 가 import 됨(격리 실패)';"
        "v=i18n.t('nsmsg.saved');"
        "assert v!='nsmsg.saved' and '{n}' in v, ('미등록/원시키: '+repr(v));"
        "print('OK')"
    )
    r = subprocess.run([sys.executable, "-c", code], cwd=R,
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, (r.stdout, r.stderr)
