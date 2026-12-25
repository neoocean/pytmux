# 배포용 이진을 굽는다(Windows) — `build_release.sh` 의 짝. 근거는 그쪽 머리말에
# 다 적었다. 요지: rustc 가 박는 절대 소스경로에 이 상자의 계정·워크스페이스가 들어가고
# (실측 `C:\Users\<계정>\.cargo` 1013건 · `<드라이브>:\<depot 루트>\...` 21건 — 자리표시자로
# 적는 이유는 실제 문자열을 적으면 이 파일이 미러 게이트 ⑤ 에 걸리기 때문이다), `build/` 는 공개 git
# 미러로 함께 나가므로 되돌릴 수 없다. `--remap-path-prefix` 로 두 뿌리를 중립화한다.
#
# 크로스 컴파일이 안 되므로(GUI 가 창·GPU 백엔드를 실제로 링크한다) Windows 이진은
# 반드시 이 상자에서 이 스크립트로 구워야 한다.
#
# ★ 굽는 것은 둘이다(pytmux-1044): GUI `pytmux-gui` 와 Rust 서버 `pytmux-server`.
#   `$env:PYTMUX_RELEASE` 로 고른다 — `all`(기본 · 둘 다) · `gui` · `server`. 서버 몫은
#   `build\pytmux-server-windows-x64.exe` 와 그 옆의 번들 ConPTY `build\conpty\`(conpty.dll ·
#   OpenConsole.exe — `bundle_conpty.py`)다. 서버는 이진 옆의 `conpty\` 를 스스로 찾는다.
# ⚠ 부를 때 `2>&1` 을 붙이지 않는다 — 이 파일은 `$ErrorActionPreference = "Stop"` 아래 돌고,
#   Windows PowerShell 5.1 은 그 설정에서 네이티브 명령(cargo)의 stderr 줄을 종료 오류로 만든다.

$ErrorActionPreference = "Stop"

$release = if ($env:PYTMUX_RELEASE) { $env:PYTMUX_RELEASE.Trim().ToLower() } else { "all" }
if (@("all", "gui", "server") -notcontains $release) {
    Write-Error "build_release: PYTMUX_RELEASE 는 all · gui · server 중 하나다 (받은 값: $release)"
}
$bakeGui = ($release -ne "server")
$bakeServer = ($release -ne "gui")

$client = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$repo   = (Resolve-Path (Join-Path $client "..")).Path
Set-Location $client

if (-not (Get-Command cargo -ErrorAction SilentlyContinue)) {
    Write-Error "build_release: cargo 를 찾을 수 없다 (PATH 에 %USERPROFILE%\.cargo\bin 이 있는지 확인)"
}

# cargo 홈은 환경변수가 있으면 그것이 정본이다.
$cargoRoot = if ($env:CARGO_HOME) { $env:CARGO_HOME } else { Join-Path $env:USERPROFILE ".cargo" }

# macOS 쪽과 달리 Windows 는 `.cargo/config.toml` 에 target 별 rustflags 가 없다 —
# RUSTFLAGS 를 세워도 잃을 값이 없다. 생기면 sh 쪽처럼 여기에 다시 적고 가드를 달 것.
$env:RUSTFLAGS = "--remap-path-prefix=$repo=/pytmux --remap-path-prefix=$cargoRoot=/cargo"

# 산출물 자리 — 기본은 `build\`. `PYTMUX_RELEASE_OUT` 은 시험 굽기용(저장소의 선빌드를 안 건드린다).
$dist = if ($env:PYTMUX_RELEASE_OUT) { $env:PYTMUX_RELEASE_OUT } else { Join-Path $client "build" }
New-Item -ItemType Directory -Force $dist | Out-Null
# cargo 산출물 자리 — `CARGO_TARGET_DIR` 가 있으면 그것(시험 굽기 · 공유 target)을 따른다.
$targetDir = if ($env:CARGO_TARGET_DIR) { $env:CARGO_TARGET_DIR } else { Join-Path $client "target" }
$out = "pytmux-gui-windows-x64.exe"
$outServer = "pytmux-server-windows-x64.exe"
$names = @()
if ($bakeGui) { $names += $out }
if ($bakeServer) { $names += $outServer }
Write-Host "build_release: $($names -join ' · ')"
Write-Host "  워크스페이스 $repo -> /pytmux"
Write-Host "  cargo 홈     $cargoRoot -> /cargo"

# ⛔ **"있나" 가 아니라 "도나" 로 고른다**(pytmux-383) — `python` 이 깔려 있지 않은
# 상자에서 그 이름은 Store 앱 실행 별칭이고, 그것은 스크립트를 안 돌린다. 별칭이
# 조용히 rc 0 으로 끝나는 판에서는 아래 둘이 **아무것도 안 재고** 통과해, 서드파티
# 고지를 안 재고 이진이 `build\` 로 들어간다.
# ★ 그리고 이것이 `build_release.sh` 와 **같은 차례**를 본다 — 종전에는 이쪽 기본값이
# `python`, 저쪽이 `python3` 이라 같은 일을 하는 두 짝이 서로 다른 자를 집었다.
# (정본 규칙은 `scripts\pick_python.sh` 다. PowerShell 은 sh 를 source 할 수 없어
#  모양만 옮겨 적는다 — 그 파일 머리말이 왜 그렇게 고르는지를 쥔다.)
function Get-Python3 {
    # ⚠ 이 파일은 `$ErrorActionPreference = "Stop"` 아래 돈다 — 그대로 두면 **후보가
    #   죽는 것 자체가** 스크립트를 끝낸다(별칭은 rc 49 로 죽고 stderr 도 쓴다. 게다가
    #   Windows PowerShell 5.1 은 네이티브 명령의 `2>` 를 그 설정에서 종료 오류로 만든다).
    #   고르는 동안만 되돌린다 — 여기서 후보가 죽는 것은 «답»이지 «사고»가 아니다.
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        foreach ($cand in @($env:PYTMUX_PYTHON, $env:PYTHON, "python3", "python", "py")) {
            if (-not $cand) { continue }
            if (-not (Get-Command $cand -ErrorAction SilentlyContinue)) { continue }
            $major = $null
            try { $major = & $cand -c "import sys; print(sys.version_info[0])" 2>$null }
            catch { continue }
            if ($LASTEXITCODE -eq 0 -and "$major".Trim() -eq "3") { return $cand }
        }
    } finally {
        $ErrorActionPreference = $prev
    }
    return $null
}

$py = Get-Python3
if (-not $py) {
    Write-Error "build_release: 쓸 만한 파이썬 3 을 못 찾았다 — 경로 유출·서드파티 고지를 못 쟀다. PYTHON=<경로> 로 지정할 것."
}

# ★ 순서(E1 · pytmux-1080): 서버 → 번들 ConPTY → 런타임(서버 동봉) → GUI. GUI 이진이 Rust 서버와
# ConPTY 를 **덩어리 안에** 싣고 다니므로 둘이 런타임보다 먼저 있어야 한다. 서버 이진 굽기는
# `PYTMUX_RELEASE=server` 때와 같은 것이라 여기서 먼저 한 번 굽고, 아래 cargo 는 이미 빌드된 것을 재사용한다.
# `PYTMUX_RELEASE_OUT` 이 있으면 `build\` 대신 그 폴더로 낸다(시험 굽기 — 저장소를 안 건드린다).
if ($bakeGui) {
    cargo build --release -p server @args
    if ($LASTEXITCODE -ne 0) { Write-Error "build_release: 서버 cargo build 실패" }
    & $py (Join-Path $client "scripts\bundle_conpty.py")
    if ($LASTEXITCODE -ne 0) { Write-Error "build_release: 번들 ConPTY 를 못 놓았다 — 서버 동봉 없이는 굽지 않는다." }
}

# 내장 서버 런타임(pytmux-739) — 파이썬 + pytmuxlib + 서버 의존 + (E1) Rust 서버·ConPTY 를 한 덩어리로 구워 이진에 싣는다.
# 이것이 있어야 pytmux·파이썬이 없는 상자에서도 GUI 가 서버를 띄운다(제보 2026-12-05).
# ⛔ 못 구우면 **멈춘다** — 런타임 없는 이진이 배포로 나가면 그 제보가 그대로 돌아온다.
if ($bakeGui) {
    $runtime = Join-Path $client "target\runtime\windows-x64.bin"
    & $py (Join-Path $client "scripts\build_runtime.py") --target windows-x64 --out $runtime --server-bin (Join-Path $targetDir "release\pytmux-server.exe") --conpty-dir (Join-Path $client "build\conpty")
    if ($LASTEXITCODE -ne 0) { Write-Error "build_release: 내장 서버 런타임을 못 구웠다 — 굽지 않는다." }
    $env:PYTMUX_GUI_RUNTIME = $runtime
}

# 남은 인자는 cargo 로 넘긴다 — CI 는 `--locked` 를 붙인다(sh 쪽과 같다).
$packages = @()
if ($bakeGui) { $packages += @("-p", "gui") }
if ($bakeServer) { $packages += @("-p", "server") }
cargo build --release @packages @args
if ($LASTEXITCODE -ne 0) { Write-Error "build_release: cargo build 실패" }

$bin = Join-Path $targetDir "release\pytmux-gui.exe"
$binServer = Join-Path $targetDir "release\pytmux-server.exe"
$baked = @()
if ($bakeGui) { $baked += $bin }
if ($bakeServer) { $baked += $binServer }
foreach ($b in $baked) {
    if (-not (Test-Path $b)) { Write-Error "build_release: $b 이 안 나왔다" }
}

if ($bakeGui) {
    # 굽힌 이진에 런타임이 **실제로** 실렸나 — build.rs 가 env 를 못 봤으면 빈 조각이 실린다.
    # ⚠ 매직 글자만 찾으면 안 된다 — `proto::bundle::MAGIC` 상수로 이진에 늘 들어 있다. 덩어리
    #   머리의 «인터프리터 줄 + 진입점 줄» 은 덩어리에만 있다.
    & $py -c "import re, sys; sys.exit(0 if re.search(rb'PYTMUXRT1\n[0-9a-f]{16}\npython/python\.exe\npytmux/pytmux\.py\n', open(sys.argv[1], 'rb').read()) else 1)" $bin
    $found = ($LASTEXITCODE -eq 0)
    if (-not $found) { Write-Error "build_release: 이진에 내장 서버 런타임이 없다 — build\ 에 넣지 않는다." }
}

# 굽자마자 미러 문턱과 **같은 자**로 잰다.
& $py (Join-Path $repo "scripts\check_mirror.py") --scan @baked
if ($LASTEXITCODE -ne 0) {
    Write-Error "build_release: 갓 구운 이진에 이 상자의 경로가 남았다 — build\ 에 넣지 않는다. remap 이 안 먹었다(CARGO_HOME 확인)."
}

# 방금 링크된 서드파티 크레이트가 **전부** 저작권 고지 안에 있나(pytmux-193). 근거는
# `build_release.sh` 의 같은 자리에 적었다 — 요지: 이진만 받아 간 사람 손에 고지가
# 닿아야 하고, 여기서 재는 것은 「이 이진을 덮나」이지 「고지가 최신인가」가 아니다.
& $py (Join-Path $client "scripts\third_party_notices.py") --covers
if ($LASTEXITCODE -ne 0) {
    Write-Error "build_release: 이 이진의 서드파티 고지가 모자라다 — build\ 에 넣지 않는다."
}

# 서버의 번들 ConPTY(pytmux-1044) — 서버 이진보다 **먼저** 놓는다. 이것 없이 서버만 나가면
# 서버가 시스템 conhost 로 조용히 떨어져(느리고 `?1049h` 를 삼킨다) 받은 사람이 까닭을 못 찾는다.
# 바이트는 해시로 고정돼 있다(`bundle_conpty.py` 머리말) — 못 맞추면 굽지 않는다.
if ($bakeServer) {
    & $py (Join-Path $client "scripts\bundle_conpty.py")
    if ($LASTEXITCODE -ne 0) {
        Write-Error "build_release: 번들 ConPTY 를 못 놓았다 — 서버 이진을 build\ 에 넣지 않는다."
    }
}

$shipped = @()
if ($bakeGui) {
    Copy-Item $bin (Join-Path $dist $out) -Force
    $shipped += $out
}
if ($bakeServer) {
    Copy-Item $binServer (Join-Path $dist $outServer) -Force
    $shipped += $outServer
}

# 고지를 이진 옆에 둔다(sh 쪽과 같다 — 정본은 client\THIRD-PARTY-NOTICES.md 한 벌).
# ⚠ 줄바꿈 이음(백틱)을 안 쓴다 — 뒤에 공백 하나만 붙어도 그 줄이 조용히 끊긴다.
$notices = Join-Path $client "THIRD-PARTY-NOTICES.md"
Copy-Item $notices (Join-Path $dist "THIRD-PARTY-NOTICES.md") -Force

foreach ($name in $shipped) {
    $size = (Get-Item (Join-Path $dist $name)).Length
    Write-Host "build_release: build\$name ($size bytes) — p4 edit/add 후 제출할 것"
}
if ($bakeServer) {
    Write-Host "build_release: build\conpty\conpty.dll · OpenConsole.exe 도 함께 제출할 것(서버가 이진 옆에서 찾는다)"
}
Write-Host "build_release: build\THIRD-PARTY-NOTICES.md 도 함께 갱신했다 — 같이 제출할 것"
