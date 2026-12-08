"""p4-show-submitted-changelists 플러그인 테스트 — 서버 파싱(p4 -G 마샬), 라이브 화면
플로(목록→Enter 상세 팝업→Esc), 도구 표 계약.

하이픈 패키지라 `from ... import` 가 안 돼 `importlib.import_module` 로 가져온다
(usage-view/claude-code 계약 테스트와 동일 — PLUGIN_MANUAL §3.3).

서버 테스트는 실제 p4 에 의존하지 않게 `subprocess.run` 을 가짜 마샬 스트림으로
monkeypatch 한다(p4 없는 CI 에서도 결정론적). 라이브 화면 테스트도 서버 왕복 대신
합성 메시지를 클라에 직접 dispatch 해 client 경로만 탄다."""
import importlib
import io
import marshal

import harness  # noqa: F401  (sys.path 주입)

from pytmuxlib import featurecalls_io

_PKG = "pytmuxlib.p4changes"
server = importlib.import_module(_PKG + ".server")
plugin_mod = importlib.import_module(_PKG)

_P4_CMDS = {"p4changes", "submitted", "p4-changes"}


# --------------------------------------------------------------------------- #
# 가짜 p4 — subprocess.run 을 대체해 마샬 스트림/텍스트를 돌려준다
# --------------------------------------------------------------------------- #
class _FakeCompleted:
    def __init__(self, stdout=b"", stderr=b"", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


def _marshal_stream(records):
    """p4 -G 출력 흉내 — dict 들을 연속 마샬링(키/값은 bytes)."""
    buf = io.BytesIO()
    for rec in records:
        marshal.dump({k.encode(): (v.encode() if isinstance(v, str) else v)
                      for k, v in rec.items()}, buf)
    return buf.getvalue()


class _FakeServer:
    def _resolve_start_cwd(self, sess, which):
        return "/tmp"


class _patch_run:
    """server.subprocess.run 을 가짜로 교체했다 복원하는 컨텍스트(커스텀 러너엔
    pytest monkeypatch fixture 가 없어 직접 저장/복원한다)."""
    def __init__(self, fn):
        self._fn = fn

    def __enter__(self):
        self._orig = server.subprocess.run
        server.subprocess.run = self._fn
        return self

    def __exit__(self, *exc):
        server.subprocess.run = self._orig
        return False


# --------------------------------------------------------------------------- #
# server.py — p4 -G 파싱(순수, subprocess 직접 패치)
# --------------------------------------------------------------------------- #
async def test_list_changes_parses_marshal():
    info_rec = [{"serverAddress": "p4d:1666", "userName": "woojinkim",
                 "clientName": "playground"}]
    change_recs = [
        {"change": "58585", "time": "1718200000", "user": "woojinkim",
         "client": "office", "status": "submitted",
         "desc": "first line\nsecond line"},
        {"change": "58584", "time": "1718100000", "user": "woojinkim",
         "client": "office", "status": "submitted", "desc": "another"},
    ]

    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        # argv = ["p4", "-G", <sub>, ...]
        if argv[2] == "info":
            return _FakeCompleted(stdout=_marshal_stream(info_rec))
        if argv[2] == "changes":
            return _FakeCompleted(stdout=_marshal_stream(change_recs))
        return _FakeCompleted()

    with _patch_run(fake_run):
        msg = server.list_changes_msg(_FakeServer(), None, 50)

    assert msg["t"] == "p4_changes"
    assert msg["err"] is None
    assert msg["info"] == {"port": "p4d:1666", "user": "woojinkim",
                           "client": "playground"}
    assert [r["change"] for r in msg["rows"]] == ["58585", "58584"]
    # 에폭 → 'YYYY/MM/DD HH:MM' 로 포맷(로컬타임이라 날짜만 느슨 검증).
    assert msg["rows"][0]["when"].startswith("20") and "/" in msg["rows"][0]["when"]
    assert msg["rows"][0]["desc"] == "first line\nsecond line"
    # -m / -s submitted 인자가 실제로 들어갔는지.
    chg = next(c for c in calls if c[2] == "changes")
    assert "-s" in chg and "submitted" in chg and "50" in chg


async def test_list_changes_surfaces_p4_error():
    err_rec = [{"code": "error", "data": "Perforce password (P4PASSWD) invalid"}]

    def fake_run(argv, **kw):
        if argv[2] == "info":
            return _FakeCompleted(stdout=b"")           # info 비어도 graceful
        return _FakeCompleted(stdout=_marshal_stream(err_rec))

    with _patch_run(fake_run):
        msg = server.list_changes_msg(_FakeServer(), None, 10)
    assert msg["rows"] == []
    assert "P4PASSWD" in msg["err"]


async def test_list_changes_p4_missing():
    def fake_run(argv, **kw):
        raise FileNotFoundError("no p4")

    with _patch_run(fake_run):
        msg = server.list_changes_msg(_FakeServer(), None, 10)
    assert msg["rows"] == [] and "no p4" in msg["err"]


async def test_describe_sections_split_at_the_file_list():
    """§10-21ⓛ2 — 상세를 **구역으로 나눈다**(설명 · 파일 목록).

    제보: 설명 뒤에 `Affected files ...` 가 이어져 눈으로 안 갈린다. 그 경계를 아는
    쪽은 이 플러그인뿐이다(p4 가 적은 글이라 클라는 그것이 경계인 줄 모른다).

    나눈 뒤 무엇을 그릴지는 뷰가 정한다 — 정본은 선문자 줄, GUI 는 실제 선."""
    text = "\n".join([
        "Change 58584 by woojinkim@box on 2026/08/04",
        "",
        "\t설명 한 줄",
        "",
        "Affected files ...",
        "",
        "... //depot/a#1 edit",
    ])
    parts = server.describe_sections(text)
    assert len(parts) == 2, parts
    assert "설명 한 줄" in parts[0] and "Affected files" not in parts[0]
    assert parts[1].startswith("Affected files")
    # 경계를 못 찾으면 **한 구역**이다 — 안 나뉜 것이 잘못 나뉜 것보다 낫다.
    assert server.describe_sections("설명뿐") == ["설명뿐"]
    assert server.describe_sections("") == []


async def test_describe_text_and_error():
    def fake_ok(argv, **kw):
        return _FakeCompleted(stdout="Change 58585 by woojinkim@office\n\n\tdesc"
                                     .encode())
    with _patch_run(fake_ok):
        msg = server.describe_msg(_FakeServer(), None, "58585")
    assert msg["t"] == "p4_describe" and msg["change"] == "58585"
    assert msg["err"] is None and "Change 58585" in msg["text"]

    def fake_err(argv, **kw):
        return _FakeCompleted(stderr=b"no such changelist", returncode=1)
    with _patch_run(fake_err):
        msg = server.describe_msg(_FakeServer(), None, "999999")
    assert msg["err"] == "no such changelist"


# --------------------------------------------------------------------------- #
# 서버 요청 디스패치 — 레지스트리 훅 경유
# --------------------------------------------------------------------------- #
async def test_server_request_dispatch():
    def fake_run(argv, **kw):
        if argv[2] == "info":
            return _FakeCompleted(stdout=b"")
        return _FakeCompleted(stdout=_marshal_stream(
            [{"change": "1", "time": "1718200000", "user": "u",
              "client": "c", "desc": "d"}]))

    import inspect

    with _patch_run(fake_run):
        # p4 서브프로세스는 executor 로 오프로드된다(LOOP-2, 2026-07-17) — 훅은
        # awaitable 을 돌리고 serverio 가 await 한다. 종전엔 dict 를 곧바로 반환해
        # describe 타임아웃(20s)이 그대로 이벤트 루프 정지 시간이었다.
        resp = featurecalls_io.p4changes_request(_FakeServer(), None,
                                                 "request_p4_changes", {"count": 3})
        assert inspect.isawaitable(resp), "p4 서브프로세스는 awaitable 로 오프로드돼야 한다"
        resp = await resp
    assert resp and resp["t"] == "p4_changes" and resp["rows"][0]["change"] == "1"
    # 미지의 action 은 None(코어가 계속 다른 경로 탐색).
    assert featurecalls_io.p4changes_request(_FakeServer(), None, "nope", {}) is None


async def test_count_clamped():
    seen = {}

    def fake_run(argv, **kw):
        if argv[2] == "changes":
            seen["m"] = argv[argv.index("-m") + 1]
        return _FakeCompleted(stdout=b"")
    with _patch_run(fake_run):
        featurecalls_io.p4changes_request(_FakeServer(), None,
                                          "request_p4_changes", {"count": 99999})
    assert seen["m"] == "500"            # _MAX_COUNT 로 클램프


# --------------------------------------------------------------------------- #
# 도구 표 계약 — (S13b · pytmux-812) `test_contract_gone_without_plugin`(레지스트리에서 빼면
# 훅이 None) 은 레지스트리와 함께 은퇴했다. 짝: `test_live_screen_flow` + 위 서버 요청 단위 시험.
# --------------------------------------------------------------------------- #
async def test_contract_present_when_loaded():
    from pytmuxlib import clientutil as cu
    names = {n for (n, *_rest) in cu.TOOL_COMMANDS}     # 도구 표(pytmux-807 S08)
    assert "p4changes" in names, "p4 플러그인이 로드되지 않음 — 전제 실패"


# --------------------------------------------------------------------------- #
# 라이브 통합 — 실제 Textual 클라이언트 화면 플로
# --------------------------------------------------------------------------- #
async def test_live_screen_flow():
    """목록 메시지 → ChangesScreen 풀스크린, ↓ 이동, Enter → DescribeScreen 팝업,
    상세 메시지 채움, Esc 로 팝업 닫고 다시 Esc 로 목록(탭) 닫아 종료."""
    from harness import (make_app, server_only, teardown, wait_mounted,
                         wait_until)

    srv, task, sock = await server_only()
    try:
        app = make_app(sock, None, None)
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause(0.4)
            # ① 목록 메시지 합성 dispatch(서버 왕복 없이 client 경로만).
            app._want_p4_changes = True
            app._dispatch({"t": "p4_changes",
                           "info": {"port": "p4d:1666"},
                           "err": None,
                           "rows": [
                               {"change": "58585", "when": "2026/06/12 23:23",
                                "user": "woojinkim", "client": "o",
                                "desc": "첫째\t탭"},
                               {"change": "58584", "when": "2026/06/12 23:17",
                                "user": "woojinkim", "client": "o", "desc": "둘째"}]})
            top = await wait_mounted(pilot, "ChangesScreen")
            assert top.__class__.__name__ == "ChangesScreen", top.__class__.__name__
            assert app.view._cells, "목록 화면 합성 실패"
            view = top._view
            assert view._sel == 0
            # 설명의 탭은 **칸 기준으로 펴서** 그린다(35-p4-describe 결함 · 2026-12-08).
            # 탭을 남기면 앱의 제어문자 필터가 `␉` 로 그린다 — 그리는 줄 그 자체를 잰다.
            from pytmuxlib.clientutil import neutralize_controls
            row0 = "".join(s.text for s in view.render_line(0))
            assert "\t" not in row0, repr(row0)
            assert "\u2409" not in neutralize_controls(row0), repr(row0)
            # `첫째`(4칸) 뒤 탭은 다음 8칸 정지까지 4칸 — 글자 수로 세면 6칸이 된다.
            assert "첫째    탭" in row0, repr(row0)
            # ② ↓ 이동 — 하이라이트가 둘째 행으로.
            await pilot.press("down")
            await wait_until(pilot, lambda: view._sel == 1)
            assert view._sel == 1 and view._cur() == "58584"
            # ③ Enter → DescribeScreen 팝업이 스택 위로(서버에 describe 요청도 나감).
            await pilot.press("enter")
            pop = await wait_mounted(pilot, "DescribeScreen")
            assert pop.__class__.__name__ == "DescribeScreen", pop.__class__.__name__
            assert pop._change == "58584"
            # ④ 상세 메시지 채움 — 팝업 내용이 갱신된다.
            app._dispatch({"t": "p4_describe", "change": "58584",
                           "text": "Change 58584 by woojinkim\n\n\t둘째 상세\n"
                                   "Affected files ...\n... //depot/a#1 edit",
                           "err": None})
            await wait_until(pilot,
                             lambda: any("58584" in ln for ln in pop._view._lines))
            assert any("58584" in ln for ln in pop._view._lines)
            # §10-21ⓛ2: 설명과 파일 목록 **사이에 선**이 있다. 나누는 함수만 재면 그것을
            # 붙이는 호출을 지워도 통과한다 — 호출부까지 단언한다.
            lines = pop._view._lines
            at = next(i for i, ln in enumerate(lines)
                      if ln.startswith("Affected files"))
            assert set(lines[at - 1]) == {"─"}, lines[max(0, at - 3):at + 1]
            # `p4 describe` 는 설명 줄마다 탭을 붙인다 — 그 탭이 `␉` 로 찍히면 안 된다
            # (35-p4-describe 결함). 메시지 → fill → 뷰 → **그리는 줄**까지 잰다.
            assert not any("\t" in ln for ln in lines), lines
            assert " " * 8 + "둘째 상세" in lines, lines
            drawn = ["".join(s.text for s in pop._view.render_line(y))
                     for y in range(len(lines))]
            assert not any("\u2409" in neutralize_controls(d) for d in drawn), drawn
            # ⑤ Esc → 팝업만 닫히고 목록으로.
            await pilot.press("escape")
            await wait_until(
                pilot,
                lambda: app.screen_stack[-1].__class__.__name__ == "ChangesScreen")
            assert app.screen_stack[-1].__class__.__name__ == "ChangesScreen"
            # ⑥ Esc → 목록(탭) 닫혀 플러그인 종료.
            await pilot.press("escape")
            await wait_until(
                pilot,
                lambda: app.screen_stack[-1].__class__.__name__ != "ChangesScreen")
            assert app.screen_stack[-1].__class__.__name__ != "ChangesScreen"
    finally:
        await teardown(srv, task, sock)
