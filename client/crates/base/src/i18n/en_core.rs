//! `base` 문자열의 영어 번역. 키는 **한국어 원문 그대로**다
//! (모듈 문서 [`crate::i18n`] — 원문이 키라서 ko 는 표가 필요 없다).
//!
//! 규약:
//! - 원문을 코드에서 지우면 여기 줄도 같이 지운다(고아 줄은 조용히 죽은 무게다).
//! - `{name}` 꼴 자리는 양쪽에 같은 이름으로 둔다([`crate::i18n::tf`] 가 채운다).
//! - 명령 이름·서버 어휘(`split-window`·`on`/`off` 등)는 싣지 않는다 — 번역 대상이 아니다.
//! - 같은 원문이 여러 파일에서 나오면 **첫 등장 파일 아래 한 줄**만 둔다(중복 키는
//!   `en_tables_have_no_duplicate_keys` 가 잡는다).

pub static EN: &[(&str, &str)] = &[
    // ── lang 명령 자체의 표면(파이썬 `lang.changed`/`lang.usage` 와 같은 문구) ──
    ("언어: {name}", "Language: {name}"),
    ("언어", "Language"),
    // ── block.rs ──
    ("{cmd} · {state} · {n}줄", "{cmd} · {state} · {n} lines"),
    // ── chrome.rs ──
    ("알림", "Notices"),
    ("서버", "Server"),
    ("시계", "Clock"),
    ("달력", "Calendar"),
    ("전체 화면", "Full screen"),
    // ── keys.rs — InputMode::badge ──
    // 정본 `i18n.py` 의 `ui.cmd_mode_badge` 와 같은 짝이다(꼬리 공백만 다르다).
    ("CMD(←↑↓→ 이동, : 명령)", "CMD(←↑↓→ move, : cmd)"),
    // ── keymap.rs — Action::label ──
    // 글자 배율 셋(§10-21ⓐ) — 액션 이름 둘 + 되돌리기.
    ("글자 크게", "Larger text"),
    ("글자 작게", "Smaller text"),
    ("글자 크기 기본", "Reset text size"),
    ("좌우 분할", "Split left/right"),
    ("상하 분할", "Split top/bottom"),
    ("패널 닫기", "Kill pane"),
    ("새 탭", "New tab"),
    ("새 탭 (Claude Code)", "New tab (Claude Code)"),
    ("탭 닫기", "Kill tab"),
    ("탭 닫기 (앱까지)", "Close tab (with apps)"),
    ("다음 탭", "Next tab"),
    ("이전 탭", "Previous tab"),
    ("직전 탭", "Last tab"),
    ("번호로 탭", "Tab by number"),
    ("번호로 비고정 탭", "Unpinned tab by number"),
    ("번호로 고정 탭", "Pinned tab by number"),
    ("다시 그리기", "Redraw"),
    ("줌", "Zoom"),
    ("다음 패널", "Next pane"),
    ("직전 패널", "Last pane"),
    ("레이아웃 순환", "Cycle layout"),
    ("패널 회전", "Rotate panes"),
    ("패널 교환", "Swap pane"),
    ("새 탭으로", "Break to new tab"),
    ("패널 이동", "Select pane"),
    ("패널 크기", "Resize pane"),
    ("탭 고정", "Pin tab"),
    ("버퍼 붙여넣기", "Paste buffer"),
    // ⚠ 위와 **다른 기능**이다 — 저쪽은 서버가 든 버퍼, 이쪽은 이 상자의 OS 클립보드다
    //   (`Action::PasteClipboard` 문서). 영어도 그 갈림이 보이게 적는다.
    ("클립보드 붙여넣기", "Paste clipboard"),
    // 커서 판(pytmux-375) — 판 제목이자 `Action::ShowCursor` 의 라벨이다(같은 낱말).
    ("커서", "Cursor"),
    // `font` 명령의 라벨(pytmux-678 · `Action::FontPrompt`).
    ("글꼴", "Font"),
    ("키 도움말", "Key help"),
    ("탭 스위처", "Tab switcher"),
    ("트리(개요)", "Tree (overview)"),
    ("버퍼 선택", "Choose buffer"),
    ("탭 이름변경", "Rename tab"),
    ("탭 이동", "Move tab"),
    ("명령 팔레트", "Command palette"),
    ("설정", "Settings"),
    ("서버 종료", "Kill server"),
    ("서버 재시작", "Restart server"),
    ("원격 붙이기", "Remote attach"),
    ("원격 새 탭", "Remote new tab"),
    ("원격 떼기", "Remote detach"),
    // 옛 원문(플러그인 관리 판 · pytmux-802 에서 걷힘) — 구판 서버가 보내는 낱말을 위해 남긴다.
    ("플러그인", "Plugins"),
    // 새 낱말(pytmux-816 S17 · 사용자 결정 2026-12-07) — 보이는 글은 «기능» 으로 부른다.
    ("기능", "Features"),
    ("패널 제목 변경", "Rename pane"),
    ("패널 번호", "Pane numbers"),
    ("메뉴", "Menu"),
    ("알림 이력", "Notice history"),
    // §10-21ⓓ — 화면에서 뺀 요약 구역이 판이 됐다.
    ("블록 · Claude 요약", "Blocks · Claude summary"),
    ("블록·Claude 요약", "Blocks · Claude summary"),
    ("블록도 Claude 항목도 없습니다", "No blocks and no Claude items"),
    // `Action::SelectBlocks` 의 라벨(pytmux-18) — 팔레트·메뉴·키 도움말이 같이 쓴다.
    ("블록 고르기", "Select blocks"),
    ("패널에 ESC", "ESC to pane"),
    ("패널에 `", "` to pane"),
    ("패널 동기화", "Sync panes"),
    ("활동 감시", "Monitor activity"),
    ("벨 감시", "Monitor bell"),
    ("자동 이름", "Auto rename"),
    ("패널 제목 항상", "Pane titles always"),
    ("비활성 딤", "Inactive dim"),
    ("스크롤백 비우기", "Clear scrollback"),
    ("고른 탭 옮기기", "Move chosen tab"),
    ("탭 교환", "Swap tab"),
    ("탭 고정 해제", "Unpin tab"),
    ("패널 캡처", "Capture pane"),
    ("패널 캡처(스크롤백 전체)", "Capture pane (entire scrollback)"),
    ("패널 출력 파이프", "Pipe pane output"),
    ("패널 합치기", "Join pane"),
    ("버전", "Version"),
    ("재시작 점검", "Restart check"),
    ("릴리스 노트 탭", "Release notes tab"),
    ("원격 탭 머지", "Merge remote tab"),
    ("팝업", "Popup"),
    ("팝업 닫기", "Close popup"),
    ("셸 명령", "Shell command"),
    ("조건부 셸", "Conditional shell"),
    ("메시지 표시", "Display message"),
    ("설정 다시 읽기", "Reload config"),
    ("옵션 설정", "Set option"),
    ("옵션 보기", "Show options"),
    ("훅 걸기", "Set hook"),
    ("인자 고르기", "Choose arguments"),
    ("패널 동기화 정하기", "Set pane sync"),
    ("감시 정하기", "Set monitoring"),
    ("자동 이름 정하기", "Set auto rename"),
    ("서버 옵션 정하기", "Set server option"),
    ("패널 제목 줄 정하기", "Set pane border status"),
    // 판 제목 — 영어 짝이 없어 en 에서도 한국어로 보였다(pytmux-571 의 판 내용 자가 잡았다 · 정본 `Search all`).
    ("전역 검색", "Search all"),
    ("훅 보기", "Show hooks"),
    ("키 주입", "Send keys"),
    ("키 바인딩", "Bind key"),
    ("키 바인딩 해제", "Unbind key"),
    ("레이아웃 프리셋", "Layout presets"),
    ("탭 배치 저장", "Save tab layout"),
    ("탭 배치 불러오기", "Load tab layout"),
    ("탭 배치 → 새 탭", "Tab layout → new tab"),
    ("전체 배치 저장", "Save full layout"),
    ("전체 배치 복원", "Restore full layout"),
    ("패널 되살리기", "Respawn pane"),
    ("다음", "Next"),
    ("이전", "Previous"),
    ("처음", "First"),
    ("끝", "Last"),
    ("접기/펴기", "Collapse/expand"),
    ("플랜/거부", "Plan/rejections"),
    ("스크롤", "Scroll"),
    ("이전 프롬프트로", "To previous prompt"),
    ("다음 프롬프트로", "To next prompt"),
    ("작성창", "Composer"),
    ("상태 (서버·세션)", "Status (server·session)"),
    ("프롬프트 클리어", "Prompt clear"),
    ("재접속", "Reconnect"),
    ("전체 재시작", "Restart all"),
    ("완전 재시작", "Cold restart"),
    (
        "서버와 pty-host를 완전히 종료하고 다시 시작합니다. 모든 라이브 셸과 작업이 사라집니다. 계속할까요?",
        "Shut down the server and PTY host completely, then start again. All live shells and jobs will be lost. Continue?",
    ),
    ("종료", "Quit"),
    // ── keymap.rs — EnumOpt/TabMove/ServerOpt ──
    ("VT 파서", "VT parser"),
    ("창 크기 규칙", "Window size rule"),
    ("스크롤백 행 수", "Scrollback rows"),
    ("탭 왼쪽으로", "Tab left"),
    ("탭 오른쪽으로", "Tab right"),
    ("탭 맨 앞으로", "Tab to front"),
    ("탭 맨 뒤로", "Tab to back"),
    ("단일 테두리", "Single border"),
    ("갱신 모으기", "Coalesce repaints"),
    ("빈 서버 종료", "Exit when empty"),
    ("exit! 처리", "Claude exit!"),
    ("셸 통합", "Shell integration"),
    ("고정 프롬프트 바", "Pinned prompt bar"),
    ("재시작 뒤 Claude 세션 자동 리줌", "Auto-resume Claude sessions after a restart"),
    ("중첩 자동 attach", "Nested auto attach"),
    ("Windows 마우스 이동", "Windows mouse motion"),
    // ── keymap.rs — MENU(소비는 뷰 쪽 `t(entry.label)`) ──
    ("패널 분할 │ (좌우)", "Split pane │ (left/right)"),
    ("패널 분할 ─ (상하)", "Split pane ─ (top/bottom)"),
    ("패널 줌 토글 ⛶", "Toggle pane zoom ⛶"),
    ("패널 회전 ↻", "Rotate panes ↻"),
    ("패널 교환 (다음 패널과)", "Swap pane (with next)"),
    ("패널 → 새 탭으로 분리", "Break pane → new tab"),
    ("새 탭에서 Claude Code 실행", "New tab running Claude Code"),
    ("패널 → 다른 탭에 합치기 (join-pane <탭>)", "Join pane → another tab (join-pane <tab>)"),
    (
        "원격 탭 → 현재 탭에 pane 으로 머지 (같은 서버)",
        "Merge remote tab into this tab as a pane (same server)",
    ),
    ("레이아웃 프리셋…", "Layout presets…"),
    ("프롬프트 단위 클리어 토글", "Toggle per-prompt clear"),
    ("레이아웃 저장(현재 탭)", "Save layout (this tab)"),
    ("레이아웃 불러오기(현재 탭 덮어쓰기)", "Load layout (overwrite this tab)"),
    ("레이아웃 불러오기(새 탭)", "Load layout (into a new tab)"),
    ("다음 레이아웃 프리셋", "Next layout preset"),
    // 파이썬 `menu.search` 와 같은 문구.
    ("스크롤백 검색", "Search scrollback"),
    ("검색 반복 ↑", "Repeat search ↑"),
    ("검색 반복 ↓", "Repeat search ↓"),
    // `/` 물음의 문구(파이썬 `search.prompt_up` 동형).
    ("search ↑ (이전 방향)", "search ↑ (previous)"),
    ("패널 삭제 ✕", "Kill pane ✕"),
    ("입력 동기화 토글", "Toggle input sync"),
    ("탭 이름 변경", "Rename tab"),
    ("탭 삭제", "Kill tab"),
    ("탭 고정 토글 (오른쪽 구역으로)", "Toggle tab pin (to right section)"),
    ("탭 선택기(트리)", "Tab picker (tree)"),
    ("마우스 제스처 도움말", "Mouse gesture help"),
    ("명령 입력", "Enter command"),
    ("⚙ 설정…", "⚙ Settings…"),
    ("detach (앱 종료, 셸 유지)", "detach (quit app, keep shells)"),
    ("서버 종료 (모든 탭/셸 종료)", "Kill server (kills all tabs/shells)"),
    // ── keymap.rs — LAYOUT_PRESETS(소비는 뷰 쪽) ──
    ("바둑판 tiled", "Tiled"),
    ("가로 균등 even-horizontal", "Even horizontal"),
    ("세로 균등 even-vertical", "Even vertical"),
    ("메인 세로 main-vertical", "Main vertical"),
    ("메인 가로 main-horizontal", "Main horizontal"),
    // ── keymap.rs — key_help_lines ──
    // 정본 `klist.p_d`(pytmux-595).
    ("detach", "Detach"),
    ("패널에 Ctrl+B 보내기", "Send Ctrl+B to pane"),
    ("── esc 모드 ──", "── esc mode ──"),
    ("패널에 ESC (모드 없이)", "ESC to pane (no mode)"),
    ("이 화면", "This screen"),
    ("── 스크롤 모드 ──", "── scroll mode ──"),
    ("스크롤백 이동", "Move through scrollback"),
    ("라이브로 복귀", "Back to live"),
    // 블록 선택 모드(pytmux-18).
    ("── 블록 선택 모드 ──", "── block select mode ──"),
    ("한 블록씩 이동", "Move one block at a time"),
    ("고른 블록 전체 복사", "Copy the whole block selection"),
    ("고른 블록 접기·펼치기", "Toggle folding for the picked block"),
    ("패널의 접힘 모두 풀기", "Unfold all blocks in the pane"),
    ("대체 화면에서는 블록을 접거나 펼칠 수 없습니다", "Block folding is unavailable on the alternate screen"),
    ("블록 선택 범위 늘리기·줄이기", "Extend or shrink the block selection"),
    ("프롬프트 복사", "Copy prompt"),
    ("응답 복사", "Copy response"),
    ("블록 전체 복사", "Copy entire block"),
    ("프롬프트만 복사", "Copy the prompt only"),
    ("응답만 복사", "Copy the response only"),
    (
        "이 블록은 프롬프트와 응답의 경계를 모릅니다",
        "The boundary between the prompt and response is unknown for this block",
    ),
    ("범위에서는 전체 복사만 됩니다", "Only whole-block copying is available for a block range"),
    ("고르기 끝", "Done selecting"),
    // Claude 프롬프트 입력박스 직접 선택·편집(pytmux-862) — 정본 `klist.c_*`·`kkey.c_*`·`klist.sub_claude` 의 en.
    (
        "── Claude 프롬프트 입력박스 (직접 선택·편집) ──",
        "── Claude prompt input box (direct select & edit) ──",
    ),
    ("한 글자씩 고르기", "Select one character at a time"),
    ("낱말 단위로 고르기", "Select word by word"),
    ("줄 처음·끝까지 고르기", "Select to line start / end"),
    ("윗줄·아랫줄 같은 자리까지 고르기", "Select to the same spot on the line above / below"),
    ("글 처음·끝까지 고르기", "Select to prompt start / end"),
    ("전체 선택(set claude-edit-ctrl-a)", "Select all (set claude-edit-ctrl-a)"),
    (
        "고른 글 복사(선택이 없으면 종전대로 패널로)",
        "Copy the selection (no selection: sent to the pane as before)",
    ),
    ("고른 글 잘라내기", "Cut the selection"),
    ("고른 글 지우기", "Delete the selection"),
    ("글자 입력", "Typing"),
    ("고른 글을 친 글로 바꾸기", "Replace the selection with what you type"),
    ("바로 앞 직접 편집 되돌리기", "Undo the last direct edit"),
    ("클릭 · 드래그 · 두 번 클릭", "Click · drag · double-click"),
    (
        "커서 옮기기 · 고르기 · 낱말 고르기(입력박스 안)",
        "Move the cursor · select · select a word (inside the input box)",
    ),
    ("── 마우스 ──", "── mouse ──"),
    // MOUSE_GESTURES — 정본 `keys.g_*` 여섯의 ko/en 을 첫 ` — ` 에서 가른 것 그대로(pytmux-652).
    ("휠", "Wheel"),
    ("스크롤백 스크롤 · 클릭 — 패널 포커스", "scroll scrollback · Click — focus pane"),
    ("경계선 드래그", "Drag divider"),
    ("패널 크기 조절", "resize panes"),
    ("패널 헤더(위 테두리) 드래그", "Drag pane header (top border)"),
    (
        "패널을 들어 다른 패널과 swap · 탭으로 이동 · [+]에 놓아 새 탭",
        "pick up the pane: swap with another · move to a tab · drop on [+] for a new tab",
    ),
    ("왼쪽 드래그", "Left-drag"),
    (
        "텍스트 선택 → 클립보드 복사(최소 이동 mouse-drag-threshold)",
        "select text → copy to clipboard (minimum travel: mouse-drag-threshold)",
    ),
    ("Shift+드래그", "Shift+drag"),
    (
        "내부 앱에 마우스 전달(에디터 패널 스플리터 등)",
        "forward the drag to the app inside (e.g. an editor's pane splitter)",
    ),
    ("탭 드래그", "Drag tab"),
    ("탭 재정렬 · 패널 위로 끌어 분할", "reorder · drop onto a pane to split"),
    ("── 사용자 키 바인딩 ──", "── user key bindings ──"),
    // 확인 화면의 **버튼 두 개**(screens.rs `confirm_buttons`). 2026-07-31 라이브 컷에서
    // 제목·물음만 영어이고 버튼만 한국어로 남아 있는 것이 잡혔다 — 되돌릴 수 없는 것
    // 앞의 화면이라 어느 쪽이 '아니오'인지 못 읽으면 그 화면의 취지가 무너진다.
    //
    // ☠ **그때 설명만 적고 항목을 안 넣었다**(§10-21ⓖ2 — 2026-08-03 에 제보로 다시 왔다).
    //   `닫기` 는 아래에 있었는데 `취소` 가 없어, 판이 `Close` + `취소` 로 반쯤 영어였다.
    //   이제 **그려진 프레임에 한글이 남는지**를 재는 오라클이 이 자리를 지킨다
    //   (`gui` 의 `no_korean_survives_on_the_confirm_screen`).
    ("취소", "Cancel"),
    ("재시작", "Restart"),
    // 확인 판의 안내줄 — 정본 `screen.confirm_sub` 그대로(pytmux-648).
    (
        "(←→ 이동 · Enter 확정 · y/n · Esc 취소)",
        "(←→ move · Enter confirm · y/n · Esc cancel)",
    ),
    // ── 설정 줄 이름 · 값 낱말(정본 setting.*/setval.* — gen_setting_labels.py) ──
    ("setting\u{0004}비활성 패널 흐리게", "Dim inactive panes"),
    ("setting\u{0004}패널 헤더 표시", "Pane header"),
    ("setting\u{0004}단일 패널 테두리", "Single-pane border"),
    ("setting\u{0004}탭 바 표시", "Tab bar"),
    ("setting\u{0004}흐리게 세기", "Dim strength"),
    // GUI 만의 줄(§10-21ⓐ) — 정본에 짝이 없어 이름도 번역도 우리가 짓는다.
    ("setting\u{0004}글자 크기 배율", "Text size"),
    // 같은 부류(pytmux-408) — 정본의 글꼴은 호스트 단말의 것이라 저쪽에 짝이 없다.
    ("setting\u{0004}고정폭 글꼴", "Monospace font"),
    // 같은 부류 — 한글·CJK 글자만 그리는 글꼴(2026-11-30).
    ("setting\u{0004}한글·CJK 글꼴", "Korean/CJK font"),
    // 같은 부류(pytmux-792 S3) — 커서 아래 리가처(kitty `disable_ligatures`).
    ("setting\u{0004}리가처 끄기", "Disable ligatures"),
    // 커서 넷도 GUI 만의 줄이다(`pytmux/pytmux-161`) — 정본의 커서는 호스트 단말의 것이라
    // 저쪽에 짝이 없다.
    ("setting\u{0004}커서 모양", "Cursor shape"),
    // 두께(`pytmux/pytmux-375` ⓑ) — 제보의 낱말은 「높이」였지만 `bar` 에서는 그것이
    // 가로 폭이라, 넷을 한 낱말로 옳게 덮는 것은 「두께」뿐이다(`Config` 머리말).
    ("setting\u{0004}커서 두께(px)", "Cursor thickness (px)"),
    ("setting\u{0004}커서 색", "Cursor color"),
    // 캔버스 색(pytmux-786) — 테마와 그 위에 얹는 색별 덮어쓰기 넷. 정본에 짝이 없다.
    ("setting\u{0004}색 테마", "Color theme"),
    ("setting\u{0004}16색 덮어쓰기", "Palette overrides (16 colors)"),
    ("setting\u{0004}기본 글자색", "Default foreground"),
    ("setting\u{0004}기본 배경색", "Default background"),
    ("setting\u{0004}선택 배경색", "Selection background"),
    ("setting\u{0004}커서 깜빡임", "Cursor blink"),
    ("setting\u{0004}커서 깜빡임 주기(ms)", "Cursor blink interval (ms)"),
    // ⛔ 모양의 값(`hollow`·`block`·`underline`·`bar`)은 **안 옮긴다** — 설정 파일에
    //   그 철자로 적는 기술 값이라, 옮기면 화면에서 본 낱말로는 파일을 못 쓴다
    //   (`vi`·`pyte`·`native` 와 같은 규칙 · `SETTING_VALUE_LABELS` 머리말).
    ("setting\u{0004}상태줄 위치", "Status bar position"),
    ("setting\u{0004}원격 탭 제목", "Remote tab title"),
    ("setting\u{0004}언어", "Language"),
    ("setting\u{0004}prefix 키", "Prefix key"),
    ("setting\u{0004}마우스", "Mouse"),
    ("setting\u{0004}드래그 복사(외곽선 없이)", "Drag-to-copy (no borders)"),
    ("setting\u{0004}드래그 인정 최소 이동(칸)", "Drag threshold (cells)"),
    ("setting\u{0004}모호폭 문자 처리", "Ambiguous-width chars"),
    ("setting\u{0004}복사 시 접힌 줄 펴기", "Unwrap folded lines on copy"),
    (
        "setting\u{0004}앱의 복사를 클립보드에(OSC 52)",
        "App copies reach the clipboard (OSC 52)",
    ),
    ("setting\u{0004}Claude 프롬프트 편집 키 번역", "Translate Claude prompt editing keys"),
    ("setting\u{0004}Claude 프롬프트 실행 취소 키", "Claude prompt undo key"),
    ("setting\u{0004}Claude 프롬프트 Shift 선택", "Claude prompt Shift selection"),
    ("setting\u{0004}Claude 프롬프트 Ctrl+A", "Claude prompt Ctrl+A"),
    ("setting\u{0004}탭으로 쓰는 스크롤 UI", "Tap-driven scroll UI"),
    ("setting\u{0004}복사 모드 키", "Copy-mode keys"),
    ("setting\u{0004}붙여넣기 테두리 제거", "Strip pane borders on paste"),
    ("setting\u{0004}휠 스크롤백(1007)", "Wheel scrollback (1007)"),
    ("setting\u{0004}터미널 제목 설정", "Set terminal title"),
    ("setting\u{0004}OS 알림(벨·Claude 턴 끝)", "Desktop notifications (bell, Claude turn end)"),
    ("setting\u{0004}리페인트 합치기", "Coalesce repaints"),
    ("setting\u{0004}중첩 자동 승격", "Nested auto-attach"),
    ("setting\u{0004}Windows 마우스 이동 추적", "Windows mouse motion"),
    ("setting\u{0004}세션 0개 시 종료", "Exit on empty"),
    ("setting\u{0004}Claude exit! 로 탭 닫기", "Close tab on Claude exit!"),
    ("setting\u{0004}셸 통합 자동 주입", "Auto shell integration"),
    ("setting\u{0004}Claude 최근 프롬프트 고정 바", "Pin latest Claude prompt"),
    ("setting\u{0004}재시작 뒤 Claude 세션 자동 리줌", "Auto-resume Claude sessions after a restart"),
    ("setting\u{0004}새 패널 시작 경로", "New-pane start path"),
    ("setting\u{0004}Claude 탭 실행 명령(esc c)", "Claude tab command (esc c)"),
    ("setting\u{0004}상태줄 갱신 주기(초)", "Status update interval (s)"),
    ("setting\u{0004}VT 파서 백엔드", "VT parser backend"),
    ("setting\u{0004}창 크기 규칙", "Window size rule"),
    ("setting\u{0004}스크롤백 행 수(새 패널부터)", "Scrollback rows (new panes)"),
    // 퀵 터미널 셋(pytmux-790 S3) — GUI 만의 줄이라 정본에 짝이 없다. 가장자리 값
    //   (`top`·`bottom`·`left`·`right`)은 정본 `setval` 낱말 표가 정한다(`SETTING_VALUE_LABELS`).
    ("setting\u{0004}퀵 터미널 위치", "Quick terminal position"),
    ("setting\u{0004}퀵 터미널 크기(%)", "Quick terminal size (%)"),
    ("setting\u{0004}퀵 터미널 자동 숨김", "Quick terminal auto-hide"),
    // 보안 키보드 입력(pytmux-794 S1) — GUI 만의 줄(정본에 짝이 없다 · `NO_CANON_LABEL`). 설정 판의
    //   줄 이름은 `SETTING_LABELS` 의 글 그대로라 메뉴 줄(«보안 키보드 입력 (macOS)» · 띄어쓰기 있음)과
    //   열쇠가 다르다 — 그 줄만 있고 이 줄이 없어서 영어 화면의 설정 판에 한국어로 남았다(2026-12-08 맥 실측).
    ("setting\u{0004}보안 키보드 입력(macOS)", "Secure Keyboard Entry (macOS)"),
    // Claude 범주의 줄들 — 정본 영어는 `pytmuxlib/spec/i18n_modules.json` 의 `setting.*` 에 있다
    //   (기능 카탈로그라 `i18n_core.json` 만 읽는 정본 대조 픽스처가 못 본다). 영어 화면에서 한국어로
    //   남던 것을 `config::tests::every_setting_label_has_an_english_name` 이 잡았다(2026-12-08).
    // pytmux-882: 옛 «Claude 설정…» 링크 대신 그 팝업에서 남은 셋(정본 `setting.*` 영어 그대로).
    ("setting\u{0004}auto 모드에서 yes/no 자동 «예»", "Auto-«Yes» on yes/no in auto mode"),
    ("setting\u{0004}Claude 화면 깨짐 자동 완화", "Auto-mitigate Claude screen corruption"),
    ("setting\u{0004}프롬프트 단위 클리어(활성 패널)", "Per-prompt clear (active pane)"),
    ("setting\u{0004}Claude 모델/컨텍스트…", "Claude model/context…"),
    ("setting\u{0004}Claude 토큰 사용량…", "Claude token usage…"),
    ("setting\u{0004}입력 동기화", "Synchronize input"),
    ("setting\u{0004}활동 모니터", "Activity monitor"),
    ("setting\u{0004}벨 모니터", "Bell monitor"),
    ("setting\u{0004}탭 자동 이름", "Tab auto-rename"),
    ("setting\u{0004}상태줄 왼쪽 포맷", "Status-left format"),
    ("setting\u{0004}상태줄 오른쪽 포맷", "Status-right format"),
    ("setting\u{0004}상태줄 배경색", "Status background"),
    ("setting\u{0004}상태줄 글자색", "Status foreground"),
    ("setting\u{0004}키 바인딩 목록…", "Key bindings…"),
    ("setval\u{0004}항상", "always"),
    ("setval\u{0004}자동", "auto"),
    ("setval\u{0004}아래", "bottom"),
    ("setval\u{0004}English", "English"),
    ("setval\u{0004}한국어", "Korean"),
    ("setval\u{0004}왼쪽", "left"),
    ("setval\u{0004}꺼짐", "off"),
    ("setval\u{0004}켜짐", "on"),
    ("setval\u{0004}오른쪽", "right"),
    ("setval\u{0004}Shift 로", "on Shift"),
    ("setval\u{0004}위", "top"),
    ("setting\u{0004}열기", "open"),
    ("setting\u{0004}미설정", "unset"),
    ("setting\u{0004}미상(서버)", "unknown (server)"),
    ("setting\u{0004}재시작 시 발효", "takes effect on restart"),
    ("setting\u{0004}이 앱에서는 효과 없음", "no effect in this app"),
    ("예", "Yes"),
    ("아니오", "No"),
    // 확인 판의 **상황별 제목·동사**(정본 `dialog.kill_*` 과 같은 낱말).
    ("닫기", "Close"),
    ("pytmux 종료", "Quit pytmux"),
    ("고정 탭 닫기", "Close pinned tab"),
    // 원격 탭 닫기 = 분리(정본 `dialog.detach_remote_*` · pytmux-601).
    ("원격 탭 분리", "Detach remote tab"),
    (
        "원격 탭 {host} 을(를) 분리할까요? 원격 셸은 그대로 두고 이 탭만 닫힙니다.",
        "Detach remote tab {host}? The remote shell stays running; only this tab closes.",
    ),
    // ★ 확인 물음 넷 — 정본 `dialog.*_msg` 의 ko/en 그대로(pytmux-595).
    ("이 탭을 닫을까요? 탭의 셸이 종료됩니다.", "Close this tab? The tab's shells will end."),
    (
        "이 탭을 닫으면 pytmux 가 종료됩니다(모든 셸 종료). 닫을까요?",
        "Closing this tab will quit pytmux (all shells end). Close?",
    ),
    (
        "이것이 마지막 로컬 탭입니다. 닫으면 pytmux 가 종료되고(모든 셸 종료) 열려 있는 원격 탭 보기도 함께 끊깁니다. 닫을까요?",
        "This is the last local tab. Closing it quits pytmux (all shells end) and also disconnects your open remote tab views. Close?",
    ),
    // ⚠ 종전 열쇠는 `{name}` 없는 옛 글이라 **실제 물음과 짝이 안 맞았다** — 영어 판에서 이 물음이
    //   한국어로 떴다(`t(match …)` 를 i18n 게이트가 못 봐서 · pytmux-595).
    (
        "고정 탭 '{name}' 을(를) 닫을까요? 고정 탭은 상시 유지용입니다 — 탭의 셸이 종료됩니다.",
        "Close pinned tab '{name}'? Pinned tabs are meant to stay — the tab's shells will end.",
    ),
    // "(없음)" 은 en_proto 에 이미 있다(첫 등장 파일 규칙 — 중복 키는 게이트가 잡는다).
    // ── screens.rs — Screen::title ──
    // pytmux-468: 서버가 내는 판 제목과 **같은 글자**라야 한다(정본 카탈로그가 정본).
    ("플랜 · 거부", "Plan · denied"),
    ("탭 전환", "Switch tab"),
    ("트리 (개요)", "Tree (overview)"),
    ("입력", "Input"),
    ("확인", "Confirm"),
    ("명령", "Commands"),
    ("훅", "Hooks"),
    ("인자", "Arguments"),
    ("레이아웃", "Layouts"),
    ("셸 결과", "Shell output"),
    ("프롬프트 작성 (블록 선택 편집)", "Compose prompt (block-select editing)"),
    ("상태", "Status"),
    // ── screens.rs — Screen::hint ──
    ("(아무 키나 닫기 · ↑↓ 스크롤)", "(any key closes · ↑↓ scroll)"),
    // ★ 아래 여섯은 정본 글 그대로다(pytmux-648 · `screen.*_sub`·`*_hint`·`plugins.hint`) — 괄호만
    //   우리 꼬리줄 문법이다.
    (
        "(↑↓ PgUp/PgDn Home/End 이동 · ⏎ 전문 · c 복사 · Esc 닫기)",
        "(↑↓ PgUp/PgDn Home/End move · ⏎ full text · c copy · Esc close)",
    ),
    (
        "(Tab 다음 · Shift+Tab 이전 · Enter 전환 · Esc 취소)",
        "(Tab next · Shift+Tab prev · Enter switch · Esc cancel)",
    ),
    ("(↑↓ 이동 · Enter 그 자리로 · Esc 닫기)", "(↑↓ move · Enter jump there · Esc close)"),
    ("(↑↓ 고르기 · Enter 이동 · Esc 취소)", "(↑↓ choose · Enter go · Esc cancel)"),
    ("(↑↓ 고르기 · Enter 붙여넣기 · Esc 취소)", "(↑↓ choose · Enter paste · Esc cancel)"),
    ("(Enter 확정 · Esc 취소)", "(Enter confirm · Esc cancel)"),
    ("(y / Enter 예 · n / Esc 아니오)", "(y / Enter yes · n / Esc no)"),
    (
        "(타이핑 검색 · ←→/클릭 탭 · ↑↓ 명령 · Home/End 처음·끝 · Tab 채우기 · Enter 선택 · Esc 닫기)",
        "(Type to search · ←→/click tabs · ↑↓ commands · Home/End first·last · Tab complete · Enter select · Esc close)",
    ),
    (
        "(↑↓ 이동 · ←→ 값 변경 · Tab/클릭 카테고리 · Enter 입력/열기 · Esc 닫기)",
        "(↑↓ move · ←→ change · Tab/click category · Enter edit/open · Esc close)",
    ),
    // 커서 판(pytmux-375) — 같은 손인데 **분류가 없어** `Tab` 칸만 뺐다.
    (
        "(↑↓ 고르기 · ←→ 값 · Enter 바꾸기 · Esc 닫기)",
        "(↑↓ choose · ←→ value · Enter change · Esc close)",
    ),
    // ── screens.rs — Screen::title 의 정본 글(pytmux-648 · 자리표는 `Screens::panel_title` 이 채운다) ──
    ("알림 이력 (최근 {n})", "Notice history (last {n})"),
    ("{cmd} 옵션 · ←→ 값 · Enter 실행 · Esc", "{cmd} options · ←→ value · Enter run · Esc"),
    (
        "원격 탭 머지 → {dir} · Enter 선택 · h/v 방향 · Esc",
        "Merge remote tab → {dir} · Enter select · h/v dir · Esc",
    ),
    ("가로 │", "side │"),
    ("세로 ─", "stack ─"),
    (
        "(←→ 메뉴 이동 · ↑↓ 항목 고르기 · Enter 열기/실행 · Esc/F10 뒤로)",
        "(←→ switch menus · ↑↓ choose an item · Enter open/run · Esc/F10 back)",
    ),
    ("(↑↓ 고르기 · Enter 적용 · Esc 취소)", "(↑↓ choose · Enter apply · Esc cancel)"),
    // 저장된 레이아웃 판(pytmux-623) — 정본 `screen.layout_load`·`layout_to_*`·`no_layouts`.
    ("(↑↓ 고르기 · Enter 불러오기 · Esc 취소)", "(↑↓ choose · Enter load · Esc cancel)"),
    ("레이아웃 불러오기", "Load layout"),
    ("레이아웃 → 새 탭", "Layout → new tab"),
    ("레이아웃 → 현재 탭 덮어쓰기", "Layout → overwrite current tab"),
    ("(저장된 레이아웃 없음)", "(no saved layouts)"),
    // 팔레트 인자 자리 후보의 부류(pytmux-621) — 정본 `screen.arg_recent`·`screen.arg_choice`.
    ("arg\u{0004}이전 입력", "recent"),
    ("arg\u{0004}선택지", "choice"),
    // `set` 뒤 옵션 목록의 설명(pytmux-1112) — 정본 `setopt.*`. 나머지 옵션은 설정 이름을 쓴다.
    ("setopt\u{0004}상태줄 표시·줄 수", "Status bar on/off or line count"),
    ("setopt\u{0004}상태줄 추가 줄 포맷(번호 포맷)", "Format of an extra status line (number format)"),
    ("setopt\u{0004}마우스 진단 로그", "Mouse diagnostic log"),
    ("setopt\u{0004}터미널 제목 포맷", "Terminal title format"),
    // `debug-stats` 서버 절반의 「세션」 — 정본 `diag.sessions` 는 복수형이다(pytmux-627 ②).
    ("diag\u{0004}세션", "Sessions"),
    ("(←→ 값 · Enter 실행 · Esc 취소)", "(←→ value · Enter run · Esc cancel)"),
    ("(아무 키나 닫기)", "(any key closes)"),
    (
        "(↑↓ 고르기 · h/v 방향 · Enter 합치기 · Esc 취소)",
        "(↑↓ choose · h/v direction · Enter join · Esc cancel)",
    ),
    (
        "(Enter 전송 · Shift+Enter 줄바꿈 · Esc 메뉴 · Shift+방향키/Ctrl+A 선택)",
        "(Enter send · Shift+Enter newline · Esc menu · Shift+arrows/Ctrl+A select)",
    ),
    ("(←→ 탭·닫기[x] · ↑↓ 항목 · Enter/Esc 닫기)", "(←→ tabs·close[x] · ↑↓ items · Enter/Esc close)"),
    // ── screens.rs — 작성창 const 셋(소비는 뷰 쪽 `t(...)`) ──
    (
        "ESC 메뉴 — : 명령 · Esc 취소 · 그 외 키 편집 복귀",
        "ESC menu — : command · Esc cancel · any other key resumes editing",
    ),
    ("ESC 모드", "ESC mode"),
    ("(빈 내용 — 투입할 것이 없습니다)", "(empty — nothing to inject)"),
    (
        "작성창 적용 확인 실패 — 프롬프트가 작성한 글과 다릅니다(esc Ins 로 다시 고치세요)",
        "Compose apply not confirmed — the prompt differs from the composed text (esc Ins to fix)",
    ),
    (
        "작성창 적용 안 함 — 연 뒤로 프롬프트가 바뀌었습니다(초안은 남았습니다 · esc Ins 로 다시 여세요)",
        "Compose not applied — the prompt changed after it was opened (draft kept · esc Ins to reopen)",
    ),
    // ── screens.rs — Prompt::question ──
    ("탭 이름:", "Tab name:"),
    ("옮길 자리(번호):", "Destination (number):"),
    ("이 패널을 닫을까요?", "Kill this pane?"),
    // 정본 `search.all_prompt`·`menu.search_all` 의 en(pytmux-595 — 영어 판에서 한국어로 떴다).
    ("모든 탭·패널 검색", "Search all tabs/panes"),
    ("서버의 물음:", "Server asks:"),
    ("패널 제목:", "Pane title:"),
    ("맞바꿀 탭 번호:", "Tab number to swap with:"),
    ("출력을 흘릴 명령 (비우면 끄기):", "Command to pipe output to (empty to turn off):"),
    ("합칠 패널이 있는 탭 번호:", "Tab number holding the pane to join:"),
    ("띄울 메시지:", "Message to display:"),
    (
        "새 탭이 시작할 자리 (current · home · 절대경로):",
        "Where new tabs start (current · home · absolute path):",
    ),
    (
        "esc c 가 실행할 명령 (비우면 셸만):",
        "Command esc c runs (empty = plain shell):",
    ),
    (
        "상태줄 왼쪽 (#S 세션 · #I 탭 · #W 이름 · #h 호스트 · %H:%M):",
        "Status line left (#S session · #I tab · #W name · #h host · %H:%M):",
    ),
    (
        "상태줄 오른쪽 (#{pane_title} · #h · %H:%M %Y-%m-%d):",
        "Status line right (#{pane_title} · #h · %H:%M %Y-%m-%d):",
    ),
    (
        "상태줄 배경색 (예: blue · brightblack · 비우면 테마):",
        "Status line background (e.g. blue · brightblack · empty for theme):",
    ),
    ("상태줄 글자색 (비우면 테마):", "Status line foreground (empty for theme):"),
    (
        "커서 색 (예: blue · brightblack · #ff8800 · 비우면 테마):",
        "Cursor color (e.g. blue · brightblack · #ff8800 · empty for theme):",
    ),
    (
        "16색 덮어쓰기 (예: 1=#ff5555 9=#ff6e6e · 비우면 테마):",
        "Palette overrides (e.g. 1=#ff5555 9=#ff6e6e · empty for theme):",
    ),
    (
        "기본 글자색 (예: white · #c0caf5 · 비우면 테마):",
        "Default foreground (e.g. white · #c0caf5 · empty for theme):",
    ),
    (
        "기본 배경색 (예: black · #1a1b26 · 비우면 테마):",
        "Default background (e.g. black · #1a1b26 · empty for theme):",
    ),
    (
        "선택 배경색 (예: blue · #44475a · 비우면 반전):",
        "Selection background (e.g. blue · #44475a · empty for reverse):",
    ),
    (
        "고정폭 글꼴 (예: Cascadia Mono · Consolas · 비우면 자동):",
        "Monospace font (e.g. Cascadia Mono · Consolas · empty for auto):",
    ),
    (
        "한글·CJK 글꼴 (예: D2Coding · Malgun Gothic · 비우면 자동 · Tab 자동완성):",
        "Korean/CJK font (e.g. D2Coding · Malgun Gothic · empty for auto · Tab completes):",
    ),
    ("설정 (예: mouse off · prefix C-a):", "Set option (e.g. mouse off · prefix C-a):"),
    (
        "훅 (client-attached · after-new-window · alert-bell) <명령> · 지우기 -u <이벤트>:",
        "Hook (client-attached · after-new-window · alert-bell) <command> · remove with -u <event>:",
    ),
    ("보낼 키 (예: hello Enter · C-c):", "Keys to send (e.g. hello Enter · C-c):"),
    ("팝업에서 띄울 명령 (비우면 셸):", "Command to run in popup (empty for shell):"),
    ("돌릴 셸 명령:", "Shell command to run:"),
    (
        "조건 | 성공 명령 | 실패 명령(생략 가능) (예: git st | redraw | display-message):",
        "Condition | on success | on failure (optional) (e.g. git st | redraw | display-message):",
    ),
    (
        "바인딩 ([-n] <키> <명령> · 예: r source-file):",
        "Binding ([-n] <key> <command> · e.g. r source-file):",
    ),
    ("풀 키 ([-n] <키>):", "Key to unbind ([-n] <key>):"),
    ("저장할 배치 이름:", "Layout name to save:"),
    ("불러올 배치 이름 (지금 탭을 덮어씁니다):", "Layout name to load (overwrites this tab):"),
    ("불러올 배치 이름 (새 탭으로):", "Layout name to load (into a new tab):"),
    ("새 prefix 키 (C-a · M-x 표기):", "New prefix key (C-a · M-x notation):"),
    (
        "서버와 모든 탭·셸을 종료합니다. 이 pytmux 세션이 끝납니다. 계속할까요?",
        "This kills the server and all tabs/shells. This pytmux session will end. Continue?",
    ),
    (
        "서버를 재시작할까요? (셸은 유지되고 화면이 잠깐 끊깁니다)",
        "Restart the server? (shells survive; the screen blinks briefly)",
    ),
    (
        "서버와 이 클라를 함께 재시작할까요? (셸은 유지됩니다)",
        "Restart the server and this client together? (shells survive)",
    ),
    ("붙을 상자 (host):", "Box to attach to (host):"),
    ("새 셸을 띄울 상자 (host):", "Box to open a new shell on (host):"),
    ("뗄 상자 (host · 비우면 전부):", "Box to detach (host · empty for all):"),
    // ── config.rs — SETTINGS 카테고리(소비는 뷰 쪽 `t(setting.cat)`) 와 표면 ──
    ("표시", "Display"),
    // "동작" 은 설정 카테고리(Behavior)이자 resize-pane 폼의 줄 이름(Action)이다 —
    // 원문이 키라 부딪힌다. 폼 쪽이 평문 키를 갖고, 카테고리는 **문맥 키**(`tc("setcat",…)`,
    // 파이썬 `setcat.동작` 과 같은 갈래)로 파이썬 정본의 낱말(Behavior)을 쓴다.
    ("동작", "Action"),
    ("setcat\u{0004}동작", "Behavior"),
    // "입력" 도 화면 제목(Input)과 카테고리가 겹친다 — 카테고리는 파이썬 정본대로.
    ("setcat\u{0004}입력/키", "Input/Keys"),
    ("상태줄", "Status line"),
    ("고급", "Advanced"),
    // 설정 화면의 **왼쪽 세로 탭**은 파이썬 `setcat.<cat>` 과 같은 낱말을 쓴다(같은 자리에
    // 같은 이름 — `category_i18n.rs` 가 정본 카탈로그와 글자 단위로 대조한다). 평문 키가
    // 이미 같은 값인 「표시」는 폴백으로 충분해 줄을 두지 않는다.
    ("setcat\u{0004}상태줄", "Status bar"),
    ("setcat\u{0004}고급/기능", "Advanced/Features"),
    // «키» 탭(pytmux-592) — 정본 `setcat.키` 와 같은 낱말.
    ("setcat\u{0004}키", "Keys"),
    // ── keymap.rs — 팔레트 탭(파이썬 `cat.<name>`) ──
    ("cat\u{0004}전체", "All"),
    ("cat\u{0004}패널", "Pane"),
    ("cat\u{0004}탭", "Tab"),
    ("cat\u{0004}복사/버퍼", "Copy/Buffer"),
    ("cat\u{0004}설정/기타", "Settings/Misc"),
    ("cat\u{0004}레이아웃", "Layout"),
    ("cat\u{0004}모니터", "Monitor"),
    ("cat\u{0004}탐색", "Navigation"),
    // ── keymap.rs — 메뉴 그룹(파이썬 `menu.group.<g>`) ──
    // 평문 「레이아웃」은 화면 제목이라 복수(Layouts)다 — 그룹 이름은 정본대로 단수.
    ("menugroup\u{0004}패널", "Pane"),
    ("menugroup\u{0004}레이아웃", "Layout"),
    ("menugroup\u{0004}탭", "Tab"),
    ("menugroup\u{0004}도구", "Tools"),
    // 서버 표면이 낸 메뉴 줄 — 문구의 주인이 그 기능이라 정본도 그쪽에서 register 한다.
    ("달력 오버레이 토글(현재 패널 이번 달)", "Toggle calendar overlay (this month on current pane)"),
    ("시계 모드 토글(현재 패널 큰 시계)", "Toggle clock mode (big clock on current pane)"),
    ("(테마)", "(theme)"),
    // `selection-color` 의 빈 값 = 반전(종전 동작 · pytmux-786).
    ("(반전)", "(reverse)"),
    (
        "palette 에서 못 읽은 조각: {bad} (N=#rrggbb · N 은 0–15)",
        "palette: could not read {bad} (use N=#rrggbb · N is 0–15)",
    ),
    // ── color_theme/ghostty.rs — Ghostty 테마 파일(pytmux-889) ──
    (
        "테마를 못 찾았습니다: {name} — 기본 테마로 그립니다 (찾아 본 곳: {tried})",
        "Theme not found: {name} — using the default theme (looked in: {tried})",
    ),
    (
        "테마 파일을 못 읽었습니다: {path} ({err}) — 기본 테마로 그립니다",
        "Could not read the theme file: {path} ({err}) — using the default theme",
    ),
    ("테마 {name} 에서 못 읽어 버린 줄: {lines}", "Theme {name}: dropped unreadable lines: {lines}"),
    (
        "테마 {name}: 같은 이름의 내장 테마 대신 파일을 씁니다 ({path})",
        "Theme {name}: using the file instead of the built-in theme of the same name ({path})",
    ),
    (
        "테마 {name} 에서 pytmux 에 짝이 없어 건너뛴 줄: {keys}",
        "Theme {name}: skipped lines pytmux has no counterpart for: {keys}",
    ),
    (
        "theme 값의 light:/dark: 짝이 맞지 않습니다: {value} — light:X,dark:Y 로 적습니다. 기본 테마로 그립니다",
        "theme: the light:/dark: pair is malformed: {value} — write light:X,dark:Y. Using the default theme",
    ),
    // ⛔ 「(테마)」와 **다른 낱말**이다(pytmux-408) — 색의 빈 값은 «테마가 정한다»이고
    //    글꼴의 빈 값은 «이 상자에 있는 것에서 고른다»다.
    ("(자동)", "(auto)"),
    // ── options.rs — 인자 폼 라벨(소비는 `row_text`) ──
    ("토글", "Toggle"),
    ("켜기", "On"),
    ("끄기", "Off"),
    ("방향", "Direction"),
    ("좌우 분할 │ (-h)", "Split left/right │ (-h)"),
    ("상하 분할 ─ (-v)", "Split top/bottom ─ (-v)"),
    ("이동", "Move"),
    ("◀ 왼쪽", "◀ Left"),
    ("▶ 오른쪽", "▶ Right"),
    ("▲ 위", "▲ Up"),
    ("▼ 아래", "▼ Down"),
    ("줌 토글 ⛶", "Zoom toggle ⛶"),
    ("범위", "Range"),
    ("보이는 영역", "Visible area"),
    ("스크롤백 전체 -S", "Entire scrollback -S"),
    ("동기화", "Sync"),
    ("활동", "Activity"),
    ("벨", "Bell"),
    ("자동이름", "Auto rename"),
    ("비활성흐리게", "Inactive dim"),
    ("테두리제거", "Strip borders"),
    ("흐리게세기", "Dim strength"),
    ("아주 옅게 0.10", "Very light 0.10"),
    ("옅게 0.18", "Light 0.18"),
    ("보통 0.30", "Medium 0.30"),
    ("진하게 0.45", "Strong 0.45"),
    ("단일테두리", "Single border"),
    ("리페인트합치기", "Coalesce repaints"),
    ("중첩자동승격", "Nested auto attach"),
    ("세션0개시종료", "Exit when no sessions"),
    ("exit!처리", "Claude exit!"),
    ("셸통합", "Shell integration"),
    ("고정프롬프트바", "Pinned prompt bar"),
    ("세션자동리줌", "Auto-resume sessions"),
    ("윈도우모션", "Windows mouse motion"),
    ("VT파서", "VT parser"),
    ("공유크기", "Shared size"),
    // ── hooks.rs ──
    (
        "걸어 둔 훅이 없습니다 (set-hook <이벤트> <명령>)",
        "No hooks set (set-hook <event> <command>)",
    ),
    // ── restart.rs ──
    ("서버 re-exec 지원(POSIX·이벤트루프)", "Server re-exec support (POSIX·event loop)"),
    // §10-21ⓔ3 — Windows 서버는 execv 가 없어 pty-host 인수인계로 같은 일을 한다.
    ("서버 재기동 지원(pty-host 인수인계)", "Server relaunch support (pty-host handover)"),
    ("복원할 세션 존재", "Sessions to restore exist"),
    ("상태 직렬화 round-trip", "State serialization round-trip"),
    ("패널 master fd 보유", "Pane master fds held"),
    ("클라 재기동 가능(이진 경로 해석)", "Client relaunch possible (binary path resolved)"),
    ("이진 경로를 못 찾았습니다: {err}", "Could not find binary path: {err}"),
    ("다시 띄우지 못했습니다: {err}", "Failed to relaunch: {err}"),
    // ── diag.rs — `debug-stats` 판(pytmux-457) ──
    // ⚠ 판 제목(`debug-stats`)과 팔레트 이름은 **번역하지 않는다** — 명령 이름이라
    //   옮기면 정본과 이름이 갈리고, 그러면 「어느 명령이 이 판을 열었나」가 끊긴다.
    ("격자", "Grid"),
    ("상주 메모리", "Resident memory"),
    ("이 OS 에서는 못 잽니다", "not measurable on this OS"),
    ("못 쟀습니다", "not measured"),
    ("그리는 쪽", "Drawing"),
    ("그린 프레임", "Frames drawn"),
    ("GUI 프레임 단계", "GUI frame stages"),
    ("뷰 생성", "View build"),
    ("배치·페인트", "Layout and paint"),
    ("표면 획득", "Surface acquire"),
    ("GPU 명령·제출", "GPU encode and submit"),
    ("present 호출", "Present call"),
    ("키→present", "Key to present"),
    ("중앙값", "median"),
    ("프레임 중앙값", "Frame median"),
    ("최댓값", "max"),
    ("최근 표본", "recent samples"),
    ("프레임 시간 표본이 아직 없습니다", "No frame-time samples yet"),
    ("키→화면 중앙값", "Key→screen median"),
    ("키→화면 표본이 아직 없습니다", "No key→screen samples yet"),
    ("글리프 캐시", "Glyph cache"),
    ("씬 원소", "Scene elements"),
    ("그린 칸", "Cells painted"),
    ("붙어 있는 쪽", "Link"),
    ("링크 RTT", "Link RTT"),
    ("아직 표본이 없습니다", "no samples yet"),
    ("보낼 큐 깊이", "Outgoing queue depth"),
    ("탭", "Tabs"),
    ("패널", "Panes"),
    ("판 깊이", "Screen depth"),
    // ⛔ 이 판은 줄을 안 접는다(읽는 판) — **짧게** 옮긴다. 긴 한 줄은 판 밖에서 잘리고
    //    잘린 문장은 없느니만 못하다(실기 컷 2026-09-03).
    ("이 표는 **이 프로세스**를 잽니다.", "This table measures **this process**."),
    (
        "정본의 같은 이름은 파이썬 클라의 힙을 잽니다 — 항목이 1:1 이",
        "The canon command of the same name measures the Python client's",
    ),
    (
        "아닌 것은 그래서입니다(런타임이 다릅니다).",
        "heap — that is why the entries are not 1:1 (different runtimes).",
    ),
    (
        "값이 «자랐다가 멈추는» 모양이면 상시 세금이지 누적이 아닙니다.",
        "Values that grow and then flatten are a standing cost, not a leak.",
    ),
    (
        "계속 자라면 그것이 새 결함입니다.",
        "Values that keep growing are a new defect.",
    ),
    // ── proto/diag.rs — `debug-stats` 판의 **서버 절반**(pytmux-382) ──
    ("서버 쪽", "Server"),
    ("기동 뒤", "up"),
    ("스레드", "threads"),
    ("asyncio 태스크", "asyncio tasks"),
    ("클라", "Clients"),
    ("마지막 수신", "last seen"),
    ("원격 링크", "remote links"),
    ("재연결 중", "reconnecting"),
    // 「세션」은 en_proto 가 이미 든다(중복 키 게이트) — 그쪽 번역을 그대로 쓴다.
    ("스크롤백 행", "scrollback rows"),
    ("산 객체", "Live objects"),
    ("수거", "collections"),
    ("거둔 것", "collected"),
    ("못 거둔 것", "uncollectable"),
    ("프로브 마지막 회차", "probe last run"),
    ("성공", "ok"),
    ("실패", "failed"),
    // ⚠ 서버 절반의 두 글은 정본 `clientdiag.render_server` 의 글 그대로다(해라체여도 — pytmux-595 규칙 ⓐ).
    ("프로브가 아직 한 번도 안 돌았다", "probe has not run yet"),
    ("전", "ago"),
    ("서버가 아직 답하지 않았다", "The server has not answered yet"),
    // ── proto/diag.rs — 단계별 시간 · 루프 지연(pytmux-898 · 정본 `clientdiag.render_perf`) ──
    ("단계별 시간", "Phase timings"),
    ("못 쟀다", "not measured"),
    ("기동 뒤 합 · p50/p95 는 최근 표본", "totals since start · p50/p95 over recent samples"),
    ("PTY 읽기", "PTY reads"),
    ("평균", "avg"),
    ("바깥 칸 합", "Top-level sum"),
    ("이벤트 루프 지연", "Event loop lag"),
    // ── session_view.rs — 붙여넣은 그림의 썸네일(pytmux-472) ──
    ("그림 읽는 중…", "Loading image…"),
    ("그림을 못 읽었습니다", "Could not read the image"),
    // ── lifecycle.rs — 접속 수명(pytmux-585 · 정본 `msg.*` 와 같은 글) ──
    ("pytmux: 서버 재시작 중…", "pytmux: server restarting…"),
    ("pytmux: 서버 재시작 완료 — 재접속됨", "pytmux: server restarted — reconnected"),
    ("pytmux: 재접속됨 — 화면 재동기", "pytmux: reconnected — resyncing screen"),
    ("pytmux: 재접속 중…", "pytmux: reconnecting…"),
    ("pytmux: 재접속 중… (자동 회복)", "pytmux: reconnecting… (auto recovery)"),
    ("pytmux: 재접속 실패 — 네트워크 확인", "pytmux: reconnect failed — check network"),
    ("pytmux: 서버가 종료되었습니다", "pytmux: server has terminated"),
    ("pytmux: 서버 재접속 실패", "pytmux: server reconnect failed"),
    (
        "pytmux: 서버 연결이 끊겼고 재접속에 실패했습니다 — 서버 프로세스가 외부에서 강제 종료됐는지 확인하세요(pythonw 일괄 kill 등)",
        "pytmux: lost the server connection and could not reconnect — check whether the server process was killed externally (e.g. a blanket pythonw kill)",
    ),
    (
        "pytmux: 서버가 인증을 거부했습니다 — 토큰이 맞지 않습니다(다른 사용자의 서버이거나 토큰 파일이 지워졌습니다)",
        "pytmux: the server refused authentication — the token does not match (another user's server, or the token file was removed)",
    ),
    (
        "pytmux: 서버와 프로토콜 버전이 다릅니다(서버 {server} · 클라 {client}) — 서버와 클라를 같은 판으로 맞추세요",
        "pytmux: protocol version differs from the server (server {server} · client {client}) — run the same version of server and client",
    ),
    // ── announce.rs — 화면 낭독기 방송 문장(pytmux-795) ──
    ("새 탭: {name}", "New tab: {name}"),
    ("탭을 닫았습니다. 지금 탭: {name}", "Tab closed. Now on tab: {name}"),
    ("탭 {pos}/{total}: {name}", "Tab {pos} of {total}: {name}"),
    ("패널 {id}", "Pane {id}"),
    ("{mode} 열림", "{mode} opened"),
    ("일반 모드", "Normal mode"),
    ("오류: {text}", "Error: {text}"),
    ("세션 {name}", "Session {name}"),
    ("패널 {pos}/{total}", "Pane {pos} of {total}"),
    // ── announce_text.rs — 패널 본문 낭독(pytmux-795 S2) ──
    ("출력 {n}줄 — 마지막 줄: {last}", "{n} lines of output — last line: {last}"),
    ("패널 낭독 일시중지", "Pane reading paused"),
    ("패널 낭독 재개", "Pane reading resumed"),
    // ── secure_input.rs — 상태줄 자물쇠(pytmux-794) ──
    ("보안 입력", "Secure input"),
    ("보안 입력(대기)", "Secure input (paused)"),
    ("보안 입력(macOS 전용)", "Secure input (macOS only)"),
    // ── keymap.rs — GUI 만의 메뉴 토글·액션 라벨(pytmux-794·795) ──
    ("보안 키보드 입력 (macOS)", "Secure Keyboard Entry (macOS)"),
    ("보안 키보드 입력", "Secure keyboard entry"),
    ("화면 낭독 일시중지", "Pause screen reader"),
    ("화면 낭독 일시중지/재개", "Pause/resume screen reader"),
    // 새 OS 창(pytmux-794 S4) — 액션 라벨·메뉴 줄·팔레트 설명이 같은 낱말이다.
    ("새 창", "New Window"),
    // ── font_features.rs (pytmux-792 S2) ──
    (
        "font-features: 읽지 못한 항목을 버렸습니다 — {items}",
        "font-features: ignored unreadable items — {items}",
    ),
];
