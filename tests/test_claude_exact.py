"""Claude 프롬프트 정확 채널(pytmux-857) — Ctrl+G 외부 편집기에 pytmux 도우미를 건다.

재는 것:
- 와이어 글자가 한 벌인가(도우미 · 서버 기능 · 코어 차례표 · 스펙).
- 도우미의 «걸린 일 없음» 갈래가 **원래 편집기를 같은 인자로** 돌린다(대조군) — 서버를
  못 찾아도, Claude 의 파일이 아니어도.
- 가짜 Claude(qa/fake_claude.py)의 Ctrl+G 모형이 실측 규칙대로 군다.
- 실 서버 + 실 PTY + 가짜 Claude + 도우미 왕복: 읽기가 줄 끝 공백까지 정확 · 쓰기가 통째
  대체 + 커서 끝 · 기대가 틀리면 안 덮음(changed) · 사용자가 직접 누른 Ctrl+G 는 원래
  편집기 · Ctrl+G 를 못 받으면 timeout → 늦은 도우미는 abort · 무장 안 된 패널은 not_armed.
"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile

import harness
from harness import patched, running_server, wait_for

from pytmuxlib import featurecalls_io, promptreplace
from pytmuxlib.claude import exact_helper, exactedit

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QA = os.path.join(ROOT, "qa")
if QA not in sys.path:
    sys.path.insert(0, QA)
import fake_claude  # noqa: E402

_RECORDER = r'''
import json, os, sys
out = os.environ["PYTMUX_TEST_REC_OUT"]
path = sys.argv[-1] if len(sys.argv) > 1 else None
body = None
if path and os.path.isfile(path):
    with open(path, encoding="utf-8", newline="") as fh:
        body = fh.read()
with open(out, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"argv": sys.argv[1:], "body": body}) + "\n")
'''


def _recorder(tmp):
    """원래 편집기 대역 — 받은 인자와 파일 내용을 적고 아무것도 안 고친 채 0 으로 끝난다."""
    path = os.path.join(tmp, "rec_editor.py")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(_RECORDER)
    return path


def _records(out):
    try:
        with open(out, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]
    except OSError:
        return []


def _claude_file(tmp, body="x"):
    d = os.path.join(tmp, "claude")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, "claude-prompt-0b5c7c5e-2f0a-4f59-9a77-5d7f1c1e2a33.md")
    with open(p, "w", encoding="utf-8", newline="") as fh:
        fh.write(body)
    return p


# ── 와이어 한 벌 ──────────────────────────────────────────────────────────────

def test_wire_words_are_one_source():
    assert exact_helper.REQUEST_TYPE == exactedit.REQUEST_TYPE == featurecalls_io.CLAUDE_EXACT_REQUEST
    assert exact_helper._PROMPT_FILE.pattern == exactedit._PROMPT_FILE.pattern
    assert (exact_helper.OK, exact_helper.CHANGED, exact_helper.FAILED) == (
        exactedit.OK, exactedit.CHANGED, exactedit.FAILED)
    assert exactedit.ACTION == promptreplace.EXACT_ACTION == "claude_exact"
    reasons = {v for k, v in vars(exactedit).items()
               if k.isupper() and isinstance(v, str) and k in (
                   "OK", "NOT_ARMED", "REMOTE", "NO_PANE", "BUSY", "BAD", "TIMEOUT", "CHANGED",
                   "FAILED", "TOO_LARGE")}
    assert reasons == set(promptreplace.EXACT_REASONS), reasons
    assert promptreplace.EXACT_CHANGED == exactedit.CHANGED
    # 클라 보호 기한은 서버 기한(claim + done)보다 길어야 서버의 timeout 회신을 먼저 받는다.
    assert promptreplace.EXACT_GUARD > exactedit.CLAIM_TIMEOUT + exactedit.DONE_TIMEOUT


def test_server_advertises_the_action():
    from pytmuxlib import servercmd
    assert promptreplace.EXACT_ACTION in servercmd._CMD_TABLE
    assert servercmd._CMD_TABLE[promptreplace.EXACT_ACTION][1] == servercmd.HANDLED


def test_claude_prompt_path_shape():
    ok = os.path.join("C:\\t", "claude", "claude-prompt-1f2e3d4c-aaaa-4bbb-8ccc-123456789abc.md")
    for p in (ok, "/tmp/claude/claude-prompt-abc.md"):
        assert exactedit.is_claude_prompt_path(p), p
    for p in ("COMMIT_EDITMSG", "/tmp/claude-prompt-.md", "/tmp/x/claude-prompt-a.txt",
              "/tmp/git-rebase-todo", None, 3):
        assert not exactedit.is_claude_prompt_path(p), p


# ── 도우미: 걸린 일 없음 = 원래 편집기(대조군) ──────────────────────────────────

def _helper_env(tmp, **extra):
    out = os.path.join(tmp, "rec.jsonl")
    env = {k: v for k, v in os.environ.items()
           if k not in ("PYTMUX", "PYTMUX_PANE_REF", "VISUAL", "EDITOR", exact_helper.ENV_REAL)}
    env["PYTMUX_TEST_REC_OUT"] = out
    env.update(extra)
    return env, out


def test_helper_runs_real_editor_with_same_args_when_not_claude_file():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        rec = _recorder(tmp)
        env, out = _helper_env(tmp, **{exact_helper.ENV_REAL: f"{sys.executable} {rec} --wait"})
        target = os.path.join(tmp, "COMMIT_EDITMSG")
        with open(target, "w") as fh:
            fh.write("msg")
        rc = exact_helper.main(["-n", target], env)
        assert rc == 0
        assert _records(out) == [{"argv": ["--wait", "-n", target], "body": "msg"}], _records(out)


def test_helper_falls_back_when_server_unreachable_or_absent():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        rec = _recorder(tmp)
        path = _claude_file(tmp, "a  ")
        # ⑴ 패널 환경이 없다(PYTMUX 없음) · ⑵ 있지만 서버가 없다(죽은 엔드포인트)
        env1, out = _helper_env(tmp, **{exact_helper.ENV_REAL: f"{sys.executable} {rec}"})
        env2 = dict(env1, PYTMUX="tcp:127.0.0.1:1", PYTMUX_PANE_REF="0123456789abcdef")
        for env in (env1, env2):
            assert exact_helper.main([path], env) == 0
        got = _records(out)
        assert [r["argv"] for r in got] == [[path], [path]], got
        assert all(r["body"] == "a  " for r in got)


def test_helper_uses_editor_when_real_visual_empty():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        rec = _recorder(tmp)
        env, out = _helper_env(tmp, **{exact_helper.ENV_REAL: "",
                                        "EDITOR": f"{sys.executable} {rec}"})
        assert exact_helper.real_argv(env, ["f"]) == [sys.executable, rec, "f"]
        assert exact_helper.main([os.path.join(tmp, "nope.txt")], env) == 0
        assert _records(out)[0]["argv"] == [os.path.join(tmp, "nope.txt")]
    default = "notepad" if os.name == "nt" else "vi"
    assert exact_helper.real_argv({}, ["f"]) == [default, "f"]


def test_helper_entry_point_as_visual_command():
    """`VISUAL` 에 심는 그 명령 꼴로(`<python> <도우미>` + 경로) 실제로 띄워 본다."""
    cmd = exactedit.visual_command()
    assert cmd and len(cmd.split()) == 2, cmd
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        rec = _recorder(tmp)
        env, out = _helper_env(tmp, **{exact_helper.ENV_REAL: f"{sys.executable} {rec}"})
        path = _claude_file(tmp, "z")
        r = subprocess.run(cmd.split() + [path], env=env, timeout=30)
        assert r.returncode == 0
        assert _records(out) == [{"argv": [path], "body": "z"}]


def test_pane_env_arms_only_when_on():
    class S:
        claude_edit_exact = False
        issue_device_id = "d" * 64

        def _log_error(self, *a, **k):
            pass
    s = S()
    env = {"VISUAL": "vim -f"}
    exactedit.pane_env(s, env, "a" * 16)
    assert env == {"VISUAL": "vim -f"}, "꺼져 있으면 흔적 0"
    s.claude_edit_exact = True
    exactedit.pane_env(s, env, "a" * 16)
    assert env["VISUAL"] == exactedit.visual_command()
    assert env[exactedit.ENV_REAL] == "vim -f"
    assert "a" * 16 in s._exact_armed
    # 이미 도우미를 든 셸(중첩) — 원래 값을 물려받는다(도우미 → 도우미 고리 없음).
    env2 = dict(env)
    exactedit.pane_env(s, env2, "b" * 16)
    assert env2[exactedit.ENV_REAL] == "vim -f"
    # 설치 키가 없어 패널 참조가 설 수 없는 서버는 심지 않는다.
    s.issue_device_id = None
    env3 = {"VISUAL": "nano"}
    exactedit.pane_env(s, env3, "c" * 16)
    assert env3 == {"VISUAL": "nano"}


# ── 가짜 Claude 의 Ctrl+G 모형(실측 §5) ────────────────────────────────────────

def test_fake_claude_ctrl_g_model():
    seen = []

    def editor(rewrite=None, rc=0):
        def run(argv):
            path = argv[-1]
            with open(path, encoding="utf-8", newline="") as fh:
                seen.append((argv[:-1], os.path.basename(os.path.dirname(path)),
                             os.path.basename(path), fh.read()))
            if rewrite is not None:
                with open(path, "w", encoding="utf-8", newline="") as fh:
                    fh.write(rewrite)
            return rc
        return run

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        ed = fake_claude.run_keys("hello world  \x1b[D\x1b[D")      # 커서가 끝 공백 앞
        cur = ed.cur
        assert fake_claude.external_edit(ed, ["ed", "-x"], tmp, editor()) == "unchanged"
        assert (ed.text, ed.cur) == ("hello world  ", cur), "그대로면 버퍼·커서 무변"
        argv, sub, name, body = seen[-1]
        assert argv == ["ed", "-x"] and sub == "claude" and exactedit.is_claude_prompt_path(name)
        assert body == "hello world  ", "줄 끝 공백 보존 · 끝 줄바꿈 없음"
        assert fake_claude.external_edit(ed, ["ed"], tmp, editor("새 글\n둘째  \n")) == "applied"
        assert (ed.text, ed.cur) == ("새 글\n둘째  ", len("새 글\n둘째  ")), "끝 줄바꿈 하나만 뗌 · 커서 끝"
        assert fake_claude.external_edit(ed, ["ed"], tmp, editor("버려질 글", rc=1)) == "rc"
        assert ed.text == "새 글\n둘째  ", "종료 코드 ≠ 0 이면 적용 안 함"
        assert os.listdir(os.path.join(tmp, "claude")) == [], "임시 파일은 지운다"
        # 붙여넣기 자리표시자 — 파일에는 펼쳐져 들어가고, 본문이 남으면 다시 접힌다.
        ed2 = fake_claude.run_keys("A\x1b[200~l1\nl2\nl3\x1b[201~",
                                   fake_claude.Faults(paste_collapse=2))
        token = next(iter(ed2.pastes))
        assert ed2.text == "A" + token
        fake_claude.external_edit(ed2, ["ed"], tmp, editor("B" + "l1\nl2\nl3"))
        assert seen[-1][3] == "Al1\nl2\nl3"
        assert ed2.text == "B" + token and ed2.expanded() == "Bl1\nl2\nl3"
        assert fake_claude.external_edit(ed2, [], tmp, editor()) == "none"


# ── 실 서버 · 실 PTY · 가짜 Claude · 도우미 ────────────────────────────────────

class _Client:
    remote_view = None


async def _exact(server, client, sess, replies, **msg):
    n = len(replies)
    await exactedit.start(server, client, sess, msg)
    assert await wait_for(lambda: len(replies) > n, timeout=15), "회신이 안 왔다"
    return replies[-1]


def _state(path):
    return fake_claude.read_state(path)


async def _fake_pane(server, sess, tmp, name, extra_env=None):
    state = os.path.join(tmp, name + ".json")
    fake = os.path.join(QA, "fake_claude.py")
    env = {**os.environ, **(extra_env or {})}
    with patched(os, environ=env):
        server.new_window(sess, cmd=f"{sys.executable} {fake} --state {state}")
    pane = sess.active_window.active_pane
    assert await wait_for(lambda: _state(state).get("ready"), timeout=20), "가짜 Claude 가 안 떴다"
    return pane, state


async def test_exact_channel_round_trip_on_real_pty():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        rec = _recorder(tmp)
        rec_out = os.path.join(tmp, "rec.jsonl")
        base_env = {"VISUAL": f"{sys.executable} {rec}", "PYTMUX_TEST_REC_OUT": rec_out,
                    "TEMP": tmp, "TMP": tmp, "TMPDIR": tmp}
        async with running_server() as (server, _, _):
            replies = []

            async def send_to(c, obj):
                replies.append(obj)
                return True
            server._send_to = send_to
            try:
                sess = server.ensure_default_session(100, 30)
                client = _Client()
                # 꺼진 채 띄운 패널 = 무장 안 됨(대조군).
                plain, _ = await _fake_pane(server, sess, tmp, "plain", base_env)
                r = await _exact(server, client, sess, replies, op="read", pane=plain.id, req=1)
                assert (r["ok"], r["reason"], r["req"]) == (False, exactedit.NOT_ARMED, 1), r
                assert "exact" not in server._layout_msg(sess)["panes"][0], "무장 안 된 패널에 칸"

                server.set_claude_edit_exact(True)
                pane, state = await _fake_pane(server, sess, tmp, "armed", base_env)
                with patched(os, environ={**os.environ, **base_env}):
                    env = server._panel_env(pane.pane_key)
                assert env["VISUAL"] == exactedit.visual_command()
                assert env[exactedit.ENV_REAL] == base_env["VISUAL"]

                lay = server._layout_msg(sess)["panes"]
                assert [p.get("exact") for p in lay if p["id"] == pane.id] == [True], lay
                assert featurecalls_io.claude_exact_armed(server, pane) is exactedit.armed(
                    server, pane) is True
                pane.pty.write("hello  ".encode())
                assert await wait_for(lambda: _state(state).get("buffer") == "hello  ")
                # 읽기 — 줄 끝 공백까지 정확(화면 긁기는 rstrip 한다).
                r = await _exact(server, client, sess, replies, op="read", pane=pane.id, req=2)
                assert (r["ok"], r["text"], r["op"], r["pane"]) == (True, "hello  ", "read",
                                                                      pane.id), r
                assert _state(state)["buffer"] == "hello  "
                # 쓰기 — 기대가 맞으면 통째 대체 · 커서는 끝.
                new = "새 글\n둘째 줄  "
                r = await _exact(server, client, sess, replies, op="write", pane=pane.id, req=3,
                                 text=new, expect="hello  ")
                assert (r["ok"], r["reason"], r["text"]) == (True, exactedit.OK, new), r
                assert await wait_for(lambda: _state(state).get("buffer") == new)
                assert _state(state)["cursor"] == len(new)
                # 커서가 줄 가운데여도 통째로 — 커서 뒤 글이 안 남고 커서는 끝(키 합성과 다른 점).
                pane.pty.write(b"\x1b[D\x1b[D\x1b[D\x1b[D")
                assert await wait_for(lambda: _state(state).get("cursor") == len(new) - 4)
                mid = "가운데서 바꾼 글"
                r = await _exact(server, client, sess, replies, op="write", pane=pane.id, req=31,
                                 text=mid, expect=new)
                assert (r["ok"], r["text"]) == (True, mid), r
                assert await wait_for(lambda: _state(state).get("buffer") == mid)
                assert _state(state)["cursor"] == len(mid)
                # 긴 입력 — 인증 전 첫 프레임 상한(64KiB)을 넘는 글도 왕복한다(도우미는 경로만 싣는다).
                long = "\n".join(f"{i:04d} 긴 줄 · trailing  " for i in range(4000))
                assert len(long.encode()) > 64 * 1024
                r = await _exact(server, client, sess, replies, op="write", pane=pane.id, req=32,
                                 text=long, expect=mid)
                assert (r["ok"], r["reason"]) == (True, exactedit.OK), r["reason"]
                assert await wait_for(lambda: _state(state).get("buffer") == long, timeout=20)
                r = await _exact(server, client, sess, replies, op="read", pane=pane.id, req=33)
                assert r["ok"] and r["text"] == long, (r["reason"], len(r["text"] or ""))
                r = await _exact(server, client, sess, replies, op="write", pane=pane.id, req=34,
                                 text=new, expect=long)
                assert r["ok"], r["reason"]
                assert await wait_for(lambda: _state(state).get("buffer") == new)
                # 쓰기 — 기대가 틀리면 안 덮는다(changed) · 지금 버퍼를 돌려준다.
                runs0 = _state(state)["editor_runs"]
                r = await _exact(server, client, sess, replies, op="write", pane=pane.id, req=4,
                                 text="덮으면 안 됨", expect="stale")
                assert (r["ok"], r["reason"], r["text"]) == (False, exactedit.CHANGED, new), r
                # 편집기(도우미)가 끝나 Claude 가 파일을 다시 본 뒤에 잰다 — 고정 대기 대신.
                assert await wait_for(lambda: _state(state)["editor_runs"] == runs0 + 1)
                assert _state(state)["buffer"] == new
                assert _records(rec_out) == [], "걸린 일이 있는 동안 원래 편집기를 띄웠다"
                # 사용자가 직접 누른 Ctrl+G — 걸린 일 없음 → 원래 편집기를 같은 인자로.
                runs = _state(state)["editor_runs"]
                pane.pty.write(b"\x07")
                assert await wait_for(lambda: _records(rec_out), timeout=15)
                got = _records(rec_out)
                assert len(got) == 1 and len(got[0]["argv"]) == 1, got
                assert exactedit.is_claude_prompt_path(got[0]["argv"][0])
                assert got[0]["body"] == new
                assert await wait_for(lambda: _state(state)["editor_runs"] == runs + 1)
                assert _state(state)["buffer"] == new
                # 모양이 틀린 요청 · 원격 보기 · 없는 패널.
                r = await _exact(server, client, sess, replies, op="nuke", pane=pane.id, req=5)
                assert r["reason"] == exactedit.BAD
                remote = _Client()
                remote.remote_view = object()
                r = await _exact(server, remote, sess, replies, op="read", pane=pane.id, req=6)
                assert r["reason"] == exactedit.REMOTE
                r = await _exact(server, client, sess, replies, op="read", pane=987654, req=7)
                assert r["reason"] == exactedit.NO_PANE

                # Ctrl+G 를 못 받는 Claude(권한 상자 등) — timeout 회신, 늦은 도우미는 abort.
                deaf, _dstate = await _fake_pane(
                    server, sess, tmp, "deaf",
                    {**base_env, "PYTMUX_FAKE_CLAUDE_IGNORE_KEY": "ctrl-g"})
                with patched(exactedit, CLAIM_TIMEOUT=0.3):
                    r = await _exact(server, client, sess, replies, op="read", pane=deaf.id,
                                     req=8)
                assert (r["ok"], r["reason"]) == (False, exactedit.TIMEOUT), r
                late = exactedit.handle_request(server, deaf.pane_key, {
                    "op": "claim", "path": _claude_file(tmp)})
                assert late == {"job": {"op": "abort"}}, late
                assert exactedit.handle_request(server, deaf.pane_key, {
                    "op": "claim", "path": _claude_file(tmp)}) == {"job": None}
                # Claude 의 파일이 아닌 claim 은 일을 가져가지 않는다.
                assert exactedit.handle_request(server, pane.pane_key, {
                    "op": "claim", "path": os.path.join(tmp, "COMMIT_EDITMSG")}) == {"job": None}
            finally:
                del server._send_to


# ── 정본 클라: 작성창 인계·적용이 정확 채널을 먼저 탄다 ─────────────────────────

def _client_bits():
    from test_compose_prompt import _claude_prompt_screen, _wait_compose, _with_app
    return _claude_prompt_screen, _wait_compose, _with_app


def _arm(app, pid, on=True):
    """서버가 그 패널에 `exact` 칸을 실은 것처럼 · 서버가 action 을 아는 것처럼 둔다."""
    for p in app.layout.get("panes", []):
        if p["id"] == pid:
            if on:
                p["exact"] = True
            else:
                p.pop("exact", None)
    app.server_caps = frozenset(app.server_caps or ()) | {promptreplace.EXACT_ACTION}


def _rig(app):
    sent_in, sent_cmd, msgs = [], [], []
    app.send_input = lambda d: sent_in.append(d)
    app.send_cmd = lambda action, **kw: sent_cmd.append((action, kw))
    app.display_message = lambda t, *a, **kw: msgs.append(t)
    return sent_in, sent_cmd, msgs


async def _cancel(pilot, app):
    scr = app.screen_stack[-1]
    await pilot.press("escape")                 # 메뉴 모드
    assert await harness.wait_until(pilot, lambda: scr._esc_mode is True)
    await pilot.press("escape")                 # 취소
    assert await harness.wait_until(pilot, lambda: len(app.screen_stack) == 1)


def _exact_cmds(sent_cmd):
    return [kw for a, kw in sent_cmd if a == promptreplace.EXACT_ACTION]


async def test_compose_reads_exact_buffer_and_writes_back_whole():
    """무장된 Claude 패널: 열기 = 정확한 버퍼를 읽은 뒤에야 뜬다(끝 공백·화면 밖 줄 그대로) ·
    적용 = 키 합성 없이 `write`(기대 = 읽은 글) · ok 면 화면 확인만 건다."""
    from textual.widgets import TextArea
    from pytmuxlib import i18n
    shot, wait_compose, with_app = _client_bits()

    async def body(app, pilot, srv):
        sent_in, sent_cmd, msgs = _rig(app)
        pid = app.layout.get("active")
        shot(app, pid, "hello")                 # 화면은 rstrip 된 글만 보인다
        _arm(app, pid)
        app.open_compose()
        reqs = _exact_cmds(sent_cmd)
        assert [(r["op"], r["pane"]) for r in reqs] == [("read", pid)], sent_cmd
        assert len(app.screen_stack) == 1, "회신 전에 작성창이 떴다"
        app.open_compose()                      # 읽는 중 두 번째 열기는 무시
        assert len(_exact_cmds(sent_cmd)) == 1
        exact = "hello  \n화면 밖 둘째 줄"
        # 호출부까지 — 서버 프레임 디스패치(`_dispatch`)가 회신을 이 자리로 넘긴다.
        app._dispatch({"t": promptreplace.EXACT_MSG, "req": reqs[0]["req"], "op": "read",
                       "pane": pid, "ok": True, "reason": "ok", "text": exact})
        await wait_compose(pilot, app)
        ta = app.screen_stack[-1].query_one(TextArea)
        assert ta.text == exact, repr(ta.text)
        ta.text = "고친 글  "
        await pilot.press("ctrl+s")
        assert await harness.wait_until(pilot, lambda: len(_exact_cmds(sent_cmd)) == 2)
        w = _exact_cmds(sent_cmd)[1]
        assert (w["op"], w["pane"], w["text"], w["expect"]) == ("write", pid, "고친 글  ", exact), w
        assert sent_in == [] and not [c for c in sent_cmd if c[0] == "paste"], "키 합성이 섞였다"
        assert app._exact_reply({"t": "claude_exact", "req": w["req"], "op": "write",
                                 "pane": pid, "ok": True, "reason": "ok", "text": "고친 글  "})
        assert app._prompt_verify and app._prompt_verify["expect"] == "고친 글  "
        assert sent_in == [] and msgs == []
        # 늦은 회신 · 남의 회신은 버린다.
        assert not app._exact_reply({"t": "claude_exact", "req": w["req"], "ok": True})
        assert i18n.t("compose.exact_changed") not in msgs
    await with_app(body)


async def test_compose_exact_fallbacks_and_changed_guard():
    """read 실패 → 긁기 시드로 열고 적용은 키 합성 · write `changed` → 안 덮고 알림(초안 보존) ·
    write 그 밖의 실패(timeout) → 키 합성으로 떨어진다 · 보호 기한."""
    from textual.widgets import TextArea
    from pytmuxlib import i18n
    shot, wait_compose, with_app = _client_bits()

    async def body(app, pilot, srv):
        sent_in, sent_cmd, msgs = _rig(app)
        pid = app.layout.get("active")
        shot(app, pid, "abc")
        _arm(app, pid)
        # ⑴ read not_armed → 긁기 시드 · 적용은 종전 키 합성(write 를 안 보낸다).
        app.open_compose()
        req = _exact_cmds(sent_cmd)[-1]["req"]
        app._exact_reply({"t": "claude_exact", "req": req, "ok": False, "reason": "not_armed"})
        await wait_compose(pilot, app)
        app.screen_stack[-1].query_one(TextArea).text = "X"
        await pilot.press("ctrl+s")
        assert await harness.wait_until(pilot, lambda: sent_in)
        assert sent_in == [promptreplace.clear_bytes("abc")]
        assert [r["op"] for r in _exact_cmds(sent_cmd)] == ["read"]
        assert await harness.wait_until(pilot, lambda: len(app.screen_stack) == 1)
        # ⑵ read ok · write changed → 아무것도 안 보내고 알린다 · 초안은 남는다.
        sent_in.clear()
        app._prompt_verify = None
        app.open_compose()
        req = _exact_cmds(sent_cmd)[-1]["req"]
        app._exact_reply({"t": "claude_exact", "req": req, "ok": True, "text": "abc"})
        await wait_compose(pilot, app)
        app.screen_stack[-1].query_one(TextArea).text = "새것"
        await pilot.press("ctrl+s")
        assert await harness.wait_until(pilot, lambda: _exact_cmds(sent_cmd)[-1]["op"] == "write")
        w = _exact_cmds(sent_cmd)[-1]
        app._exact_reply({"t": "claude_exact", "req": w["req"], "ok": False,
                          "reason": promptreplace.EXACT_CHANGED, "text": "남이 바꾼 글"})
        assert sent_in == [] and msgs[-1] == i18n.t("compose.exact_changed"), msgs
        assert app._compose_draft == "새것" and app._prompt_verify is None
        # ⑶ write timeout → 키 합성 폴백.
        assert await harness.wait_until(pilot, lambda: len(app.screen_stack) == 1)
        app.open_compose()
        req = _exact_cmds(sent_cmd)[-1]["req"]
        app._exact_reply({"t": "claude_exact", "req": req, "ok": True, "text": "abc"})
        await wait_compose(pilot, app)
        app.screen_stack[-1].query_one(TextArea).text = "Y"
        await pilot.press("ctrl+s")
        assert await harness.wait_until(pilot, lambda: _exact_cmds(sent_cmd)[-1]["op"] == "write")
        app._exact_reply({"t": "claude_exact", "req": _exact_cmds(sent_cmd)[-1]["req"],
                          "ok": False, "reason": "timeout"})
        assert sent_in == [promptreplace.clear_bytes("abc")], sent_in
        assert ("paste", {"text": "Y"}) in sent_cmd
        # ⑷ 보호 기한(회신 없음) → 긁기 시드로 연다 · 그 뒤의 진짜 회신은 버린다.
        assert await harness.wait_until(pilot, lambda: len(app.screen_stack) == 1)
        app.open_compose()
        req = _exact_cmds(sent_cmd)[-1]["req"]
        assert app._exact_reply(None, req=req)
        await wait_compose(pilot, app)
        assert app.screen_stack[-1].query_one(TextArea).text == "abc"
        assert not app._exact_reply({"t": "claude_exact", "req": req, "ok": True, "text": "늦음"})
    await with_app(body)


async def test_compose_without_exact_column_never_asks():
    """대조군 — 레이아웃에 `exact` 칸이 없거나(기본 off) 서버가 action 을 모르거나 Claude
    패널이 아니면 한 번도 묻지 않고 곧바로 연다(종전과 같다)."""
    shot, wait_compose, with_app = _client_bits()

    async def body(app, pilot, srv):
        _sent_in, sent_cmd, _msgs = _rig(app)
        pid = app.layout.get("active")
        shot(app, pid, "abc")
        _arm(app, pid, on=False)
        app.open_compose()
        await wait_compose(pilot, app)
        assert _exact_cmds(sent_cmd) == []
        await _cancel(pilot, app)
        _arm(app, pid)
        app.server_caps = frozenset()              # 옛 서버
        app.open_compose()
        await wait_compose(pilot, app)
        assert _exact_cmds(sent_cmd) == []
        await _cancel(pilot, app)
        _arm(app, pid)
        app.pane_claude = {}                       # Claude 패널이 아니다(긁기 불가)
        app.open_compose()
        await wait_compose(pilot, app)
        assert _exact_cmds(sent_cmd) == []
    await with_app(body)
