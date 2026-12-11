//! `proto` 문자열의 영어 번역(규약은 `en_core.rs` 머리말).

pub static EN: &[(&str, &str)] = &[
    // ── session.rs — 상태줄 표식(StatusFlags::badges) ──
    ("[줌]", "[zoom]"),
    ("[동기화]", "[sync]"),
    ("[활동감시]", "[activity]"),
    ("[벨감시]", "[bell]"),
    ("[프롬프트클리어]", "[prompt-clear]"),
    // ── session.rs — version 회신 한 줄 ──
    (
        "서버 {version} · 가동 {min}분 · pid {pid}",
        "Server {version} · up {min} min · pid {pid}",
    ),
    // ── info.rs — 정보 팝업("서버" 는 en_core.rs 에 이미 있다) ──
    ("세션", "Session"),
    // ── 정보 팝업 RTT (G9u — 파이썬 hoststatus.* 동형 · REC 탭 낱말은 pytmux-930 에서 걷었다) ──
    ("RTT: {rtt} ms (임계 {thr} ms)", "RTT: {rtt} ms (threshold {thr} ms)"),
    ("RTT 그래프 (최근 60분):", "RTT graph (last 60 min):"),
    ("-60분", "-60m"),
    ("지금", "now"),
    ("peak {peak} ms · 평균 {avg} ms · 표본 {n}개", "peak {peak} ms · avg {avg} ms · {n} samples"),
    ("· 측정 없음(클라 미가동/끊김 구간)", "· no data (client offline / gap)"),
    ("응답성: {state}", "Responsiveness: {state}"),
    ("저하(degraded) — 빨간 외곽선", "degraded — red border"),
    ("정상", "normal"),
    (
        "degraded 고착 시 reconnect / resync 명령으로 재접속",
        "If degraded sticks, reconnect with the reconnect / resync command",
    ),
    ("서버에 묻는 중…", "Asking the server…"),
    // ── info.rs — 버전 판(§10-21ⓐ3 · 정본 `version.*` 카탈로그와 같은 모양) ──
    ("pytmux 버전 / 업타임", "pytmux version / uptime"),
    ("  클라이언트  {ver}  업타임 {up}", "  Client  {ver}  uptime {up}"),
    ("  서버        {ver}  업타임 {up}", "  Server  {ver}  uptime {up}"),
    ("  서버        {ver}", "  Server  {ver}"),
    ("  (서버 pid {pid})", "  (server pid {pid})"),
    ("  (빌드 {name})", "  (build {name})"),
    // ── info.rs — 재시작 점검 판(§10-21ⓓ3 · 정본 `restartcheck.*` 와 같은 모양) ──
    // 정본 `restartcheck.safe`/`unsafe` 의 ko/en 그대로(pytmux-595).
    ("✅ 안전 — restart-all 수행 가능", "✅ Safe — restart-all can proceed"),
    ("⚠️ 주의 — 아래 FAIL 항목 확인 후 진행", "⚠️ Caution — review FAIL items below before proceeding"),
    // `  [{res}] {label}` 은 두 로케일이 같은 글이라 표에 안 넣는다(같은 번역은
    // 표를 키우기만 하고, 폴백이 이미 그 글을 준다 — `en_tables_have_no_identity_rows`).
    ("  서버 버전: 실행={run}  디스크={disk}", "  Server version: running={run}  disk={disk}"),
    ("  (동일)", "  (same)"),
    ("  → 재시작 시 갱신됨", "  → will update on restart"),
    ("        직렬화 오류: {err}", "        serialize error: {err}"),
    (
        "  (버전 차이는 위험이 아니라 '재시작이 새 코드를 로드'를 뜻함)",
        "  (a version diff is not a risk — it means 'restart loads new code')",
    ),
    ("호스트   {name}", "Host       {name}"),
    ("연결     {mode}", "Link       {mode}"),
    ("엔드포인트 {endpoint}", "Endpoint   {endpoint}"),
    ("버전     {version}", "Version    {version}"),
    ("(모름)", "(unknown)"),
    ("원격 탭 있음", "has remote tabs"),
    ("로컬", "local"),
    ("세션     {name}", "Session    {name}"),
    ("탭       {n}개", "Tabs       {n}"),
    ("패널     {n}개 (이 탭)", "Panes      {n} (this tab)"),
    ("활성 탭  {tab}", "Active tab {tab}"),
    ("활성 패널 {title}", "Active pane {title}"),
    ("(이름 없음)", "(unnamed)"),
    ("(없음)", "(none)"),
    ("(제목 없음)", "(untitled)"),
    ("표식     {list}", "Flags      {list}"),
    // ── footer.rs — 요약 구역 머리줄 ──
    (" 블록 {n}개", " {n} blocks"),
    (" Claude {n}개", " {n} Claude items"),
    (
        " · 원격 상류가 Claude 대화를 안 보냅니다",
        " · the remote upstream does not send Claude conversations",
    ),
    // ── blocks.rs ──
    ("(명령 미상)", "(command unknown)"),
    // ── command.rs — copy_note · 정본 `msg.copied_chars` + `msg.clipboard_suffix` 그대로(pytmux-655) ──
    ("{n} chars 복사됨", "{n} chars copied"),
    (" (클립보드)", " (clipboard)"),
    // ── link.rs ──
    ("기록판이 망가졌습니다", "the recording pad is broken"),
    ("보낼 연결이 없습니다", "no connection to send on"),
    ("읽기 스레드가 끝났습니다", "the reader thread ended"),
    // ── transport.rs ──
    ("주소를 못 찾았습니다", "address not found"),
    (
        "이 OS 에는 AF_UNIX 경로가 없습니다 — 서버는 루프백 TCP 로 듣습니다",
        "no AF_UNIX path on this OS — the server listens on loopback TCP",
    ),
    // ── client.rs — AttachError ──
    ("서버를 찾을 수 없습니다 (후보: {names})", "Server not found (candidates: {names})"),
    ("{endpoint} 에 연결하지 못했습니다: {source}", "Could not connect to {endpoint}: {source}"),
    (
        "포트파일에서 포트를 못 읽었습니다: {path}",
        "Could not read the port from the port file: {path}",
    ),
    (
        "인증 토큰을 못 읽었습니다: {path} (서버가 띄운 사용자와 같은 계정인지 확인하세요)",
        "Could not read the auth token: {path} (check you are the same account that started the server)",
    ),
    (
        "루프백이 아닌 호스트({host})에는 이 상자의 인증 토큰을 보내지 않습니다 — 원격은 remote-attach 를 쓰세요 (꼭 필요하면 PYTMUX_ALLOW_REMOTE_TOKEN=1)",
        "Not sending this machine's auth token to a non-loopback host ({host}) — use remote-attach for remote servers (set PYTMUX_ALLOW_REMOTE_TOKEN=1 if you really need to)",
    ),
    ("핸드셰이크 실패: {err}", "Handshake failed: {err}"),
    // ── framing.rs — FrameError ──
    ("연결이 닫혔습니다", "Connection closed"),
    (
        "프레임이 너무 큽니다: {advertised} 바이트 (상한 {limit})",
        "Frame too large: {advertised} bytes (limit {limit})",
    ),
    // 길이 자리에 본문 글자가 온 경우의 덧말(pytmux-171) — 그 수를 손으로
    // 16진수로 바꿔 보는 일을 오류가 대신한다.
    (
        "— 길이 자리에 글자가 왔습니다: {text} (스트림이 어긋났습니다)",
        "— text arrived where the length should be: {text} (the stream is out of sync)",
    ),
    (
        "프레임이 중간에 끊겼습니다: {got}/{want} 바이트",
        "Frame stopped mid-way: {got}/{want} bytes",
    ),
    ("입출력 오류: {err}", "I/O error: {err}"),
    ("프레임을 해석할 수 없습니다: {err}", "Could not decode the frame: {err}"),
    // ── boot.rs — 서버를 못 띄웠을 때(§10-24 · pytmux-36) ──
    // 어디를 찾아봤는지 나열하는 두 마디. `$PYTMUX_BIN` 같은 환경변수 이름은 번역
    // 대상이 아니라(모듈 머리말의 "서버 어휘" 규약) 이 둘만 옮긴다.
    ("PATH 의 pytmux", "pytmux on PATH"),
    ("트리의 pytmux.py", "pytmux.py in the tree"),
    (
        "서버를 띄울 pytmux 를 찾지 못했습니다 (찾아본 곳: {tried}). {hint}",
        "Could not find a pytmux to start the server (looked in: {tried}). {hint}",
    ),
    (
        "서버는 파이썬으로 돕니다 — 그 파이썬을 찾지 못했습니다 ({script}). 파이썬을 설치하거나 $PYTMUX_PYTHON 으로 지목하세요. {hint}",
        "The server runs on Python — and that Python was not found ({script}). Install Python, or point at it with $PYTMUX_PYTHON. {hint}",
    ),
    // 위 둘의 꼬리에 붙는 한 마디(`{hint}`) — **이미 떠 있는 서버에 붙는 길**을 말한다.
    (
        "이미 떠 있는 서버가 있으면 `pytmux-gui --socket <엔드포인트>` 로 지목하고, 그리기만 보려면 `pytmux-gui demo`",
        "If a server is already up, point at it with `pytmux-gui --socket <endpoint>`; to see only the drawing, run `pytmux-gui demo`",
    ),
    (
        "서버 기동을 실행하지 못했습니다: {source} ({argv})",
        "Could not execute the server launch: {source} ({argv})",
    ),
    ("서버 기동 실패", "Server launch failed"),
    ("서버 기동 실패: {detail}", "Server launch failed: {detail}"),
    // 내장 서버 런타임(pytmux-739)을 풀지 못했을 때.
    ("내장 서버 런타임을 준비하지 못했습니다: {reason}. {hint}", "Could not prepare the bundled server runtime: {reason}. {hint}"),
    (
        "서버 기동이 시한 안에 끝나지 않았습니다",
        "The server launch did not finish in time",
    ),
    // ── status.rs — 붙어 있지 않을 때의 그 한 줄(message_line) ──
    ("연결 종료: {reason}", "Disconnected: {reason}"),
    ("서버 오류: {err}", "Server error: {err}"),
    // ── command.rs — command_help (팔레트 설명 · 정본 clientutil i18n en 블록) ──
    //
    // **손으로 다듬지 말 것** — 문구의 주인은 파이썬 정본이다. 픽스처
    // `client_surface.json` 의 `command_help_en` 과의 동치를 proto 적합성 테스트
    // (`tests/help_i18n.rs`)가 강제하므로, 정본이 바뀌면 생성기를 돌리고 여기를 맞춘다.
    // 같은 ko 원문이 다른 표면(액션 라벨)과 겹치되 정본 영어가 **다른** 두 줄만
    // `cmd` 문맥(msgctxt — G9i 의 tc)으로 싣는다. 겹치고 영어도 같은 일곱 줄은
    // en_core.rs 의 것을 그대로 쓴다(중복 키 게이트가 재등재를 막는다).
    ("IPC 강제 재접속 — degraded(빨간 외곽선) 고착 회복(서버 보존)", "Force IPC reconnect — recover stuck degraded (red border) state (server preserved)"),
    ("OS 클립보드 붙여넣기", "Paste from OS clipboard"),
    ("UI 언어 전환 (lang ko|en) — 한국어/영어", "Switch UI language (lang ko|en) — Korean/English"),
    ("VT 파서 백엔드 선택 pyte|native (재시작 시 발효 · vt-parser pyte|native)", "Select VT parser backend pyte|native (takes effect on restart · vt-parser pyte|native)"),
    // 기본이 2026-09-02 에 ON 으로 뒤집혔다(pytmux-423 — Windows 실기 실측으로 누출이
    // 없고, 끈 값으로는 hover 계열이 하나도 안 살았다).
    (
        "Windows 마우스 모션(any-motion) 패스스루 on/off — 기본 on(끄면 hover 계열이 안 산다 · pytmux-423) (win-mouse-motion on|off|toggle)",
        "Windows mouse motion (any-motion) passthrough on/off — default on (off kills hover-driven UI · pytmux-423) (win-mouse-motion on|off|toggle)",
    ),
    ("prefix 후 키에 명령 바인딩 (bind-key <key> <command> · -n 은 prefix 없이 root)", "Bind command to key after prefix (bind-key <key> <command> · -n = root, no prefix)"),
    ("같은 원격 서버의 다른 원격 탭을 현재 탭에 pane 으로 머지 (피커, 별칭 merge-remote) — §1.7 페더레이션", "Merge another remote tab from the same server into the current tab as a pane (picker, alias merge-remote) — federation"),
    ("다른 탭의 패널을 현재로 합치기 (-h)", "Join a pane from another tab (-h)"),
    ("패널당 스크롤백 행 수 100~100000 — tmux history-limit 동형, 새 패널부터 발효(history-limit <행수>)", "Scrollback rows per pane 100-100000 — tmux history-limit equivalent, applies to new panes only (history-limit <rows>)"),
    ("다중 클라 미러링 시 공유 크기 규칙 smallest|latest|largest|focused — focused=포커스를 얻었거나 마지막 조작한 창 크기(window-size smallest|latest|largest|focused)", "Shared grid sizing rule for multi-client mirroring smallest|latest|largest|focused — focused=size of the client that last gained focus or was operated (window-size smallest|latest|largest|focused)"),
    ("클라 런타임 계측 팝업 — 산 객체·GC 세대·판 깊이·Timer 수(-c 면 전체 수거까지 재고 그만큼 멎는다). pytmux-382 「수 일 두면 느려진다」를 그 자리에서 재는 자", "Client runtime diagnostics popup — live objects · GC generations · screen depth · timer count (-c also runs a full collection and pauses that long). The measuring stick for pytmux-382 「slows down after days」"),
    ("대량 출력 시 alt-screen 풀스크린 리페인트 합치기 on/off — ssh 반응성(coalesce-repaints on|off|toggle)", "Coalesce alt-screen full repaints on heavy output on/off — ssh responsiveness (coalesce-repaints on|off|toggle)"),
    ("독립 드라이런 — 실행 없이 안전성(re-exec·직렬화·fd·relaunch) 점검 팝업(별칭 restart-dry-run)", "Standalone dry-run — check safety (re-exec·serialize·fd·relaunch) without running, popup (alias restart-dry-run)"),
    ("레이아웃 불러오기 → 새 탭 (이름)", "Load layout → new tab (name)"),
    ("저장한 레이아웃 목록 → 골라서 현재 탭에 불러오기 (별칭 list-layouts)", "Saved layouts → pick one to load into the current tab (alias list-layouts)"),
    ("레이아웃 불러오기 → 현재 탭 덮어쓰기 (이름)", "Load layout → overwrite current tab (name)"),
    ("레이아웃 프리셋 (even-h/v, main-h/v, tiled)", "Layout preset (even-h/v, main-h/v, tiled)"),
    ("마우스 제스처 도움말 팝업(헤더 드래그 swap·탭 드래그·Shift+선택 등, 별칭 mouse)", "Mouse gesture help popup (header-drag swap·tab drag·Shift+select etc., alias mouse)"),
    ("명령 실행 결과를 팝업으로", "Show command output in a popup"),
    ("벨 모니터링 [on|off]", "Bell monitoring [on|off]"),
    ("붙여넣기 시 패널 테두리(박스드로잉) 제거 토글 [on|off]", "Toggle stripping pane borders (box-drawing) on paste [on|off]"),
    ("비활성 패널 흐리게 세기 [0~0.8]", "Dimming strength of inactive panes [0~0.8]"),
    ("비활성 패널 흐리게 토글 [on|off]", "Toggle dimming of inactive panes [on|off]"),
    ("상태줄에 메시지 표시", "Show message in status bar"),
    ("새 탭 (새 윈도우 1개 생성, = new-window)", "New tab (creates one new window, = new-window)"),
    ("새 탭에서 Claude Code 실행 (현재 디렉토리 · esc c · 실행할 명령은 set claude-command)", "New tab running Claude Code (current dir · esc c · command from set claude-command)"),
    ("서버와 모든 탭/셸 종료", "Kill server and all tabs/shells"),
    ("설정 파일 다시 불러오기", "Reload config file"),
    ("세션이 0개여도 서버 종료 on/off — tmux exit-empty 동형, off=원격 federation 링크 보존용 상주(exit-empty on|off|toggle)", "Exit server when session count hits 0 on/off — tmux exit-empty equivalent, off=stay resident for remote federation links (exit-empty on|off|toggle)"),
    ("Claude 입력칸 exit! 로 Claude 와 셸을 함께 끝내 탭 닫기 on/off(exit-bang on|off|toggle)", "Claude prompt exit! ends Claude and the shell to close the tab on/off (exit-bang on|off|toggle)"),
    ("새 패널 셸(bash·zsh·PowerShell)에 셸 통합(OSC 133 블록·OSC 7 cwd) 자동 주입 on/off — 새 패널부터 발효(shell-integration on|off|toggle)", "Auto-inject shell integration (OSC 133 blocks, OSC 7 cwd) into new pane shells (bash, zsh, PowerShell) on/off — applies to new panes (shell-integration on|off|toggle)"),
    ("Claude 패널 첫 줄에 가장 최근 프롬프트 고정 바 on/off(prompt-history-bar on|off|toggle)", "Pin the latest prompt on the first row of Claude panes on/off (prompt-history-bar on|off|toggle)"),
    ("namesync 규칙 경로에서 Claude 가 뜨면 탭·패널·세션 이름 자동 통일 on/off(namesync-auto on|off|toggle)", "Auto-unify tab, pane and session names when Claude starts in a namesync rule path on/off (namesync-auto on|off|toggle)"),
    ("셸 명령 실행", "Run shell command"),
    ("옵션 설정 (prefix/mouse/status-*/mode-keys 등)", "Set option (prefix/mouse/status-*/mode-keys etc.)"),
    ("원격 pytmux 서버의 탭을 이 pytmux 에 어태치 (remote-attach <host>) — §1.7 페더레이션", "Attach a remote pytmux server's tabs into this one (remote-attach <host>) — federation"),
    ("원격 pytmux 에 새 터미널을 만들어 새 탭으로 붙이기 (remote-new-tab <host>; 미어태치면 먼저 어태치)", "Spawn a new terminal on a remote pytmux and attach it as a new tab (remote-new-tab <host>; attaches first if needed)"),
    ("원격 어태치 해제 (remote-detach [host], 생략=전부)", "Detach remote attach (remote-detach [host], omit=all)"),
    ("원격에서 pytmux 실행 시 거부 대신 자동 remote-attach 승격 on/off (nest-auto-attach on|off|toggle)", "Auto-promote remote pytmux run to remote-attach instead of rejecting on/off (nest-auto-attach on|off|toggle)"),
    ("윈도우 내 패널 회전", "Rotate panes in window"),
    ("이벤트 훅 설정 (<event> <cmd>)", "Set event hook (<event> <cmd>)"),
    ("입력 동기화 토글 [on|off]", "Toggle input sync [on|off]"),
    ("작업 보존 재시작 — 셸/PTY 를 살린 채 서버 코드만 교체(재접속). 실행 전 드라이런 자동 점검, FAIL 시 재확인", "Work-preserving restart — swap server code keeping shells/PTY (reconnect). Auto dry-run first, re-confirm on FAIL"),
    ("전체 레이아웃 복원(서버 영속)", "Restore full layout (server-persisted)"),
    ("전체 레이아웃 저장(서버 영속)", "Save full layout (server-persisted)"),
    ("전체 명령 목록 보기('?' 도 동일, 카테고리 탭)", "Show full command list ('?' too, category tabs)"),
    ("전체 명령 목록 보기(help 별칭)", "Show full command list (alias of help)"),
    ("전체 재시작 — 서버 세션유지 재시작 + 클라 재기동(별칭 full-restart). 서버·클라 코드 모두 갱신. 실행 전 드라이런 자동 점검, FAIL 시 재확인", "Full restart — server session-preserving restart + client relaunch (alias full-restart). Updates both server·client code. Auto dry-run first, re-confirm on FAIL"),
    ("조건부 셸 실행", "Conditional shell run"),
    ("cmd\u{0004}직전 탭", "Last (previous) tab"),
    ("클라/서버 버전(p4 CL)·업타임 팝업", "Client/server version (p4 CL)·uptime popup"),
    ("pytmux 정보 탭 — 버전·사이트·만든 사람·라이선스", "pytmux info tab — version, site, author, licenses"),
    ("릴리스 노트 탭 — 판(날짜)별 변경 내역, 최신이 위", "Release notes tab — changes per version (date), newest first"),
    ("키 바인딩 해제 (unbind-key <key> | -n <key> | -a)", "Unbind key (unbind-key <key> | -n <key> | -a)"),
    ("탭 고정 토글 (별칭 pin)", "Toggle tab pin (alias pin)"),
    ("탭 고정(오른쪽 구역으로·실수 닫기 방지)", "Pin tab (move to right zone · prevent accidental close)"),
    ("탭 교환 (-t N)", "Swap tabs (-t N)"),
    ("탭 삭제 (= kill-window)", "Delete tab (= kill-window)"),
    ("탭 닫기 — 탭 안 앱·셸까지 끝낸다 (로컬 탭)", "Close tab — also ends the apps and shells in it (local tabs)"),
    ("탭 선택 (-t N)", "Select tab (-t N)"),
    ("탭 이동 (-t N)", "Move tab (-t N)"),
    ("탭 자동 이름 [on|off]", "Auto-rename tab [on|off]"),
    ("탭/패널 트리(전환·종료, 실행 앱·로컬/원격 표시. d/x=종료)", "Tab/pane tree (switch·kill, shows app·local/remote. d/x=kill)"),
    ("통합 설정 화면(모든 설정을 한 곳에서)", "Unified settings screen (all settings in one place)"),
    ("패널 내용을 버퍼로 캡처 (-S 전체)", "Capture pane content to buffer (-S all)"),
    ("패널 분할 (-h 좌우 │ · -v/기본 상하 ─)", "Split pane (-h side-by-side │ · -v/default stacked ─)"),
    ("패널 셸 재시작", "Restart pane shell"),
    ("패널 위치 교환 (-U/-D 인접 · -s/-t 번호 임의)", "Swap pane position (-U/-D adjacent · -s/-t by number)"),
    ("패널 이동 (-L/-R/-U/-D) 또는 제목 (-T)", "Move to pane (-L/-R/-U/-D) or set title (-T)"),
    ("cmd\u{0004}패널 제목 변경", "Rename pane title"),
    ("패널 출력을 외부 명령으로 파이프", "Pipe pane output to external command"),
    ("패널 크기 (-Z 줌 · -L/-R/-U/-D 분할선 이동)", "Resize pane (-Z zoom · -L/-R/-U/-D move divider)"),
    ("패널에 키 주입 (예: Enter, C-c)", "Inject keys to pane (e.g. Enter, C-c)"),
    ("패널을 새 탭으로 분리", "Break pane into a new tab"),
    ("패널이 하나뿐일 때 테두리 표시 on/off (single-border on|off|toggle)", "Show border when only one pane on/off (single-border on|off|toggle)"),
    ("페이스트 버퍼 붙여넣기 (N)", "Paste from paste buffer (N)"),
    ("페이스트 버퍼 선택기", "Paste buffer picker"),
    ("현재 옵션 보기", "Show current options"),
    ("현재 키 바인딩 목록 팝업", "Popup current key bindings"),
    ("현재 탭 레이아웃 저장 (이름)", "Save current tab layout (name)"),
    ("현재 탭을 맨 뒤로", "Move current tab to end"),
    ("현재 탭을 맨 앞으로", "Move current tab to front"),
    ("현재 탭을 오른쪽으로", "Move current tab right"),
    ("현재 탭을 왼쪽으로", "Move current tab left"),
    ("현재 패널 삭제", "Delete current pane"),
    ("화면 전체 강제 재그리기 (깨진/잔상 화면 회복; 별칭 refresh·refresh-client, prefix r)", "Force full screen redraw (recover broken/stale screen; aliases refresh·refresh-client, prefix r)"),
    ("활동 모니터링 [on|off]", "Activity monitoring [on|off]"),
    ("활성 패널에 ESC 전달 (Shift+ESC 안 먹는 터미널용 — bind-key 로 전용 키에 바인딩)", "Send ESC to active pane (for terminals where Shift+ESC fails — bind to a key with bind-key)"),
    ("훅 목록 보기", "Show hook list"),
    // ── session.rs — SearchResults(pytmux-27, 정본 clientscreens.SearchResultsScreen 과 같은 문구) ──
    (
        "전역 검색 «{q}» — {n}건 · 패널 {panes}개",
        "Search all «{q}» — {n} hits · {panes} panes",
    ),
    (
        "상한 {cap}건에서 잘렸다(검색어를 좁힐 것)",
        "cut at the {cap} cap (narrow the query)",
    ),
    ("패널 {n}개는 {per}건까지만 실었다", "{n} pane(s) capped at {per}"),
    ("원격 {ok}/{total}곳", "remote {ok}/{total}"),
    ("빠진 곳 — {names}", "missing — {names}"),
    ("숨긴 탭 {n}건", "{n} hidden tab(s)"),
    ("상한에 걸려 {n}건 못 실었다", "{n} dropped at the cap"),
    // ── endpoint.rs — validate_local_socket(정본 `ipc.validate_local_socket` · pytmux-586 G3) ──
    ("소켓 경로가 심볼릭 링크임(보안상 거부): {path}", "socket path is a symlink (refused for safety): {path}"),
    ("소켓이 아닌 파일임(보안상 거부): {path}", "not a socket file (refused for safety): {path}"),
    ("소켓 소유자가 현재 사용자가 아님(보안상 거부): {path}", "socket is not owned by the current user (refused for safety): {path}"),
    ("소켓이 다른 사용자에게 열려 있음(보안상 거부): {path}", "socket is open to other users (refused for safety): {path}"),
    // ── content.rs — about 콘텐츠 탭 문서(정본 pytmuxlib/about.py · i18n about.* 와 같은 영어) ──
    ("클라이언트", "Client"),
    ("클라이언트 버전", "Client version"),
    ("클라이언트 업타임", "Client uptime"),
    ("서버 버전", "Server version"),
    ("서버 업타임", "Server uptime"),
    ("서버 pid", "Server pid"),
    ("서버 파이썬", "Server Python"),
    ("서버 OS", "Server OS"),
    ("웹사이트", "Website"),
    ("소스 저장소", "Source repository"),
    ("만든 사람", "Author"),
    ("이름", "Name"),
    ("이메일", "Email"),
    ("라이선스", "License"),
    ("저작권", "Copyright"),
    ("의존성 라이선스", "Dependency licenses"),
    ("판", "Version"),
    ("서버(파이썬)", "Server (Python)"),
    ("이 클라이언트", "This client"),
    ("전문은 이진 옆의 {file} 에 있습니다", "Full texts are in {file} next to the binary"),
    // ── content.rs — release-note 콘텐츠 탭(정본 pytmuxlib/releasenotes.py · i18n relnote.* 와 같은 영어) ──
    ("릴리스 노트를 찾지 못했습니다", "No release notes found"),
    ("웹에서 보기", "View on the web"),
];
