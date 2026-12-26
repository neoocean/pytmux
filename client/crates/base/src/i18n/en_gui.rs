//! `gui` 문자열의 영어 번역(규약은 `en_core.rs` 머리말).
//!
//! GUI 뷰의 문구는 대부분 TUI 와 **같은 원문**이라 번역이 이미 `en_tui.rs` 에 있다
//! (중복 키 금지 — 첫 등장 파일에만 둔다). 여기에는 GUI 에만 있는 원문이 남는다.

pub static EN: &[(&str, &str)] = &[
    // ── 퀵 창의 새 OS 창 거절(pytmux-790 · `quick_terminal::new_window_refused_line`) ──
    (
        "퀵 창에서는 새 창을 열지 않습니다 — 새 창은 보통 pytmux-gui 창에서 엽니다",
        "The quick terminal does not open new windows — open one from a regular pytmux-gui window",
    ),
    // ── 서버가 없을 때의 판(pytmux-798) ──
    ("OS 입력 모드를 전환할 수 없습니다", "Could not switch the OS input mode"),
    ("서버에 연결되어 있지 않습니다", "Not connected to a server"),
    ("서버 시작", "Start server"),
    ("앱 종료", "Quit app"),
    ("연결 끊김 · Enter 로 다시 열기", "Disconnected · Enter to reopen"),
    ("서버를 시작하는 중…", "Starting the server…"),
    ("서버를 시작하지 못했습니다: {why}", "Could not start the server: {why}"),
    ("서버를 시작하지 못했습니다", "Could not start the server"),
    ("서버를 시작할 수 없습니다", "Cannot start a server here"),
    (
        "Enter 선택 · ←/→ 이동 · s 서버 시작 · q 앱 종료 · Esc 취소",
        "Enter select · ←/→ move · s start server · q quit · Esc cancel",
    ),
    // ── 빈 상태(pytmux-405) ──
    ("찾는 중…", "Searching…"),
    // ── root_view.rs — 블록 데모 창 제목 줄(TUI 데모와 같은 원문 — 여기가 주인) ──
    ("pytmux-gui · 블록 데모", "pytmux-gui · block demo"),
    // ── session_view.rs — 글자 배율 한 마디(§10-21ⓐ) ──
    // ⚠ 끝값 둘을 **문장 통째로** 둔다. 방향("키울 수"/"줄일 수")을 인자로 넘기면 그
    //   낱말만 한국어로 남는다(2026-08-02p 에서 배운 자리 — 사유를 줄에 이어 붙이지
    //   않는다). 줄이 둘로 늘어도 그쪽이 옳다.
    ("글자 크기: {scale}×", "Text size: {scale}×"),
    ("글자 크기: {scale}× — 더 키울 수 없습니다", "Text size: {scale}× — cannot go larger"),
    ("글자 크기: {scale}× — 더 줄일 수 없습니다", "Text size: {scale}× — cannot go smaller"),
    // 트리 판이 개요를 기다리는 동안의 한 줄(§10-21ⓖ2 — 프레임 오라클이 잡았다).
    ("개요를 기다리는 중…", "Waiting for the overview…"),
    ("첫 화면을 기다리는 중…", "Waiting for the first frame…"),
    ("맞는 명령이 없습니다", "No matching command"),
    // 빈 검색 결과 — 정본 `screen.no_search_results`.
    ("(검색 결과 없음)", "(no results)"),
    // 빈 판 둘 — 정본 `screen.notice_history_empty`·`screen.no_buffers` 그대로(pytmux-595).
    ("(지나간 알림 없음)", "(no past notices)"),
    ("(버퍼 없음)", "(no buffers)"),
    ("(탭 없음)", "(no tabs)"),
    // §10-21ⓓ3 — 재시작 점검 판의 단추.
    ("지금 재시작 (restart-all)", "Restart now (restart-all)"),
    // 블록 선택 모드(pytmux-18) — 고를 것이 없을 때의 한 마디. **이유까지** 적는다:
    // "블록이 없다"만으로는 사용자가 제품 결함으로 읽는다(원인은 셸 통합이다).
    (
        "이 패널에는 블록이 없다 — 셸 통합(OSC 133)이 명령 경계를 알려 줘야 생긴다",
        "This pane has no blocks — they need shell integration (OSC 133) to mark command boundaries",
    ),
    // Claude 패널에서는 **이유가 다르다**(pytmux-21). 경계가 OSC 133 이 아니라 프롬프트
    // 마커에서 오므로, 여기서 위 문구를 쓰면 고칠 수 없는 것을 고치라는 안내가 된다.
    (
        "이 패널에는 아직 고를 턴이 없다 — 프롬프트를 한 번 보내면 턴 단위로 골라진다",
        "No turns to pick in this pane yet — send a prompt once and turns become selectable",
    ),
    (
        "이 Claude 패널에는 스크롤백이 없습니다 — fullscreen(대체 화면)이면 pytmux가 턴을 나눌 수 없으니 Claude의 transcript 모드를 쓰세요",
        "This Claude pane has no scrollback — in fullscreen (alternate screen), pytmux can't split turns. Use Claude's transcript mode.",
    ),
    // ─────────────────────────────────────────────────────────────────────────
    // §10-24(pytmux-36) — 소스 스캔이 세던 나머지. 대부분 **오류·지나가는 말**이라
    // 영어로 열어 놓고 화면을 훑는 프레임 오라클이 닿지 못하던 자리다(그 오류를
    // 실제로 일으켜야 화면에 오른다). 그래서 en 사용자는 **뭔가 잘못된 순간에만**
    // 한국어를 봤다 — 무엇이 왜 실패했는지 읽어야 하는 바로 그때.
    // ─────────────────────────────────────────────────────────────────────────
    // ── console.rs — 창도 못 띄운 실패의 대화상자 제목(Windows) ──
    ("pytmux 를 시작하지 못했습니다", "Could not start pytmux"),
    // ── session_view.rs · 설정을 만졌을 때 ──
    ("설정을 다시 읽었습니다", "Reloaded the config"),
    // 정본 `msg.setting_save_failed` 그대로(pytmux-595).
    ("설정 파일 저장 실패: {err}", "Failed to save config file: {err}"),
    ("설정 형식이 아닙니다: {line}", "Not a config line: {line}"),
    ("읽을 수 없는 키 표기: {answer}", "Unreadable key notation: {answer}"),
    // ── session_view.rs · OS 클립보드 붙여넣기(pytmux-159·363·364) ──
    // ⛔ 영어는 **정본이 이미 적은 것 그대로**다(`pytmuxlib/spec/i18n_core.json` 의 `msg.paste_*`
    //    ·`msg.clipboard_empty`). 같은 일이 두 클라에서 다른 말로 보고되면 그것도 갈림이다.
    ("클립보드 이미지 → 경로 붙여넣기: {path}", "Clipboard image → pasted path: {path}"),
    ("이미지 붙여넣기 → 내부 앱(Alt+V)", "Image paste → inner app (Alt+V)"),
    (
        "작성창엔 이미지를 넣을 수 없음(경로 저장 실패)",
        "Can't add image to compose (path save failed)",
    ),
    (
        "입력 칸엔 이미지를 넣을 수 없음(경로 저장 실패)",
        "Can't add image to the input field (path save failed)",
    ),
    ("클립보드가 비어있거나 읽을 수 없음", "Clipboard is empty or unreadable"),
    // ── session_view.rs · 오버레이(시계·달력)를 아직 못 켜는 자리(pytmux-366) ──
    ("아직 화면을 받지 못했습니다 — 잠시 뒤 다시 시도하세요", "No frame yet — try again in a moment"),
    // 원격 탭 — 파일은 이 상자에 생기므로 `scp` 로 옮긴 뒤 저쪽 경로를 붙인다.
    // ⚠ 「중…」 줄만 정본과 다르다: 정본은 `(ESC 로 빠져나가기)` 를 붙이는데 그건 그동안
    //   키를 막기 때문이다(`_pasting` 가드). 여기서는 스레드로 나가 아무것도 안 막으므로
    //   빠져나갈 것이 없다 — 없는 길을 안내하지 않는다.
    ("클립보드 붙여넣기 중… 잠시만요", "Pasting clipboard… please wait"),
    (
        "클립보드 이미지 → 원격 전송 후 경로 붙여넣기: {path}",
        "Clipboard image → transferred to remote, pasted path: {path}",
    ),
    (
        "이미지 원격 전송 실패(scp 오류) — 로컬 경로 붙여넣기: {path}",
        "Image remote transfer failed (scp error) — pasted local path: {path}",
    ),
    // ── session_view.rs · 원격 탭 합치기(G8n) ──
    // 정본 `msg.merge_remote_not_remote`·`msg.merge_remote_no_peers` 그대로(pytmux-595).
    (
        "원격 탭을 보고 있을 때만 원격 탭을 머지할 수 있습니다",
        "You can only merge a remote tab while viewing a remote tab",
    ),
    ("같은 원격 서버의 머지할 다른 탭이 없습니다", "No other tab from the same remote server to merge"),
    ("분할 방향: {dir}", "Split direction: {dir}"),
    // ⚠ 끝값 둘은 `분할 방향: {dir}` 에 끼워지는 낱말이다. 낱말만 한국어로 남으면 그
    //   줄은 반만 영어다 — 명령 도움말(`패널 분할 (-h 좌우 │ · -v/기본 상하 ─)`)이
    //   이미 쓰는 그 낱말로 맞춘다.
    ("좌우 │", "side-by-side │"),
    ("상하 ─", "stacked ─"),
    // ── session_view.rs · 조각을 눌렀을 때(링크·경로) ──
    ("링크를 열었습니다: {url}", "Opened the link: {url}"),
    ("링크를 열지 못했습니다: {url}", "Could not open the link: {url}"),
    ("경로를 복사했다: {path}", "Copied the path: {path}"),
    ("경로를 복사하지 못했습니다: {path}", "Could not copy the path: {path}"),
    ("명령을 복사했습니다: {command}", "Copied the command: {command}"),
    ("명령을 복사하지 못했습니다: {command}", "Could not copy the command: {command}"),
    // ── session_view.rs · 알림 이력 `c`(pytmux-539) ──
    // ── session_view.rs · 재시작(§10-21ⓓ3) ──
    (
        "재시작 안전성 점검 중… (부작용 없는 드라이런)",
        "Checking restart safety… (dry run, no side effects)",
    ),
    // ── session_view.rs · 재시작을 못 하는 서버(pytmux-514 · 정본 `restart.cannot`) ──
    (
        "재시작할 수 없다 — {why}. 창을 닫고 pytmux 를 다시 띄우면 새 코드로 뜬다(그때 패널은 사라진다)",
        "Cannot restart — {why}. Close the window and start pytmux again to run the new code (the panes will be gone then)",
    ),
    ("이 서버는 자기를 다시 띄울 수 없다", "this server cannot relaunch itself"),
    // ── session_view.rs · 프롬프트 점프(pytmux-544 · 정본 `jump.no_scrollback`) ──
    (
        "뛸 프롬프트가 없다 — 이 패널은 스크롤백이 비어 있다(Claude 가 fullscreen 이면 스티키 바를 누르거나 transcript 모드의 이전·다음 프롬프트 키를 쓴다)",
        "No prompt to jump to — this pane has no scrollback (in Claude fullscreen, click its sticky bar or use the transcript mode prompt keys)",
    ),
    (
        "전체 재시작 — 클라를 다시 띄웠습니다 (pid {pid})",
        "Full restart — relaunched the client (pid {pid})",
    ),
    ("전체 재시작 취소: {why}", "Full restart cancelled: {why}"),
    ("서버를 재시작합니다 (셸은 유지됩니다)", "Restarting the server (shells survive)"),
    // ── session_view.rs · if-shell/run-shell 이 끝났을 때 ──
    ("조건이 실패했습니다(코드 {code})", "The condition failed (code {code})"),
    ("끝났습니다(코드 {code})", "Finished (code {code})"),
    ("모르는 명령입니다: {name}", "Unknown command: {name}"),
    ("조건과 명령을 `|` 로 갈라 적습니다", "Write the condition and the command separated by `|`"),
    // ── session_view.rs · set-hook 한 줄 ──
    ("훅 {event} → {command}", "Hook {event} → {command}"),
    ("훅 {event} 를 풀었습니다", "Unset hook {event}"),
    ("그런 훅이 없습니다", "No such hook"),
    (
        "훅은 <이벤트> <명령> 또는 -u <이벤트> 로 적습니다",
        "Write a hook as <event> <command>, or -u <event>",
    ),
    // ── session_view.rs · 쓰는 법을 되돌려 주는 한 줄들 ──
    // (`display-popup` 사용법은 정본처럼 판에 영어 원문 두 줄로 뜬다 — pytmux-664 ② · 옮길 글 없음.)
    // 팔레트에서 인자를 **이어 칠 수 있다**는 힌트. `{q}` 는 물음 판이 쓰는 그 문구다.
    ("{q} (이어서 치기)", "{q} (type it inline)"),
    // ── session_view.rs · 보일 것이 없을 때 ──
    // `막힌 호출` = "Denied call"(en_claude.rs)에 맞춘다 — 같은 판의 두 낱말이다.
    // pytmux-468: 서버가 짓는 판의 문구와 **같은 글자**라야 한다(그 판을 두 클라가
    // 같이 그린다) — 정본 카탈로그가 정본이고 여기는 그것을 따른다.
    ("보여 줄 플랜도 거부도 없다", "No plan or denial to show"),
    ("… (잘림)", "… (truncated)"),
    // ── session_view.rs · 아직 못 그리는 화면 모양(설계 §8-5) ──
    // 이 파일의 다른 막다른 길 문구와 **같은 문형**으로 둔다 — 두 막다른 길이 다른
    // 말을 하면 사용자는 둘을 다른 고장으로 읽는다.
    (
        "이 화면 모양({kind})은 이 클라에서 아직 못 그립니다 — 터미널 클라(pytmux)에서 쓰세요",
        "This screen kind ({kind}) cannot be drawn in this client yet — use the terminal client (pytmux)",
    ),
    // ── session_view.rs — render_search_results(pytmux-27) ──
    // ── session_view.rs — 커서 판(pytmux-375) ──
    ("미리보기", "Preview"),
    // 두께 줄이 `block` 에서 흐린 이유. 값 대신 **왜 없는지**를 적는 자리라, 영어도
    // 「반전한다」를 그대로 옮긴다 — 그것이 두께를 줄 자리가 없는 진짜 이유다.
    (
        "채운 네모는 칸을 반전합니다 — 두께를 줄 자리가 없습니다",
        "the filled block inverts the cell — there is no edge to thicken",
    ),
    // ── session_view.rs · 고른 글꼴이 이 상자에 없을 때(pytmux-408 ③) ──
    (
        "글꼴 «{name}» 이 이 상자에 없습니다 — 기본 글꼴로 그립니다",
        "font «{name}» is not on this box — drawing with the default",
    ),
    // ── mono_font.rs · 고른 글꼴이 고정폭이 아닐 때(pytmux-832 — 받아들이되 말한다) ──
    (
        "글꼴 «{name}» 은 고정폭이 아닙니다 — 글자가 칸에 안 맞아 커서·줄 끝이 어긋날 수 있습니다",
        "font «{name}» is not monospaced — glyphs will not fit the cells, so the cursor and line ends may drift",
    ),
    // ── session_view.rs · 설정 파일 bind 경고가 셋을 넘을 때(pytmux-607 · 정본 `msg.config_warn_more`) ──
    (" 외 {n}건", " +{n} more"),
    // ── 명령 줄의 이번 판 켜고끄기·탭 번호(pytmux-572 · 정본 `msg.*` 카탈로그와 같은 글) ──
    ("비활성 패널 흐리게 {state}", "Inactive-pane dim {state}"),
    ("비활성 패널 흐리게 세기 {ratio}", "Inactive-pane dim strength {ratio}"),
    ("세기는 0~0.8 사이 숫자여야 합니다", "Strength must be a number between 0 and 0.8"),
    ("붙여넣기 시 테두리 제거 {state}", "Strip pane borders on paste {state}"),
    ("탭 번호 범위 초과: {v}", "Tab number out of range: {v}"),
    ("사용법: window-size [smallest|latest|largest|focused]", "Usage: window-size [smallest|latest|largest|focused]"),
    ("사용법: history-limit <행수 100~100000>", "Usage: history-limit <rows 100-100000>"),
    ("마우스 진단 로그: {path}", "Mouse debug log: {path}"),
];
