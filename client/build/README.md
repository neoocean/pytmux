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
| `THIRD-PARTY-NOTICES.md` | **이진들이 지고 있는 서드파티 저작권 고지** | 둘 다(같은 바이트) |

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

위 표는 "CI 가 채울 자리"의 정의이기도 하다 — 둘이 다 안 오면 publish 잡이 실패한다.

⛔ **리눅스 선빌드는 없다**(2026-12-04 · pytmux-738 · 사용자 결정). 종전에는 `pytmux-gui-linux-x64`
(Linux x86_64 · ELF · `ubuntu-latest`)도 여기 있었지만 10-16 판에 멈춘 채 낡아 갔고, 사용자가
리눅스 배포를 접었다. 리눅스에서는 **소스로 빌드한다** — `client/scripts/build_release.sh` 가 그
상자에서 `pytmux-gui-linux-x64`(aarch64 면 `pytmux-gui-linux-arm64`)라는 이름으로 굽는다. 그 이름은
배포 표에 없는 **소스 빌드 이름**이다. 컴파일과 시험은 `rust.yml` 의 ubuntu 갈래가 계속 잰다.

이름에 **플랫폼·아키텍처를 적는다.** 종전 스냅샷은 `pytmux-client-tui.exe` 하나뿐이라
확장자로 갈렸지만, macOS 와 Linux 이진은 둘 다 확장자가 없어 이름이 겹친다.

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

푸시마다 돌지 **않는다** — 이진 둘이 ~32MB 이고 개정마다 통째로 새 blob 이라 히스토리가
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
