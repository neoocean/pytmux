"""데몬화 · 런처 · 외부 제어 CLI.

OS 별 분기(데몬화/소켓)는 직접 알지 않고 추상층만 부른다(docs/internal/WINDOWS_PORT.md §7-c):
  * 서버 데몬 기동/존재확인 → pytmuxlib.proc (Unix setsid 분리 / Windows DETACHED).
  * 소켓 접속/제어/probe → pytmuxlib.ipc (Unix AF_UNIX / Windows TCP 루프백+포트파일).
"""
from __future__ import annotations

import argparse
import contextlib
import ipaddress
import json
import os
import re
import stat
import sys
import time

from . import ipc, proc, protocol, sshwrap

# ── CLI 출력은 UTF-8 로 고정한다 ──────────────────────────────────────────────
# 이 CLI 의 메시지는 전부 한글이다(`실행 중인 서버 없음` 등). 파이썬은 **진짜 콘솔**
# 에는 UTF-16 으로 쓰지만, 출력이 **파이프나 파일로 가면** 로케일 인코딩을 쓴다 — 그
# 상자가 한국어 로케일이 아니면(예: en-US 의 cp1252) 그 print 가 `UnicodeEncodeError`
# 로 **죽는다**. 실측(2026-08-03): Git Bash 에서 `python pytmux.py ls | head` 가
# "실행 중인 서버 없음" 을 찍으려다 traceback 으로 끝났다 — 판정을 내리기 전에 죽으니
# 스크립트에서 이 CLI 를 못 쓴다.
#
# 이 저장소의 **스크립트**들(tests/run.py · scripts/publish_check.py · check_all.py ·
# check_mirror.py · gen_*.py)에는 이미 같은 처방이 한 줄씩 들어 있는데, 정작 **제품
# CLI** 에만 없었다. errors 도 관대하게 둬 인코딩이 어떻든 **메시지와 종료코드는
# 반드시 나오게** 한다(게이트들과 같은 판단).
#
# ⚠ 진짜 콘솔은 건드리지 않는다 — 거기서는 파이썬이 이미 UTF-8/콘솔 API 로 쓰고 있고,
# 코드페이지가 cp949 인 한국어 콘솔에서 UTF-8 로 바꾸면 오히려 한글이 깨진다.
for _stream in (sys.stdout, sys.stderr):
    try:
        if not _stream.isatty():
            _stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    except (AttributeError, ValueError, OSError):
        pass
# NOTE: client(=textual)·server(=model→pyte→wcwidth) 는 여기서 import 하지 않는다.
# 가벼운 제어 명령(ls/cmd/kill)이 launcher 만 거쳐도 textual 전체나 pyte/wcwidth 를
# 로드해 기동이 느려졌다(Windows 제보). attach 경로의 client, `server` 명령의
# run_server 모두 main() 안에서 필요 시점에만 지연 import 한다(A4).


def can_connect(sock_path: str) -> bool:
    return ipc.probe(sock_path)


# §5.9: wait_server 백오프 상수(종전 루프 본문 bare 리터럴 → 명명·튜닝 일원화). 초기
# 폴 간격→상한까지 지수 증가. 총 예산 polls*interval(≈4s)은 종전과 동일.
_WAIT_POLL_INITIAL = 0.002   # 첫 폴 간격(서버가 <20ms 에 뜨면 체감 지연 최소화)
_WAIT_POLL_BACKOFF = 1.6     # 폴 간격 지수 증가율(interval 상한까지)
# 원격(stdio-proxy) 자동 기동 대기 예산: 500*0.02 = 10s. 로컬 기본(4s)보다 넉넉하되
# serverremote 의 핸드셰이크 readline 타임아웃(15s) 안에 든다.
_REMOTE_START_POLLS = 500
# 「인증을 거부한 기존 서버」가 스스로 토큰을 다시 게시하기를 기다리는 예산(pytmux-543):
# 100*0.02 = 2s. 거절 한 번이 서버의 자가 점검을 부르고(serverio.handle_client), 그 점검은
# 어긋남을 다시 보기 전에 0.3s 숨을 고른다(serverpersist._ENDPOINT_RECHECK_DELAY).
_HEAL_WAIT_POLLS = 100
# 방금 띄운 서버가 **아직 살아 있으면**(= 부팅 중) 기본 예산(4s) 뒤에도 기다리는 상한(초)
# (pytmux-839). 고정 4초는 「서버가 4초 안에 선다」에 거는 내기였고, 부하가 걸린 상자에서
# 그 내기에 졌다 — 실측(2026-12-08 · CPU 100 개 부하): `start-server` 가 4초에 rc=1 ·
# 사유 0줄(「서버 기동 실패」)을 찍고 나간 **3.5초 뒤** 그 서버가 멀쩡히 인증을 받았다.
# 실패라고 보고한 서버가 살아서 남은 것이다. 이제 판정은 시계가 아니라 **그 프로세스**다:
# 살아 있으면 이 상한까지 기다리고, 죽으면 예산이 남았어도 바로 사유와 함께 실패한다.
_BOOT_ALIVE_CAP = 30.0


def _poll_until(check, *, polls: int, interval: float, pid=None, alive_cap=None) -> bool:
    """`check()` 가 참이 될 때까지 백오프 폴링(wait_server·wait_server_authed 의 공통 몸통).

    기본 예산은 `polls*interval` 이다. `pid`(방금 띄운 서버)를 주면 ⑴ 그 프로세스가 죽으면
    예산이 남았어도 그만 기다리고(마지막으로 한 번 더 묻는다 — 다른 주인이 섰을 수 있다)
    ⑵ `alive_cap` 을 함께 주면 예산이 다 돼도 **살아 있는 동안** 그 상한(초)까지 더 기다린다.
    생사를 모르면(`proc.spawned_alive` 가 None) 종전 그대로 예산에서 끝난다."""
    start = time.monotonic()
    deadline = start + polls * interval
    hard = start + max(alive_cap or 0.0, polls * interval)
    delay = _WAIT_POLL_INITIAL
    while True:
        if check():
            return True
        alive = proc.spawned_alive(pid) if pid else None
        if alive is False:
            return bool(check())
        now = time.monotonic()
        if now >= deadline and not (alive and now < hard):
            return False
        time.sleep(min(delay, interval))
        delay *= _WAIT_POLL_BACKOFF


def wait_server(sock_path: str, *, polls: int = 200, interval: float = 0.02,
                pid=None, alive_cap=None) -> bool:
    """서버가 listen 떠 접속 가능해질 때까지 폴링. 성공이면 True, 시간 초과면 False.

    A2: 초기엔 촘촘히(2ms~) 지수 백오프 후 `interval`(20ms) 상한으로 폴 — 서버가
    빨리(<20ms) 뜬 경우의 체감 지연을 줄인다(고정 20ms 면 최대 20ms 허비). 총 예산은
    기존과 동일(polls*interval ≈ 4s)으로 유지. `pid`·`alive_cap` 은 `_poll_until`."""
    return _poll_until(lambda: ipc.probe(sock_path), polls=polls, interval=interval,
                       pid=pid, alive_cap=alive_cap)


def server_auth_ok(sock_path: str) -> bool:
    """서버가 listen 만 하는 게 아니라 **인증까지 통과**하는지 검사(probe 보강).

    probe() 는 connect 가능 여부만 본다 — 토큰 파일이 사라졌거나 어긋난 좀비
    서버도 listen 은 계속하므로 살아있어 보이지만, 그 서버엔 어떤 클라이언트도
    다시 붙지 못한다(attach 가 화면만 깜빡이고 빠져나옴: 핸드셰이크 auth_failed).
    가벼운 `list` 제어 요청으로 토큰 인증까지 왕복해, 정상 응답이면 True. 무응답
    (None)·error(auth_failed 등)이면 False. 새 서버는 token 을 listen **전에**
    게시하므로(serverio.serve), 소켓 경로가 새 서버로 원자 교체(ipc.start_server
    의 os.replace)된 순간부터 True 가 된다 — 같은 경로를 잠깐 더 붙든 좀비는 옛
    토큰이라 여기서 True 가 되지 않는다(race-free 판정)."""
    reply = control_request(sock_path, {"t": "list"})
    return isinstance(reply, dict) and reply.get("t") != "error"


def wait_server_authed(sock_path: str, *, polls: int = 200,
                       interval: float = 0.02, pid=None, alive_cap=None) -> bool:
    """server_auth_ok 가 True 가 될 때까지 폴링(wait_server 의 auth 판정판).

    좀비를 교체하려 새 서버를 띄운 직후엔 connectability(probe)만으로는 부족하다
    — 경로가 새 서버로 교체되기 전 짧은 창엔 probe 가 좀비를 맞혀 True 가 되기
    때문. auth 를 기다려야 새 서버를 정확히 본다. 백오프 예산은 wait_server 와 동일.
    `pid`·`alive_cap`(방금 띄운 서버의 생사로 대기를 늘리고 줄인다)은 `_poll_until`."""
    return _poll_until(lambda: server_auth_ok(sock_path), polls=polls, interval=interval,
                       pid=pid, alive_cap=alive_cap)


def existing_server_usable(sock_path: str) -> bool:
    """probe 가 붙은 기존 서버를 **그대로 써도 되나**(pytmux-543).

    `auth_failed` 는 두 경우가 있다 — ⑴ 토큰 파일이 OS 정리 작업(macOS `tmp_cleaner`
    · Linux `systemd-tmpfiles`)에 지워졌을 뿐인 **살아 있는** 서버, ⑵ 정말로 죽어 가는
    좀비. 종전에는 둘을 가리지 않고 새 서버로 교체했고, ⑴ 이면 그 교체가 사용자의
    탭 전부를 **고아**로 만들었다(앱은 계속 도는데 어느 클라도 다시 못 붙는다 —
    실측 2026-10-02 playground). 이제 그 거절이 서버의 자가 점검을 부르므로(⑴ 이면 같은
    토큰이 곧 다시 게시된다) 짧은 예산 안에서 인증을 다시 확인하고, 그래도 안 될 때만
    False(= 교체)다. `auth_failed` 가 아닌 오류(proto 불일치 등)는 종전대로 True — 정상
    서버를 가로채지 않고 클라가 처리한다."""
    reply = control_request(sock_path, {"t": "list"})
    if not (isinstance(reply, dict) and reply.get("error") == "auth_failed"):
        return True
    return wait_server_authed(sock_path, polls=_HEAL_WAIT_POLLS)


def server_boot_log(sock_path: str) -> str:
    """서버 데몬의 **부팅 stderr** 를 받아 두는 파일 경로(<sock>.boot.log).

    서버가 여는 `<sock>.error.log` 는 서버가 살아난 **뒤**의 예외만 담는다 — 그
    앞에서 죽으면(import 실패·구문 오류·권한) 아무 흔적도 남지 않았다.

    ⛔ 프리픽스는 `ipc.state_base()` 다 — TCP 엔드포인트("tcp:127.0.0.1:0")를 그대로
    붙이면 Windows 에서 못 만드는 이름이 되어 사유가 통째로 사라졌다(pytmux-827)."""
    return ipc.state_base(sock_path) + ".boot.log"


# ── 어느 서버를 띄우나 (pytmux-1044) ───────────────────────────────────────────
#
# 차례: ① `PYTMUX_SERVER_BIN`(이진의 경로 · `proc.server_argv` 가 읽는다) → ② 설정 파일의
# `set server-impl rust`(이진을 찾아서) → ③ 파이썬 서버(**기본값**).
SERVER_IMPLS = ("python", "rust")


class ServerImplError(RuntimeError):
    """`server-impl` 설정대로 서버를 띄울 수 없다(모르는 값 · Rust 이진을 못 찾음).

    ⛔ **파이썬으로 조용히 떨어지지 않는다.** 설정이 Rust 를 골랐는데 파이썬 서버가 뜨면 사용자는
    어느 구현이 도는지 모른 채 쓴다 — 두 구현의 차이를 재려는 단계에서 가장 나쁜 실패다.
    `RuntimeError` 의 하위라 서버를 띄우는 기존 호출부가 사유 한 줄로 보고한다.
    """


def server_impl() -> str:
    """설정 파일의 `set server-impl <python|rust>` → 구현 이름(없으면 `python`).

    이 줄은 **런처만** 읽는다 — 서버가 뜨기 전에 정해져야 해서 설정 표(`clientutil.SETTINGS`)에
    없고 `:set` 으로 못 바꾼다. 파일은 클라가 읽는 것과 같은 것이다(`keymap.config_file_for_read`).
    """
    from . import keymap
    raw = keymap.read_set_option("server-impl")
    value = (raw or "python").strip().lower()
    if value not in SERVER_IMPLS:
        raise ServerImplError(
            f"설정 `set server-impl {raw}` 을 모른다 — python · rust 중 하나다")
    return value


def resolve_server_bin():
    """설정이 고른 서버 이진의 경로. 파이썬 서버면 `None`.

    `PYTMUX_SERVER_BIN` 이 서 있으면 설정을 **읽지도 않는다** — 그 변수가 이긴다.
    """
    if os.environ.get("PYTMUX_SERVER_BIN", "").strip():
        return None
    if server_impl() != "rust":
        return None
    path, looked = proc.find_server_bin()
    if path is None:
        # ⚠ **마지막 줄이 곧 사유다** — GUI 는 런처 stderr 의 마지막 줄만 사용자에게 보인다
        #   (`client/crates/proto/src/boot.rs`). 그래서 원인과 처방을 그 한 줄에 함께 싣는다.
        raise ServerImplError(
            "Rust 서버 이진(pytmux-server)을 못 찾았다 — 파이썬 서버로 대신 띄우지 않는다.\n"
            "  찾아본 자리:\n"
            + "".join(f"    {p}\n" for p in looked)
            + "  설정이 `set server-impl rust` 인데 pytmux-server 이진이 없다 — 경로를"
              " PYTMUX_SERVER_BIN 으로 주거나 설정을 `set server-impl python` 으로 되돌린다")
    return path


def spawn_server(sock_path: str, *, cold: bool = False, generation: int | None = None):
    """서버 데몬을 분리 기동하고 그 pid 를 돌려준다(부팅 stderr 는 진단용으로 boot.log 에 남긴다).
    호출부는 그 pid 를 `wait_server_authed(..., pid=)` 에 넘겨 «부팅 중» 과 «죽음» 을 가른다.

    모든 자동 기동 지점(attach·stdio-proxy·ensure_server·start-server)이 이 한
    곳을 지나 실패 사유가 항상 회수 가능하게 한다.

    소켓의 상위 디렉터리는 미리 만든다(0o700). 기본 경로는 ipc 가 만들어 주지만
    명시 `--socket` 은 아무도 만들지 않아, 없는 디렉터리를 주면 서버가 bind 에서
    죽고 **error.log 도 같은 없는 디렉터리라 못 써서** 흔적 없이 rc=0 으로 사라졌다
    (런처는 사유 0줄의 '서버 기동 실패'만 출력). 디렉터리가 있어야 boot.log 도
    쓸 수 있다 — 진단의 전제 조건이다."""
    # 맨 먼저 — 못 띄울 설정이면 디렉터리도 예약 대기도 건드리기 전에 멈춘다(ServerImplError).
    server_bin = resolve_server_bin()
    d = os.path.dirname(os.path.abspath(server_boot_log(sock_path)))
    try:
        os.makedirs(d, exist_ok=True)
        if os.name != "nt":
            os.chmod(d, 0o700)          # 토큰/소켓이 사는 곳 — 소유자 전용
    except OSError:
        pass                            # 만들지 못해도 기동은 시도(사유는 아래서 보고)
    env = os.environ.copy()
    # 「어디서 찾나」 힌트는 **런처까지만** 간다 — 서버가 물려받으면 패널의 셸로 샌다.
    env.pop("PYTMUX_SERVER_DIR", None)
    if cold:
        for key in ("PYTMUX", "PYTMUX_PANE_REF", "LC_PYTMUX", "PYTMUX_SSHWRAP_TOK",
                    "PYTMUX_DEVICE_ID"):
            env.pop(key, None)
        env["PYTMUX_COLD_START_NO_EVICT"] = "1"
    else:
        if generation is None:
            generation = ipc.cold_generation(sock_path)
        while ipc.cold_reserved(sock_path) or generation != ipc.cold_generation(sock_path):
            _wait_cold_reservation(sock_path)
            generation = ipc.cold_generation(sock_path)
            if server_auth_ok(sock_path):
                return None  # The replacement is already running.
        env["PYTMUX_START_GENERATION"] = str(generation)
    # 고른 이진이 있을 때만 인자를 싣는다 — 없으면 종전과 **같은 호출**이다(기본값 = 파이썬).
    argv = (proc.server_argv(sock_path, server_bin=server_bin) if server_bin
            else proc.server_argv(sock_path))
    return proc.spawn_detached(argv, stderr_path=server_boot_log(sock_path), env=env)


def _wait_cold_reservation(sock_path: str) -> None:
    from . import i18n

    deadline = time.monotonic() + ipc.COLD_RESERVATION_WAIT
    while ipc.cold_reserved(sock_path):
        if time.monotonic() >= deadline:
            raise RuntimeError(i18n.t("restart_cold.busy"))
        time.sleep(0.05)


# requirements.txt 의 배포 이름 → import 이름이 다른 것(그 밖은 소문자·`-`→`_` 로 같다).
_DIST_TO_IMPORT = {"pywinpty": "winpty"}
# 파일을 못 읽을 때(설치본 등)의 바닥값 + textual 이 끌고 오는 직접 의존(rich).
_EXTERNAL_FALLBACK = frozenset({"textual", "rich", "wcwidth", "winpty"})


def external_requirement_modules() -> frozenset:
    """requirements.txt 의 **외부 의존성**을 import 최상위 이름 집합으로 돌려준다(pytmux-828).

    파일은 패키지 옆(저장소 루트)의 것을 읽고, 못 읽으면 바닥값만 쓴다. 주석·마커·버전
    지정은 떼어 낸다."""
    names = set(_EXTERNAL_FALLBACK)
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "requirements.txt")
    try:
        with open(path, encoding="utf-8") as f:
            for ln in f:
                m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", ln.split("#", 1)[0])
                if m:
                    dist = m.group(1).lower()
                    names.add(_DIST_TO_IMPORT.get(dist, dist.replace("-", "_")))
    except OSError:
        pass
    return frozenset(names)


def is_external_dependency(module: str) -> bool:
    """`No module named '<module>'` 가 **pip 로 고칠 외부 의존성** 누락인가.

    아니면(`pytmuxlib.*` 기능 모듈·저장소 안 모듈 오타 등) pip 안내는 거짓 처방이다 —
    그 경우는 코드/기능 import 결함으로 보고한다."""
    return (module or "").split(".", 1)[0] in external_requirement_modules()


def missing_module_hint(module: str, py: str, *, detail_at: str) -> str:
    """누락 모듈 한 줄 안내 — 외부 의존성이면 설치 명령, 아니면 코드 결함 + 자세히 볼 곳."""
    if is_external_dependency(module):
        return (f"필수 의존성 '{module}' 이(가) 없습니다 "
                f"({py}) — `{py} -m pip install -r requirements.txt`")
    return (f"기능/코드 import 결함 — 모듈 '{module}' 을(를) 찾지 못했습니다"
            f"(외부 의존성이 아니라 pip 설치로 고쳐지지 않습니다). 자세히: {detail_at}")


def server_boot_error(sock_path: str, *, tail: int = 4096) -> str:
    """기동 실패 시 boot.log 에서 **사람이 읽을 한 줄 사유**를 뽑는다(없으면 "").

    실측 사례(2026-07-28): 원격 호스트의 `python3` 가 homebrew 업그레이드로
    3.13→3.14 로 바뀌어 requirements 가 없는 인터프리터를 가리켰다. 데몬은
    ModuleNotFoundError 로 즉사했지만 stderr 가 /dev/null 이라 사용자에게는
    '인증 대기 시한 초과' 만 보였다 — 원인이 인터프리터에 있음을 알 길이 없었다.
    의존성 누락은 특히 흔하므로 **어느 인터프리터에 무엇이 없는지 + 설치 명령**
    까지 만들어 준다."""
    text = ""
    try:
        with open(server_boot_log(sock_path), "rb") as f:
            try:
                f.seek(-tail, os.SEEK_END)
            except OSError:                    # 파일이 tail 보다 짧음
                f.seek(0)
            text = f.read().decode("utf-8", "replace")
    except OSError:
        pass
    m = re.search(r"ModuleNotFoundError: No module named '([^']+)'", text)
    if m:
        py = proc.server_argv(sock_path)[0]
        hint = missing_module_hint(m.group(1), py,
                                   detail_at=server_boot_log(sock_path))
        return f"서버 인터프리터: {hint}"
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if lines:
        return lines[-1][:300]
    # 로그가 비었다 = 데몬이 stderr 한 줄 못 남기고 죽었거나, 로그 자체를 못 썼다.
    # 후자는 소켓 디렉터리 문제인데 그러면 서버도 bind 못 해 같이 죽는다 — 여기서
    # 짚어 주지 않으면 사유가 영영 0줄이다(런처가 만들 수 있는 마지막 단서).
    d = os.path.dirname(os.path.abspath(sock_path))
    if not os.path.isdir(d):
        return f"소켓 디렉터리가 없습니다: {d}"
    if not os.access(d, os.W_OK):
        return f"소켓 디렉터리에 쓸 수 없습니다(권한): {d}"
    return ""


def server_process_state(pid, waited: float | None = None) -> str:
    """boot.log 가 비었을 때 붙일 마지막 단서 — 띄운 서버 프로세스의 생사(pytmux-839).

    종전 실패 문구는 사유 0줄(「서버 기동 실패」)이라 «부팅이 느려 시한을 넘겼다» 와
    «조용히 죽었다» 가 구분되지 않았다. 생사를 모르면 ""(없는 원인을 지어내지 않는다)."""
    alive = proc.spawned_alive(pid) if pid else None
    if alive is None:
        return ""
    if alive:
        took = f"{waited:.0f}초 기다려도 " if waited else ""
        return (f"{took}인증 응답이 없습니다 — 서버 프로세스(pid {pid})는 아직 살아 있습니다"
                f"(부팅이 끝나지 않았거나 멎었습니다)")
    return f"서버 프로세스(pid {pid})가 인증 전에 종료됐습니다(boot.log 에 사유 없음)"


def report_server_start_failure(sock_path: str, headline: str, *, pid=None,
                                waited: float | None = None) -> None:
    """기동 실패를 stderr 로 보고한다 — 가능하면 boot.log 의 진짜 사유를 붙여서.
    boot.log 가 비었으면 `pid`(띄운 서버)의 생사라도 붙인다(`server_process_state`).
    (원격 stdio-proxy 의 stderr 는 ssh 를 타고 로컬 notice 로 그대로 표시된다.)"""
    detail = server_boot_error(sock_path) or server_process_state(pid, waited)
    print(f"{headline}: {detail}" if detail else headline, file=sys.stderr)


def ensure_server(sock_path: str):
    generation = ipc.cold_generation(sock_path)
    if ipc.cold_reserved(sock_path):
        _wait_cold_reservation(sock_path)
        generation = ipc.cold_generation(sock_path)
    if ipc.probe(sock_path):
        return
    # 부모 생애와 무관하게 살아남는 분리 서버 프로세스를 띄운다(Unix setsid /
    # Windows DETACHED_PROCESS). 그 뒤 listen 이 떠 접속 가능해질 때까지 대기 —
    # 그 프로세스가 살아 있는 동안은 기본 예산 뒤에도(pytmux-839).
    try:
        pid = spawn_server(sock_path, generation=generation)
    except ServerImplError as e:
        print(f"pytmux: 서버 기동 실패: {e}", file=sys.stderr)
        sys.exit(1)
    if not wait_server(sock_path, pid=pid, alive_cap=_BOOT_ALIVE_CAP):
        report_server_start_failure(sock_path, "pytmux: 서버 기동 실패",
                                    pid=pid, waited=_BOOT_ALIVE_CAP)
        sys.exit(1)


def control_request(sock_path: str, obj: dict, *, timeout: float | None = None):
    """제어 요청 한 번(연결→보내기→한 프레임 받기→닫기). 답이 없으면 None.

    `timeout` 을 주면 **붙은 뒤의 recv 에도** 그 시한이 걸린다(검수 2026-09-05 S-1).
    안 주면 종전대로 답이 올 때까지 기다린다 — 사람이 친 CLI 는 그쪽이 맞다. 시한이
    필요한 것은 **서버가 서버를 부르는** 자리다: 앞 서버가 accept 는 하는데 답을 못 하는
    상태(pytmux-435 가 잰 「RSS 172MB·무응답」 부류)면, 시한이 없는 recv 는 새 서버를
    bind 앞에서 **영원히** 세운다.
    """
    s = ipc.control_socket(sock_path, io_timeout=timeout)
    if s is None:
        return None
    # 제어 프레임에도 와이어 버전을 실어 서버가 비호환을 거절할 수 있게 한다(#7).
    # 연결 인증 토큰(F1)도 함께 실어 서버가 무인가 접속을 거절하게 한다(없으면 생략).
    frame = {"proto": protocol.PROTO_VERSION}
    if "token" not in obj and (tok := ipc.read_token(sock_path)):
        frame["token"] = tok
    frame.update(obj)
    data = json.dumps(frame).encode()
    try:
        s.sendall(len(data).to_bytes(4, "big") + data)
    except OSError:                 # 시한 초과 포함(socket.timeout 은 OSError 다)
        s.close()
        return None
    try:
        header = _recvn(s, 4)
        if not header:
            return None
        n = int.from_bytes(header, "big")
        if n > protocol.MAX_FRAME:      # 무제한 응답 길이 → OOM 방지(read_msg 와 동일 상한)
            return None
        payload = _recvn(s, n)
        try:
            return json.loads(payload)  # bytes 직접; 손상·비-JSON 응답은 None
        except (ValueError, UnicodeDecodeError):
            return None
    except OSError:
        return None                 # 시한 초과·끊김 — 「답이 없었다」와 같은 뜻이다
    finally:
        s.close()


def _recvn(s, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = s.recv(n - len(buf))
        if not chunk:
            break
        buf += chunk
    return buf


# 원격(ssh) 중첩 표식. 패널 셸 env 에 심기고 ssh 래퍼가 SendEnv 로 원격에 전파한다
# (pytmuxlib.sshwrap). sshwrap.NEST_MARKER 와 반드시 일치.
NEST_MARKER = "LC_PYTMUX"


def nesting_blocked() -> bool:
    """pytmux 패널 안에서 또 pytmux 를 띄우려는 중첩인지(로컬·원격 공통 판정 지점).

    - **로컬**: 패널 셸에 서버가 `$PYTMUX`(소켓 경로)를 심으므로 그게 설정돼 있으면 중첩.
    - **원격(ssh)**: `$PYTMUX` 는 ssh 로 전파 안 되지만, 패널 셸의 ssh 래퍼가 표식
      `$LC_PYTMUX` 를 SendEnv 로 원격에 전파한다(sshwrap). 원격 pytmux 는 `$PYTMUX`
      가 없어도 이 표식을 보고 중첩을 거부한다(docs/internal/HANDOFF.md §10).

    **liveness 게이트**: env 마커는 떠난 세션의 잔재로 남는다 — 패널 안에서 띄운
    터미널/claude 가 detach·서버 종료 뒤에도 `$PYTMUX`/`$LC_PYTMUX` 를 물려받은
    채로 살아 있으면, 마커 *존재* 만으로 거부하던 옛 로직은 죽은 서버에도 영구
    오탐(처음 실행인데 "이미 안에서 실행 중")을 냈다. 그래서 마커별로 권위 조건을 둔다:
    - `$PYTMUX`(소켓 경로)는 **그 소켓이 실제 접속 가능할 때만** 로컬 중첩으로 본다
      (`ipc.probe`). 죽은 소켓을 가리키면 잔재이므로 무시.
    - `$LC_PYTMUX` 는 ssh 로 전파되는 *원격* 표식이라 **SSH 세션 안에서만** 권위가
      있다. 비-ssh(로컬) 셸의 표식은 잔재이므로 무시(진짜 로컬 중첩은 위의 살아있는
      `$PYTMUX` 가 이미 잡는다 — 패널 셸엔 둘 다 심긴다).

    우회 수단은 `unset PYTMUX LC_PYTMUX` 뿐(강제 옵션은 제공하지 않는다)."""
    sock = os.environ.get("PYTMUX")
    if sock and ipc.probe(sock):
        return True
    return bool(os.environ.get(NEST_MARKER)) and bool(
        os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"))


# §1.7 in-band 중첩 감지 프로브 대기 상한. 호스트가 pytmux 면 응답은 보통 수십 ms
# (ssh RTT)에 오고, 실제 터미널은 자기 이름으로 응답해(iTerm2/kitty/xterm 등 XTVERSION
# 지원) 조기 종료된다 — 전체 대기는 XTVERSION 무응답 단말에서만 발생.
NEST_PROBE_TIMEOUT = 0.4


def host_terminal_is_pytmux(timeout: float = NEST_PROBE_TIMEOUT,
                            rfd: int | None = None,
                            wfd: int | None = None) -> bool:
    """호스팅 단말에 XTVERSION(ESC[>0q)을 질의해 응답 단말명이 pytmux 면 True(§1.7).

    env 마커(`$PYTMUX`/`$LC_PYTMUX`)는 전파 의존이라 빈틈이 있다 — ssh 래퍼 우회
    (절대경로/alias 의 ssh), sshd `AcceptEnv` 에 LC_* 부재, 비-SendEnv 클라이언트.
    그 경로로 원격 pytmux 가 패널 안에서 실제로 떠 버리면 textual-in-pyte 중첩이
    crash-relaunch·net 워치독 재접속 루프("재접속 반복")로 나타난다. 이 프로브는
    전송과 무관하게 **단말 자체에게 물어** 중첩을 확정한다: 외부 pytmux 서버는 패널
    출력의 질의를 보고 `DCS >| pytmux ST` 로 응답한다(serverpty.NEST_REPLY).

    POSIX + 양쪽 tty 일 때만 동작(아니면 False). 응답이 pytmux 가 아닌 완결 DCS 면
    실제 터미널이므로 조기 False. cbreak 로 에코를 막고 원상복구한다.
    rfd/wfd 는 테스트 주입용(기본 stdin/stdout)."""
    if os.name == "nt":
        return False
    if rfd is None or wfd is None:
        try:
            if not (sys.stdin.isatty() and sys.stdout.isatty()):
                return False
        except (ValueError, OSError):
            return False
        rfd, wfd = sys.stdin.fileno(), sys.stdout.fileno()
    import select
    import termios
    import tty
    try:
        old = termios.tcgetattr(rfd)
    except termios.error:
        return False
    buf = b""
    try:
        tty.setcbreak(rfd, termios.TCSANOW)
        os.write(wfd, b"\x1b[>0q")
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            r, _, _ = select.select([rfd], [], [], left)
            if not r:
                return False
            try:
                chunk = os.read(rfd, 256)
            except OSError:
                return False
            if not chunk:
                return False
            buf += chunk
            if b"pytmux" in buf:
                return True
            if b"\x1b\\" in buf:    # 완결 DCS 인데 pytmux 아님 → 실제 터미널
                return False
    finally:
        try:
            termios.tcsetattr(rfd, termios.TCSADRAIN, old)
        except termios.error:
            pass


# 모호폭(East Asian Ambiguous) 자동감지 CPR 대기 상한. 단말 응답은 보통 즉답(<10ms)
# 이라 짧게 — 무응답(파이프·미지원 단말)이면 narrow 로 폴백한다.
AMBIG_PROBE_TIMEOUT = 0.3
# 자동감지 테스트 문자: EAW='A'(Ambiguous)·wcwidth=1 이라 좁은 단말은 1칸, CJK
# 로케일 단말은 2칸으로 그린다. 사용자의 깨진 출력에도 나타난 대표 문자(·).
_AMBIG_PROBE_CH = "·"


def _read_cpr(rfd, deadline) -> tuple[int, int] | None:
    """CPR 응답 ``ESC [ row ; col R`` 을 읽어 (row, col) 반환(타임아웃/형식오류=None)."""
    import re
    import select
    buf = b""
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            return None
        r, _, _ = select.select([rfd], [], [], left)
        if not r:
            return None
        try:
            chunk = os.read(rfd, 64)
        except OSError:
            return None
        if not chunk:
            return None
        buf += chunk
        m = re.search(rb"\x1b\[(\d+);(\d+)R", buf)
        if m:
            return int(m.group(1)), int(m.group(2))


def detect_ambiguous_width(opt: str = "auto",
                           rfd: int | None = None,
                           wfd: int | None = None) -> str:
    """단말이 East Asian Ambiguous 문자를 몇 칸으로 그리는지 결정 → "wide"|"narrow".

    opt 가 "narrow"/"wide" 면 그대로(감지 생략). "auto" 면 단말에 질의: 현재 커서
    위치를 CPR 로 받고(c0), 모호폭 문자 1개를 출력한 뒤 다시 CPR(c1)로 전진 칸수를
    측정해 ≥2 면 wide. 측정 후 그 문자를 지운다(원위치로 가 EOL 삭제). POSIX+양쪽
    tty 가 아니거나 무응답/미지원이면 narrow(현행). rfd/wfd 는 테스트 주입용."""
    if opt in ("narrow", "wide"):
        return opt
    if os.name == "nt":
        return "narrow"     # Windows ConPTY 는 별도(현행 narrow 가 안전)
    if rfd is None or wfd is None:
        try:
            if not (sys.stdin.isatty() and sys.stdout.isatty()):
                return "narrow"
        except (ValueError, OSError):
            return "narrow"
        rfd, wfd = sys.stdin.fileno(), sys.stdout.fileno()
    import termios
    import tty
    try:
        old = termios.tcgetattr(rfd)
    except termios.error:
        return "narrow"
    try:
        tty.setcbreak(rfd, termios.TCSANOW)
        deadline = time.monotonic() + AMBIG_PROBE_TIMEOUT
        os.write(wfd, b"\x1b[6n")
        p0 = _read_cpr(rfd, deadline)
        if p0 is None:
            return "narrow"
        os.write(wfd, _AMBIG_PROBE_CH.encode("utf-8") + b"\x1b[6n")
        p1 = _read_cpr(rfd, deadline + AMBIG_PROBE_TIMEOUT)
        # 잔상 제거: 원래 커서 위치로 가 그 줄을 우측까지 지운다(왼쪽 프롬프트 보존).
        os.write(wfd, f"\x1b[{p0[0]};{p0[1]}H\x1b[K".encode("ascii"))
        if p1 is None or p1[0] != p0[0]:
            return "narrow"     # 무응답·줄바꿈(가장자리)면 안전하게 narrow
        return "wide" if (p1[1] - p0[1]) >= 2 else "narrow"
    finally:
        try:
            termios.tcsetattr(rfd, termios.TCSADRAIN, old)
        except termios.error:
            pass


# 승격 요청 ack 대기 상한(NESTED_ATTACH ㉤). 프로브(0.4s)보다 길게 — 바깥 서버의
# 스캔→ack 는 즉답이지만 경로에 ssh 왕복이 2회(REQ 나감·ACK 들어옴) 낀다.
NEST_ACK_TIMEOUT = 1.0


def request_nest_promotion(timeout: float = NEST_ACK_TIMEOUT,
                           rfd: int | None = None,
                           wfd: int | None = None) -> bool:
    """중첩 감지 후 거부 대신 **바깥 pytmux 에 승격을 요청**한다(NESTED_ATTACH §4).

    NEST_ATTACH_REQ(DCS, self-report=`user@hostname` b64)를 단말(=바깥 패널 스트림)
    에 쓰고 NEST_ACK 를 기다린다. ack = 바깥 서버가 접수(그 패널의 ssh 래퍼가
    기록한 **실제 ssh 목적지**로 remote_attach 시작 — self-report 는 2단 ssh 대조용
    일 뿐 attach 인자가 아니다, 시나리오 §7) → 호출부는 위임 안내 후 exit 0.
    무응답(구버전 바깥/기능 OFF/목적지 미기록/호스트 불일치/mosh DCS 미통과) =
    False → 호출부는 현행 거부 메시지로 폴백(열화 없음). 단말 처리(POSIX·tty·
    cbreak)는 host_terminal_is_pytmux 와 동일 패턴. rfd/wfd 는 테스트 주입용."""
    if os.name == "nt":
        return False
    if rfd is None or wfd is None:
        try:
            if not (sys.stdin.isatty() and sys.stdout.isatty()):
                return False
        except (ValueError, OSError):
            return False
        rfd, wfd = sys.stdin.fileno(), sys.stdout.fileno()
    import base64
    import select
    import socket
    import termios
    import tty
    user = os.environ.get("USER") or os.environ.get("LOGNAME") or ""
    try:
        host = socket.gethostname()
    except OSError:
        host = ""
    payload = base64.b64encode(f"{user}@{host}".encode("utf-8", "replace"))
    try:
        old = termios.tcgetattr(rfd)
    except termios.error:
        return False
    buf = b""
    try:
        tty.setcbreak(rfd, termios.TCSANOW)
        os.write(wfd, sshwrap.NEST_REQ_PRE + payload + sshwrap.DCS_ST)
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            r, _, _ = select.select([rfd], [], [], left)
            if not r:
                return False
            try:
                chunk = os.read(rfd, 256)
            except OSError:
                return False
            if not chunk:
                return False
            buf += chunk
            if b"pytmux-nest-ack" in buf:
                return True
    finally:
        try:
            termios.tcsetattr(rfd, termios.TCSADRAIN, old)
        except termios.error:
            pass


def _try_nest_promotion() -> bool:
    """원격 로그인의 중첩 거부 지점 공통 승격 시도 + 성공 안내 출력(NESTED_ATTACH).
    로컬 중첩($PYTMUX, 비 ssh)은 대상이 아니다 — 자기 자신 attach 는 무의미하고
    serverremote 도 자기 endpoint 를 거부한다."""
    if not (os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY")):
        return False
    if not request_nest_promotion():
        return False
    print("pytmux: 바깥 pytmux 가 이 호스트를 원격 탭(⇄)으로 어태치합니다 — "
          "결과는 바깥 상태줄 notice 로 표시됩니다.")
    return True


def run_stdio_proxy(sock_path: str) -> int:
    """원격 어태치 페더레이션의 원격 측 전송 프리미티브(§1.7 Stage 1·3).

    `ssh -T <host> pytmux stdio-proxy` 로 실행되면 ① 이 머신(원격)의 서버 인증
    토큰을 `TOKEN <hex>\\n` 한 줄로 알리고 ② 이후 stdin↔서버소켓↔stdout 을 그대로
    스플라이스한다. ssh exec 채널(-T, TTY 없음)은 8-bit clean 파이프라 와이어
    프로토콜의 길이-프레임이 무손상으로 통과한다 — 로컬 pytmux 서버는 이 파이프
    위에서 원격 서버에 hello(+토큰)로 attach 해 원격 탭/패널을 흡수한다.

    **POSIX·Windows 공통**(Stage 3, 제보 — office Windows 박스): asyncio
    add_reader(POSIX 전용) 대신 **블로킹 스레드 2개 + 동기 소켓**(ipc.control_socket
    — Unix=AF_UNIX, Windows=TCP 루프백+포트파일)으로 스플라이스한다. 새 프로세스라
    원격 서버 재시작 없이 코드 동기화만으로 동작.

    **원격 서버 자동 기동(reliability)**: 원격에 서버가 없으면(원격 재부팅 후·최초
    접속·서버 종료 뒤) 종전엔 즉시 1 로 실패했다 — 원격-attach 실패 신고의 가장 흔한
    원인이었다(사용자는 attach 전에 원격에 손수 서버를 띄워야 했다). 이제 tmux 의
    'attach 가 서버를 띄운다' 모델을 따라 **분리(detached) 서버를 자동 기동**하고
    인증까지 기다린 뒤 스플라이스한다. 비대화식 ssh exec 라도 spawn_detached 는
    setsid(Unix)/DETACHED_PROCESS(Windows)로 ssh 세션과 무관하게 살아남는다(메인
    attach 경로 need_spawn 분기와 동형). 끄려면 원격 셸 환경에
    `PYTMUX_NO_REMOTE_AUTOSTART=1`(그러면 종전대로 '실행 중인 서버 없음' 1)."""
    generation = ipc.cold_generation(sock_path)
    try:
        if ipc.cold_reserved(sock_path):
            _wait_cold_reservation(sock_path)
            generation = ipc.cold_generation(sock_path)
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        return 1
    if not ipc.probe(sock_path):
        if os.environ.get("PYTMUX_NO_REMOTE_AUTOSTART"):
            print("pytmux: 실행 중인 서버 없음", file=sys.stderr)
            return 1
        try:
            pid = spawn_server(sock_path, generation=generation)
        except Exception as e:                       # 기동 자체 실패(권한·실행파일 등)
            print(f"pytmux: 서버 자동 기동 실패: {e}", file=sys.stderr)
            return 1
        # connectability 가 아니라 auth 까지 기다린다 — 좀비 소켓 교체 창에서 probe 가
        # 옛 서버를 맞히는 레이스를 피한다(메인 attach need_spawn 분기와 동일 판정).
        # 예산은 로컬(4s)보다 넉넉한 _REMOTE_START_POLLS: 원격은 콜드 부팅(인터프리터
        # 시작+pyte/model import)이 로컬보다 느린데, 실패하면 원격 탭이 통째로 날아가고
        # 사용자는 다시 시도해야 한다. 로컬 측 핸드셰이크 타임아웃(15s) 안에 든다.
        # `pid` 는 «죽으면 바로 사유와 함께 끝» 에만 쓴다 — 여기는 `alive_cap` 을 안 준다:
        # 로컬 측 핸드셰이크 타임아웃(15s)이 이 예산(10s) 위에 있다(pytmux-839).
        if not wait_server_authed(sock_path, polls=_REMOTE_START_POLLS, pid=pid):
            # 종전엔 '인증 대기 시한 초과' 만 찍어 원인이 사라졌다 — 데몬 stderr 가
            # /dev/null 이었기 때문. 이제 boot.log 의 실제 사유를 실어 보낸다(이 stderr
            # 는 ssh 를 타고 로컬 pytmux 의 notice 로 그대로 뜬다).
            report_server_start_failure(
                sock_path, "pytmux: 서버 자동 기동 실패(인증 대기 시한 초과)", pid=pid)
            return 1
    elif not server_auth_ok(sock_path):
        # 떠 있는데 인증이 안 된다 — 토큰 파일이 정리 작업에 지워졌을 수 있다(pytmux-543).
        # 위 거절이 서버의 자가 점검을 불렀으니 잠깐 기다렸다가 다시 게시된 토큰을 알린다.
        # 여기서는 교체하지 않는다: 원격 측 교체는 그 머신 사용자의 탭을 고아로 만든다.
        wait_server_authed(sock_path, polls=_HEAL_WAIT_POLLS)
    import socket as _socket
    sock = ipc.control_socket(sock_path)
    if sock is None:
        print("pytmux: 서버 접속 실패", file=sys.stderr)
        return 1
    sock.settimeout(None)              # 스플라이스는 무기한 블로킹 read/recv
    out = sys.stdout.buffer            # 바이너리(Windows CRLF 변환 없음)
    # S1 신뢰 모델(docs/internal/CODE_AUDIT_2026-06-13): 여기서 내보내는 토큰은 서버 인증
    # 토큰이다. 이 stdout 은 sshd↔이 프로세스 사이의 사설 파이프이고 ssh 채널은
    # 암호화돼 있어 전송 중 노출은 없다. 같은-UID 프로세스만 stdio-proxy 를 띄우거나
    # 이 파이프를 관찰할 수 있는데, 그런 프로세스는 어차피 0600 토큰 파일을 직접
    # 읽을 수 있으므로 **추가 노출이 없다**(같은-UID 등가). 서버 측은 받은 연결에
    # F2 peer-UID(Unix)와 F1 상수시간 토큰 검증을 모두 적용한다(serverio.handle_client).
    # → 토큰을 ssh 채널로 넘기는 것은 페더레이션의 의도된 인증 방식이다.
    tok = ipc.read_token(sock_path) or ""
    out.write(f"TOKEN {tok}\n".encode())
    out.flush()

    import threading
    done = threading.Event()

    def _stdin_to_sock():
        try:
            while True:
                data = sys.stdin.buffer.read1(65536)
                if not data:           # ssh 끊김/로컬 측 종료
                    break
                sock.sendall(data)
        except (OSError, ValueError):
            pass
        finally:
            try:                       # 서버에 EOF 전달(half-close)
                sock.shutdown(_socket.SHUT_WR)
            except OSError:
                pass
            done.set()

    def _sock_to_stdout():
        try:
            while True:
                data = sock.recv(65536)
                if not data:           # 서버 종료
                    break
                out.write(data)
                out.flush()
        except (OSError, ValueError):
            pass
        finally:
            done.set()

    t_out = threading.Thread(target=_sock_to_stdout, daemon=True)
    t_in = threading.Thread(target=_stdin_to_sock, daemon=True)
    t_out.start()
    t_in.start()
    done.wait()
    # 한쪽이 끝나면 반대쪽 잔여(서버가 보내던 마지막 프레임)를 짧게 드레인한 뒤
    # 닫는다. 데몬 스레드라 남은 블로킹 read 는 프로세스 종료와 함께 정리된다.
    t_out.join(timeout=3)
    try:
        sock.close()
    except OSError:
        pass
    # 데몬 _sock_to_stdout 가 join 안에 못 끝났으면(서버가 소켓을 늦게 닫음) 아직
    # out.write/flush 중이라 stdout BufferedWriter 락을 쥔 채로 남는다. 여기서 그대로
    # return 하면 sys.exit→Py_FinalizeEx 가 데몬을 강제 종료하면서 그 락이 풀리지 않은
    # 채 stdout TextIOWrapper 를 닫으려다 `_enter_buffered_busy` fatal abort() →
    # macOS "Python quit unexpectedly" 팝업(원격-attach/stdio-proxy 자식에서 간헐).
    # 이 프로세스는 stdin↔소켓↔stdout 만 잇는 잎(leaf) 릴레이라 인터프리터 finalize 가
    # 할 일이 없다 → 우리 스트림만 flush 하고 os._exit 로 finalize 를 건너뛰어 레이스를
    # 원천 차단한다. (정상 종료(서버가 소켓 닫음)도 동일 경로라 항상 깔끔히 끝난다.)
    for s in (sys.stdout, sys.stderr):
        try:
            s.flush()
        except (OSError, ValueError):
            pass
    os._exit(0)


def _relay_host_ok(host: str) -> bool:
    """릴레이 목적지로 쓸 수 있는 문자열인가 — `_remote_transport` 와 **같은 규칙**.

    선행 `-` 는 ssh 가 옵션으로 해석한다(`-oProxyCommand=…` → 임의 명령 실행). 공백은
    argv 한 칸을 쪼갠다. 규칙을 여기서 한 번 더 거는 이유: 이 프로세스는 **B 에서**
    도는 별개 프로세스라 A 의 검증을 믿을 수 없다 — A 가 침해됐거나 구버전일 수 있다.
    경계마다 자기 입력을 검증한다."""
    return bool(host) and not host.startswith("-") and not any(
        c.isspace() for c in host)


def _relay_allowed(sock_path: str, host: str) -> bool:
    """이 상자(B)의 `remote_allowed_hosts` 가 이 목적지를 허용하나.

    **중계자가 자기 egress 정책의 주인**이라는 것이 이 함수의 존재 이유다. 안 그러면
    A 가 B 를 임의 호스트로 가는 도약대로 쓸 수 있다 — B 에 로그인할 수 있다는 것과
    B 를 통해 아무 데나 갈 수 있다는 것은 다른 권한이다.

    서버와 **같은 파일**(`<state>.opts.json`)을 읽는다. 서버가 안 떠 있어도(릴레이는
    B 의 서버와 무관하다) 파일만 있으면 정책이 선다.

    ★ **목록이 비면 거부한다**(fail-closed, 2026-08-01 · §10-16ⓔ). 종전에는 비면
    허용이었다 — "정책 미설정"을 "전부 허용"으로 읽은 것이고, 그 기본값에서 B 는
    자기가 도약대로 쓰이는 줄도 모른 채 아무 데나 나간다. 이 함수가 지키는 것이
    **B 의 egress** 라, 모르면 안 나가는 쪽이 맞는 기본값이다.

    바꿔도 되는 이유(호환): 이 경로는 **다중홉 릴레이 전용**이다(`relay-proxy`).
    평범한 원격 attach(A→B)는 여기를 지나지 않으므로 기존 사용자의 동선은 그대로다.
    다중홉은 아직 웹·가이드에 싣지 않은 미공개 기능이라(§10-15 라이브 3대 미검증)
    지금이 기본값을 바로잡는 가장 싼 시점이다."""
    try:
        with open(ipc.state_base(sock_path) + ".opts.json", encoding="utf-8") as f:
            opts = json.load(f)
    except (OSError, ValueError):
        return False
    if not isinstance(opts, dict):
        return False
    allow = opts.get("remote_allowed_hosts", [])
    if isinstance(allow, str):
        allow = [allow]
    if not isinstance(allow, (list, tuple)) or not allow:
        return False
    return host in [str(h) for h in allow]


def run_relay_proxy(sock_path: str, host: str) -> int:
    """다중홉 페더레이션의 **중계 상자(B)** 전송 프리미티브(설계 §4).

    `ssh -T -- B pytmux relay-proxy C` 로 실행되면 B 에서 다시
    `ssh -T -- C pytmux stdio-proxy` 를 띄우고 자기 stdin↔그 자식↔자기 stdout 을
    스플라이스한다. A 입장에서 파이프 반대편은 여전히 "TOKEN 줄을 먼저 뱉는 무언가"라
    **와이어 프로토콜·서버 로직 변경이 0** 이다(파이프 반대편이 누구냐만 달라진다).
    TOKEN 은 **C 가** 낸 것이 그대로 통과하므로 `_is_self_ssh_token` 자기-attach
    가드도 그대로 유효하다.

    **왜 중첩 ssh 문자열(`ssh B "ssh C …"`)이 아닌가**: 그건 B 의 로그인 셸이 문자열을
    해석한다 — 지금 argv 형이라 존재하지 않던 셸 인젝션 표면이 생기고, 인용 규칙이 B 의
    셸/OS 마다 갈리며, B 가 자기 egress 정책을 강제할 자리가 사라진다. 여기서는 argv 를
    끝까지 고정한다.

    **홉 깊이는 1**이다 — relay-proxy 는 자기 목적지에 다시 relay-proxy 를 부르지
    않는다(재귀 루프와 진단 난이도 원천 차단).

    **에러 줄에는 `relay-proxy(<host>): ` 접두를 붙인다.** 세 자리(A→B ssh · 여기 ·
    B→C ssh)의 stderr 가 전부 한 파이프로 합류하는데 A 는 마지막 줄만 보여 주므로,
    접두가 없으면 "어느 홉이 실패했나"가 즉시 흐려진다."""
    tag = f"relay-proxy({host})"

    def _err(msg: str):
        print(f"{tag}: {msg}", file=sys.stderr)

    if not _relay_host_ok(host):
        _err(f"잘못된 목적지: {host!r}")
        return 1
    if not _relay_allowed(sock_path, host):
        _err("이 상자의 remote_allowed_hosts 가 허용하지 않는 목적지입니다")
        return 1
    import subprocess
    import threading
    # 아래 지역변수 proc 가 모듈 proc 를 가리므로 별칭으로 집는다.
    from . import proc as _proc_mod
    try:
        proc = subprocess.Popen(
            ["ssh", "-T", "-o", "BatchMode=yes",
             "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3", "--",
             host, "pytmux", "stdio-proxy"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, **_proc_mod.no_window_kwargs())  # pytmux-1005
    except OSError as e:
        # B 에 ssh 가 없거나 실행 못 함 — 이 줄이 A 의 notice 에 그대로 뜬다.
        _err(f"ssh 를 실행하지 못했습니다: {e}")
        return 1

    out = sys.stdout.buffer
    done = threading.Event()

    def _pump(src, dst_write, close_after=None):
        try:
            while True:
                data = src.read1(65536) if hasattr(src, "read1") else src.read(65536)
                if not data:
                    break
                dst_write(data)
        except (OSError, ValueError):
            pass
        finally:
            if close_after is not None:
                try:
                    close_after()
                except OSError:
                    pass
            done.set()

    def _write_out(data):
        out.write(data)
        out.flush()

    def _write_child(data):
        proc.stdin.write(data)
        proc.stdin.flush()

    def _pump_err():
        # 안쪽 ssh 의 stderr 도 **같은 접두로 감싸** 흘린다 — 그래야 A 가 마지막 줄만
        # 봐도 "B→C 홉에서 났다"를 안다. 줄 단위라 부분 줄은 다음 것과 합쳐진다.
        try:
            for line in proc.stderr:
                text = line.decode("utf-8", "replace").rstrip("\r\n")
                if text:
                    _err(text)
        except (OSError, ValueError):
            pass

    t_out = threading.Thread(target=_pump, args=(proc.stdout, _write_out),
                             daemon=True)
    t_in = threading.Thread(
        target=_pump, args=(sys.stdin.buffer, _write_child, proc.stdin.close),
        daemon=True)
    t_err = threading.Thread(target=_pump_err, daemon=True)
    for t in (t_out, t_in, t_err):
        t.start()
    done.wait()
    t_out.join(timeout=3)
    try:
        proc.kill()
    except OSError:
        pass
    # stdio-proxy 와 같은 이유로 finalize 를 건너뛴다(데몬 스레드가 stdout 락을 쥔 채
    # 남으면 `_enter_buffered_busy` fatal abort → macOS 크래시 팝업).
    for s in (sys.stdout, sys.stderr):
        try:
            s.flush()
        except (OSError, ValueError):
            pass
    os._exit(0)


def run_retired_subcommand(name: str) -> int:
    """은퇴한 하위 명령(`record`·`replay` · pytmux-930) — 안내를 stderr 에 한 줄 적고 rc 2.

    글은 은퇴 표(`claude.cmdmap.RETIRED_REC_COMMANDS`)가 고른 열쇠 그대로다 — 서버가 없어도 답한다(파일을 읽지도
    쓰지도 않는다)."""
    from . import i18n
    from .claude import cmdmap
    key = cmdmap.retired(name)
    sys.stderr.write(f"{name}: {i18n.t(key) if key else name}\n")
    return 2


def run_start_server(sock_path: str, *, quiet: bool = False, cold: bool = False) -> int:
    """`pytmux start-server` — 서버 데몬만 분리 기동하고 attach 없이 돌아온다.

    tmux 의 `start-server` 대응. 쓰임새:
      * **원격 호스트 준비**: `ssh <host> pytmux start-server` — 로컬에서 원격 탭을
        열기 전에 원격 서버를 올려 두고, **실패하면 그 자리에서 이유를 본다**
        (원격 탭 실패는 stdio-proxy 자동 기동 뒤에야 드러나 진단이 늦었다).
      * 부팅 스크립트/서비스에서 서버만 미리 띄우기(클라이언트는 나중에 attach).
    이미 인증까지 정상인 서버가 있으면 아무것도 하지 않는다(멱등)."""
    if cold:
        if ipc.probe(sock_path) or ipc.read_server_pid(sock_path) is not None:
            return 1
        try:
            pid = spawn_server(sock_path, cold=True)
        except ServerImplError as e:
            print(f"pytmux: 서버 기동 실패: {e}", file=sys.stderr)
            return 1

        def new_server_is_ready():
            if ipc.read_server_pid(sock_path) != pid:
                return False
            reply = control_request(sock_path, {"t": "cold-restart-ready"}, timeout=1.0)
            return (isinstance(reply, dict) and reply.get("t") == "cold-restart-ready"
                    and reply.get("pid") == pid)

        if _poll_until(new_server_is_ready, polls=200, interval=0.02,
                       pid=pid, alive_cap=_BOOT_ALIVE_CAP):
            return 0
        report_server_start_failure(sock_path, "pytmux: cold restart startup failed",
                                    pid=pid, waited=_BOOT_ALIVE_CAP)
        return 1
    generation = ipc.cold_generation(sock_path)
    try:
        if ipc.cold_reserved(sock_path):
            _wait_cold_reservation(sock_path)
            generation = ipc.cold_generation(sock_path)
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        return 1
    if server_auth_ok(sock_path):
        if not quiet:
            print(f"pytmux: 서버가 이미 실행 중입니다: {sock_path}")
        return 0
    if ipc.probe(sock_path):
        # listen 은 하는데 인증이 안 된다. 위 거절이 서버의 자가 점검을 불렀으니
        # (pytmux-543) 토큰만 지워졌던 살아 있는 서버면 곧 붙는다 — 그러면 교체하지
        # 않는다(교체는 그 서버의 탭을 고아로 만든다). 그래도 안 될 때만 좀비로 본다.
        if wait_server_authed(sock_path, polls=_HEAL_WAIT_POLLS):
            if not quiet:
                print(f"pytmux: 서버가 이미 실행 중입니다(지워진 인증 토큰을 다시 "
                      f"게시했습니다): {sock_path}")
            return 0
        print("pytmux: 기존 서버가 인증을 거부하고 스스로 복구하지도 못했습니다"
              "(좀비 서버로 추정) — 새 서버로 교체합니다.", file=sys.stderr)
    try:
        pid = spawn_server(sock_path, generation=generation)
    except Exception as e:                   # 실행파일/권한 등 spawn 자체 실패
        print(f"pytmux: 서버 기동 실패: {e}", file=sys.stderr)
        return 1
    # 띄운 프로세스가 살아 있는 동안은 기본 예산(4s) 뒤에도 기다리고, 죽으면 바로 사유와
    # 함께 끝낸다(pytmux-839 — 고정 4초가 부하 아래서 «살아서 남는 실패» 를 만들었다).
    if not wait_server_authed(sock_path, pid=pid, alive_cap=_BOOT_ALIVE_CAP):
        report_server_start_failure(sock_path, "pytmux: 서버 기동 실패",
                                    pid=pid, waited=_BOOT_ALIVE_CAP)
        return 1
    if not quiet:
        print(f"pytmux: 서버 기동됨: {sock_path}")
    return 0


def _cold_restart_local(endpoint: str) -> bool:
    if not endpoint or endpoint.startswith("ssh:"):
        return False
    try:
        kind = ipc.parse_endpoint(endpoint)
    except ValueError:
        return False
    if kind[0] == "unix":
        return True
    host = kind[1]
    if host.lower() == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return (getattr(address, "ipv4_mapped", None) or address).is_loopback


def _cold_restart_file_present(path: str) -> bool:
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    return True


def _socket_inode(path: str) -> int | None:
    """path 가 유닉스 소켓이면 그 inode, 아니면(없음·포트 파일) None."""
    try:
        info = os.lstat(path)
    except OSError:
        return None
    return info.st_ino if stat.S_ISSOCK(info.st_mode) else None


def restart_cold(endpoint: str, *, timeout: float = 30.0,
                 expected_token: str | None = None,
                 expected_orphan_token: str | None = None) -> tuple[bool, str]:
    """Stop the local server and PTY host, then start an authenticated server.

    timeout is the shutdown budget, including the shutdown request. Startup
    waits for an authenticated reply from the server started here.
    """
    from contextlib import ExitStack
    from . import i18n, ptyhostmgr

    try:
        if not _cold_restart_local(endpoint):
            return False, i18n.t("restart_cold.remote")
        if not ipc.is_tcp(endpoint):
            endpoint = os.path.abspath(endpoint)

        deadline = time.monotonic() + timeout
        timeout_msg = i18n.t("restart_cold.timeout", endpoint=endpoint)
        if time.monotonic() >= deadline:
            return False, timeout_msg
        server_files = (ipc.portfile_for(endpoint), ipc.server_pidfile(endpoint),
                        ipc.token_path(endpoint))
        if not ipc.is_tcp(endpoint):
            server_files += (endpoint,)
        host_address = ptyhostmgr.listen_endpoint(endpoint)
        if ipc.is_tcp(host_address):
            host_address = ptyhostmgr.host_portfile(endpoint)
        host_files = (host_address, ptyhostmgr.host_pidfile(endpoint),
                      ptyhostmgr.host_tokenfile(endpoint), ptyhostmgr._spawn_lockfile(endpoint))

        stop_failed = i18n.t("restart_cold.stop_failed", endpoint=endpoint)
        server_pid = ipc.read_server_pid(endpoint)
        token = ipc.read_token(endpoint)
        if expected_token is not None and (token or "") != expected_token:
            return False, stop_failed
        if ipc.is_tcp(endpoint):
            _, _, port = ipc.parse_endpoint(endpoint)
            if port and ipc._read_portfile(ipc.portfile_for(endpoint)) not in (None, port):
                return False, stop_failed
        host_pid = ptyhostmgr.read_host_pid(endpoint)
        host_token = ptyhostmgr._read_host_token(endpoint)
        if not token and host_token != expected_orphan_token:
            return False, stop_failed
        server_listening = ipc.probe(endpoint)
        if server_listening and (server_pid is None or not token):
            return False, i18n.t("restart_cold.no_pid", endpoint=endpoint)
        if server_pid is not None and not server_listening:
            return False, stop_failed

        with ExitStack() as watchers:
            if not watchers.enter_context(ipc.reserve_cold_start(endpoint)):
                return False, i18n.t("restart_cold.busy")
            if (ipc.read_server_pid(endpoint) != server_pid or ipc.read_token(endpoint) != token
                    or ptyhostmgr.read_host_pid(endpoint) != host_pid
                    or ptyhostmgr._read_host_token(endpoint) != host_token):
                return False, stop_failed
            if (host_token or host_pid is not None
                    or any(map(_cold_restart_file_present, host_files))):
                if not host_token or not ptyhostmgr.shutdown_orphan_sync(
                        endpoint, orphan_token=host_token, expected_owner=server_pid, query=True):
                    return False, i18n.t("restart_cold.host_unsupported", endpoint=endpoint)
            server_exited = (watchers.enter_context(proc.watch_process_exit(server_pid))
                             if server_pid is not None else lambda: True)
            host_exited = (watchers.enter_context(proc.watch_process_exit(host_pid))
                           if host_pid is not None else lambda: True)
            if server_listening:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False, timeout_msg
                # The frame must carry the token captured before the request.
                reply = control_request(endpoint, {"t": "cold-restart-stop",
                                                   "token": token, "pid": server_pid},
                                        timeout=min(1.0, remaining))
                if (reply is None and not any(map(_cold_restart_file_present, host_files))
                        and ipc.read_server_pid(endpoint) == server_pid
                        and ipc.read_token(endpoint) == token):
                    # Older in-process servers have the authenticated kill-server frame.
                    # Their host shutdown rereads the host publication, so do not use
                    # this fallback when a host is present.
                    remaining = deadline - time.monotonic()
                    if remaining > 0:
                        legacy = control_request(endpoint, {"t": "list", "token": token},
                                                 timeout=min(1.0, remaining))
                        remaining = deadline - time.monotonic()
                        if (isinstance(legacy, dict) and legacy.get("t") == "list"
                                and remaining > 0
                                and not any(map(_cold_restart_file_present, host_files))
                                and ipc.read_server_pid(endpoint) == server_pid
                                and ipc.read_token(endpoint) == token):
                            reply = control_request(endpoint, {"t": "kill-server", "token": token},
                                                    timeout=min(1.0, remaining))
                if not isinstance(reply, dict) or reply.get("t") != "ok":
                    return False, stop_failed

            host_shutdown_sent = False
            host_socket = _socket_inode(host_address) if host_pid is not None else None
            while time.monotonic() < deadline:
                if (ipc.read_server_pid(endpoint) not in (None, server_pid)
                        or ipc.read_token(endpoint) not in (None, token)
                        or ptyhostmgr.read_host_pid(endpoint) not in (None, host_pid)
                        or ptyhostmgr._read_host_token(endpoint) not in (None, host_token)):
                    return False, stop_failed
                if server_exited() and not ipc.probe(endpoint):
                    # 파이썬 3.12 이하의 옛 pty-host 는 소켓 파일을 남기고 끝난다(pytmux-1093).
                    # 죽은 것을 확인한 그 host 의 소켓일 때만 치운다.
                    if (host_socket is not None and host_exited()
                            and _socket_inode(host_address) == host_socket):
                        with contextlib.suppress(FileNotFoundError):
                            os.unlink(host_address)
                    if (host_exited()
                            and not any(map(_cold_restart_file_present, host_files + server_files))):
                        if time.monotonic() >= deadline:
                            break
                        if run_start_server(endpoint, quiet=True, cold=True) == 0:
                            return True, i18n.t("restart_cold.started", endpoint=endpoint)
                        return False, i18n.t("restart_cold.start_failed", endpoint=endpoint)
                    if host_token and not host_exited() and not host_shutdown_sent:
                        host_shutdown_sent = ptyhostmgr.shutdown_orphan_sync(
                            endpoint, orphan_token=host_token, expected_owner=server_pid)
                time.sleep(max(0.0, min(0.05, deadline - time.monotonic())))
        return False, timeout_msg
    except (OSError, RuntimeError, ValueError) as exc:
        return False, i18n.t("restart_cold.failed", error=exc)


def _confirm_kill_server(command: str = "kill-server") -> bool:
    """CLI `kill-server` 확인 가드. 진행해도 되면 True.

    - 대화형(stdin 이 TTY): `[y/N]` 로 묻고 'y'/'yes' 만 승인(기본 거부).
    - 비대화형(파이프·리다이렉트·자동화): 물을 수 없으니 **거부**하고 `--yes`
      를 안내한다(`stdin.isatty()` False). 이게 핵심 — 패널 안 도구가 무심코
      돌린 `kill-server`(비대화형)가 호스트 세션을 죽이지 못하게 막는다.
    프롬프트는 stderr 로 내보내 stdout 파이프(`| ...`)를 오염시키지 않는다.
    """
    interactive = sys.stdin.isatty()
    if not interactive:
        print(f"pytmux: {command} 는 서버와 모든 탭/셸을 종료합니다. 비대화형 "
              "호출에서는 거부합니다 — 확실하면 `--yes` 를 붙이세요.",
              file=sys.stderr)
        return False
    nested = " (이 pytmux 세션 안에서 실행 중!)" if nesting_blocked() else ""
    prompt = f"서버와 모든 탭/셸을 종료합니다{nested}. 계속할까요? [y/N] "
    if command == "restart-cold":
        from . import i18n
        print(f"{i18n.t('dialog.restart_cold_msg')}{nested} [y/N] ",
              end="", file=sys.stderr, flush=True)
        prompt = ""
    try:
        ans = input(prompt)
    except (EOFError, KeyboardInterrupt):
        print(file=sys.stderr if command == "restart-cold" else sys.stdout)
        return False
    return ans.strip().lower() in ("y", "yes")


# ⚠ 2026-08-01: `--native`(러스트 TUI 를 띄우던 플래그)와 그 탐색·실행 함수를 지웠다.
# 클라 제품은 **정본 Textual 클라와 warp 기반 GUI 둘**이다(사용자 결정 —
# docs/internal/CLIENT_PRODUCT_SET_2026-08-01.md). GUI 는 `pytmux-gui` 를 직접 실행한다.


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "--issue-focus-url":
        # OS launches always enter this branch, including malformed or missing URLs.
        if ipc.IS_WINDOWS:
            from . import issue_focus_win as receiver
        elif sys.platform == "darwin":
            from . import issue_focus_macos as receiver
        else:
            raise SystemExit("Issue focus URL receiver is available on Windows and macOS.")

        raise SystemExit(receiver.main(argv[1:]))
    parser = argparse.ArgumentParser(prog="pytmux", description="tmux 유사 터미널 멀티플렉서")
    parser.add_argument("--socket", default=None,
                        help="엔드포인트 — 유닉스 소켓 경로 또는 tcp:[NAME@]HOST:PORT")
    sub = parser.add_subparsers(dest="command")
    p_attach = sub.add_parser("attach", help="실행 중인 서버에 attach (없으면 기동)")
    sub.add_parser("ls", help="탭/패널 요약")
    p_kill = sub.add_parser("kill-server", help="서버와 모든 탭/셸 종료")
    p_kill.add_argument("-y", "--yes", action="store_true",
                        help="확인 없이 즉시 종료(스크립트/자동화용)")
    p_cold = sub.add_parser("restart-cold", help="모든 셸/작업을 종료하고 서버를 새로 기동")
    p_cold.add_argument("-y", "--yes", action="store_true",
                        help="확인 없이 완전 재시작(스크립트/자동화용)")
    p_cold.add_argument("--require-token", action="store_true", help=argparse.SUPPRESS)
    p_cmd = sub.add_parser("cmd", help="실행 중 서버에 명령 전송(외부 제어)")
    p_cmd.add_argument("words", nargs=argparse.REMAINDER,
                       help="예: cmd new-tab / cmd split-window -h / "
                            "cmd restart-all(서버+클라 전체 재시작)")
    # §1.7 원격 어태치 페더레이션 Stage 1 전송 프리미티브: `ssh -T <host> pytmux
    # stdio-proxy` 로 원격에서 실행되면 원격 서버 소켓 ↔ stdio 를 스플라이스한다.
    sub.add_parser("stdio-proxy",
                   help="(페더레이션) 로컬 서버 소켓 ↔ stdio 스플라이스")
    # 다중홉(A→B→C): 이 상자가 **중계자**가 된다. A 가 `ssh -T -- B pytmux
    # relay-proxy C` 로 부르고, 우리는 C 의 stdio-proxy 를 다시 띄워 스플라이스한다.
    p_relay = sub.add_parser(
        "relay-proxy",
        help="(페더레이션) 이 상자를 거쳐 <host> 의 stdio-proxy 로 중계")
    p_relay.add_argument("host", help="중계할 목적지(이 상자에서 ssh 가 되는 호스트)")
    # attach 없이 서버만 올린다(tmux start-server 대응). `server` 는 전경 데몬 본체라
    # 사람이 직접 쓰는 명령이 아니다 — 그 구분을 이름으로 드러낸다.
    sub.add_parser("start-server",
                   help="서버만 분리 기동(attach 하지 않음). 예: "
                        "ssh <host> pytmux start-server")
    p_srv = sub.add_parser("server", help="(내부) 서버를 전경 실행")
    p_srv.add_argument("--foreground", action="store_true")
    # 작업 보존 재시작(re-exec): 새 서버 이미지가 이 상태 파일로 상속된 PTY 를 채택.
    p_srv.add_argument("--resume", default=None,
                       help="(내부) 재시작 보존 상태 파일로 부트")
    # `record`·`replay` 는 pytmux-930 에서 출력 캡처(REC)와 함께 은퇴했다. 하위 명령은 남겨 두되
    # (모르는 명령 오류 대신) 무엇을 붙여 쳤든 은퇴 안내 한 줄로 답한다 — 정본 클라·서버·GUI 와
    # 같은 표(`claude.cmdmap.RETIRED_REC_COMMANDS`)·같은 글이다. 하위 명령 도움말 줄은 없다(help 를 안 준다).
    for _retired in ("record", "replay"):
        sub.add_parser(_retired, add_help=False).add_argument(
            "rest", nargs=argparse.REMAINDER)
    # `parse_known_args` — 은퇴한 두 하위 명령은 옛 옵션(`--cols` 등)을 붙여 쳐도 안내로 답해야
    # 한다(REMAINDER 는 첫 칸이 옵션 모양이면 못 받는다). 다른 명령은 종전 그대로 엄격하다.
    args, _extra = parser.parse_known_args(argv)
    if _extra and args.command not in ("record", "replay"):
        parser.error("unrecognized arguments: " + " ".join(_extra))

    # 명시 --socket 이 없으면 이미 떠 있는 서버를 찾아 붙는다(ssh 로그인 등으로
    # XDG_RUNTIME_DIR 유무가 갈려 소켓 경로가 어긋나도 같은 서버에 attach 하도록).
    # 서버가 없으면 canonical 기본 경로로 떨어져 종전과 동일하게 새로 기동한다.
    sock_path = args.socket or ipc.resolve_default_endpoint()

    if args.command == "stdio-proxy":
        sys.exit(run_stdio_proxy(sock_path))
    if args.command == "relay-proxy":
        sys.exit(run_relay_proxy(sock_path, args.host))
    if args.command == "start-server":
        sys.exit(run_start_server(sock_path))
    if args.command == "server":
        # 레버 H(콜드 스타트 겹치기): host 인터프리터 startup(~400ms)을 아래 무거운
        # `from .server import run_server`(pyte/model ~140ms)+서버 부팅과 겹치도록, host 를
        # **먼저** detached 로 띄운다. host 모드 OFF·이미 떠 있는 host(재시작)면 no-op.
        # best-effort — 실패해도 serve()→ensure_connected 가 정상 경로로 띄운다.
        try:
            from . import ptyhostmgr
            if os.environ.get("PYTMUX_COLD_START_NO_EVICT") != "1":
                generation = os.environ.setdefault(
                    "PYTMUX_START_GENERATION", str(ipc.cold_generation(sock_path)))
                if ipc.cold_reserved(sock_path) or generation != str(ipc.cold_generation(sock_path)):
                    return
                if ptyhostmgr.host_enabled():
                    with open(ipc.state_base(sock_path) + ".server.startlock", "ab+") as lock:
                        ipc._try_start_lock(lock)
                        if (not ipc.cold_reserved(sock_path)
                                and generation == str(ipc.cold_generation(sock_path))):
                            ptyhostmgr.prespawn_host(sock_path)
        except Exception:
            pass
        try:
            from .server import run_server   # 지연 import: 서버 데몬 경로에서만 model/pyte 로드
        except BaseException:
            # pytmux-829: `import pytmuxlib.server` 가 claude·rec 기능을 먼저 읽는다 — 여기서
            # 깨지면 run_server 의 거두기에 닿지 못하므로, 위에서 미리 띄운 host 를 여기서 거둔다.
            try:
                from . import ptyhostmgr
                ptyhostmgr.reap_unused_prespawned_host(sock_path)
            except Exception:
                pass
            raise
        run_server(sock_path, resume_path=getattr(args, "resume", None))
        return
    if args.command in ("record", "replay"):
        sys.exit(run_retired_subcommand(args.command))
    if args.command == "ls":
        reply = control_request(sock_path, {"t": "list"})
        if not reply:
            print("실행 중인 서버 없음")
            return
        for s in reply.get("sessions", []):
            print(f"{s['windows']} tabs, {s['panes']} panes")
        return
    if args.command == "restart-cold":
        expected = os.environ.pop("PYTMUX_COLD_RESTART_TOKEN", None)
        if args.require_token and not expected:
            parser.error("cold restart requires the connected server identity")
        identity = {}
        if expected is None and _cold_restart_local(sock_path):
            expected = ipc.read_token(sock_path) or ""
            if not expected:
                from . import ptyhostmgr

                identity["expected_orphan_token"] = ptyhostmgr._read_host_token(sock_path)
        if not args.yes and not _confirm_kill_server("restart-cold"):
            sys.exit(2)
        ok, msg = restart_cold(sock_path, expected_token=expected, **identity)
        print(msg, file=sys.stdout if ok else sys.stderr)
        sys.exit(0 if ok else 1)
    if args.command == "kill-server":
        # kill-server 는 서버와 **모든** 탭/셸을 내린다. 패널 안에서 돌던 도구·
        # 벤치마크가 무심코 호출해 자기 호스트 세션을 통째로 죽인 사례가 있어
        # 확인 가드를 둔다(자살 방지). 대화형 TTY 면 [y/N] 로 묻고(기본 거부),
        # 비대화형(파이프·리다이렉트·자동화)이면 묻지 못하므로 **거부**하고
        # 명시 `--yes` 를 요구한다 — 사고를 낸 `kill-server 2>$null | Out-Null`
        # 같은 비대화형 호출이 바로 이 분기에서 막힌다.
        if not getattr(args, "yes", False) and not _confirm_kill_server():
            return
        reply = control_request(sock_path, {"t": "kill-server"})
        if reply:
            print("서버 종료됨")
            return
        # 서버가 없어도 **pty-host 는 남아 있을 수 있다**(서버 크래시·강제종료 등 —
        # PTYHOST_ORPHAN_2026-07-24). 그 host 는 자식 셸까지 붙들고 있는데 종전엔
        # 겨냥할 수단이 없어 사용자가 손으로 kill 해야 했다. 명시 종료 명령이므로
        # 패널이 있어도 내린다(어차피 소유 서버가 없는 고아 셸이다).
        killed = False
        try:
            from . import ptyhostmgr
            killed = ptyhostmgr.shutdown_host_sync(sock_path)
        except Exception:
            pass
        print("실행 중인 서버 없음 — 남아 있던 pty-host 를 정리했습니다"
              if killed else "실행 중인 서버 없음")
        return
    if args.command == "cmd":
        line = " ".join(args.words)
        reply = control_request(sock_path, {"t": "control", "line": line})
        if not reply:
            print("실행 중인 서버 없음")
        else:
            print(reply.get("result", "ok"))
        return

    # 기본 동작 = attach (필요 시 데몬 기동). 단일 세션 모델: 세션 이름 없음.
    # 중첩 실행 거부: pytmux 패널 안($PYTMUX 설정)에서 다시 attach 하면 막는다
    # (재귀 렌더·입력 꼬임 방지). `unset PYTMUX LC_PYTMUX` 로만 우회(강제 옵션 없음).
    if nesting_blocked():
        # NESTED_ATTACH: 원격 중첩이면 거부 대신 바깥 pytmux 에 자동 승격을 먼저
        # 요청한다(ack=위임 후 정상 종료). 무응답/로컬 중첩은 현행 거부 폴백.
        if _try_nest_promotion():
            sys.exit(0)
        print("pytmux: 이미 pytmux 안에서 실행 중입니다(로컬/원격 중첩). 원격 탭이 "
              "필요하면 로컬 pytmux 에서 ':remote-attach <이 호스트>' (§1.7 페더레이션). "
              "우회는 'unset PYTMUX LC_PYTMUX'.", file=sys.stderr)
        sys.exit(1)
    # §1.7 env 마커가 전파되지 않는 원격 경로(ssh 래퍼 우회·sshd AcceptEnv 부재) 대비
    # in-band 감지: 원격 로그인(SSH_*)에서만 단말에 XTVERSION 을 질의해, 호스트가
    # pytmux 로 응답하면 중첩으로 거부한다 — 중첩 TUI 가 떠서 crash-relaunch/재접속
    # 루프로 빠지는 것을 전송과 무관하게 차단(완화). 실제 터미널은 자기 이름으로
    # 응답해 조기 통과하므로 비중첩 원격 attach 의 지연은 RTT 수준.
    if (os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY")) \
            and host_terminal_is_pytmux():
        if _try_nest_promotion():        # NESTED_ATTACH: 프로브 확정 중첩도 승격 우선
            sys.exit(0)
        print("pytmux: 호스트 단말이 pytmux 입니다(원격 중첩 감지 — env 마커 없이 "
              "단말 질의로 확인). 이중 실행을 막습니다. 원격 탭이 필요하면 로컬 "
              "pytmux 에서 ':remote-attach <이 호스트>'.", file=sys.stderr)
        sys.exit(1)
    # 서버 기동(없으면)과 textual 로드를 **겹쳐서** 체감 기동을 줄인다: 서버를 먼저
    # 띄워두고(분리 프로세스), 그 부팅(수백 ms)이 도는 동안 무거운 client(=textual)
    # 를 import 한 뒤 readiness 를 폴링한다. 직렬(기동 완료 후 import)보다 빠르다.
    generation = ipc.cold_generation(sock_path)
    try:
        if ipc.cold_reserved(sock_path):
            _wait_cold_reservation(sock_path)
            generation = ipc.cold_generation(sock_path)
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)
    need_spawn = not ipc.probe(sock_path)
    if not need_spawn:
        # probe 는 connectability 만 본다. 토큰 파일이 사라졌거나 어긋난 좀비
        # 서버(예: 옛 서버가 default 소켓을 붙든 채 /tmp 의 토큰만 정리된 경우)도
        # listen 은 계속하므로 살아있어 보이지만, 그대로 attach 하면 클라가
        # handshake 에서 auth_failed 로 즉시 끊겨 **화면만 깜빡이고 프롬프트로**
        # 돌아온다. auth 까지 확인해 좀비면 새 서버로 교체한다(아래 spawn 의
        # os.replace 가 소켓 경로를 새 서버로 원자 교체 — 좀비는 고아 inode 에
        # 남지만 새 연결은 새 서버로 간다). auth_failed 만 좁게 본다: proto 불일치
        # 등 다른 error 는 정상 서버를 가로채지 않도록 그대로 attach 해 클라가 처리.
        # ⚠ 그 교체는 기존 서버의 탭을 **고아**로 만든다(앱은 계속 돈다 · 다시 못 붙는다).
        # 토큰이 정리 작업에 지워졌을 뿐인 살아 있는 서버는 거절 한 번에 스스로 같은
        # 토큰을 다시 게시하므로, 교체는 그 자가 복구를 기다린 뒤에도 안 될 때뿐이다
        # (pytmux-543 · `existing_server_usable`).
        if not existing_server_usable(sock_path):
            print("pytmux: 기존 서버가 인증을 거부하고 스스로 복구하지도 못했습니다"
                  "(좀비 서버로 추정) — 새 서버로 교체합니다. 기존 서버의 탭은 이 "
                  "경로로 다시 붙을 수 없습니다.", file=sys.stderr)
            need_spawn = True
    try:
        pid = spawn_server(sock_path, generation=generation) if need_spawn else None
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)
    try:
        from .client import run_client   # 지연 import: 서버 부팅과 병렬로 textual 로드
    except ModuleNotFoundError as e:
        # client 는 textual/pyte/wcwidth 등 requirements.txt 의 서드파티에 의존한다.
        # 미설치면 raw traceback 대신 설치 방법을 안내한다(Windows 사용자가 자주 겪음).
        # 단 저장소 안 기능 모듈이 깨진 것이면 pip 는 거짓 처방이다(pytmux-828).
        if not is_external_dependency(e.name or ""):
            import traceback
            traceback.print_exc()
            print("pytmux: " + missing_module_hint(
                e.name or "?", os.path.basename(sys.executable),
                detail_at="위 트레이스백"), file=sys.stderr)
            sys.exit(1)
        print(f"pytmux: 필수 의존성 '{e.name}' 이(가) 설치돼 있지 않습니다.\n"
              "        다음으로 의존성을 설치한 뒤 다시 실행하세요:\n"
              f"          {os.path.basename(sys.executable)} -m pip install -r requirements.txt",
              file=sys.stderr)
        sys.exit(1)
    # 새로 띄웠다면 connectability(probe)가 아니라 auth 까지 기다린다 — 좀비를
    # 교체하는 경우 경로가 새 서버로 바뀌기 전 probe 가 좀비를 맞힐 수 있어서다.
    # 띄운 서버가 살아 있는 동안은 기본 예산 뒤에도 기다린다(pytmux-839 · run_start_server 와 같다).
    if need_spawn and not wait_server_authed(sock_path, pid=pid, alive_cap=_BOOT_ALIVE_CAP):
        report_server_start_failure(sock_path, "pytmux: 서버 기동 실패",
                                    pid=pid, waited=_BOOT_ALIVE_CAP)
        sys.exit(1)
    run_client(sock_path, None)


if __name__ == "__main__":
    main()
