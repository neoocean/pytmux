# `build/` — 배포용 선빌드 이진

`p4 add` 로 depot 이 추적하고, **공개 git 미러에도 함께 올린다**(2026-08-01 p4 69022 —
루트 `.gitignore` 의 `/client/build/*` 앵커를 풀었다. 종전 근거였던 "공개 배포는 GitHub
릴리스 자산으로"(트리 통합 계획 §5.3)는 그 릴리스 경로가 구현된 적이 없어 **이진을 받을
길이 depot 뿐**이었다).

## 지금 들어 있는 것

| 파일 | 무엇 | 굽는 러너 |
|---|---|---|
| `pytmux-gui-macos-arm64.app` | macOS(Apple Silicon) GUI 릴리스 빌드 · `.app` 번들(ad-hoc 서명 · 안에 Mach-O arm64) | `macos-latest` |
| `pytmux-gui-windows-x64.exe` | Windows(x86_64-pc-windows-msvc) GUI 릴리스 빌드 · PE32+ | `windows-latest` |
| `pytmux-server-macos-arm64` | macOS(Apple Silicon) **Rust 서버** 릴리스 빌드 · 맨 Mach-O arm64(링커의 ad-hoc 서명) | `macos-latest` |
| `pytmux-server-windows-x64.exe` | Windows **Rust 서버** 릴리스 빌드 · PE32+ | `windows-latest` |
| `conpty/conpty.dll` · `conpty/OpenConsole.exe` | Windows Rust 서버의 **번들 ConPTY**(Microsoft Terminal · MIT · 남의 바이트) | 굽지 않는다 — `bundle_conpty.py` 가 해시로 고정 |
| `THIRD-PARTY-NOTICES.md` | **이진들이 지고 있는 서드파티 저작권 고지** | 둘 다(같은 바이트) |

Rust 서버 쪽 전부(쓰는 법 · 런처가 고르는 규칙 · 격리 · ConPTY 의 출처)는 아래 §Rust 서버.

★ **고지가 이진 옆에 있는 이유**(pytmux-193): MIT·BSD·ISC·Zlib·Apache-2.0 은 소스뿐
아니라 **이진 재배포에도** 저작권 고지 재현을 요구한다 — 여기서 이진만 받아 간 사람
손에 그 글이 닿아야 한다. 정본은 `client/THIRD-PARTY-NOTICES.md` 한 벌이고 이 파일은
`build_release.{sh,ps1}` 이 이진과 **같은 순간에** 놓는 사본이다(러너 셋이 각자 복사해도
같은 바이트다 — 생성기가 배포 트리플 전부의 합집합을 담아 상자와 무관하게 같은 파일을
낸다). ⛔ **손으로 고치지 않는다** — 고치는 자리는 `client/scripts/third_party_notices.py`
이고, 낡았는지는 커밋 게이트 `check_licenses.sh` 가 잰다.
⚠ 이 사본이 옆의 이진보다 **새 의존 목록**을 담고 있을 수 있다 — 둘이 같은 순간에
갱신되는 것은 릴리스 빌드 때이고, 그 사이에 `Cargo.lock` 이 움직이면 고지가 먼저 따라
간다. 모자란 쪽으로는 안 어긋난다: 굽는 자리가 `--covers` 로 「이 이진의 크레이트가
전부 고지 안에 있나」를 재고, 아니면 이진을 여기 안 넣는다.

⛔ **무엇이 지금 들어 있는지는 이 문서가 아니라 명령이 답한다**:

```sh
ls -la client/build/          # 파일·크기·날짜
```

수를 글자로 적어 두면 낡는다 — 실제로 낡았다. 2026-08-01 에 *"지금 실물은 macOS 것
하나뿐이다"* 라고 적어 뒀는데(그때는 참이었다: Linux 것은 없었고 Windows 것은 손으로
구워 실 경로를 품고 있어 지웠다), 그 사이 셋이 다 채워졌고 문장만 남았다 — 배포 축에서
가장 먼저 읽히는 문단이 **1년 중 가장 틀리기 쉬운 자리**였다(검수 2026-08-09 B-6 ·
그때 실측: macOS 7.6MB(08-01) · Linux 29MB(08-01) · Windows 16.9MB(08-09 CL 71347)).

위 표는 "CI 가 채울 자리"의 정의이기도 하다 — 이진 넷(두 OS × GUI·서버)이 다 안 오면 publish 잡이 실패한다.

⛔ **리눅스 선빌드는 없다**(2026-12-04 · pytmux-738 · 사용자 결정). 종전에는 `pytmux-gui-linux-x64`
(Linux x86_64 · ELF · `ubuntu-latest`)도 여기 있었지만 10-16 판에 멈춘 채 낡아 갔고, 사용자가
리눅스 배포를 접었다. 리눅스에서는 **소스로 빌드한다** — `client/scripts/build_release.sh` 가 그
상자에서 `pytmux-gui-linux-x64`(aarch64 면 `pytmux-gui-linux-arm64`)라는 이름으로 굽는다. 그 이름은
배포 표에 없는 **소스 빌드 이름**이다. 컴파일과 시험은 `rust.yml` 의 ubuntu 갈래가 계속 잰다.

이름에 **플랫폼·아키텍처를 적는다.** 종전 스냅샷은 `pytmux-client-tui.exe` 하나뿐이라
확장자로 갈렸지만, macOS 와 Linux 이진은 둘 다 확장자가 없어 이름이 겹친다.

## Rust 서버 `pytmux-server` (pytmux-1044)

`client/crates/server` 가 내는 서버 이진이다 — 파이썬 서버(`pytmux.py server`)와 **같은 소켓 프로토콜**로
같은 클라(Textual · GUI · CLI)를 받는다. ★ **런처의 기본값은 여전히 파이썬 서버다.** 이 이진은 고른 사람에게만 뜬다.
★ **예외 하나 — Windows GUI 가 서버를 띄울 때는 내장 Rust 서버가 기본이다**(pytmux-1080~1082 · 아래
「Windows GUI 의 내장 Rust 서버」). 런처(`pytmux.py`)와 macOS GUI 의 선택은 그대로다.

### 런처가 어느 서버를 띄우나 — 선택 규칙

런처(`pytmux` · `pytmux start-server` · GUI 가 부르는 `start-server`)가 서버를 **새로 띄울 때** 이 차례로 정한다.

1. `PYTMUX_SERVER_BIN=<이진 경로>` 가 서 있으면 그 이진이다(설정을 읽지 않는다).
2. 설정 파일에 `set server-impl rust` 가 있으면 Rust 서버 `pytmux-server` 다. 이진은
   ① `$PYTMUX_SERVER_DIR`(GUI 가 제 실행 파일의 폴더를 싣는다) → ② 런처 옆(`pytmux.py` 의 폴더) →
   ③ 그 옆의 `client/build/` → ④ `PATH` 의 차례로, 각 폴더에서 `pytmux-server` 와
   `pytmux-server-<플랫폼>`(Windows 는 `.exe`) 두 이름으로 찾는다. `client/target/` 의 개발 빌드는 보지 않는다.
3. 그 밖(줄이 없거나 `set server-impl python`)은 **파이썬 서버**다.

⛔ 2 에서 이진을 못 찾으면 **실패한다 — 파이썬 서버로 대신 띄우지 않는다.** 찾아본 자리와 처방
(`PYTMUX_SERVER_BIN` 으로 경로를 주거나 `set server-impl python` 으로 되돌린다)을 사유로 내고 rc 1 로 끝난다.
모르는 값(`set server-impl rsut`)도 같은 실패다. 조용히 떨어지면 어느 구현이 도는지 모른 채 쓰게 된다.

- `server-impl` 은 **런처만 읽는 줄**이다. 서버가 뜨기 전에 정해져야 해서 설정 표에 없고 `:set` 으로 못 바꾼다.
  파일은 클라가 읽는 것과 같은 것이다(`$PYTMUX_CONFIG` → `<PYTMUX_HOME>/config` → `~/.config/pytmux/config` → `~/.pytmux.conf`).
- **이미 도는 서버에는 영향이 없다.** `restart-server`(세션 유지 재시작)는 도는 구현을 그대로 다시 띄운다.
  구현을 바꾸려면 `kill-server` 뒤 새로 띄우거나 `restart-cold` 를 쓴다(둘 다 런처를 다시 지난다).
- 개발 빌드(`client/target/…/pytmux-server`)를 쓰려면 `PYTMUX_SERVER_BIN` 으로 경로를 직접 준다 — 낡은 빌드가
  조용히 뜨지 않게 일부러 후보에서 뺐다.
- 구현은 `pytmuxlib/launcher.py`(`server_impl` · `resolve_server_bin`)와 `pytmuxlib/proc.py`(`find_server_bin` ·
  `server_argv`), 재는 것은 `tests/test_server_impl.py` · `tests/test_proc.py` 다.

직접 띄우는 모양은 런처가 부르는 것과 같다: `pytmux-server --socket <엔드포인트> server`(전경으로 돈다).

### ⛔ 격리 — Rust 서버도 파이썬 서버와 같은 규칙이다

정본은 루트 `CLAUDE.md` 의 「프로세스 이름으로 일괄 kill 금지」 절이고, 서버 구현이 바뀌어도 한 글자도 달라지지 않는다.

- 실험으로 띄울 때는 **`PYTMUX_HOME=<스크래치>` 와 `PYTMUX_CONFIG=<실제로 만든 빈 파일>` 을 둘 다** 세운다.
  상태·소켓·토큰은 `PYTMUX_HOME` 아래로 가고, **어느 서버를 띄울지는 설정 파일이 정한다** — `PYTMUX_CONFIG` 를
  안 세우면 런처가 이 상자의 진짜 설정(`set server-impl …`)을 읽는다. `PYTMUX_CLAUDE_USAGE_API=0` 도 함께.
- 이름을 따로 주려면 `--socket <이름>`(Windows 는 `tcp:<이름>@127.0.0.1:0` · Unix 는 스크래치 안의 소켓 경로).
- 내릴 때는 그 홈에서 `python3 pytmux.py [--socket …] kill-server --yes`. Rust 서버도 이 명령에 답하고 제 pty-host 까지 거둔다.
- 정리됐는지는 **그 홈의 상태 파일**로 본다(`<홈>/state/` 에 `*.port`·`*.sock`·`*.server.pid`·`*.ptyhost.pid` 가 없다).
  전역 프로세스 목록으로 확인하지 않는다.
- ⛔ **`pytmux-server*` 와 `OpenConsole.exe` 도 이름으로 죽이지 않는다.** 사용자의 라이브 서버가 Rust 서버일 수 있고
  (`set server-impl rust`), `OpenConsole.exe` 는 Windows Terminal 도 쓰는 이름이다. 남으면 **pid 로만**.

### 굽는 법

`build_release.{sh,ps1}` 이 GUI 와 **함께** 굽는다. 무엇을 구울지는 `PYTMUX_RELEASE` 로 고른다 —
`all`(기본 · 둘 다) · `gui` · `server`. 모르는 값은 멈춘다.

```sh
PYTMUX_RELEASE=server sh client/scripts/build_release.sh --locked     # macOS · Linux
```
```powershell
$env:PYTMUX_RELEASE = 'server'; client\scripts\build_release.ps1 --locked   # Windows — 뒤에 2>&1 을 붙이지 않는다
```

`server` 만 구우면 내장 런타임 굽기와 GUI 빌드를 건너뛴다(네트워크가 필요 없고 1~2분이면 끝난다). 서버 이진도
GUI 와 같은 remap · 같은 `check_mirror.py --scan` · 같은 `--covers` 를 지난 것만 여기 놓인다.
⚠ Windows 에서 `2>&1` 을 붙이면 PowerShell 5.1 이 cargo 의 stderr 줄을 종료 오류로 만들어 굽기가 중간에 죽는다.

### 맥에서 서버를 `.app` 번들에 넣지 않은 까닭

서버는 맥에서도 **맨 이진** `pytmux-server-macos-arm64` 로 번들 옆에 놓는다. 번들 안의 파일은 서명
(`_CodeSignature/CodeResources`)이 바이트로 봉인해서, 서버만 다시 구워도 번들을 다시 서명해야 하고 그러면
**GUI 이진의 서명 바이트까지 바뀐다** — 서버 한 줄 고칠 때마다 25MB 짜리 GUI 이진이 새 blob 으로 쌓이고,
GUI 쪽 변경과 서버 쪽 변경이 같은 이진에서 부딪친다. 맨 이진은 터미널에서 직접 띄우는 물건이라 Finder 문제
(번들을 만든 까닭 — 아래 §macOS `.app` 번들)도 없다. Mach-O arm64 라 링커가 붙인 ad-hoc 서명이 있고
(`codesign -dv` → `adhoc,linker-signed`), p4/git 으로 받은 것에는 격리 표시가 없어 바로 돈다.
⚠ 그래서 **웹에서 받는 `.app.zip` 에는 Rust 서버가 없다.** 번들만 받은 사람이 `set server-impl rust` 를 쓰면
위 규칙대로 «못 찾았다» 로 멈춘다(파이썬 내장 런타임은 그대로 뜬다 — 그 줄을 지우면 된다). 번들에 싣는 것은
GUI 를 다시 구울 때 함께 넣는 방식으로 따로 정한다(런처는 `$PYTMUX_SERVER_DIR` = GUI 실행 파일의 폴더를 이미 본다).

### Windows 의 번들 ConPTY — 어디서 오나

Windows 의 Rust 서버는 `conpty.dll` + `OpenConsole.exe` 가 있어야 제 동작·성능이 난다. 시스템 conhost 로 띄우면
에코가 15.7 ms · 처리량이 5 MB/s 로 떨어지고, 대체 화면 진입(`?1049h`)을 삼키며 중첩 승격 신호(DCS)를 넘기지 않는다.
서버는 그 두 파일을 `PYTMUX_CONPTY_DIR` → 이진 옆 → **이진 옆의 `conpty/`** 차례로 찾는다
(`crates/pty/src/win/host.rs` · 못 찾으면 시스템 conhost). 그래서 `pytmux-server-windows-x64.exe` 옆에 `conpty/` 가 함께 나간다 —
**서버 이진을 다른 데로 옮길 때는 `conpty/` 폴더도 같이 옮긴다.**

- **출처**: pywinpty 휠이 싣고 오는 Microsoft Terminal 의 ConPTY 재배포본(MIT · 두 파일 다 Microsoft 의 Authenticode 서명).
  지금 판은 **Windows Terminal 1.24.2605.12001**(pywinpty 3.0.5 win_amd64 휠의 것)이다. 내장 런타임 덩어리가 품은 것
  (pywinpty 3.0.3 의 것)과는 판이 다르다 — 그쪽은 파이썬 서버가, 이쪽은 Rust 서버가 쓴다.
- **고정**: `client/scripts/bundle_conpty.py` 가 두 파일의 SHA-256 을 품고 있다. 이미 맞게 놓여 있으면 그대로 두고,
  아니면 `--from <폴더>` 또는 그 파이썬에 깔린 pywinpty 에서 가져오되 **해시가 다르면 싣지 않고 멈춘다**. 내려받지 않는다.
  `build_release.ps1` 이 서버 이진을 놓기 **전에** 부르고, CI 의 publish 잡은 `--check` 로 다시 잰다.
- **판을 올릴 때**: pywinpty 를 그 판으로 깔고 → `bundle_conpty.py` 의 `PINNED`·`VERSION` 을 고치고 → 다시 돌리고 →
  Rust 서버의 ConPTY 시험을 다시 돌린다 — `PYTMUX_TEST_CONPTY_DIR` 와 `PYTMUX_CONPTY_DIR` 를 `client\build\conpty` 로 세우고
  `cargo test -p pty -p server`.
  ⚠ **합본 게이트(`scripts/check_all.py`)는 이 값을 세우지 않는다** — Rust 스위트는 시스템 conhost 로 돌고, 번들 ConPTY 가
  있어야 하는 시험(`pty/tests/conpty_live.rs` · `server/tests/core_remote.rs` 일부 · `core_features.rs` 일부)은 «못 잰다» 로
  건너뛴다. 배포 구성을 재려면 손으로 세워 돌린다.
- **고지**: 라이선스 글은 `client/runtime/licenses/microsoft-terminal-LICENSE.txt`, 신고는 `third_party_notices.py` 의
  `BUNDLED`(`ships`)다. `--check` 는 이 디렉터리에 **신고 안 된 남의 파일**이 놓이면 운다(우리 선빌드 이름
  `pytmux-gui-*`·`pytmux-server-*` 와 `.app` 번들은 넘긴다).

### 서명

- Windows `pytmux-server-windows-x64.exe`: **서명 없음**(GUI 이진과 같다). `conpty/` 의 두 파일은 Microsoft 서명 그대로다.
- macOS `pytmux-server-macos-arm64`: 링커의 ad-hoc 서명뿐이다. Developer ID 서명·공증은 사람 몫이다(아래 번들 절의 1~3 과 같은 절차).

## Windows GUI 의 내장 Rust 서버 (pytmux-1080~1082 · 2026-12-25)

계획 = 트래커 문서 `pytmux/windows-gui-embedded-rust-server-plan-2026-12-25`.
Windows GUI 의 런타임 덩어리(아래 절)에는 **Rust 서버 이진과 번들 ConPTY 도 실린다**. 풀린 자리는
`<runtime>/<id>/pytmux/server/pytmux-server.exe` · `…/server/conpty/{conpty.dll,OpenConsole.exe}` 이다.
그 조상 `<id>/pytmux/` 에 `pytmuxlib/`·`docs/landing/changes.html` 이 있어서, 서버는 셸 통합·콘텐츠 탭 자산을
환경변수 없이 찾는다.

**GUI 가 서버를 «새로» 띄울 때 고르는 규칙**(`proto/src/native_start.rs` `choose` · 재는 것은 `native_start_tests.rs`):

1. 이미 도는 서버가 있으면 그것에 붙는다(구현과 상관없이 · 종전과 같다).
2. `PYTMUX_SERVER_BIN` 이나 `PYTMUX_BIN` 이 서 있으면 → 종전 런처 길(위 선택 규칙).
3. 설정 파일에 `set server-impl python` 이 있으면 → 종전 런처 길이다. 파이썬 서버로 돌아가는 탈출구이고,
   마지막 줄이 이긴다. `rust` 는 막지 않는다.
4. 그 밖, Windows 이고 덩어리에 서버가 있으면 → **내장 Rust 서버**를 파이썬 없이 직접 띄운다.
5. macOS · 서버가 없는 덩어리 → 종전 런처 길이다. 이 경우 덩어리를 풀지도 않는다.

- 띄우는 의미는 정본 `launcher.run_start_server`·`spawn_server`·`proc.spawn_detached` 를 옮긴 것이다.
  - 멱등이고, 응답 없는 서버는 회복을 기다린 뒤 좀비로 교체한다.
  - 콜드 예약을 기다리고 `PYTMUX_START_GENERATION` 을 싣는다.
  - 분리 프로세스로 띄우고 `<state_base>.boot.log` 를 매번 비운다. 실패하면 그 마지막 줄을 사유로 낸다.
  - 내장 서버가 기동에 실패해도 런처로 대신 띄우지 않는다. 어느 구현이 도는지 모르게 하지 않으려는 것이다.
- **콜드 재시작**(GUI 의 완전 재시작)도 같은 길이면 파이썬 없이 돈다(`native_start::restart_cold`).
  옛 서버·pty-host 는 그 엔드포인트의 상태 파일이 가리키는 pid·토큰으로만 내린다.
- pty-host·세션유지 재시작 후계자는 `current_exe()` 라 같은 캐시 사본에서 뜬다. 서버가 도는 동안에도 GUI exe 는 바꿀 수 있다.
- ⛔ 그러므로 **Windows 에서 GUI 로 띄운 라이브 서버의 이름은 `pytmux-server.exe` 다**(캐시 폴더 안).
  격리·내리기 규칙은 위 「⛔ 격리」와 한 글자도 다르지 않다.
- 굽기: `build_release.ps1` 이 서버 → 번들 ConPTY → 런타임(`build_runtime.py --server-bin … --conpty-dir …`) → GUI
  차례로 굽는다. `PYTMUX_RELEASE_OUT` 로 산출물 자리를 스크래치로 돌릴 수 있다.

## 내장 서버 런타임 (pytmux-739 · macOS pytmux-741)

`pytmux-gui-windows-x64.exe` 와 `pytmux-gui-macos-arm64.app` 은 **서버 런타임을 품고 있다** —
파이썬 런타임 + `pytmux.py`·`pytmuxlib`(소스 확장자 허용 목록으로만) + 서버 의존(wcwidth ·
Windows 는 pywinpty). 파이썬은 Windows 가 python.org 의 embeddable CPython 3.12, macOS 가
python-build-standalone 의 CPython 3.12(가지치기)다. pytmux·파이썬이 없는 상자에서 다른 런처가
없으면(또는 고른 런처가 기동에 실패하면) 처음 한 번 사용자 데이터 자리
(Windows `%LOCALAPPDATA%\pytmux\runtime\<id>\` · macOS `~/Library/Application Support/pytmux/runtime/<id>/`)
에 풀고 그 파이썬으로 정본 `start-server` 를 부른다. 서버는 분리 데몬이라 **GUI 를 닫아도 산다**(pytmux-740).
굽는 것은 `client/scripts/build_runtime.py`, 싣는 것은 `build_release.ps1`·`build_release.sh`
(macOS arm64) 다 — 이진 크기가 Windows 약 14MB · macOS 약 11MB 는다(덩어리 크기 · 2026-12-06 pytmux-778 덜어내기 뒤 · 항목별 표는 `python3 client/scripts/runtime_inventory.py <덩어리>`). macOS 런타임이 libpython 에
정적으로 링크한 서드파티 여덟(OpenSSL 3·SQLite 등)의 고지는 `client/runtime/licenses/pbs-*` 에 있고
`THIRD-PARTY-NOTICES.md` 에 실린다(고르는 법 = `build_runtime.py` 의 `PBS_STATIC_NOTICES`).
Intel 맥·리눅스 판에는 런타임 덩어리가 없다.

⚠ 덩어리의 `pytmuxlib` 은 **굽는 상자의 작업 트리**에서 온다. 굽기 전에 그 워크스페이스가
depot head 와 같은지(`p4 sync` · 열린 파일 없음) 본다 — 안 그러면 제출 안 된 편집이 배포된다.

## 갱신하는 법 — **CI 가 굽는다**

정상 경로는 GitHub Actions 다: **`release-binaries` 워크플로를 손으로 돌리거나**
(`workflow_dispatch`) `v*` 태그를 밀면, 두 러너(macOS · Windows)가 각각 굽고 한 커밋으로 이 디렉토리에
들어온다(`.github/workflows/release-binaries.yml`).

푸시마다 돌지 **않는다** — 이진이 합쳐 ~75MB(GUI 둘 ~62MB · 서버 둘 ~14MB)이고 개정마다 통째로 새 blob 이라 히스토리가
금방 부푼다. 코드가 깨졌는지는 `rust.yml` 이 매 푸시마다 이미 잰다.

CI 로 굽는 이유는 편의가 아니다: 손으로 구우면 **굽는 사람 상자의 절대경로가 이진에
박히고**(아래), Windows 이진을 위해 그 OS 상자를 각각 갖고 있어야 한다.

## 손으로 굽는 법 — **스크립트로만 굽는다**

CI 를 못 쓰는 자리(로컬 확인·급한 스냅샷)에서는 아래를 쓴다. CI 도 **이 스크립트를 그대로
부르므로** 두 길의 산출물이 갈리지 않는다.

```sh
client/scripts/build_release.sh          # macOS · Linux
```
```powershell
client\scripts\build_release.ps1         # Windows
```

`cargo build --release -p gui` 를 손으로 돌리고 여기에 복사하면 **안 된다.** rustc 는
패닉 위치·`file!()` 을 위해 **컴파일 시점의 절대경로를 이진에 박고**, 그 경로에는 이
상자의 계정과 워크스페이스 구조가 그대로 들어간다. 2026-08-01 첫 미러 푸시 준비에서
실측한 값(그때까지 손으로 구운 이진 둘):

| 이진 | 워크스페이스 경로 | cargo 홈 경로 |
|---|---|---|
| macOS | `/Users/<계정>/p4/...` 16건 | `/Users/<계정>/.cargo` **329건** |
| Windows | `<드라이브>:\<depot 루트>\<머신>\...` 21건 | `C:\Users\<계정>\.cargo` **1013건** |

(표의 자리표시자는 **일부러** 자리표시자다 — 실제 문자열을 그대로 적으면 이 문서가
`scripts/check_mirror.py` ⑤ 에 걸린다. 게이트에 예외를 뚫는 대신 문서가 모양만 적는다.)

`build/` 는 이제 공개 미러로 나가고 이진은 개정마다 통째로 새 blob 이라, 한 번 푸시하면
히스토리에서 빼는 길이 history rewrite 뿐이다 — **되돌릴 수 없는 방향**이므로 굽는
자리에서 막는다. 스크립트는 `--remap-path-prefix` 로 두 뿌리(워크스페이스 → `/pytmux`,
cargo 홈 → `/cargo`)를 중립 이름으로 바꾸고, 구운 뒤 **미러 게이트와 같은 자**
(`scripts/check_mirror.py --scan`)로 재서 통과한 것만 `build/` 에 넣는다. 백트레이스는
`/pytmux/client/crates/...` 로 읽힌다(경로 문자열만 바뀌고 파일 접근은 그대로다).

⚠ **크로스 컴파일은 안 된다.** GUI 는 창·GPU 백엔드를 실제로 링크하므로 그 OS 에서
빌드해야 한다(`scripts/check_windows.sh` 는 링크 없이 `cargo check` 만 한다 — 그것이
통과한다고 Windows 이진이 나오는 것은 아니다). 손으로 구울 때 이진 셋의 갱신이 **각
상자에서** 따로 도는 이유이고, CI 로 옮긴 이유이기도 하다 — 러너는 세 OS 를 다 준다.

## 지운 것

`pytmux-client-tui.exe`(2.8MB)는 2026-08-01 에 지웠다 — Rust TUI 가 퇴역했고(클라는 정본
Textual TUI 와 이 GUI 둘), 퇴역한 제품의 이진을 두면 다음 사람이 그걸 받아 쓰게 된다.
`check_mirror.py` ① 이 이름으로 가리키던 규칙도 같이 지웠다(없는 파일을 재는 규칙은
아무것도 안 재면서 재는 척을 한다).

## macOS `.app` 번들 (pytmux-787 · pytmux-849)

★ **맥 선빌드는 맨 이진이 아니라 `pytmux-gui-macos-arm64.app` 번들이다**(pytmux-849 · 사용자 지시 2026-12-09).
종전의 맨 Mach-O(`pytmux-gui-macos-arm64`)는 Finder 가 «Unix 실행 파일» 로 보고 **Terminal.app 안에서** 띄웠다 —
두 번 누르면 터미널이 먼저 떴다. 번들은 LaunchServices 가 GUI 앱으로 바로 띄운다(실측: `open` → 부모가 launchd · 새
Terminal 없음). 종전 결정(«`.app` 은 커밋하지 않는다 — 사본이 두 벌 쌓인다»)은 **맨 이진을 갈아 끼우는 것**으로 풀었다:
이진은 여전히 한 벌이고, 그 자리가 `Contents/MacOS/pytmux-gui` 로 옮겨졌을 뿐이다.

- 조립·서명: `sh client/scripts/make_app_bundle.sh build [이진] [출력]` — `Contents/MacOS` 이진 · `Info.plist`(번들 id
  `org.woojinkim.pytmux-gui` · 버전 · `NSHighResolutionCapable`) · `Resources/pytmux.icns` · 재배포 고지(`THIRD-PARTY-NOTICES.md`·
  `LICENSE`)로 감싸 ad-hoc 서명(`codesign -s -`)하고 `--deep --strict` 로 검증한다. `build_release.sh` 가 맥에서 굽자마자 이것을 부른다.
- ⛔ **번들 안 파일은 서명(`_CodeSignature/CodeResources`)이 바이트로 봉인한다** — 줄끝이 한 글자 바뀌어도 서명이 깨진다.
  depot 은 `binary`(실행 파일은 `binary+x`), git 은 `.gitattributes` 의 `binary` 로 싣는다. Windows 에서 git 에 담을 때는
  실행 비트를 `git update-index --chmod=+x` 로 세운다(core.filemode 가 꺼져 있다).

**배포(pytmux-836)**: 웹 내려받기 `/download/pytmux-gui-macos-arm64.app.zip` 이 이것이다 — Pages 워크플로
(`.github/workflows/pages.yml`)의 `app` 잡이 macOS 러너에서 `make_app_bundle.sh zip` 으로 이 번들을 엄격 검증하고 `ditto` zip 으로
묶고, 배포 잡이 그 zip 을 `scripts/landing_downloads.py --app-zip` 으로 받아 SHA256SUMS 와 함께 싣는다(다시 조립하지 않는다 —
웹으로 나가는 것이 이 디렉터리의 그 바이트다). 웹에서 받은 번들은 ad-hoc 서명이라 첫 실행에 Gatekeeper 가 한 번 막는다 —
Finder 우클릭 → 열기, macOS 15 이상은 «시스템 설정 → 개인정보 보호 및 보안 → 그래도 열기», 또는
`xattr -dr com.apple.quarantine pytmux-gui-macos-arm64.app`. p4/git 으로 받은 번들에는 격리 표시가 없어 바로 열린다.
내장 런타임은 이진 안에 있고 `~/Library/Application Support/pytmux/runtime/` 로 풀려 번들 위치와 무관하다.

사람이 결정/실행해야 하는 것(Apple 계정 필요 — 시도하지 않았다):
1. Apple Developer Program 가입, "Developer ID Application" 인증서를 키체인에 설치.
2. 서명: `codesign --force --deep --options runtime --timestamp -s "Developer ID Application: <이름> (<TEAMID>)" pytmux-gui-macos-arm64.app`
   (hardened runtime 에서 내장 런타임 python 실행에 entitlement 가 필요한지 시험: `com.apple.security.cs.allow-unsigned-executable-memory` · `disable-library-validation`).
3. 공증: `xcrun notarytool store-credentials pytmux --apple-id <id> --team-id <TEAMID> --password <앱 암호>` →
   `ditto -c -k --keepParent pytmux-gui-macos-arm64.app n.zip && xcrun notarytool submit n.zip --keychain-profile pytmux --wait` → `xcrun stapler staple pytmux-gui-macos-arm64.app`.
4. Pages 단계(`scripts/landing_downloads.py`, 리눅스 러너)는 서명할 수 없다 — 서명·공증된 zip 을 맥에서 만들어 릴리스 자산(GitHub Release)에 올리고 사이트는 그것을 링크할지 결정.
5. Homebrew cask: 별도 tap 저장소 `homebrew-pytmux` 에 `Casks/pytmux-gui.rb`(`url` = 릴리스 zip · `sha256` · `app "pytmux-gui-macos-arm64.app"`) — 공증 뒤에만 의미 있다.
