"""한/영 교정 `ime-fix` — 원격(페더레이션) 패널(pytmux/pytmux-961 · 시나리오 §13 Q4 결정).

계약 정본 = `pytmuxlib/ime/fix.py` 머리말(G11) + `protocol.py` «한/영 교정 `ime-fix`» 의 원격 줄.

서버 **둘**(로컬 A · 원격 B)을 한 프로세스에 띄우고 실 소켓으로 직결한다(`test_remote.py` 와 같은
`remote_attach endpoint` 갈래 — ssh 없이 같은 업스트림 클라 코드를 탄다). 클라는 A 에 hello 로
붙어 B 의 탭을 본다. B 패널에는 줄편집기 대역 PTY(받은 키를 화면에 에코)를 끼운다 — 바이트와
**B 의 화면** 둘 다 잰다.

  ⑴ 교정 성공 — A 가 명령을 통째로 B 로 중계하고 B 가 자기 패널 화면으로 에코를 대조해 한 번에
     쓴다. 회신은 요청 클라에게만(같은 링크를 보는 다른 클라에게 안 샌다 · `_req_token`).
  ⑵ 되돌리기 — 같은 길로 원문이 돌아온다.
  ⑶ 옛 판 원격(광고에 `ime-fix` 없음) — 그 보기의 `view_lacks` 에 실리고, 늦게 온 명령은 A 가
     `why:"remote"` 로 거절하며 스페이스는 **정확히 한 번** 평소 입력으로 B 에 간다(I3). 알림
     갈래(`rnotice.relay_unknown`)로 떨어져 스페이스가 사라지지 않는다.
  ⑷ 로컬 패널에는 한 바이트도 안 간다(섞기 금지 §1.7-c).

뮤테이션(손으로 확인 · pytmux-961): 중계 목록에서 `ime-fix` 를 빼면 ⑴ 이 운다 · `serverio` 의 전용
갈래를 지우면 ⑶ 이 운다(알림만 오고 스페이스가 사라진다) · 회신의 `_req_token` 을 빼면 ⑴ 의 «다른
클라에게 안 샌다» 가 운다.
"""
import asyncio
import base64
import time
import unicodedata

import harness
from harness import hush_pane, patched, server_only, teardown, wait_for
from pytmuxlib import ipc
from pytmuxlib.ime import fix
from pytmuxlib.protocol import PROTO_VERSION, VIEW_LACKS_FIELD, read_msg, write_msg

BS = fix.BS
SPACE = b" "
# 대역은 줄편집기(원시 모드)다. 안 주면 밑의 진짜 PTY 값을 읽는데, macOS 는 IUTF8 이 꺼진 정규 모드로
# 열려 한글 지우기를 «iutf8» 로 거절한다(제품은 그게 맞다 — 커널이 BS 하나에 한 바이트만 지운다).
RAW = fix.TtyModes(canon=False, echo=False, iutf8=True, verase=BS)


class EchoPty:
    """줄편집기 대역 — 받은 키를 기록하고 화면에 에코한다(BS 는 마지막 글자 하나를 통째로 지운다).
    크기 통지 등 나머지는 진짜 PTY 가 받는다. ⛔ 제품의 셀 폭 계산을 쓰지 않는다."""

    def __init__(self, pane, real):
        self.pane = pane
        self.buf = []
        self.writes = []
        self._real = real

    def __getattr__(self, name):
        real = self.__dict__.get("_real")
        if real is None:
            raise AttributeError(name)
        return getattr(real, name)

    def write(self, data):
        data = bytes(data)
        self.writes.append(data)
        out = []
        for ch in data.decode("utf-8"):
            if ch == "\x7f":
                if self.buf:
                    w = 2 if unicodedata.east_asian_width(self.buf.pop()) in ("W", "F") else 1
                    out.append("\b" * w + " " * w + "\b" * w)
            else:
                self.buf.append(ch)
                out.append(ch)
        self.pane.feed("".join(out).encode("utf-8"))

    def sent(self, since=0) -> bytes:
        return b"".join(self.writes[since:])


class _Spy:
    def __init__(self, real):
        self.writes = []
        self._real = real

    def __getattr__(self, name):
        return getattr(self.__dict__["_real"], name)

    def write(self, data):
        self.writes.append(bytes(data))


async def _hello(sock):
    reader, writer = await ipc.open_connection(sock)
    hello = {"t": "hello", "proto": PROTO_VERSION, "cols": 80, "rows": 24}
    tok = ipc.read_token(sock)
    if tok:
        hello["token"] = tok
    await write_msg(writer, hello)
    return reader, writer


async def _until(reader, pred, timeout=8.0, what="msg", seen=None):
    end = time.monotonic() + timeout
    kinds = []
    while time.monotonic() < end:
        msg = await asyncio.wait_for(read_msg(reader), max(0.1, end - time.monotonic()))
        if msg is None:
            raise AssertionError(f"연결이 닫혔다 — {what} 대기 중: {kinds}")
        kinds.append(msg.get("t"))
        if seen is not None:
            seen.append(msg)
        if pred(msg):
            return msg
    raise AssertionError(f"시한 초과 — {what}: {kinds}")


async def _quiet(reader, pred, window=0.6):
    """`window` 초 동안 `pred` 에 맞는 프레임이 안 온다(음성 검사)."""
    end = time.monotonic() + window
    while time.monotonic() < end:
        try:
            msg = await asyncio.wait_for(read_msg(reader), max(0.05, end - time.monotonic()))
        except asyncio.TimeoutError:
            return
        if msg is None:
            return
        assert not pred(msg), f"오면 안 되는 프레임: {msg}"


def _input(pane_id, text):
    return {"t": "input", "pane": pane_id,
            "data": base64.b64encode(text.encode("utf-8")).decode()}


def _row(pane) -> str:
    scr = pane.screen
    line = scr.buffer.get(scr.cursor.y)
    return "".join(line[x].data for x in range(scr.columns)).rstrip() if line is not None else ""


async def _view_remote(sock, n_local=None):
    """A 에 붙어 원격 탭을 보는 클라 하나 → (reader, writer, 원격 활성 패널 id)."""
    reader, writer = await _hello(sock)
    st = await _until(reader, lambda m: m.get("t") == "status"
                      and (n_local is None or len(m["windows"]) > n_local), what="status")
    return reader, writer, st


class Fed:
    """서버 둘 + A 의 클라(B 탭을 보는 중) + B 패널의 에코 대역 + A 패널의 스파이."""

    async def start(self):
        self.srvA, self.taskA, self.sockA = await server_only()
        self.srvB, self.taskB, self.sockB = await server_only()
        self.writers = []
        sessB = self.srvB.ensure_default_session(80, 24)
        self.pB = sessB.active_window.active_pane
        hush_pane(self.pB)                    # 진짜 셸의 배너가 B 화면을 덮지 않게(생긴 직후)
        sessA = self.srvA.ensure_default_session(80, 24)
        self.pA = sessA.active_window.active_pane
        hush_pane(self.pA)
        self.pB.feed(b"\x1b[2J\x1b[H$ ")
        self.pB.pty = self.echo = EchoPty(self.pB, self.pB.pty)
        self.pA.pty = self.spyA = _Spy(self.pA.pty)

        self.reader, writer, st0 = await _view_remote(self.sockA)
        self.writers.append(writer)
        self.n_local = len(st0["windows"])
        await write_msg(writer, {"t": "cmd", "action": "remote_attach", "endpoint": self.sockB})
        await _until(self.reader, lambda m: m.get("t") == "status"
                     and any(w.get("remote") for w in m["windows"]), what="병합 status")
        self.link = next(iter(self.srvA._remotes_dict().values()))
        self.writer = writer
        self.rid = await self.enter(self.reader, writer)
        assert self.rid == self.pB.id, (self.rid, self.pB.id)
        return self

    async def enter(self, reader, writer):
        await write_msg(writer, {"t": "cmd", "action": "select_window", "index": self.n_local})
        lay = await _until(reader, lambda m: m.get("t") == "layout", what="원격 layout")
        return lay["active"]

    async def second_viewer(self):
        reader, writer, _st = await _view_remote(self.sockA, self.n_local)
        self.writers.append(writer)
        await self.enter(reader, writer)
        return reader, writer

    async def type(self, text):
        await write_msg(self.writer, _input(self.rid, text))

    async def fix(self, expect, replace, then=" ", **kw):
        msg = {"t": "cmd", "action": "ime-fix", "pane": self.rid, "expect": expect,
               "replace": replace, "then": then, "wait_ms": 150, **kw}
        await write_msg(self.writer, msg)
        seen = []
        reply = await _until(self.reader, lambda m: m.get("t") == "ime_fix",
                             what="ime_fix 회신", seen=seen)
        return reply, seen

    async def close(self):
        for w in self.writers:
            w.close()
        await teardown(self.srvA, self.taskA, self.sockA)
        await teardown(self.srvB, self.taskB, self.sockB)


async def test_remote_pane_is_corrected_by_the_upstream_and_the_reply_comes_back():
    fed = await Fed().start()
    try:
        reader2, _w2 = await fed.second_viewer()
        assert fix.ACTION in fed.link.server_caps, "새 상류가 ime-fix 를 광고하지 않았다"
        mark = len(fed.echo.writes)
        await fed.type("dkssud")                       # 에코를 기다리지 않고 곧바로 명령
        reply, _ = await fed.fix("dkssud", "안녕", id=7)
        assert (reply["ok"], reply["why"], reply.get("id")) == (True, "ok", 7), reply
        assert "_req_token" not in reply, "라우팅 표식이 클라에게 샜다"
        assert reply["pane"] == fed.rid
        sent = fed.echo.sent(mark)
        assert sent == b"dkssud" + BS * 6 + "안녕".encode() + SPACE, sent
        assert await wait_for(lambda: _row(fed.pB) == "$ 안녕"), _row(fed.pB)
        assert fed.spyA.writes == [], "원격 교정이 로컬 패널에 썼다"
        # 같은 링크를 보는 다른 클라에게 회신이 새지 않는다(되돌리기 창·배지는 요청한 클라의 것).
        await _quiet(reader2, lambda m: m.get("t") == "ime_fix")
    finally:
        await fed.close()


async def test_remote_undo_restores_the_original_on_the_upstream():
    fed = await Fed().start()
    try:
        with patched(fix, tty_modes=lambda _pane: RAW):
            await fed.type("dkssud")
            reply, _ = await fed.fix("dkssud", "안녕", id=1)
            assert reply["ok"], reply
            mark = len(fed.echo.writes)
            reply, _ = await fed.fix("안녕 ", "dkssud", then=" ", fallback="\x7f", id=2)
            assert (reply["ok"], reply["why"], reply.get("id")) == (True, "ok", 2), reply
            assert fed.echo.sent(mark) == BS * 3 + b"dkssud" + SPACE, fed.echo.sent(mark)
            assert await wait_for(lambda: _row(fed.pB) == "$ dkssud"), _row(fed.pB)
            # 대조 실패(화면이 이미 바뀌었다) — 사용자의 Backspace 하나만 평소대로 간다.
            mark = len(fed.echo.writes)
            reply, _ = await fed.fix("안녕 ", "dkssud", then=" ", fallback="\x7f", id=3, wait_ms=0)
            assert (reply["ok"], reply["why"]) == (False, "echo"), reply
            assert fed.echo.sent(mark) == b"\x7f", fed.echo.sent(mark)
            assert fed.spyA.writes == []
    finally:
        await fed.close()


async def test_old_upstream_refuses_and_the_space_goes_exactly_once():
    fed = await Fed().start()
    try:
        # 옛 판 상류 = 광고를 안 한 상류(865 의 보수 규칙 — «새것은 하나도 모른다»).
        fed.link.server_caps = None
        assert fix.ACTION in fed.srvA.relay_lacks(fed.link)
        # 그 보기의 실효 능력: status 의 `view_lacks` 에 실린다 → 두 클라의 `server_knows` 가 False.
        fed.srvA._broadcast_status(next(iter(fed.srvA.sessions.values())))
        st = await _until(fed.reader, lambda m: m.get("t") == "status" and "windows" in m
                          and VIEW_LACKS_FIELD in m, what="view_lacks 가 실린 status")
        assert fix.ACTION in st.get(VIEW_LACKS_FIELD, []), st.get(VIEW_LACKS_FIELD)
        # 그래도 명령이 왔다(status 보다 먼저 친 키 — 레이스): 거절 · 스페이스는 한 번 · 상류로.
        await fed.type("dkssud")
        assert await wait_for(lambda: _row(fed.pB) == "$ dkssud"), _row(fed.pB)
        mark = len(fed.echo.writes)
        reply, seen = await fed.fix("dkssud", "안녕", id=9)
        assert (reply["ok"], reply["why"], reply.get("id")) == (False, "remote", 9), reply
        assert await wait_for(lambda: fed.echo.sent(mark) == SPACE), fed.echo.sent(mark)
        await _quiet(fed.reader, lambda m: m.get("t") == "notice"
                     and m.get("key") == "rnotice.relay_unknown", window=0.3)
        assert not any(m.get("key") == "rnotice.relay_unknown" for m in seen)
        assert fed.echo.sent(mark) == SPACE, "스페이스가 정확히 한 번이 아니다"
        assert _row(fed.pB) == "$ dkssud", _row(fed.pB)
        assert fed.spyA.writes == [], "거절 바이트가 로컬 패널로 갔다"
    finally:
        await fed.close()


async def test_remote_view_keeps_the_local_users_settings():
    """원격 탭을 보는 동안에도 로컬 설정이 status 에 남는다 — 상류의 값이 덮으면 클라의 교정 상태
    기계가 꺼져 `ime-fix` 자체가 안 나간다(서버 둘 시험은 명령을 직접 보내 이것을 못 봤다)."""
    fed = await Fed().start()
    try:
        a, b = fed.srvA, fed.srvB
        want = {"ime_autoswitch": "on", "ime_autoswitch_mode": "on", "ime_show": False,
                "shell_integration": False, "ph_max_lines": 7}
        a.ime_autoswitch, a.ime_autoswitch_mode, a.ime_show = "on", "on", False
        a.shell_integration, a._ph_max_lines = False, 7
        b.ime_autoswitch, b.ime_autoswitch_mode, b.ime_show = "off", "off", True
        b.shell_integration, b._ph_max_lines = True, 3
        for opt in ("exit_empty", "exit_bang", "namesync_auto", "prompt_history_bar"):
            want[opt] = False
            setattr(a, opt, False)
            setattr(b, opt, True)
        a.history_limit, b.history_limit = 4321, 1234
        want["history_limit"] = 4321
        b._broadcast_status(next(iter(b.sessions.values())))
        assert await wait_for(lambda: fed.link.last_status.get("history_limit") == 1234), \
            fed.link.last_status
        a._broadcast_status(next(iter(a.sessions.values())))
        st = await _until(fed.reader, lambda m: m.get("t") == "status"
                          and m.get("history_limit") in (4321, 1234), what="원격 보기 status")
        got = {k: st.get(k) for k in want}
        assert got == want, got
    finally:
        await fed.close()
