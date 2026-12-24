"""검수 새 배터리 2026-07-25 — mdir / rec / (federation 표시층) 적대적 입력.

배경: 검수 2026-07-17 §6 말미의 잔여 5줄 중 `MDIR-2/3`·`REC-1/2`·`F5/F6` 는 **이름만
있고 정의부가 없어**(전 문서 grep 0건) 다음 사이클에 복원 불가능한 부채가 됐다(§9.3).
옛 ID 를 억측으로 되살리는 대신 **세 영역을 새로 훑는** 것이 정직한 처리라고 판정했고,
이 파일이 그 배터리다. 발견은 여기 테스트로 남고(=증상+앵커+재현이 코드로 보존된다),
같은 실수를 반복하지 않는다.

이 배터리가 고정하는 계약:
  mdir · ★ **그 공격 표면이 사라졌다**(pytmux-1057 — 파일 관리자 은퇴). 종전에는 서버가 클라의
          요청으로 파일을 복사·이동·삭제했고, 이 배터리가 그 조작의 적대적 입력 여섯(목적지 트리 안
          심링크 · 끊어진 목적지 심링크 · rename 의 같은 형제 · 파일→디렉터리 덮어쓰기 · 루트·
          자기하위·경로구분자 이름 · 평범한 병합의 대조군)을 쟀다. 그 코드(`mdir/server.py`
          `mdir_op_msg`·`_merge_copy_no_follow`)가 없으므로 같은 모양의 입력으로 **아무 일도
          일어나지 않는다** 를 잰다 — 실 서버에 그 프레임이 와도 임시 디렉터리가 그대로다.
          ⛔ 실리는 경로는 **전부 그 임시 디렉터리 안**이다(루트·홈 같은 진짜 자리를 대상으로 싣지
          않는다 — 누가 핸들러를 되살렸을 때 이 시험이 사고가 되지 않게).
  rec  · (캡처 파일명 조각 `_safe` 의 탈출 방지 시험은 pytmux-930 에서 REC 와 함께 걷었다 —
          서버가 캡처 파일을 만들지 않는다.) 비공개 파일 0600(`ipc.open_private`)은 남는다.
"""
import importlib
import importlib.util
import os
import stat
import tempfile

import harness  # noqa: F401
from harness import running_server, wait_for


def _snapshot(root):
    """`root` 아래 (상대경로 → 종류·내용). 링크는 **따라가지 않고** 그 대상 글자만 적는다."""
    out = {}
    for d, dirs, files in os.walk(root, followlinks=False):
        for n in dirs + files:
            p = os.path.join(d, n)
            rel = os.path.relpath(p, root)
            if os.path.islink(p):
                out[rel] = ("link", os.readlink(p))
            elif os.path.isdir(p):
                out[rel] = ("dir", None)
            else:
                with open(p, "rb") as f:
                    out[rel] = ("file", f.read())
    return out


# ── mdir: 은퇴한 파일 조작에 적대적 입력을 넣어도 아무 일도 없다 ──────────────

async def test_the_retired_file_operations_do_nothing_with_hostile_input():
    """종전 배터리의 입력 모양(끊어진 목적지 심링크 · 목적지 트리 안 심링크 · 파일→디렉터리 ·
    자기 하위 · 경로 구분자 이름)을 실 서버의 `request_mdir_op` 로 넣는다. 서버는 은퇴 안내 하나로
    답하고(트레이스백 없음 — `running_server` 가 끝에 error.log 를 단언한다) 임시 디렉터리는
    그대로다. 심링크를 못 만드는 상자(Windows 권한 없음)에서는 링크 없이 같은 조작을 잰다."""
    from pytmuxlib import i18n
    from pytmuxlib.model import ClientConn

    assert importlib.util.find_spec("pytmuxlib.mdir") is None, "파일 조작 코드가 되살아났다"

    class _W:
        def write(self, b):
            pass

        def is_closing(self):
            return False

    with tempfile.TemporaryDirectory(prefix="pytmux-1057-audit-") as d:
        src = os.path.join(d, "src")
        dst = os.path.join(d, "dst")
        victim = os.path.join(d, "victim")
        for sub in (os.path.join(src, "clash"), os.path.join(dst, "inner"), victim):
            os.makedirs(sub)
        for path, body in ((os.path.join(src, "clash", "f.txt"), b"payload"),
                           (os.path.join(src, "plain.txt"), b"plain"),
                           (os.path.join(victim, "keep.txt"), b"keep")):
            with open(path, "wb") as f:
                f.write(body)
        links = True
        try:
            os.symlink(victim, os.path.join(dst, "clash"))                 # 목적지 트리 안 링크
            os.symlink(os.path.join(d, "nowhere"), os.path.join(dst, "plain.txt"))   # 끊어진 링크
        except OSError as e:
            if not (os.name == "nt" and getattr(e, "winerror", None) == 1314):
                raise
            links = False
        before = _snapshot(d)
        assert before[os.path.join("victim", "keep.txt")] == ("file", b"keep")
        ops = [
            {"op": "copy", "src": [os.path.join(src, "clash")], "dst": dst, "overwrite": True},
            {"op": "copy", "src": [os.path.join(src, "plain.txt")], "dst": dst, "overwrite": True},
            {"op": "rename", "src": [os.path.join(src, "plain.txt")], "name": "plain.txt",
             "dst": dst},
            {"op": "copy", "src": [os.path.join(src, "plain.txt")],
             "dst": os.path.join(dst, "inner"), "overwrite": True},        # 파일 → 디렉터리
            {"op": "move", "src": [src], "dst": os.path.join(src, "clash")},       # 자기 하위
            {"op": "mkdir", "dst": dst, "name": "a" + os.sep + "b"},               # 경로 구분자 이름
            {"op": "rename", "src": [os.path.join(victim, "keep.txt")],
             "name": os.path.join("inner", "escaped")},
            {"op": "delete", "src": [os.path.join(victim, "keep.txt")], "confirmed": True},
        ]
        for op in ops:      # ⛔ 실리는 경로는 전부 임시 디렉터리 안이다
            for path in list(op.get("src") or ()) + ([op["dst"]] if "dst" in op else []):
                assert os.path.abspath(path).startswith(os.path.abspath(d) + os.sep), (op, path)
        async with running_server() as (srv, _task, _sock):
            sess = srv.ensure_default_session(80, 24)
            client = ClientConn(_W())
            client.session, client.cols, client.rows, client.remote_view = sess, 80, 24, None
            sent = []

            async def _to(c, obj):
                sent.append(obj)
                return True
            srv._send_to = _to
            want = {"t": "notice", "sev": "info", "key": "ccmsg.retired_mdir", "kw": {},
                    "text": i18n.t("ccmsg.retired_mdir")}
            for op in ops:
                sent.clear()
                await srv._handle_cmd(client, {"t": "cmd", "action": "request_mdir_op", **op})
                assert await wait_for(lambda: sent, 2.0), op
                assert sent == [want], (op, sent)
                assert _snapshot(d) == before, f"{op}: 은퇴한 조작이 파일시스템을 건드렸다"
    if not links:
        from run import skip
        skip("Windows: 심링크 생성 권한 없음 — 링크 없이 쟀다(개발자 모드/관리자 필요)")


# ── 비공개 파일 권한(옛 rec 절에서 남은 것) ───────────────────────────────

async def test_open_private_makes_owner_only_files():
    """`ipc.open_private` 은 0600 으로 만든다(F4 규율 — 권한이 풀리면 같은 머신의 다른 로컬
    사용자가 읽는다). 종전에는 REC 캡처 파일의 계약이었고 그 기능은 pytmux-930 에서 은퇴했지만,
    같은 함수가 opts·상태 파일을 쓰므로 시험은 남긴다."""
    if os.name == "nt":
        from run import skip
        skip("POSIX 권한 전용")
    d = tempfile.mkdtemp()
    os.chmod(d, 0o755)
    from pytmuxlib import ipc
    p = os.path.join(d, "f.log")
    with ipc.open_private(p, "a") as f:
        f.write("x")
    assert stat.S_IMODE(os.stat(p).st_mode) & 0o077 == 0, "캡처 파일이 열려 있다"


# ── federation: 신뢰불가 상류가 실어 보낸 목록(F-G) ────────────────────────

async def test_mdir_frames_from_a_hostile_upstream_are_not_handled_at_all():
    """**F-G(2026-07-25)의 mdir 쪽**: 종전에는 원격 보기에서 상류가 준 `mdir_list` 가 그대로 클라의
    판에 들어갔고, 그래서 길이 상한·모양 검증(`_sane_entries`)을 쟀다. 파일 관리자가 은퇴해
    (pytmux-1057) 정본 클라에는 그 프레임을 **받는 손이 없다** — 적대적 상류가 5만 줄·잡값을 실어
    보내도 판이 열리지 않고 아무것도 정렬·렌더하지 않는다."""
    from pytmuxlib import clientfeatures

    class _App:
        def __init__(self):
            self.touched = []

        def __getattr__(self, name):          # 무엇이든 만지면 기록한다
            self.touched.append(name)
            raise AttributeError(name)

    hostile = ([{"n": "f%d" % i} for i in range(50_000)]
               + ["문자열", 42, None, {}, {"n": ""}, {"n": 7},
                  {"n": "ok", "s": "많이", "m": {"a": 1}}])
    for t in ("mdir_list", "mdir_result", "mdir_view", "mdir_arc", "mdir_conflict"):
        app = _App()
        assert clientfeatures.handle_message(
            app, {"t": t, "path": "x", "entries": hostile, "rows": hostile}) is False, t
        assert not [n for n in app.touched if "mdir" in n.lower() or n == "push_screen"], app.touched
    assert importlib.util.find_spec("pytmuxlib.mdir") is None


async def test_ncd_children_from_hostile_upstream_are_capped():
    """ncd 트리도 같은 처방(상한 + 문자열만)."""
    nscreen = importlib.import_module("pytmuxlib.ncd.screen")
    view = nscreen._NcdView.__new__(nscreen._NcdView)
    view._children = {}
    view._pending = None
    view._expanded = set()
    # 생성자를 우회하므로 생성자가 정하는 것도 여기서 정해야 한다: `_nt` 는 **경로의 OS**
    # (서버가 nc_list 로 알려 주는 값)이고 `_children` 키가 그걸로 정규화된다(p4 67613).
    view._nt = False
    view._rebuild_rows = lambda keep_path=None: None
    view.fill_children("/p", ["a"] * 50_000 + [7, None, {}, ""])
    got = view._children["/p"]
    assert len(got) <= nscreen._MAX_DIRS and all(isinstance(d, str) and d
                                                 for d in got)
