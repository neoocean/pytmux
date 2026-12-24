"""원격(ssh) pytmux 중첩 거부를 위한 표식 전파 셸 래퍼(docs/internal/HANDOFF.md §10).

pytmux 패널 안에서 ssh 로 원격에 접속한 뒤 그 원격에서 다시 pytmux 를 띄우면
재귀 렌더·입력 꼬임이 생긴다. **로컬** 중첩은 패널 셸에 서버가 심는 `$PYTMUX`
(소켓 경로)로 잡지만(launcher.nesting_blocked), **원격**은 ssh 가 환경변수를 기본
전파하지 않아 `$PYTMUX` 가 없다.

해법(서버 sshd_config 수정 불필요한 본안):
  1. 패널 셸 env 에 표식 `LC_PYTMUX=1` 을 심는다.
  2. 패널 셸 PATH 앞단에 ssh 래퍼를 깔아 `ssh -o SendEnv=LC_PYTMUX …` 로 실행한다
     (래퍼는 자기 디렉터리를 PATH 에서 빼고 진짜 ssh 를 exec — 무한 재귀 방지).
  3. 대부분의 sshd 기본 설정이 `AcceptEnv LANG LC_*` 이므로 이 표식이 원격 셸로
     전파되고, 원격 pytmux 의 nesting_blocked 가 `LC_PYTMUX` 를 보고 거부한다.

LC_* 를 못 받는(드문) sshd 면 표식이 전파되지 않아 원격 거부도 안 되지만, 깨지는
동작은 없다(우아한 열화). mosh 는 `-o` 옵션을 직접 받지 않으므로(–-ssh 경유) 래핑
대상에서 제외한다 — ssh/autossh 만 감싼다(둘 다 `-o` 를 ssh 로 전달).

**Windows(#1.4 → pytmux-34 #8)**: 예전에는 `.cmd` 배치 래퍼를 깔았지만 cmd.exe 가
`%*` 를 다시 파싱해 인자 안의 `&`·`|`·`%VAR%` 가 **로컬에서** 실행됐다(BatBadBut
부류). 배치로는 인자를 재해석 없이 넘길 수 없어 Windows 는 래퍼를 깔지 않고 표식
env 만 심는다 — 원격 중첩 거부의 전파만 열화한다. 자동 승격의 목적지(`pane._ssh_dest`)는
래퍼 대신 서버가 **패널 셸 자손 ssh.exe 의 명령줄**(PEB)에서 얻는다(pytmux-796 ·
`proc.ssh_argvs_in_tree` · `serverremote._nest_tree_dest`).

표식 이름은 launcher.NEST_MARKER 와 동일해야 한다(여기 import 하면 순환이라 상수만 공유).
"""
from __future__ import annotations

import os
import re
import secrets
import stat

# 원격에 전파할 중첩 표식 환경변수. AcceptEnv LC_* 흔한 기본값을 타도록 LC_ 접두사.
# launcher.NEST_MARKER 와 반드시 일치시킬 것.
NEST_MARKER = "LC_PYTMUX"

# ssh 래퍼 provenance 토큰을 싣는 패널 셸 환경변수(NEW-1 보안). 서버가 패널 env 에
# 심고 래퍼가 NEST_DEST DCS 머리줄에 실어 보낸다 — 서버는 이 토큰이 자기 것과
# 일치할 때만 pane._ssh_dest 를 기록한다. `cat`·스크롤백·원격 셸 출력처럼 **패널
# env 를 못 읽는** 위조 DCS 는 토큰이 없어 무시되므로, 위조된 _ssh_dest 로 임의
# 호스트에 attach 하던 경로가 막힌다(NESTED_ATTACH_SCENARIO §7·SECURITY NEW-1). 표식
# (LC_*)과 달리 이 토큰은 원격으로 SendEnv 하지 않는다 — 로컬 provenance 전용.
NEST_TOKEN_ENV = "PYTMUX_SSHWRAP_TOK"

# ---- 원격 중첩 자동 승격 in-band DCS 와이어(docs/internal/NESTED_ATTACH_SCENARIO.md §4) ----
# launcher(REQ 발신/ACK 대기)·serverpty(스캔)·래퍼(DEST 발신)가 공유한다 — 이 모듈은
# leaf(표준 lib 만 import)라 어느 쪽에서 import 해도 순환이 없다. 페이로드는 b64
# (도메인 계정 백슬래시·공백·세미콜론 보존). 형식: DCS >|pytmux-<kind>;<b64> ST
NEST_DEST_PRE = b"\x1bP>|pytmux-ssh;"     # 래퍼→서버: 패널 ssh 목적지(argv 줄단위 b64)
NEST_REQ_PRE = b"\x1bP>|pytmux-nest;"     # 원격 launcher→서버: 승격 요청(user@host b64)
NEST_ACK = b"\x1bP>|pytmux-nest-ack\x1b\\"  # 서버→원격 launcher: 접수 회신(성공보장 아님)
DCS_ST = b"\x1b\\"
# 공통 머리(빠른 부재 판정용)와 완결 NEST DCS 정규식(serverpty 스캔·model feed 제거가
# 공유). 페이로드는 b64 클래스만 허용 — 임의 출력 오인 충돌 차단 + 선형 매칭 보장.
# pyte 는 DCS 본문을 소비하지 않고 화면으로 흘리므로, model.Pane.feed 가 이 정규식으로
# 완결분을 제거하고 미완 꼬리는 다음 feed 로 미룬다(NESTED_ATTACH §4 — 화면 오염 금지).
NEST_PRE = b"\x1bP>|pytmux-"
NEST_DCS_RE = re.compile(rb"\x1bP>\|pytmux-(ssh|nest);([A-Za-z0-9+/=]{0,8192})\x1b\\")

# 래핑 대상(ssh 류). 모두 `-o SendEnv=…` 를 ssh 로 전달한다.
_WRAPPED = ("ssh", "autossh")
IS_WINDOWS = os.name == "nt"

# POSIX sh 래퍼 본문. argv0(basename)로 어떤 명령인지 알아내고, 자기 디렉터리를
# PATH 에서 제거한 뒤 진짜 바이너리에 SendEnv 표식을 끼워 exec 한다.
_WRAPPER_SH = """#!/bin/sh
# pytmux ssh 래퍼: 원격 pytmux 중첩 거부용 표식(%(marker)s)을 SendEnv 로 전파.
cmd=$(basename "$0")
d=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
# 우리 래퍼 디렉터리를 PATH 에서 빼 진짜 바이너리를 찾는다(무한 재귀 방지).
PATH=$(printf '%%s' "$PATH" | awk -v RS=: -v d="$d" \
  '$0!=d{printf "%%s%%s",(n++?":":""),$0}')
export PATH
real=$(command -v "$cmd" 2>/dev/null)
if [ -z "$real" ]; then
  echo "pytmux: $cmd 을(를) PATH 에서 찾지 못했습니다" >&2
  exit 127
fi
# 패널 ssh 목적지 in-band 기록(NESTED_ATTACH §4 NEST_DEST): provenance 토큰(머리줄,
# 서버가 패널 env 로 심은 %(tokenv)s)에 이어 argv 전체를 줄단위 b64 로 실어 DCS 로
# 바깥 서버에 알린다(목적지 파싱은 서버 파이썬 parse_dest — 래퍼는 ssh 옵션 문법을
# 모른다). argv 의 첫 칸은 프로그램 이름($cmd)이다 — 받는 쪽은 첫 칸을 건너뛰고
# 읽으므로, 빼고 보내면 인자가 한 칸씩 밀려 목적지가 틀린다(pytmux-1045).
# 토큰은 서버가 자기 것과 일치할 때만 기록을 받아들이므로(NEW-1) `cat`·
# 스크롤백 등 패널 env 를 못 읽는 위조 출력은 무시된다. stdout 파이프/리다이렉트를
# 오염하지 않게 /dev/tty 로만 쓴다 — 실패/부재 시 조용히 생략(기록이 없으면 중첩 자동
# 승격만 비활성, 거부 폴백은 그대로). 줄단위라 개행 포함 인자는 못 싣는다(병적 — 무시).
if [ -w /dev/tty ]; then
  _b64=$(printf '%%s\n' "$%(tokenv)s" "$cmd" "$@" | base64 2>/dev/null | tr -d '\r\n')
  if [ -n "$_b64" ]; then
    printf '\033P>|pytmux-ssh;%%s\033\\' "$_b64" > /dev/tty 2>/dev/null || :
  fi
fi
exec "$real" -o SendEnv=%(marker)s "$@"
"""

# (Windows `.cmd` 배치 래퍼는 pytmux-34 #8 에서 걷어냈다 — `ensure_wrapper_dir` 주석.)


def ensure_wrapper_dir(state_dir: str) -> str | None:
    """ssh 래퍼들을 담은 디렉터리를 (없으면) 만들고 경로를 반환한다.

    멱등: 이미 있으면 그대로 둔다. 생성 실패 시 None(표식 전파 없이 우아하게 동작).
    POSIX 는 `ssh`/`autossh` sh 래퍼(0o755)를 만든다. Windows 는 None(래퍼 없음 ·
    pytmux-34 #8 — 옛 `.cmd` 래퍼가 남아 있으면 지운다)."""
    wd = os.path.join(state_dir, "sshwrap")
    if IS_WINDOWS:
        # ⛔ **Windows 는 래퍼를 깔지 않는다**(pytmux-34 #8 · BatBadBut / CVE-2024-24576
        # 부류). `.cmd` 를 실행하면 cmd.exe 가 `%*` 를 **다시 토큰화**해, 호출자가 정상
        # 인용한 인자 안의 `&`·`|`·`>`·`^`·`%VAR%` 가 메타문자로 되살아난다 — PowerShell
        # 패널의 `ssh host 'ls|wc -l'` 가 **로컬에서** 파이프되고 `ssh h 'echo a&calc'`
        # 가 로컬에서 calc 를 띄웠다(패널 밖에서는 같은 스크립트가 안전해 추적도 어렵다).
        # 배치 파일로는 인자를 재해석 없이 넘길 길이 없다. 그래서 래퍼를 끄고 표식 env
        # 만 심는다 — 원격 중첩 거부의 전파만 열화한다(로컬 PYTMUX 가드는 그대로).
        # 이미 깔린 옛 래퍼는 **지운다**: 떠 있는 패널 셸의 PATH 가 이 디렉터리를
        # 아직 앞단에 두고 있어, 남겨 두면 그 패널들이 계속 재해석을 탄다.
        for name in _WRAPPED:
            try:
                os.unlink(os.path.join(wd, name + ".cmd"))
            except OSError:
                pass
        return None
    try:
        os.makedirs(wd, exist_ok=True)
        body = (_WRAPPER_SH % {"marker": NEST_MARKER,
                               "tokenv": NEST_TOKEN_ENV}).encode("utf-8")
        for name in _WRAPPED:
            path = os.path.join(wd, name)
            if _same_file(path, body):
                continue
            with open(path, "wb") as f:
                f.write(body)
            os.chmod(path, stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP
                     | stat.S_IROTH | stat.S_IXOTH)  # 0o755
        return wd
    except OSError:
        return None


# ssh(1) 에서 "다음 토큰(또는 결합)을 값으로 갖는" 단일 글자 옵션들. autossh 는
# -M <port> 가 추가로 값을 갖는다(ssh 의 -M 은 무인자 master 모드라 충돌 — basename
# 으로 구분). 목적지 추출에만 쓰므로 미지 옵션이 늘어도 최악은 "추출 실패 → 자동
# 승격 비활성"(안전한 열화)이다.
_SSH_VALUE_OPTS = frozenset("BbcDEeFIiJLlmOopQRSWw")


def parse_dest(argv: list) -> str:
    """ssh/autossh argv 에서 목적지(destination) 토큰을 추출한다(NESTED_ATTACH §4).

    규칙: 첫 **비옵션** 인자 = 목적지 — user@host·config 별칭·URI 를 **사용자가 친
    문자열 그대로**(remote_attach 가 같은 별칭/ControlMaster 레시피를 타도록). 값을
    갖는 옵션은 분리형(`-p 2222`)·결합형(`-p2222`, `-oKey=v`) 모두 건너뛰고, `--`
    뒤 첫 토큰은 무조건 목적지. 목적지 뒤(원격 명령)는 보지 않는다. 없으면 ""."""
    return parse_dest_jump(argv)[0]


def parse_dest_jump(argv: list) -> tuple:
    """`(목적지, -J 값)` — parse_dest 와 **같은 훑기**로 ProxyJump 까지 함께 뽑는다.

    §10-15 P3: 패널에서 사용자가 `ssh -J B C` 를 치면 자동승격(NESTED_ATTACH §4)이
    목적지 `C` 만 알려 주고 `-J B` 를 **조용히 떨어뜨렸다** — 그러면 우리 ssh 는 B 를
    거치지 않아 A 에서 C 로 직접 못 가는 자리에서 실패한다.

    ⚠ **`-J` 를 `via`(relay-proxy)로 번역하면 안 된다**(설계 §4.6 함정): `-J B` 는
    B 가 **TCP 만 포워드**하고 SSH 핸드셰이크는 **A↔C 종단간**이다(= 사용자가 가진
    것은 **C 의 자격증명**). `via B` 는 **B 가 C 에 로그인**한다(= B 의 자격증명).
    그래서 올바른 전파는 우리 ssh argv 에 **`-J` 를 그대로 싣는 것**이고, 링크 이름도
    1홉과 같은 `C` 다(중계 상자가 pytmux 홉이 아니므로 `B>C` 가 아니다).

    `-J` 는 분리형(`-J B`)·결합형(`-JB`)·묶음(`-4J B`) 전부 받고, 여러 번 오면
    **마지막이 이긴다**(ssh 도 나중 것을 쓴다). `-oProxyJump=B` 형태는 **안 본다** —
    `-o` 값은 종전대로 통째로 건너뛴다(자동승격이 그 형태를 놓치는 것은 종전과 동일).
    없으면 "".
    """
    if not argv:
        return "", ""
    value_opts = set(_SSH_VALUE_OPTS)
    if os.path.basename(str(argv[0] or "")).startswith("autossh"):
        value_opts.add("M")
    jump = ""
    i = 1
    while i < len(argv):
        a = str(argv[i])
        if a == "--":
            return (str(argv[i + 1]) if i + 1 < len(argv) else ""), jump
        if a.startswith("-") and len(a) > 1:
            # 묶음 플래그(-4A 등) 안에서 값 옵션을 만나면: 뒤에 글자가 남아 있으면
            # 결합값(-p2222 — 같은 토큰에서 소비), 마지막 글자면 다음 토큰이 값.
            for j, ch in enumerate(a[1:]):
                if ch in value_opts:
                    if j == len(a) - 2:
                        if ch == "J" and i + 1 < len(argv):
                            jump = str(argv[i + 1])
                        i += 1
                    elif ch == "J":
                        jump = a[j + 2:]      # 결합값(-JB / -4JB)
                    break
            i += 1
            continue
        return a, jump
    return "", jump


def report_argv(lines: list) -> list:
    """래퍼 기록(NEST_DEST · 토큰 줄 **뒤**)의 줄들을 `parse_dest_jump` 가 읽는 argv —
    첫 칸이 프로그램 이름 — 로 만든다(pytmux-1045).

    래퍼는 `ssh`/`autossh`(자기 이름)를 첫 줄로, 그 뒤에 사용자가 친 인자를 싣는다. 그런데
    **옛 래퍼는 인자만 실었다**(`"$@"`) — 그것을 그대로 `parse_dest_jump` 에 주면 첫 인자가
    프로그램 이름으로 읽혀 건너뛰어지고 `ssh myhost` 의 목적지가 사라진다(`ssh -p 22 h`
    → `22` · `ssh -J B C` → `B`). 래퍼 파일은 **패널을 새로 띄울 때만** 다시 쓰이므로
    (`ensure_wrapper_dir`), 서버만 새 판으로 갈린 뒤(세션 유지 재시작) 떠 있는 패널은 옛
    파일을 계속 부른다. 그래서 받는 쪽이 가른다: 첫 줄이 래퍼 이름이면 그대로 argv 이고,
    아니면 옛 래퍼의 기록으로 보고 `ssh` 를 앞에 세운다.

    남는 모호함: 옛 래퍼에서 사용자가 친 **첫 인자가 글자 그대로 `ssh`/`autossh`** 인 경우
    (그런 이름의 호스트)는 프로그램 이름으로 읽힌다 — 이 수정 전과 같은 결과이고(더 나빠지지
    않는다), 틀린 목적지는 승격 때 원격의 자기 이름과 대조돼 거절된다. 옛 래퍼는 `autossh`
    인지도 알릴 길이 없어 `-M <포트>` 를 값 옵션으로 못 읽는다(종전과 같다).

    Windows 의 자식 `ssh.exe` 명령줄(`serverremote._nest_tree_dest`)은 이 함수를 안 지난다 —
    OS 가 준 명령줄에는 늘 프로그램 이름이 첫 칸에 있다."""
    args = [str(s) for s in lines if s]
    if args and args[0] in _WRAPPED:
        return args
    return ["ssh"] + args


def load_or_create_token(state_dir: str) -> str:
    """ssh 래퍼 provenance 토큰(NEST_TOKEN_ENV)을 없으면 생성해 반환한다.

    같은 머신의 여러 서버·세션유지 재시작에서 일관되도록 `<state_dir>/sshwrap.tok`
    에 0600 으로 영속한다(재시작 후에도 기존 패널 셸의 토큰이 유효 → 자동 승격 유지).
    파일 IO 실패 시 빈 문자열을 돌려 우아하게 열화한다(provenance 검증 불가 → 자동
    승격만 비활성, 거부 폴백·로컬 가드는 그대로). 동시 생성 경쟁은 O_EXCL 로 한쪽만
    쓰고 진 쪽은 그 값을 읽는다. leaf 모듈이라 ipc import 없이 stdlib 만 쓴다."""
    path = os.path.join(state_dir, "sshwrap.tok")
    try:
        with open(path) as f:
            tok = f.read().strip()
        if tok:
            return tok
    except OSError:
        pass
    tok = secrets.token_hex(16)
    try:
        os.makedirs(state_dir, exist_ok=True)
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            os.write(fd, tok.encode())
        finally:
            os.close(fd)
        return tok
    except FileExistsError:
        try:                                  # 경쟁 — 먼저 만든 값을 읽어 쓴다.
            with open(path) as f:
                return f.read().strip()
        except OSError:
            return ""
    except OSError:
        return ""


def _same_file(path: str, body: bytes) -> bool:
    """파일 내용이 body 와 같으면 True(멱등 — 불필요한 재작성/chmod 방지)."""
    try:
        with open(path, "rb") as f:
            return f.read() == body
    except OSError:
        return False


def panel_env(env: dict, state_dir: str) -> dict:
    """패널 셸 env 에 중첩 표식 + ssh 래퍼 PATH 앞단을 주입한다(in-place + 반환).

    표식(LC_PYTMUX)은 원격으로, ssh 래퍼는 그 표식을 SendEnv 로 끼우는 다리 역할.
    래퍼 생성이 안 되는 환경(Windows/IO 실패)에서는 표식만 심는다(로컬 PYTMUX 가드는
    여전히 동작; 원격 전파만 빠짐)."""
    env[NEST_MARKER] = "1"
    # provenance 토큰(NEW-1): 패널에서 실행된 래퍼만 이 값을 읽어 NEST_DEST 에 실을 수
    # 있다. 원격으로는 보내지 않는다(SendEnv 대상 = NEST_MARKER 만).
    tok = load_or_create_token(state_dir)
    if tok:
        env[NEST_TOKEN_ENV] = tok
    wd = ensure_wrapper_dir(state_dir)
    if wd:
        old = env.get("PATH", os.environ.get("PATH", ""))
        env["PATH"] = wd + (os.pathsep + old if old else "")
    return env
