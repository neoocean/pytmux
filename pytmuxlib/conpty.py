"""직접 소유하는 ConPTY(의사 콘솔) 저수준 래퍼 — **raw 바이트** 입출력
(docs/internal/IMPROVEMENT_OPPORTUNITIES.md §1.1②).

pywinpty(winpty-rs)의 ConPTY 백엔드는 `read()` 가 **str 전용**이고 내부에서 ReadFile
청크(≤32768B)마다 `MultiByteToWideChar` 로 **carry 없이** 디코드해, 멀티바이트(CJK/이모지)
가 청크 경계에 걸리면 우리가 바이트를 받기 전에 이미 U+FFFD 로 영구 손상한다(실측 재현).
서버 feed 경로(`vtparse.VTTokenizer`)는 영속 incremental decoder 로 바이트 경계를
carry 하므로 **raw 바이트만 받으면 Unix PTY 와 동일하게 무손상**이다.

이 모듈은 ctypes 로 ConPTY API 를 직접 호출해 의사 콘솔을 소유하고, 입출력을 우리
파이프로 직접 읽고 쓴다(winpty-rs/pywinpty 우회). 따라서 read 가 raw bytes 를 돌려주고
(디코드 안 함), write 도 raw `WriteFile`(§1.1③ — 비-UTF-8 입력 무손상)이다. PseudoConsole
3종(Create/Resize/Close)을 **어느 호스트로 라우팅하나**는 아래 §호스트 선택 한 곳이 쥔다.

**2026-06-12: §1.1② 돌파 레시피 배선됨**(opt-in `PYTMUX_PTY_BACKEND=owned`, 라이브 검증 대기).
winpty-rs(`andfoy/winpty-rs` `pty_impl.rs`)를 detached(콘솔-less = 데몬 동일) 조건에서 충실히
복제한 probe 로, 직접 소유 ConPTY 가 **대화형 cmd.exe 출력을 완전 스트리밍**(배너+프롬프트+
`dir` 결과, U+FFFD 0)함을 실증했다. 과거 "attach 돼도 23B 핸드셰이크만 흐른다"는 단정은
오류였고, 실패 원인은 **overlapped+0버퍼 파이프 + 숨은 콘솔(AllocConsole/SetStdHandle) 누락**
이었다. 본 모듈은 그 레시피를 그대로 배선한다:

  ① **숨은 콘솔**: 콘솔-less 데몬은 `CreateProcessW`+PSEUDOCONSOLE attribute 만으로는 자식을
     attach 시키지 못한다(자식 stdout 이 부모 NUL std 핸들 상속 → `GetConsoleScreenBufferInfo`
     실패, buf=0; MS EchoCon 표준 레시피도 동일 = 문서화된 콘솔-less 한계). 프로세스당 1회
     `AllocConsole`(창은 `SW_HIDE`) + `CONOUT$`/`CONIN$` 재오픈 + `SetStdHandle`(STD_OUTPUT·
     STD_ERROR·STD_INPUT — ERROR 도 포함)을 해 두면 자식이 정상 attach(buf=100, pywinpty 와
     동일)된다. `_ensure_hidden_console()` 가 담당(idempotent, 스레드 안전).
  ② **동기 파이프, 128KB 버퍼**: overlapped 가 아니라 **동기(non-overlapped) 명명 파이프**를
     128KB 버퍼로 만든다(`_make_sync_pipe`). 명명 파이프 토폴로지는 conout 도달이 실증됨(익명
     파이프는 이 빌드에서 미도달) — 스트리밍을 막던 건 **overlapped+0버퍼**라 그 둘만 제거.
  ③ **블로킹 ReadFile**: 전용 리더 스레드가 동기 블로킹 ReadFile 로 raw 바이트를 읽는다
     (`pty_backend._OwnedConPty`). write 도 동기 블로킹 WriteFile(§1.1③ — 비-UTF-8 무손상).
     Keep reading during ClosePseudoConsole so conhost can flush its final output.
     The reader exits when conhost closes the writer end (EOF/BROKEN_PIPE).

서버 feed 경로(`vtparse.VTTokenizer`)는 영속 incremental decoder 로 바이트 경계를 carry 하므로
**raw 바이트만 받으면 Unix PTY 와 동일하게 무손상**이다(read 가 디코드 안 함 = 손상 원점 회피).
PseudoConsole 3종(Create/Resize/Close)을 어느 호스트로 보내나는 §호스트 선택이 쥔다.

**잔여 갭(라이브 검증으로 판정)**: 비대화형 raw-writer 자식(`python -c "stdout.write × N"`)은
레시피를 전부 복제해도 23B 스톨(자식은 완벽 attach 하나 conhost 가 VT diff 를 emit 안 함;
pywinpty 는 같은 자식을 스트리밍 = 양성대조). 단 패널이 실제 돌리는 cmd/pwsh/**Claude** 는
콘솔 API 로 렌더하는 대화형이라 cmd 처럼 스트리밍될 것으로 본다 → run-pytmux 드라이버로 실
Claude 패널 무손상 스트리밍 검증이 §1.1② 해결 판정의 결정타. 상세: docs/internal/HANDOFF.md §9,
메모리 `pytmux-1-1-multibyte-winpty-corruption`.

**§호스트 선택 — 기본은 «번들 OpenConsole» 이다**(2026-12-10 되돌림 · pytmux/pytmux-919 ·
사용자 결정 2026-12-10). 판정은 `conpty_dll_pref()` **한 함수**이고, 실제로 무엇이 쓰였나는
`CONPTY_DLL_SOURCE` 가 말한다. 시스템 conhost 로 가는 스위치는 **`PYTMUX_CONPTY_DLL=system`**
(별칭 `conhost`) 하나다. 번들 DLL 이 없으면(pywinpty 미설치) 시스템으로 떨어진다.
- **왜 되돌렸나**: 2026-08-22 에 시스템으로 뒤집은 까닭(아래 208 · 넓은 글자 겹침)이 지금 판의 번들에서
  재현되지 않았고(904 ① · 두 호스트 겹침 0), 번들 1.24 의 걸림돌 둘 — 시작 DA1 대기·코드페이지 잔류
  (908) · 자식의 단말 질의 무응답(919) — 을 풀었다. 남는 차이는 값이다: 시스템 conhost 는 색 출력을
  다시 써서 끝단 color 처리량이 번들보다 낮다(904 ③ · 919 실측 격리 서버 10MB×2×2판: color 번들 3.1~3.4 ·
  시스템 2.4~2.5 MB/s = 번들 약 +37% · plain 6.3~6.7 로 같다 · 에코 p50 같다).
  919 실측(격리 서버 · pty-host · 기본=번들): 콜드 첫 패널 프롬프트 0.04~0.07초 · 새 창 ~0.06초 ·
  패널 코드페이지 65001 · 패널 안 앱의 DA1·CPR·DSR 답 2.4~3.0ms(한 벌씩 · CPR 정답) · 화면 누설 0.
- ⚠ 남는 것: 번들은 WriteConsoleOutputCharacterW 로 쓴 이모지를 `��`(U+FFFD 둘)로 낸다(904 · 칸 수는
  같다). 번들은 DECXCPR(`ESC[?6n`)·DA2·`CSI 18 t` 를 답하지도 넘기지도 않는다(시스템은 스스로 답한다 ·
  919 실측). 같은 겹침 모양이 다시 보이면 `PYTMUX_CONPTY_DLL=system` 으로 가르고 이슈에 적는다.
- **2026-08-22~12-10 의 시스템 기본**(208 · 사람의 결정 2026-08-16) — 아래는 그 시기의 기록이다.
- **왜 뒤집었었나**: 제보(2026-08-10 · Windows 11)에서 패널의 Claude Code 배너가
  `조조직직 보보안안` 처럼 **폭 2 글자마다 두 번** 나왔다. pytmux 격자 안에는 그 결함이
  없다(상시 오라클 `tests/test_wide_char_no_duplication.py` 가 초록으로 그것을 잰다) —
  남은 유력한 자리가 **번들 `OpenConsole.exe` 가 자기 텍스트 버퍼를 VT 로 재방출할 때
  와이드 글자의 뒤 칸(trailing cell)을 안 건너뛰는 것**이다. 같은 번들 호스트가 이미
  «일시 U+FFFD»로 upstream WON'T-FIX 판정을 받은 전력이 있다(HANDOFF §10-C).
  ⇒ 호스트를 시스템 conhost 로 바꿔서 **제보가 사라지는지 재는 실험**이다.
- ⛔ **이것은 「고쳤다」가 아니라 「재는 중」이다.** 판정은 Windows 박스에서 실제 Claude
  패널을 띄워 그 배너를 보는 것이고, 겹침이 그대로면 자리는 격자 밖·호스트 밖이다.
- ☠ **되돌려야 할 수 있는 값이 둘 있다**(둘 다 Windows 에서만 드러난다):
  ⑴ **핸드셰이크** — 번들 OpenConsole 은 `\x1b[c`·`\x1b[?9001h`(win32-input-mode)를 먼저
     내보내 pywinpty 와 **동일**했는데(2026-06-11 실측) 시스템 conhost 출력엔 그게 없다.
  ⑵ **detached 스트리밍** — 2026-06-11 실측에서 시스템 conhost 는 콘솔-less 데몬에서
     자식 출력을 우리 파이프로 못 흘렸다(초기 페인트 1회뿐). ⚠ 그 실측은 **레시피 ①
     (숨은 콘솔, 2026-06-12)보다 앞선다** — ①이 그 조건을 없앴을 수 있지만 **안 재 봤다.**
     증상은 「패널이 안 뜨고 조용하다」이고, 그때 처방은 `PYTMUX_CONPTY_DLL=bundled` 다.
  ⇒ A/B 로 재는 길: `py scripts\\validate_conpty.py --dll system|bundled`([1][2][3]+겹침 계측).
- **pytmux-904 판정(2026-12-10 · Windows 11 26200 · 번들 OpenConsole 1.24.2605 · 시스템
  conhost 10.0.26100.8875) — 기본은 그대로 시스템이다.**
  ① 겹침은 **두 호스트 다 안 난다**: 208 의 자극(VT · WriteConsoleW · WriteConsoleOutputW
     lead/trail · WriteConsoleOutputCharacterW · 넓은 칸 덮어쓰기 · Ink 식 다시 그리기 · 스크롤 ·
     리사이즈 · node)을 코드페이지 65001·949·949→65001 로 돌려 pytmux 화면을 **호스트 자신의
     버퍼**(ReadConsoleOutputW)와 대조했다 — 겹침 0 · 행 차이 0(상시 오라클
     `tests/test_conpty_wide_char_host.py`). 번들은 WriteConsoleOutputCharacterW 로 쓴 이모지를
     `��` 로 낸다(칸 수는 같다 · 208 제보 줄 머리의 그 `��`).
  ② 그런데 **번들 1.24 는 시작할 때 호스트에게 DA1(`ESC[c`)을 묻고 답을 ~3초 기다린다** —
     pytmux 는 Windows 에서 그 질의에 답하지 않는다(`model.Pane._reply_to_child` 주석). 그동안
     `force_utf8_codepage` 의 helper 가 안 끝나 1.5초 시한에 죽어 **패널이 OEM 코드페이지로
     남고**(이 상자 437 · 한국어 상자면 949 — 그 시험도 위 파일에 있다), 콜드 첫 패널은 프롬프트가
     ~3초 늦다(풀 적중 패널은 ~70ms 로 같다). 제 시각 안에 DA1 에 답하면 배너가 곧장 온다(실측).
  ③ 값: 시스템 conhost 는 색 출력을 다시 써서 끝단 color 처리량이 번들보다 ~25% 낮다
     (같은 상자 격리 서버 1.73 vs 2.17 MB/s · plain·에코 지연은 같다 · pytmux-902).
  ⇒ 번들로 되돌리려면 ②(핸드셰이크 답 · 코드페이지)를 먼저 풀어야 한다.
- **pytmux-908(2026-12-10) — ②를 풀었다, 기본은 그대로 시스템이다**(사용자 결정: 전환은 따로 묻는다).
  번들 호스트는 **첫 콘솔 클라가 붙을 때** 깨어나 DA1 을 묻는다(만든 뒤로는 0 바이트). 그래서 첫
  클라(코드페이지 helper 또는 셸)를 붙인 직후 출력 머리를 엿보고, 질의가 보이면 그때 한 번 답한다
  (`HANDSHAKE_DA1_*` 머리 주석의 조건 셋 · `_ConPty._answer_handshake_da1`). 패널 파서의 막기
  (`model.REPLY_TO_CHILD`)는 그대로 둔다 — 거기서 또 답하면 두 번째 답이 자식의 키 입력이 된다.
  실측: 번들 helper 경로 코드페이지 437 → 65001 · 자식 첫 출력 ~3.0초 → ~0.08초 · 자식이 받은
  입력 0 바이트(상시 오라클 `tests/test_conpty_handshake_da1.py`).
- **pytmux-919(2026-12-10) — 자식의 단말 질의**: 번들 1.24 는 시스템 conhost 와 달리 자식의
  DA1·CPR·DSR(그리고 DA2·DA3·kitty `?u`·APC)을 스스로 답하지 않고 우리에게 넘긴다(시스템은
  셋을 0.1ms 에 제 버퍼로 답하고 안 넘긴다). 그래서 번들 의사콘솔은 `forwards_queries` 를
  밝히고, 패널 파서가 그 패널에서만 DA1·DSR·CPR 셋에 답한다(`model.Pane._reply_query`).
  시작 핸드셰이크 질의는 위 층이 답한 뒤 **스트림에서 걷어** 파서가 두 번 답하지 않는다.
  실측: 셋 다 한 번씩 · CPR 이 호스트 버퍼의 커서와 같다 · ~25ms(상시 오라클
  `tests/test_conpty_query_answers.py`).

설계 메모(전부 데몬과 동일한 detached 조건 실측):
- 핸들 타입을 엄격히(`c_void_p`) 지정해 64비트 핸들 절단(흔한 ctypes×x64 함정)을 막는다.
- conin 배선 주의: `_make_sync_pipe` 반환은 (우리단, conhost단). 뒤집으면 conhost 가 입력을
  못 읽어 자식(cmd)이 콘솔입력 EOF 로 즉시 종료한다(ping 처럼 stdin 안 읽는 자식은 생존).
- bInheritHandles 는 **FALSE** 여야 함(TRUE 면 자식이 부모 CONOUT$ 를 상속해 attach 를
  덮어쓰고 filetype=0). 숨은 콘솔(①)과 무관하게 자식 std 핸들은 PSEUDOCONSOLE attribute 가
  의사콘솔로 연결한다.
- ⚠️ `SetStdHandle`(①)은 데몬 프로세스 전역 std 핸들을 숨은 콘솔로 돌린다. 데몬이 stderr 로
  로깅하면 그 출력이 숨은 콘솔로 가 안 보일 수 있다(owned 는 opt-in·실험적이라 용인).
"""
from __future__ import annotations

import contextlib
import ctypes
import os
import shutil
import subprocess
import threading
import time
from ctypes import wintypes
from typing import Optional

from . import proc as _proc

# 이 모듈은 Windows 전용. import 자체는 POSIX 에서도 안전하도록(상수 정의만) 하되,
# 실제 호출 진입점에서 IS_WINDOWS 를 가정한다.
IS_WINDOWS = os.name == "nt"

STILL_ACTIVE = 259
_PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE = 0x00020016
_EXTENDED_STARTUPINFO_PRESENT = 0x00080000
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
# 패널별 Job Object(pytmux-722 close-tab). 셸을 멈춘 채로 만들어 Job 에 넣고 재개하면
# 그 뒤 셸이 띄우는 자손이 전부 같은 Job 에 든다 — 닫을 때 Job 을 끝내면 콘솔에서 떨어진
# 손자까지 한 번에 끝난다. ⛔ ppid 순회·`taskkill /T` 는 쓰지 않는다(PID 재사용 사고).
_CREATE_SUSPENDED = 0x00000004
_JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION = 1
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
# 명시적으로 Job 을 떠나겠다는 자식(CREATE_BREAKAWAY_FROM_JOB)만 놓아 준다. 이 한도가
# 없으면 그런 자식의 CreateProcess 가 ACCESS_DENIED 로 실패해 앱 실행이 깨진다.
# 조용한 이탈(SILENT_BREAKAWAY)은 허용하지 않는다 — 평범한 자손은 전부 Job 안에 남는다.
_JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x00000800

# 동기(non-overlapped) 명명 파이프 상수(§1.1② 돌파 레시피 ②). overlapped 를 빼고 128KB
# 버퍼를 준다 — overlapped+0버퍼가 detached 스트리밍을 막던 원인이었다.
_PIPE_ACCESS_INBOUND = 0x00000001
_PIPE_ACCESS_OUTBOUND = 0x00000002
_FILE_FLAG_FIRST_PIPE_INSTANCE = 0x00080000
_PIPE_TYPE_BYTE = 0x00000000
_PIPE_WAIT = 0x00000000
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_FILE_SHARE_READ = 0x00000001
_FILE_SHARE_WRITE = 0x00000002
_OPEN_EXISTING = 3
_ERROR_BROKEN_PIPE = 109
_ERROR_HANDLE_EOF = 38
_ERROR_OPERATION_ABORTED = 995
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
# 파이프 버퍼 크기(레시피 ②). winpty-rs 와 동일한 128KB.
_PIPE_BUF = 128 * 1024

# 숨은 콘솔 setup 용 상수(레시피 ①). 표준 핸들 ID 는 음수라 DWORD(unsigned)로 표기.
_STD_INPUT_HANDLE = 0xFFFFFFF6   # -10
_STD_OUTPUT_HANDLE = 0xFFFFFFF5  # -11
_STD_ERROR_HANDLE = 0xFFFFFFF4   # -12
_SW_HIDE = 0

# 명명 파이프 이름 충돌 방지용 프로세스-전역 카운터(난수/시각 의존 회피). 워밍 풀
# (아래)이 백그라운드 스레드에서 _ConPty 를 만들면 전경 spawn 과 _make_sync_pipe 가
# 동시 진입할 수 있어, seq 증가를 락으로 보호한다(미보호 시 같은 seq→같은 파이프 이름→
# CreateNamedPipeW FIRST_PIPE_INSTANCE 충돌). 종전엔 spawn 이 이벤트 루프 단일 스레드라
# 경쟁이 없었다.
_pipe_seq = 0
_pipe_seq_lock = threading.Lock()

# 숨은 콘솔(레시피 ①)은 프로세스당 1회만 셋업한다 — 여러 패널이 동시에 spawn 해도 idempotent.
_console_lock = threading.Lock()
_console_ready = False

# ── ConPTY 워밍 풀(docs/WINDOWS_STARTUP_PERF §6A) ──────────────────────────────
# 새 탭 spawn 비용(~165–190ms)의 절반은 CreatePseudoConsole 이 호스트 프로세스를 띄우는
# ~90–130ms 다(셸 attach=CreateProcessW 는 ~75ms · 그 수치는 번들 OpenConsole.exe 로 쟀다 —
# 시스템 conhost(`PYTMUX_CONPTY_DLL=system`)에서는 **안 재 봤다**). 이 호스트
# 생성은 **cwd/argv 무관**이라(셸 attach 때 cwd·argv 를 준다) 미리 만들어 둘 수 있다.
# 풀은 셸을 아직 attach 하지 않은 _ConPty(의사콘솔만 준비)를 들고 있다가, 새 패널
# 요청 시 그것을 꺼내 resize→spawn(cwd) 한다 → 새 탭 체감 ~90ms 로 절반. 적중 후
# 백그라운드 스레드가 풀을 다시 채운다. 프로덕션(run_server)에서만 켠다 — 테스트는
# 실제 의사콘솔을 백그라운드로 만들지 않게 끈 채 둔다(_prewarm_session 과 동일 패턴).
_POOL_TARGET = 1
_pool: list = []
_pool_lock = threading.Lock()
_pool_dims = (120, 30)     # 미리 만들 때 크기(채택 시 요청 크기로 resize)
_pool_enabled = False
_pool_filling = False      # 리필 스레드 중복 기동 가드


def conpty_supported() -> bool:
    """이 OS 에 ConPTY API(CreatePseudoConsole)가 있으면 True(Win10 1809+/22631 충족)."""
    if not IS_WINDOWS:
        return False
    try:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        return bool(getattr(k, "CreatePseudoConsole", None))
    except OSError:
        return False


# ── 호스트 선택(§호스트 선택 · 판정은 아래 한 함수) ────────────────────────────
# 기본값 상수는 여기 하나다. 뒤집을 일이 생기면 이 줄과 머리말 §호스트 선택만 고친다.
CONPTY_DLL_DEFAULT = "bundled"


def conpty_dll_pref(value: Optional[str] = None) -> str:
    """`PYTMUX_CONPTY_DLL` 을 «어느 ConPTY 호스트를 띄울까»로 옮기는 **유일한 판정 자리**.

    돌려주는 값은 둘 — `"bundled"`(번들 OpenConsole) · `"system"`(시스템 conhost).
    `"system"`(별칭 `"conhost"`)일 때만 시스템이고, `"bundled"`(별칭 `"openconsole"`)는
    번들이며, **그 밖의 모든 값**(미설정·빈값·오타 포함)은 기본 = 번들 OpenConsole 이다
    (pytmux-919 · 2026-12-10 되돌림).

    ⛔ **모르는 값을 「기본이 아닌 쪽」으로 읽지 않는다.** 그렇게 읽으면 오타 하나가 조용히
    호스트를 바꾸고, 사람은 「안 바꿨다」고 믿은 채 회차를 거꾸로 읽는다. 이 규칙이면 오타는
    「안 바뀌었다」로 드러난다.
    ⚠ 이 함수는 **고른 것**을 말한다 — 실제로 무엇이 쓰였는지는 `CONPTY_DLL_SOURCE`
    (Windows 에서만 선다)가 말한다. 번들을 골라도 DLL 이 없으면 system 으로 떨어진다.

    value 를 주면 환경을 안 읽고 그 값을 판정한다(시험이 쓰는 길 · POSIX 에서도 돈다)."""
    raw = os.environ.get("PYTMUX_CONPTY_DLL") if value is None else value
    v = (raw or "").strip().lower()
    if v in ("system", "conhost"):
        return "system"
    if v in ("bundled", "openconsole"):
        return "bundled"
    return CONPTY_DLL_DEFAULT


def doubled_wide_chars(sent: str, seen: str) -> list:
    """«보낸 글»에는 없던 폭 2 글자의 연속 중복이 «받은 글»에 있으면 그 글자들을 돌려준다.

    pytmux/pytmux-208 진단 전용 — 라이브 검증 하네스(`scripts/validate_conpty.py`)가
    번들/시스템 두 호스트를 A/B 로 돌릴 때 쓴다. 제보 모양이 `조직` → `조조직직` 이라
    판정은 «같은 글자가 자기 바로 뒤에 한 번 더 왔나»다.

    ⛔ **「연속 중복」만 세면 안 된다** — `쓸쓸`·`감감무소식` 처럼 **원래 두 번인 우리말**이
    걸린다. 그래서 보낸 글에 이미 그 중복이 있으면 판정에서 뺀다(그 오답이 왜 비싼지는
    `tests/test_wide_char_no_duplication.py` 머리말 ②가 적는다).
    ⚠ **0 은 「고쳤다」가 아니다** — 「이 페이로드에서는 안 겹쳤다」일 뿐이다. 제보 경로는
    Claude Code 가 콘솔 API 로 그린 화면을 호스트가 VT 로 재방출하는 자리라, 이 함수가
    보는 echo 왕복에서는 안 나올 수 있다."""
    from .cellwidth import char_cells   # 지연 import(저수준 모듈이 상위 층을 안 끈다)
    out = []
    for ch in dict.fromkeys(sent):      # 보낸 글의 글자만 · 순서 유지 · 중복 제거
        if char_cells(ch) != 2 or ch * 2 in sent:
            continue
        if ch * 2 in seen:
            out.append(ch)
    return out


def reemit_verdict(sent: str, seen: str):
    """호스트가 **다시 뱉은** 글을 «셋»으로 가른다 — 겹쳤나 · 안 겹쳤나 · **못 쟀나**.

    pytmux/pytmux-208 진단 전용. [`doubled_wide_chars`](doubled_wide_chars) 는 목록
    하나만 돌려주므로 **빈 목록이 두 가지 뜻**을 진다: 「겹치지 않았다」와 「애초에 볼
    것이 안 왔다」. 재방출을 요구하는 자극(리사이즈 등)에서는 그 둘이 갈려야 한다 —
    호스트가 아무것도 다시 안 뱉었는데 「겹침 0」이라 적으면 그것이 곧 **못 잰 것을
    초록으로 위장하는** 자리다(저장소 규율).

    ⚠ 이 갈래가 필요해진 근거는 실측이다(2026-08-23 · GHA 32578439033). 라이브
    하네스 `[4]`(echo 왕복)가 **번들·시스템 두 호스트 × 파이썬 셋 = 여섯 회차 전부**
    「겹친 글자 0개」를 냈다. 그 0 은 「고쳤다」가 아니라 **「이 자극에서는 안 났다」**이고,
    그 사실은 `[4]` 의 주석이 미리 적어 둔 그대로다. 다음 자극(재방출)에서 같은 0 을
    또 「겹침 없음」이라고만 적으면 두 번째 회차도 답을 안 준다.

    돌려주는 것: `("unmeasured" | "clean" | "doubled", 겹친 글자들)`.
    """
    from .cellwidth import char_cells   # 지연 import(`doubled_wide_chars` 와 같은 규약)
    wide = [ch for ch in dict.fromkeys(sent) if char_cells(ch) == 2]
    if not wide:
        return ("unmeasured", [])       # 보낸 글에 잴 대상이 없다
    if not any(ch in seen for ch in wide):
        return ("unmeasured", [])       # 그 글이 되돌아오지 않았다 = 재방출이 없었다
    dup = doubled_wide_chars(sent, seen)
    return ("doubled" if dup else "clean", dup)


if IS_WINDOWS:
    _HANDLE = wintypes.HANDLE
    _HPCON = wintypes.HANDLE
    _LPVOID = wintypes.LPVOID
    _SIZE_T = ctypes.c_size_t

    class _COORD(ctypes.Structure):
        _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]

    class _STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
            ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
            ("hStdInput", _HANDLE), ("hStdOutput", _HANDLE), ("hStdError", _HANDLE),
        ]

    class _STARTUPINFOEXW(ctypes.Structure):
        _fields_ = [("StartupInfo", _STARTUPINFOW), ("lpAttributeList", _LPVOID)]

    class _PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [("hProcess", _HANDLE), ("hThread", _HANDLE),
                    ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]


    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    # ── 번들 OpenConsole 경로(§1.1② 진짜 해결 · **기본** — 2026-12-10 되돌림 · pytmux-919) ──
    # 2026-08-22~12-10 에는 기본이 아니었다(머리말 §호스트 선택). 시스템 conhost 로 가는
    # 스위치는 `PYTMUX_CONPTY_DLL=system`. 아래 실측은 번들 경로가 처음 생긴 까닭이다.
    # 시스템 conhost 의 CreatePseudoConsole 은 **콘솔-less 데몬**(서버=DETACHED_PROCESS)
    # 에서 자식의 지속 출력을 우리 파이프로 스트리밍하지 못한다(초기 페인트 1회뿐 —
    # 2026-06-11 실측 · ☠ 그 회차는 숨은 콘솔 레시피 ①(2026-06-12)보다 **앞선다**).
    # 반면 pywinpty(winpty-rs)는 같은 detached 조건에서 정상인데, 그
    # 차이는 winpty-rs 가 패키지에 **동봉한 MS ConPTY 재배포본 `conpty.dll`** 을 쓰고 그
    # CreatePseudoConsole 이 옆에 있는 **번들 `OpenConsole.exe`** 를 PTY host 로 띄우기
    # 때문이다(시스템 conhost 대신). 그래서 PseudoConsole 3종(Create/Resize/Close)을 이
    # 번들 DLL 로 라우팅하면 detached 스트리밍이 살아난다. HPCON 은 그 DLL 내부 상태라
    # Create/Resize/Close 는 반드시 **같은 DLL** 로 호출해야 한다(섞으면 안 됨).
    _dll_dir_cookie = None  # os.add_dll_directory 핸들(GC 되면 경로 제거 → 살려 둔다)

    def _load_bundled_conpty_dll():
        """pywinpty 동봉 conpty.dll 로드(번들 OpenConsole.exe 를 host 로 띄움). 실패=None."""
        global _dll_dir_cookie
        try:
            import winpty  # POSIX 부재 가능 — 예외는 아래서 흡수
            pkg = os.path.dirname(winpty.__file__)
            dll = os.path.join(pkg, "conpty.dll")
            if not (os.path.exists(dll) and
                    os.path.exists(os.path.join(pkg, "OpenConsole.exe"))):
                return None
            # 동봉 의존 DLL 탐색 경로 추가(cookie 를 살려 둬야 이후 로드까지 유효).
            try:
                _dll_dir_cookie = os.add_dll_directory(pkg)
            except (OSError, AttributeError):
                pass
            return ctypes.WinDLL(dll, use_last_error=True)
        except Exception:
            return None

    # 어느 호스트를 띄울까는 `conpty_dll_pref()` **한 곳**이 정한다(기본 = 번들 OpenConsole ·
    # 시스템 conhost 스위치 = PYTMUX_CONPTY_DLL=system). ⛔ 여기서 환경변수를 다시 읽지 마라 —
    # 두 곳이 읽으면 갈린다.
    _cpc = _load_bundled_conpty_dll() if conpty_dll_pref() == "bundled" else None
    # ★ **고른 것이 아니라 «실제로 쓰는 것»** 이다 — bundled 를 골랐어도 DLL 이 없으면
    # 여기서 system 으로 떨어진다. 실험 회차를 읽는 근거는 언제나 이 값이다.
    CONPTY_DLL_SOURCE = "bundled" if _cpc is not None else "system"
    if _cpc is None:
        _cpc = _k32  # 시스템 conhost(평문 export) 경로

    # 핸들/포인터는 전부 c_void_p 로 — 미지정 시 c_int(32비트)로 절단돼 어떤 핸들도
    # 무효가 되는 ctypes×x64 함정을 차단한다.
    _k32.CreatePipe.argtypes = [ctypes.POINTER(_HANDLE), ctypes.POINTER(_HANDLE),
                                _LPVOID, wintypes.DWORD]
    _k32.CreatePipe.restype = wintypes.BOOL
    # PseudoConsole 3종 함수 핸들 — Create/Resize/Close 동일 DLL 필수(HPCON 은 그 DLL
    # 내부 상태). 번들(OOB) DLL 은 **`Conpty`-접두 export**(ConptyCreatePseudoConsole 등)가
    # 진짜 OOB 구현이다 — 평문 `CreatePseudoConsole` 은 (실측) 시스템 conhost 로 위임돼
    # detached 에서 자식 attach 가 실패한다. winpty-rs 도 ConptyCreatePseudoConsole 을 쓴다.
    # 시스템 폴백(_cpc is _k32)일 땐 평문 이름만 있으므로 평문을 쓴다.
    if CONPTY_DLL_SOURCE == "bundled":
        _create_pc = _cpc.ConptyCreatePseudoConsole
        _resize_pc = _cpc.ConptyResizePseudoConsole
        _close_pc = _cpc.ConptyClosePseudoConsole
    else:
        _create_pc = _cpc.CreatePseudoConsole
        _resize_pc = _cpc.ResizePseudoConsole
        _close_pc = _cpc.ClosePseudoConsole
    _create_pc.argtypes = [_COORD, _HANDLE, _HANDLE, wintypes.DWORD,
                           ctypes.POINTER(_HPCON)]
    _create_pc.restype = ctypes.c_long  # HRESULT
    _resize_pc.argtypes = [_HPCON, _COORD]
    _resize_pc.restype = ctypes.c_long
    _close_pc.argtypes = [_HPCON]
    _close_pc.restype = None
    _k32.InitializeProcThreadAttributeList.argtypes = [
        _LPVOID, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(_SIZE_T)]
    _k32.InitializeProcThreadAttributeList.restype = wintypes.BOOL
    _k32.UpdateProcThreadAttribute.argtypes = [
        _LPVOID, wintypes.DWORD, ctypes.c_void_p, _LPVOID, _SIZE_T,
        _LPVOID, ctypes.POINTER(_SIZE_T)]
    _k32.UpdateProcThreadAttribute.restype = wintypes.BOOL
    _k32.DeleteProcThreadAttributeList.argtypes = [_LPVOID]
    _k32.DeleteProcThreadAttributeList.restype = None
    _k32.CreateProcessW.argtypes = [
        wintypes.LPCWSTR, wintypes.LPWSTR, _LPVOID, _LPVOID, wintypes.BOOL,
        wintypes.DWORD, _LPVOID, wintypes.LPCWSTR,
        ctypes.POINTER(_STARTUPINFOEXW), ctypes.POINTER(_PROCESS_INFORMATION)]
    _k32.CreateProcessW.restype = wintypes.BOOL
    _k32.ReadFile.argtypes = [_HANDLE, _LPVOID, wintypes.DWORD,
                              ctypes.POINTER(wintypes.DWORD), _LPVOID]
    _k32.ReadFile.restype = wintypes.BOOL
    # 시작 핸드셰이크(DA1) 엿보기 — 블로킹 ReadFile 전에 «지금 읽을 것이 있나»만 묻는다(pytmux-908).
    _k32.PeekNamedPipe.argtypes = [_HANDLE, _LPVOID, wintypes.DWORD,
                                   ctypes.POINTER(wintypes.DWORD),
                                   ctypes.POINTER(wintypes.DWORD),
                                   ctypes.POINTER(wintypes.DWORD)]
    _k32.PeekNamedPipe.restype = wintypes.BOOL
    _k32.WriteFile.argtypes = [_HANDLE, _LPVOID, wintypes.DWORD,
                               ctypes.POINTER(wintypes.DWORD), _LPVOID]
    _k32.WriteFile.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [_HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL
    # overlapped 명명 파이프 I/O API.
    _k32.CreateNamedPipeW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, _LPVOID]
    _k32.CreateNamedPipeW.restype = _HANDLE
    _k32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, _LPVOID,
        wintypes.DWORD, wintypes.DWORD, _HANDLE]
    _k32.CreateFileW.restype = _HANDLE
    # 숨은 콘솔 setup(레시피 ①) — AllocConsole/CONOUT$·CONIN$ 재오픈/SetStdHandle.
    _k32.AllocConsole.argtypes = []
    _k32.AllocConsole.restype = wintypes.BOOL
    _k32.GetConsoleWindow.argtypes = []
    _k32.GetConsoleWindow.restype = _HANDLE
    _k32.GetStdHandle.argtypes = [wintypes.DWORD]
    _k32.GetStdHandle.restype = _HANDLE
    _k32.SetStdHandle.argtypes = [wintypes.DWORD, _HANDLE]
    _k32.SetStdHandle.restype = wintypes.BOOL
    try:
        _user32 = ctypes.WinDLL("user32", use_last_error=True)
        _user32.ShowWindow.argtypes = [_HANDLE, ctypes.c_int]
        _user32.ShowWindow.restype = wintypes.BOOL
    except OSError:
        _user32 = None
    _k32.WaitForSingleObject.argtypes = [_HANDLE, wintypes.DWORD]
    _k32.WaitForSingleObject.restype = wintypes.DWORD
    _k32.GetExitCodeProcess.argtypes = [_HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _k32.GetExitCodeProcess.restype = wintypes.BOOL
    # 시스템 기본 코드페이지 조회(force_utf8_codepage 의 생략 판정용).
    _k32.GetOEMCP.argtypes = []
    _k32.GetOEMCP.restype = wintypes.UINT
    _k32.TerminateProcess.argtypes = [_HANDLE, wintypes.UINT]
    _k32.TerminateProcess.restype = wintypes.BOOL
    # 패널별 Job Object(pytmux-722).
    _k32.CreateJobObjectW.argtypes = [_LPVOID, wintypes.LPCWSTR]
    _k32.CreateJobObjectW.restype = _HANDLE
    _k32.AssignProcessToJobObject.argtypes = [_HANDLE, _HANDLE]
    _k32.AssignProcessToJobObject.restype = wintypes.BOOL
    _k32.TerminateJobObject.argtypes = [_HANDLE, wintypes.UINT]
    _k32.TerminateJobObject.restype = wintypes.BOOL
    _k32.SetInformationJobObject.argtypes = [_HANDLE, ctypes.c_int, _LPVOID, wintypes.DWORD]
    _k32.SetInformationJobObject.restype = wintypes.BOOL
    _k32.QueryInformationJobObject.argtypes = [
        _HANDLE, ctypes.c_int, _LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    _k32.QueryInformationJobObject.restype = wintypes.BOOL
    _k32.ResumeThread.argtypes = [_HANDLE]
    _k32.ResumeThread.restype = wintypes.DWORD

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", _SIZE_T),
                    ("MaximumWorkingSetSize", _SIZE_T),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
                    ("IoInfo", _IO_COUNTERS),
                    ("ProcessMemoryLimit", _SIZE_T),
                    ("JobMemoryLimit", _SIZE_T),
                    ("PeakProcessMemoryUsed", _SIZE_T),
                    ("PeakJobMemoryUsed", _SIZE_T)]

    class _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
        _fields_ = [("TotalUserTime", ctypes.c_int64),
                    ("TotalKernelTime", ctypes.c_int64),
                    ("ThisPeriodTotalUserTime", ctypes.c_int64),
                    ("ThisPeriodTotalKernelTime", ctypes.c_int64),
                    ("TotalPageFaultCount", wintypes.DWORD),
                    ("TotalProcesses", wintypes.DWORD),
                    ("ActiveProcesses", wintypes.DWORD),
                    ("TotalTerminatedProcesses", wintypes.DWORD)]


def _new_pane_job():
    """패널 하나의 Job 을 만든다(명시적 breakaway 만 허용). 실패하면 빈 핸들 —
    부르는 쪽은 Job 없이 종전처럼 띄운다(close-tab 은 셸만 끝내는 쪽으로 떨어진다)."""
    job = _k32.CreateJobObjectW(None, None)
    if not job:
        return _HANDLE()
    info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_BREAKAWAY_OK
    _k32.SetInformationJobObject(
        job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info),
        ctypes.sizeof(info))
    return _HANDLE(job)


def job_active_processes(job) -> Optional[int]:
    """Job 안에 살아 있는 프로세스 수. 못 물으면 None."""
    if not job:
        return None
    acct = _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION()
    if not _k32.QueryInformationJobObject(
            job, _JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION, ctypes.byref(acct),
            ctypes.sizeof(acct), None):
        return None
    return int(acct.ActiveProcesses)


def _build_env_block(env: Optional[dict]) -> Optional[ctypes.Array]:
    """CreateProcessW lpEnvironment 용 UTF-16 "K=V\\0...\\0\\0" 블록(None=상속)."""
    if env is None:
        return None
    parts = []
    for k, v in env.items():
        if k is None:
            continue
        parts.append("%s=%s" % (k, v))
    block = "\0".join(parts) + "\0\0"
    return ctypes.create_unicode_buffer(block, len(block))


def _ensure_hidden_console() -> None:
    """프로세스에 숨은 콘솔을 1회 셋업한다(§1.1② 돌파 레시피 ①).

    콘솔-less 데몬(서버=DETACHED_PROCESS)은 `CreateProcessW`+PSEUDOCONSOLE attribute 만으로는
    자식을 의사콘솔에 attach 시키지 못한다(자식 stdout 이 부모 NUL std 핸들 상속 →
    `GetConsoleScreenBufferInfo` 실패). `AllocConsole`(창은 SW_HIDE)로 콘솔을 붙이고
    `CONOUT$`/`CONIN$` 를 재오픈해 STD_OUTPUT·STD_ERROR·STD_INPUT 표준 핸들로 걸어 두면 자식이
    정상 attach(buf=100, pywinpty 와 동일)한다 — 이 셋업이 핵심 발견(2026-06-12).

    idempotent·스레드 안전(여러 패널 동시 spawn 안전). 이미 콘솔이 있으면 AllocConsole 은
    건너뛰고 표준 핸들만 (재)연결한다. 전부 best-effort — 실패해도 spawn 은 시도한다."""
    global _console_ready
    if _console_ready or not IS_WINDOWS:
        return
    with _console_lock:
        if _console_ready:
            return
        try:
            # 콘솔이 아직 없으면 새로 할당하고 창을 숨긴다(데몬은 GetConsoleWindow()=0).
            if not _k32.GetConsoleWindow():
                if _k32.AllocConsole() and _user32 is not None:
                    hwnd = _k32.GetConsoleWindow()
                    if hwnd:
                        try:
                            _user32.ShowWindow(_HANDLE(hwnd), _SW_HIDE)
                        except OSError:
                            pass
            # CONOUT$/CONIN$ 를 재오픈해 표준 핸들로 건다(레시피상 ERROR 도 OUT 과 동일 핸들).
            share = _FILE_SHARE_READ | _FILE_SHARE_WRITE
            access = _GENERIC_READ | _GENERIC_WRITE
            h_out = _k32.CreateFileW("CONOUT$", access, share, None,
                                     _OPEN_EXISTING, 0, None)
            if h_out and h_out != _INVALID_HANDLE_VALUE:
                _k32.SetStdHandle(_STD_OUTPUT_HANDLE, _HANDLE(h_out))
                _k32.SetStdHandle(_STD_ERROR_HANDLE, _HANDLE(h_out))
            h_in = _k32.CreateFileW("CONIN$", access, share, None,
                                    _OPEN_EXISTING, 0, None)
            if h_in and h_in != _INVALID_HANDLE_VALUE:
                _k32.SetStdHandle(_STD_INPUT_HANDLE, _HANDLE(h_in))
        except OSError:
            pass
        _console_ready = True


# ── 의사콘솔 코드페이지 UTF-8 강제(한글 Windows 패널 mojibake 수정, 2026-07-09) ──
_CP_UTF8 = 65001

# ── 호스트 시작 핸드셰이크(DA1)에 «물었을 때 · 기다리는 동안 · 한 번만» 답한다(pytmux-908) ──
# 번들 OpenConsole 1.24 는 **첫 콘솔 클라가 붙을 때** 깨어나 `ESC[1t ESC[c` 를 내고 DA1 답을
# ~3초 기다린다 — 그동안 그 클라(코드페이지 helper · 셸)를 안 섬긴다. 그 질의는 **자식의
# 질의가 아니라 호스트의 것**이라 답하는 자리는 패널 파서(`model.Pane._reply_to_child` —
# Windows 에서는 막혀 있다)가 아니라 첫 클라를 붙인 바로 이 층이다.
# ⛔ 답하는 조건 셋(전부 2026-12-10 실측으로 정했다 · pytmux-908 코멘트):
#   ① **호스트가 실제로 물었다** — 출력 머리에서 그 질의를 봤을 때만. 안 묻는 호스트에게
#      먼저 답을 밀어 넣으면 그 바이트가 입력 버퍼에 남아 셸에게 타이핑으로 갈 수 있다.
#   ② **호스트가 그 답을 기다리는 동안 · 의사콘솔마다 한 번** — 첫 클라를 붙인 직후 엿보기
#      한 번으로 끝낸다. 늦은 답·두 번째 답은 셸에게 키 입력으로 간다: 시스템 conhost 에 셸이
#      붙은 뒤 같은 답을 쓰면 VT 입력 모드 자식이 `ESC[?6c` 를 그대로 받았다(실측) — 2026-07-27
#      `^[[?6c` 에코 사고(그때 패널 파서가 늦게 답했다)와 같은 모양이다.
#   ③ **번들 호스트일 때만** — 시스템 conhost 는 묻지 않으므로(출력 머리가 `ESC[?9001h`)
#      엿보는 비용도 치르지 않는다.
# ★ 그리고 답한 질의는 **스트림에서 걷는다**(pytmux-919) — 번들 패널은 파서가 자식의 질의에 답하므로
#   (`forwards_queries`) 남겨 두면 파서가 두 번째로 답하고 그것이 셸의 키 입력이 된다(실측).
# 답 글은 패널이 앱에게 하는 답(`Pane.DA1_PLAIN` = VT102)과 같다 — 호스트에게 다른 정체를
# 말하지 않는다. 시한 안에 질의가 안 보이면 답하지 않는다(= 종전 동작: 호스트가 ~3초 뒤 스스로 간다).
HANDSHAKE_DA1_QUERIES = (b"\x1b[c", b"\x1b[0c")
HANDSHAKE_DA1_REPLY = b"\x1b[?6c"
HANDSHAKE_DA1_WAIT_S = 1.0
# 이것이 보이면 호스트가 질의 없이 핸드셰이크를 지나간 것이다(번들 1.24 는 질의 **뒤에** 낸다).
_HANDSHAKE_PAST = b"\x1b[?9001h"
# 늦은 핸드셰이크 질의를 걷는 창의 상한(바이트 · 919). 핸드셰이크는 23바이트다.
_HS_STRIP_MAX = 4096


def _find_handshake_query(buf: bytes):
    """buf 에서 가장 앞의 핸드셰이크 DA1 질의 (시작, 끝) — 없으면 None(pytmux-919)."""
    best = None
    for q in HANDSHAKE_DA1_QUERIES:
        i = buf.find(q)
        if i >= 0 and (best is None or i < best[0]):
            best = (i, i + len(q))
    return best


def _pc_attach_spawn(hpc, cmdline: str):
    """cmdline 을 주어진 의사콘솔(hpc)에 attach 해 띄운다(코드페이지 helper 등 저수준
    공용 — _ConPty.spawn 의 attribute-list 레시피 축약판: cwd/env 상속, 스레드 핸들
    즉시 닫음). 성공 시 (hProcess, pid), 실패 시 OSError."""
    sz = _SIZE_T(0)
    _k32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(sz))
    attrbuf = (ctypes.c_byte * sz.value)()
    if not _k32.InitializeProcThreadAttributeList(attrbuf, 1, 0, ctypes.byref(sz)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not _k32.UpdateProcThreadAttribute(
                attrbuf, 0, _PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE,
                hpc, ctypes.sizeof(_HPCON), None, None):
            raise ctypes.WinError(ctypes.get_last_error())
        si = _STARTUPINFOEXW()
        si.StartupInfo.cb = ctypes.sizeof(_STARTUPINFOEXW)
        si.lpAttributeList = ctypes.cast(attrbuf, _LPVOID)
        pi = _PROCESS_INFORMATION()
        cmdbuf = ctypes.create_unicode_buffer(cmdline)
        ok = _k32.CreateProcessW(
            None, cmdbuf, None, None, False,
            _EXTENDED_STARTUPINFO_PRESENT | _CREATE_UNICODE_ENVIRONMENT,
            None, None, ctypes.byref(si), ctypes.byref(pi))
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        _k32.DeleteProcThreadAttributeList(attrbuf)
    if pi.hThread:
        _k32.CloseHandle(pi.hThread)
    return pi.hProcess, int(pi.dwProcessId)


def force_utf8_codepage(hpc, timeout_ms: int = 1500, on_attached=None) -> bool:
    """의사콘솔 콘솔 객체의 입·출력 코드페이지를 UTF-8(65001)로 맞춘다(best-effort).

    한국어 등 비-UTF-8 OEM 코드페이지(cp949·932…) 시스템에서 새 conhost 콘솔은 OEM CP
    로 시작하고, byte-API(WriteFile/WriteConsoleA)로 UTF-8 을 쓰는 현대 CLI(Claude Code
    등)의 출력을 그 CP 로 오해석한다 — 한글이 한자 섞인 mojibake 가 되고, 멀티바이트
    lead 바이트가 뒤따르는 ESC 를 trail 로 삼켜 CSI 가 문자 그대로 노출돼 화면 전체가
    깨진다(docs/internal/LESSONS_2026-06-12.md §2 실측 메커니즘, 실박스 보고 2026-07-09).
    ConPTY 파이프단(콘솔버퍼→VT)은 무조건 UTF-8 이지만 앱→콘솔버퍼 단이 콘솔 CP 를
    따르므로, 콘솔 CP 를 65001 로 맞추면 양단이 일치한다(수동 `chcp 65001` 자동화).

    콘솔 CP 는 attach 된 프로세스만 바꿀 수 있어 같은 의사콘솔에
    `cmd /d /c chcp 65001>nul` 을 잠깐 attach 해 설정한다(chcp 는 입력·출력 CP 를 함께
    바꾼다; /d=AutoRun 생략, >nul 은 cmd 내부 리다이렉트라 패널에 아무것도 안 찍힌다).

    ⚠️ 반드시 셸 spawn **전**(패널에 어떤 출력도 생기기 전)에 부른다 — DBCS OEM CP
    (cp949·932)에서 65001 로의 전환은 conhost 가 셀 폭을 재계산하며 **화면을 통째로
    지운다**(CJK Windows 에서 `chcp` 가 화면을 클리어하는 그 동작). 셸이 배너/프롬프트를
    먼저 그린 뒤 chcp 가 실행되면 그 클리어가 프롬프트를 지워 "새 탭이 Enter 전까지
    빈 화면"이 된다(실박스 보고 2026-07-10; GHA=437 SBCS 라 클리어 없음 → CI 재현 불가).
    helper 가 첫/유일 클라이언트로 종료돼 콘솔 클라이언트가 0 이 되어도 번들
    OpenConsole 은 내려가지 않음을 GHA 라이브 프로브로 확인(2026-07-10 — 애초에
    _watch_exit 가 존재하는 이유와 동일 메커니즘: 자식이 죽어도 conhost 는 산다).
    타임아웃(콜드스타트 등)이면 helper 를 **강제 종료**한다 — 살려 두면 셸 출력 이후
    지각 chcp 가 실행돼 위 클리어 버그가 재발한다(순서 불변식 유지가 CP 설정 실패보다
    우선; 실패해도 표시 품질 문제일 뿐 spawn 자체와 무관).

    시스템 기본이 이미 UTF-8(GetOEMCP==65001, 'Beta: UTF-8' 설정)이면 새 콘솔도
    UTF-8 이라 생략하고, PYTMUX_KEEP_CODEPAGE(비어있지 않은 값)로 강제를 끌 수 있다
    (레거시 cp949 출력 앱 전용 탈출구). helper 정상 종료 여부 반환.

    on_attached: helper 를 붙인 **직후**(기다리기 전에) 부르는 것 — 번들 OpenConsole 은 첫
    클라가 붙을 때 깨어나 DA1 답을 기다리므로, 거기 답하지 않으면 helper 가 시한까지 못 끝나고
    패널이 OEM 코드페이지로 남는다(pytmux-908 · `_ConPty._answer_handshake_da1`). 그 시간도
    timeout_ms 안에서 센다."""
    if (os.environ.get("PYTMUX_KEEP_CODEPAGE") or "").strip():
        return False
    try:
        if int(_k32.GetOEMCP()) == _CP_UTF8:
            return True
    except OSError:
        pass
    comspec = os.environ.get("COMSPEC") or "cmd.exe"
    try:
        t0 = time.monotonic()
        hproc, _pid = _pc_attach_spawn(
            hpc, subprocess.list2cmdline([comspec, "/d", "/c"])
            + f" chcp {_CP_UTF8}>nul")
        try:
            if on_attached is not None:
                try:
                    on_attached()
                except OSError:
                    pass
            left = max(0, timeout_ms - int((time.monotonic() - t0) * 1000))
            ok = _k32.WaitForSingleObject(hproc, left) == 0
            if not ok:
                # 지각 chcp 차단(위 순서 불변식) — helper 를 강제 종료한다.
                try:
                    _k32.TerminateProcess(hproc, 1)
                except OSError:
                    pass
            return ok
        finally:
            _k32.CloseHandle(hproc)
    except OSError:
        return False


def _make_sync_pipe(inbound: bool):
    """동기(non-overlapped) 명명 파이프 한 쌍(§1.1② 돌파 레시피 ②). 128KB 버퍼.

    overlapped+0버퍼 명명 파이프는 콘솔-less 데몬에서 ConPTY(번들 OpenConsole) 출력이 우리
    read 단에 스트리밍되지 않았다(2026-06-12 실측: 초기 핸드셰이크 뒤 정지). overlapped 를
    빼고 128KB 버퍼를 주면 대화형 cmd 가 완전 스트리밍된다(=레시피 ②). 명명 파이프 토폴로지
    자체는 conout 도달이 실증돼 유지한다(익명 CreatePipe 는 이 빌드에서 read 단 미도달).

    inbound=True  → conout: 우리(서버)가 *읽고* conhost 가 쓴다(PIPE_ACCESS_INBOUND).
    inbound=False → conin : 우리(서버)가 *쓰고* conhost 가 읽는다(PIPE_ACCESS_OUTBOUND).

    반환: (our_end, conhost_end). conhost_end 는 CreatePseudoConsole 에 넘긴 뒤 닫는다.
    같은 프로세스에서 CreateFile 로 상대단을 곧장 열어 연결하므로 ConnectNamedPipe 불필요."""
    global _pipe_seq
    with _pipe_seq_lock:        # 워밍 풀 백그라운드 생성과 전경 spawn 의 seq 경쟁 차단
        _pipe_seq += 1
        seq = _pipe_seq
    name = r"\\.\pipe\pytmux-conpty-%d-%d-%d" % (
        os.getpid(), seq, 1 if inbound else 0)
    access = _PIPE_ACCESS_INBOUND if inbound else _PIPE_ACCESS_OUTBOUND
    # 서버단(우리): 동기(블로킹), 단일 인스턴스, 128KB 입출력 버퍼.
    srv = _k32.CreateNamedPipeW(
        name, access | _FILE_FLAG_FIRST_PIPE_INSTANCE,
        _PIPE_TYPE_BYTE | _PIPE_WAIT, 1, _PIPE_BUF, _PIPE_BUF, 0, None)
    if not srv or srv == _INVALID_HANDLE_VALUE:
        raise ctypes.WinError(ctypes.get_last_error())
    # conhost단(상대): 우리가 읽으면 conhost 는 GENERIC_WRITE, 반대면 GENERIC_READ.
    cli_access = _GENERIC_WRITE if inbound else _GENERIC_READ
    cli = _k32.CreateFileW(name, cli_access, 0, None, _OPEN_EXISTING, 0, None)
    if not cli or cli == _INVALID_HANDLE_VALUE:
        err = ctypes.get_last_error()
        _k32.CloseHandle(_HANDLE(srv))
        raise ctypes.WinError(err)
    return _HANDLE(srv), _HANDLE(cli)


def enable_pool() -> None:
    """워밍 풀을 켜고 한 칸 미리 채운다(프로덕션 데몬 run_server 에서만 호출).

    Windows·owned-ConPTY 환경에서만 의미가 있다(다른 OS/백엔드는 풀을 안 쓴다).
    켠 직후 백그라운드 리필을 시작해, 콜드 스타트 첫 패널(prewarm) 이후 사용자의
    **첫 새 탭**이 풀 적중하도록 미리 준비한다."""
    global _pool_enabled
    # owned-ConPTY 가 실제 쓰일 때만 의미가 있다: 비-Windows, ConPTY 미지원, 또는
    # PYTMUX_PTY_BACKEND 로 pywinpty 강제 시엔 풀(owned 의사콘솔)이 안 쓰이므로 끈다.
    if not IS_WINDOWS or not conpty_supported():
        return
    if (os.environ.get("PYTMUX_PTY_BACKEND") or "").strip().lower() in (
            "pywinpty", "winpty"):
        return
    _pool_enabled = True
    _pool_refill_async()


def _pool_take():
    """풀에서 미리 만든 _ConPty 를 하나 꺼낸다(없으면 None). 꺼낸 뒤 호출부가 비동기
    리필을 트리거한다. 풀이 꺼져 있으면 항상 None(전경 생성 폴백)."""
    if not _pool_enabled:
        return None
    with _pool_lock:
        return _pool.pop() if _pool else None


def _pool_fill():
    """풀을 _POOL_TARGET 까지 채운다(백그라운드 스레드 본문). 의사콘솔 생성(~90ms)은
    ctypes 호출이 GIL 을 풀어 이벤트 루프를 막지 않는다. 생성 실패/풀 초과는 조용히
    정리한다(best-effort — 실패해도 전경 spawn 이 새로 만든다)."""
    global _pool_filling
    try:
        while True:
            with _pool_lock:
                if len(_pool) >= _POOL_TARGET:
                    return
            try:
                cp = _ConPty(*_pool_dims)
            except Exception:
                return
            try:
                # 콘솔 CP UTF-8 강제를 풀 채움 시점(백그라운드)에 미리 끝낸다 —
                # 셸 attach 전이라 chcp 의 DBCS 화면 클리어가 무해하고, spawn
                # 임계경로에서 helper 대기(~수십 ms, 콜드 수백 ms)가 사라진다.
                cp.ensure_utf8_codepage()
            except Exception:
                pass   # best-effort — 실패해도 풀 객체는 유효(spawn 이 재시도 안 함)
            with _pool_lock:
                if len(_pool) >= _POOL_TARGET:
                    spare = cp           # 레이스로 초과 → 락 밖에서 닫는다
                else:
                    _pool.append(cp)
                    spare = None
            if spare is not None:
                try:
                    spare.close()
                except OSError:
                    pass
                return
    finally:
        with _pool_lock:
            _pool_filling = False


def _pool_refill_async() -> None:
    """풀 리필 스레드를 (필요하면) 띄운다. 중복 기동은 _pool_filling 가드로 막는다."""
    global _pool_filling
    if not _pool_enabled:
        return
    with _pool_lock:
        if _pool_filling or len(_pool) >= _POOL_TARGET:
            return
        _pool_filling = True
    threading.Thread(target=_pool_fill, name="conpty-pool-fill",
                     daemon=True).start()


def _pool_drain() -> None:
    """풀에 남은 미사용 의사콘솔을 모두 닫는다(서버 종료 정리 — 고아 OpenConsole 방지)."""
    global _pool_enabled
    _pool_enabled = False
    with _pool_lock:
        items, _pool[:] = list(_pool), []
    for cp in items:
        try:
            cp.close()
        except OSError:
            pass


class _ConPty:
    """ctypes 로 직접 소유하는 ConPTY. raw 바이트 read/write(overlapped 명명 파이프).

    수명: __init__(파이프+의사콘솔) → spawn(자식) → read()/write()/resize() →
    close(ClosePseudoConsole→자식 트리 hangup→핸들 해제).
    """

    # 클래스 기본값 — `__init__` 을 안 거친 대역(시험)도 read() 가 돈다(pytmux-908).
    _head = b""
    handshake_da1 = None
    _handshake_pending = False
    # 시한 안에 못 본 핸드셰이크 질의를 첫 read 들에서 걷어 낼 차례인가(919 · `_strip_handshake`).
    _hs_strip = False
    _hs_seen = 0
    # 블로킹 ReadFile 이 지금 걸려 있나(919 · `_answer_handshake_da1` 의 교착 가드).
    _read_busy = False
    # 이 호스트가 **자식의** 단말 질의(DA1·DSR·CPR)를 스스로 답하지 않고 우리에게 넘기나(919).
    # 번들 OpenConsole 1.24 만 그렇다(시스템 conhost 는 제 버퍼로 답한다 · 2026-12-10 실측).
    # 패널 파서가 이 값으로 답을 연다(`model.Pane._host_forwards_queries`).
    forwards_queries = False

    def __init__(self, cols: int, rows: int):
        if not IS_WINDOWS:
            raise NotImplementedError("ConPTY 는 Windows 전용")
        # 레시피 ①: 콘솔-less 데몬에 숨은 콘솔을 1회 붙여 자식 attach 를 성립시킨다.
        _ensure_hidden_console()
        self.pid = -1
        self._hpc = _HPCON()
        self._proc = _HANDLE()      # 자식 프로세스 핸들(wait/terminate)
        self._job = _HANDLE()       # 패널 Job(셸과 그 자손 전부 · pytmux-722)
        self._read = _HANDLE()      # 우리가 읽는 쪽(conhost 출력) — 동기 블로킹
        self._write = _HANDLE()     # 우리가 쓰는 쪽(conhost 입력) — 동기 블로킹
        self._closed = False
        self._resize_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._proc_lock = threading.Lock()
        self._wait_lock = threading.Lock()
        self._exit: Optional[int] = None
        self._utf8_forced = False   # 콘솔 CP UTF-8 강제 1회 게이트(ensure_utf8_codepage)
        self._attrbuf = None        # 자식 spawn 후까지 유지(GC 방지)
        self._cmdbuf = None
        self._envbuf = None

        # conout(우리가 읽음) / conin(우리가 씀) 동기 명명 파이프. conhost 측 핸들은
        # CreatePseudoConsole 이 내부 복제하므로 직후 닫는다. _make_sync_pipe 반환은
        # (우리단, conhost단) 순서다 — conout 은 우리가 읽고 conin 은 우리가 쓰므로,
        # 우리단을 self._read/_write 로, conhost단을 CreatePseudoConsole 의 hOutput/hInput
        # 으로 넘긴다(이 순서를 뒤집으면 conhost 가 입력을 못 읽어 자식이 콘솔입력 EOF 로
        # 즉시 종료한다).
        h_read_out, h_pty_out = _make_sync_pipe(inbound=True)
        try:
            h_write_in, h_pty_in = _make_sync_pipe(inbound=False)
        except OSError:
            _k32.CloseHandle(h_read_out); _k32.CloseHandle(h_pty_out)
            raise
        hr = _create_pc(
            _COORD(max(1, cols), max(1, rows)), h_pty_in, h_pty_out, 0,
            ctypes.byref(self._hpc))
        # 의사콘솔이 복제한 conhost 측 핸들은 즉시 닫는다(우리 read/write 단만 보존).
        _k32.CloseHandle(h_pty_in); _k32.CloseHandle(h_pty_out)
        if hr != 0:
            _k32.CloseHandle(h_write_in); _k32.CloseHandle(h_read_out)
            raise OSError("CreatePseudoConsole failed: hr=0x%08x" % (hr & 0xFFFFFFFF))
        self._read = h_read_out
        self._write = h_write_in
        self._cols = max(1, cols)
        self._rows = max(1, rows)
        # 핸드셰이크를 엿보느라 먼저 읽은 출력 머리 — 첫 read() 가 그대로 돌려준다(바이트 무손실).
        self._head = b""
        # 핸드셰이크 판정(시험·진단이 읽는다): None=안 엿봤다(시스템 호스트) ·
        # "answered"=물어서 답했다 · "not_asked"=질의 없이 지나갔다 · "timeout"=시한 안에 질의가 없었다.
        self.handshake_da1 = None
        # 번들 호스트는 **첫 콘솔 클라가 붙을 때** 깨어나 질의를 낸다(실측: 만든 뒤 0.5초 동안
        # 출력 0 바이트 → helper attach 5ms 뒤 23바이트). 그래서 엿보기는 여기가 아니라 첫 클라를
        # 붙인 직후(코드페이지 helper 또는 셸) 한 번 한다 — `_answer_handshake_da1`.
        self._handshake_pending = CONPTY_DLL_SOURCE == "bundled"
        self.forwards_queries = CONPTY_DLL_SOURCE == "bundled"

    def _answer_handshake_da1(self, wait_s: float = HANDSHAKE_DA1_WAIT_S) -> None:
        """호스트의 시작 DA1 질의에 답한다 — 조건 셋은 `HANDSHAKE_DA1_*` 머리 주석(pytmux-908).

        **첫 콘솔 클라를 붙인 직후 한 번만** 부른다(그 뒤로는 아무것도 안 한다). 출력 파이프를
        `PeekNamedPipe` 로 엿보며 머리를 읽고(블로킹 ReadFile 은 읽을 것이 있을 때만 부른다),
        질의가 보이면 입력 파이프에 답을 한 번 쓴다. 이때 호스트는 그 답을 기다리느라 클라를
        아직 안 섬기고 있으므로 답은 핸드셰이크로 소비되고 클라에게 가지 않는다(실측 · 번들
        1.24). 읽은 바이트는 `_head` 에 모아 첫 `read()` 가 돌려준다 — 패널 파서는 종전과 같은
        바이트를 받되 **답한 질의는 걷어 낸다**(pytmux-919): 번들 패널에서는 파서가 자식의
        질의에 답하므로(`model.Pane._reply_query`), 남겨 두면 그 질의에 두 번째로 답하고 그 답이
        자식의 키 입력이 된다(2026-12-10 실측 — 자식이 `ESC[?6c` 를 받았다). 시한 안에 질의를
        못 봤으면(`timeout`) 늦게 오는 그것도 첫 read 들에서 걷는다(`_strip_handshake` · 답은 안
        한다 — 호스트가 언제 그만 기다릴지 모르므로 늦은 답은 셸의 타이핑이 될 수 있다)."""
        if not self._handshake_pending:
            return
        self._handshake_pending = False
        if self._read_busy:
            # ⛔ 다른 스레드의 블로킹 ReadFile 이 이미 출력 파이프에 걸려 있다 — 동기 핸들의 I/O 는
            # 직렬화되므로 여기서 엿보면 그 ReadFile 이 끝날 때까지(= 호스트가 답을 기다리는 동안은
            # 영영) 멈춘다(2026-12-10 실측 · spawn 전에 리더를 띄운 시험이 1분 45초 시한에 걸렸다).
            # 답하지 않고(= 908 전 동작 · 호스트가 ~3초 뒤 스스로 간다) 그 질의만 걷는다.
            # 제품 경로(`pty_backend._OwnedConPty` · pty-host · 풀)는 리더를 spawn **뒤에** 띄운다.
            self.handshake_da1 = "reader_busy"
            self._hs_strip = True
            return
        deadline = time.monotonic() + max(0.0, wait_s)
        head = b""
        verdict = "timeout"
        avail = wintypes.DWORD(0)
        while True:
            avail.value = 0
            if not _k32.PeekNamedPipe(self._read, None, 0, None, ctypes.byref(avail), None):
                break                       # 호스트가 벌써 닫혔다 — 답할 상대가 없다
            if avail.value:
                n = wintypes.DWORD(0)
                buf = (ctypes.c_byte * avail.value)()
                if not _k32.ReadFile(self._read, buf, avail.value, ctypes.byref(n), None):
                    break
                head += ctypes.string_at(buf, n.value)
                hit = _find_handshake_query(head)
                if hit is not None:
                    self.write(HANDSHAKE_DA1_REPLY)
                    verdict = "answered"
                    # 답한 질의는 호스트의 것이다 — 파서에 올리지 않는다(919 · 이중 답 막기).
                    head = head[:hit[0]] + head[hit[1]:]
                    break
                if _HANDSHAKE_PAST in head:
                    verdict = "not_asked"
                    break
                continue
            if time.monotonic() >= deadline:
                break
            time.sleep(0.002)
        self._head = head
        self.handshake_da1 = verdict
        # 못 본 채 시한이 지났으면 그 질의가 늦게 올 수 있다 — 첫 read 들이 걷는다(919).
        self._hs_strip = verdict == "timeout"

    def ensure_utf8_codepage(self) -> None:
        """콘솔 코드페이지 UTF-8 강제를 이 의사콘솔에 **1회만** 시도한다(성패 무관
        재시도 없음). 반드시 셸 attach **전**에 완료돼야 한다 — DBCS(cp949 등) 콘솔의
        chcp 65001 은 화면 클리어를 동반해, 셸 프롬프트가 그려진 뒤 실행되면 새 탭이
        Enter 전까지 빈 화면이 된다(force_utf8_codepage 참조). 워밍 풀은 채움 시점에
        미리 불러 spawn 임계경로에서 helper 비용을 치우고, 풀 미적중/풀 꺼짐(pty-host
        등)은 spawn 첫 단계에서 부른다."""
        if self._utf8_forced:
            return
        self._utf8_forced = True
        # helper 가 이 의사콘솔의 첫 클라다 — 붙인 직후 번들 호스트의 핸드셰이크에 답한다(908).
        force_utf8_codepage(self._hpc, on_attached=self._answer_handshake_da1)

    def spawn(self, argv, cwd: Optional[str] = None, env: Optional[dict] = None) -> int:
        """argv 를 의사 콘솔에 attach 해 띄운다. 자식 pid 반환."""
        # 콘솔 CP UTF-8 강제(비-UTF-8 OEM 시스템의 한글 mojibake 수정)는 반드시 셸
        # attach **전** — DBCS→65001 chcp 의 화면 클리어가 셸 프롬프트를 지우지 않게
        # (2026-07-10 새 탭 빈 화면 회귀 수정; 순서 근거는 force_utf8_codepage docstring).
        self.ensure_utf8_codepage()
        appname = shutil.which(argv[0]) or argv[0]
        # 실행 파일 경로를 따옴표로 감싸고 나머지 인자를 표준 규칙으로 직렬화.
        if len(argv) > 1:
            # cmd.exe + 사용자 명령은 날것으로(pytmux-1077 · `proc.win_cmdline`) — 그 밖은 종전 그대로.
            cmdline = _proc.win_cmdline([appname] + list(argv[1:]))
        else:
            cmdline = subprocess.list2cmdline([appname])

        # PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE 속성 리스트 구성.
        sz = _SIZE_T(0)
        _k32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(sz))
        attrbuf = (ctypes.c_byte * sz.value)()
        if not _k32.InitializeProcThreadAttributeList(attrbuf, 1, 0, ctypes.byref(sz)):
            raise ctypes.WinError(ctypes.get_last_error())
        if not _k32.UpdateProcThreadAttribute(
                attrbuf, 0, _PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE,
                self._hpc, ctypes.sizeof(_HPCON), None, None):
            err = ctypes.get_last_error()
            _k32.DeleteProcThreadAttributeList(attrbuf)
            raise ctypes.WinError(err)

        si = _STARTUPINFOEXW()
        si.StartupInfo.cb = ctypes.sizeof(_STARTUPINFOEXW)
        si.lpAttributeList = ctypes.cast(attrbuf, _LPVOID)
        pi = _PROCESS_INFORMATION()
        cmdbuf = ctypes.create_unicode_buffer(cmdline)
        envbuf = _build_env_block(env)
        flags = (_EXTENDED_STARTUPINFO_PRESENT | _CREATE_UNICODE_ENVIRONMENT
                 | _CREATE_SUSPENDED)
        # bInheritHandles=FALSE: 자식 std 핸들은 의사콘솔 attribute 가 의사콘솔로 연결한다.
        # TRUE 로 하면 자식이 부모의 std 핸들(데몬의 CONOUT$ 등)을 상속해 attach 를 덮어써
        # filetype=0 깨진 핸들이 된다(실측). MS EchoCon 표준 레시피도 FALSE.
        ok = _k32.CreateProcessW(
            None, cmdbuf, None, None, False, flags,
            ctypes.cast(envbuf, _LPVOID) if envbuf is not None else None,
            cwd, ctypes.byref(si), ctypes.byref(pi))
        err = ctypes.get_last_error()
        _k32.DeleteProcThreadAttributeList(attrbuf)
        if not ok:
            raise ctypes.WinError(err)
        # 멈춘 채로 만든 셸을 패널 Job 에 넣고 재개한다(pytmux-722) — 첫 명령을 실행하기
        # 전에 들어가므로 셸이 띄우는 자손은 전부 이 Job 에 든다. Job 을 못 만들거나 못
        # 넣으면(중첩 Job 을 막는 옛 OS 등) Job 없이 띄운다. ⛔ 어떤 경우에도 재개는 한다.
        resumed = 0
        try:
            job = _new_pane_job()
            if job and not _k32.AssignProcessToJobObject(job, pi.hProcess):
                _k32.CloseHandle(job)
                job = _HANDLE()
            self._job = job
        finally:
            if pi.hThread:
                resumed = _k32.ResumeThread(pi.hThread)
                _k32.CloseHandle(pi.hThread)
        if resumed == 0xFFFFFFFF:
            # 재개 실패 = 셸이 영영 안 뜬다. 멎은 패널을 내보내지 않고 거둔 뒤 실패로 올린다.
            err = ctypes.get_last_error()
            _k32.TerminateProcess(pi.hProcess, 1)
            _k32.CloseHandle(pi.hProcess)
            if self._job:
                _k32.CloseHandle(self._job)
                self._job = _HANDLE()
            raise ctypes.WinError(err)
        # 스레드 핸들은 위에서 닫았다. 프로세스 핸들은 wait/terminate 용으로 보존.
        self._proc = _HANDLE(pi.hProcess)
        self.pid = int(pi.dwProcessId)
        # 코드페이지 helper 가 안 돌았으면(PYTMUX_KEEP_CODEPAGE · OEM 이 이미 65001) 셸이 첫
        # 클라다 — 재개한 지금 번들 호스트가 깨어나 묻는다. 이미 답했으면 아무것도 안 한다(908).
        self._answer_handshake_da1()
        # GC 로 버퍼가 사라지지 않게 인스턴스에 잡아 둔다(필요 끝나면 spawn 반환 후 무방).
        self._attrbuf = attrbuf
        self._cmdbuf = cmdbuf
        self._envbuf = envbuf
        # conhost 킥: winpty-rs/Windows Terminal 처럼 attach 직후 초기 resize 를 한 번
        # 보낸다(화면 페인트·diff 펌프를 깨운다). 돌파 레시피로 대화형 cmd 는 킥 없이도
        # 스트리밍되지만, 킥은 무해하고 호스트 정착을 돕는다. 같은 크기 resize 는 무시될
        # 수 있어 1행 줄였다가 본래 크기로 토글해 변경을 만든다.
        try:
            _resize_pc(self._hpc,
                       _COORD(self._cols, max(1, self._rows - 1)))
            _resize_pc(self._hpc, _COORD(self._cols, self._rows))
        except OSError:
            pass
        return self.pid

    def read(self, maxlen: int = 65536) -> bytes:
        """동기 블로킹 read(§1.1② 돌파 레시피 ③). 자식/콘솔이 닫히면 b"" (EOF).
        raw 바이트(디코드 안 함) — 멀티바이트 경계 손상 원점을 회피한다.

        동기 명명 파이프라 ReadFile 가 데이터가 올 때까지 블록한다(전용 리더 스레드에서).
        ClosePseudoConsole closes the writer end. Reads remain enabled during
        the hangup so the console can flush its final output."""
        head = self._head
        if head:
            # 시작 핸드셰이크를 엿보며 먼저 읽어 둔 머리(pytmux-908) — 리더는 스레드 하나다.
            self._head = b""
            return self._strip_handshake(head) if self._hs_strip else head
        if not self._read:
            return b""
        buf = (ctypes.c_byte * maxlen)()
        n = wintypes.DWORD(0)
        self._read_busy = True
        try:
            ok = _k32.ReadFile(self._read, buf, maxlen, ctypes.byref(n), None)
        finally:
            self._read_busy = False
        if not ok or n.value == 0:
            return b""          # BROKEN_PIPE/HANDLE_EOF/ABORTED/0바이트 → EOF·종료
        # c_byte 는 부호 있음(128~255 가 음수 int) → bytes(buf[:n]) 는 ValueError.
        # string_at 으로 raw 바이트를 그대로 복사한다(멀티바이트 무손상의 핵심).
        data = ctypes.string_at(buf, n.value)
        return self._strip_handshake(data) if self._hs_strip else data

    def _strip_handshake(self, data: bytes) -> bytes:
        """시한 안에 못 본 호스트 핸드셰이크 질의를 걷어 낸다(pytmux-919 · `_hs_strip` 일 때만).

        번들 1.24 는 핸드셰이크를 `ESC[1t ESC[c ESC[?1004h ESC[?9001h` 로 내고, 클라(셸)의
        출력은 그 **뒤에만** 온다(답을 받거나 그만 기다린 뒤에 섬긴다). 그래서 `ESC[?9001h`
        앞의 DA1 질의는 전부 호스트의 것이다 — 걷어 내고, 그것이 보이면(또는 질의 없이
        지나가면) 걷기를 끝낸다. 답은 하지 않는다(`_answer_handshake_da1` 끝 주석).
        ⚠ 질의가 두 read 에 갈려 오면 못 걷는다 — 호스트는 핸드셰이크를 한 번에 쓴다(23바이트 ·
        908 실측). 걷기는 `_HS_STRIP_MAX` 바이트를 지나면 무조건 끝난다."""
        past = data.find(_HANDSHAKE_PAST)
        seen = self._hs_seen = self._hs_seen + len(data)
        if past >= 0 or seen >= _HS_STRIP_MAX:
            self._hs_strip = False
        cut = past if past >= 0 else len(data)
        pre = data[:cut]
        hit = _find_handshake_query(pre)
        if hit is not None:
            self._hs_strip = False          # 호스트는 한 번만 묻는다
            return data[:hit[0]] + data[hit[1]:]
        return data

    def write(self, data: bytes) -> int:
        """동기 블로킹 write(§1.1③ — 디코드/재인코드 없음). 쓴 바이트 수 반환.

        128KB 파이프 버퍼라 일반 키스트로크·중소 paste 는 블로킹 없이 들어간다. 버퍼를
        넘는 대량 paste 버스트는 conhost 가 드레인할 때까지 블록할 수 있다(opt-in 한계)."""
        with self._write_lock:
            if self._closed or not self._write or not data:
                return 0
            n = wintypes.DWORD(0)
            cbuf = (ctypes.c_byte * len(data)).from_buffer_copy(data)
            ok = _k32.WriteFile(self._write, cbuf, len(data), ctypes.byref(n), None)
            if not ok:
                return 0
            return int(n.value)

    def resize(self, cols: int, rows: int) -> bool:
        """ResizePseudoConsole 이 성공했으면 True(HRESULT >= 0) — 탭 전환 증거(710)가
        «원복이 실제로 적용됐나»를 이것으로 판정한다."""
        with self._resize_lock:
            if self._closed or not self._hpc:
                return False
            self._cols = max(1, cols)
            self._rows = max(1, rows)   # spawn() 의 resize 킥이 최신 크기를 쓰도록 보존
            return _resize_pc(self._hpc, _COORD(self._cols, self._rows)) >= 0

    def is_alive(self) -> bool:
        with self._proc_lock:
            if not self._proc:
                return False
            code = wintypes.DWORD(0)
            if not _k32.GetExitCodeProcess(self._proc, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE

    def exit_code(self) -> Optional[int]:
        """종료됐으면 종료코드, 살아있으면 None."""
        with self._proc_lock:
            if self._exit is not None:
                return self._exit
            if not self._proc:
                return None
            code = wintypes.DWORD(0)
            if not _k32.GetExitCodeProcess(self._proc, ctypes.byref(code)):
                return None
            if code.value == STILL_ACTIVE:
                return None
            self._exit = int(code.value)
            return self._exit

    def wait(self, timeout_ms: int = 5000) -> Optional[int]:
        with self._wait_lock:
            if self._proc:
                _k32.WaitForSingleObject(self._proc, timeout_ms)
            return self.exit_code()

    def terminate(self) -> None:
        """자식 프로세스를 즉시 종료(TerminateProcess). 손주는 close() 의 콘솔
        hangup 이 정리한다."""
        with self._proc_lock:
            if self._proc:
                try:
                    _k32.TerminateProcess(self._proc, 1)
                except OSError:
                    pass

    def has_job(self) -> bool:
        return bool(self._job)

    def tree_capable(self) -> bool:
        """close-tab 이 자손까지 끝낼 수 있나(pytmux-727) — 패널 Job 이 있을 때만."""
        return self.has_job()

    def kill_tree(self, timeout: float = 2.0) -> bool:
        """셸과 그 자손 전부를 끝낸다(pytmux-722 close-tab). 패널 Job 이 비면 True.

        Job 이 없으면(만들기 실패) 셸 하나만 TerminateProcess 하고 False — 자손이
        남았을 수 있다는 뜻이다. 블로킹 대기가 있으니 서버 루프에서 부르지 않는다."""
        with self._proc_lock:
            job = self._job
            if not job:
                if self._proc:
                    with contextlib.suppress(OSError):
                        _k32.TerminateProcess(self._proc, 1)
                return False
            if not _k32.TerminateJobObject(job, 1):
                # Job 을 못 끝냈다 — 셸만이라도 끝내고 «자손이 남았을 수 있다» 로 답한다.
                if self._proc:
                    with contextlib.suppress(OSError):
                        _k32.TerminateProcess(self._proc, 1)
                return False
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            with self._proc_lock:
                # 핸들이 그새 닫혔거나 못 물으면 «확인 못 함» = None — 0 으로 접지 않는다.
                active = job_active_processes(self._job) if self._job else None
            if active == 0:
                return True
            if active is None:
                return False
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.02)

    def close(self) -> None:
        self.close_with_reader()

    def release_job(self) -> None:
        """`close_with_reader(keep_job=True)` 가 남겨 둔 패널 Job 핸들을 닫는다(pytmux-727).
        Job 에 KILL_ON_JOB_CLOSE 가 없으니 닫아도 아무것도 안 죽는다 — 핸들만 놓는다."""
        with self._proc_lock:
            job = getattr(self, "_job", None)
            if job:
                with contextlib.suppress(OSError):
                    _k32.CloseHandle(job)
                self._job = _HANDLE()

    def close_with_reader(self, join_io=None, keep_job: bool = False) -> None:
        """Hang up while the reader drains, then release the pipe and process handles.

        keep_job=True(pytmux-727 갈래 2): 셸이 **스스로** 끝난 해체는 패널 Job 핸들만 남긴다 —
        서버가 아직 그 종료를 못 본 채 보낸 close-tab 이 뒤늦게 와도 `kill_tree()` 가 그 Job
        으로 분리된 손자까지 끝낼 수 있게. 놓는 것은 부른 쪽의 `release_job()` 몫이다."""
        with self._resize_lock:
            if self._closed:
                return
            self._closed = True
        if join_io is None:
            # Pooled consoles and failed spawns may never get an attached reader.
            def drain():
                while self.read():
                    pass

            reader = threading.Thread(target=drain, name="conpty-drain", daemon=True)
            reader.start()
            join_io = reader.join
        try:
            try:
                if self._hpc:
                    _close_pc(self._hpc)
            except OSError:
                pass
            finally:
                self._hpc = _HPCON()
        finally:
            join_io()
            with self._write_lock, self._wait_lock:
                try:
                    self.exit_code()
                finally:
                    with self._proc_lock:
                        for attr in (("_write", "_read", "_proc") if keep_job
                                     else ("_write", "_read", "_proc", "_job")):
                            # `_job` 은 722 에서 생겼다 — __init__ 을 안 거친 대역에는 없다.
                            handle = getattr(self, attr, None)
                            if handle:
                                try:
                                    _k32.CloseHandle(handle)
                                except OSError:
                                    pass
                                setattr(self, attr, _HANDLE())
