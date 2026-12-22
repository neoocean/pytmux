//! **기능 표면 대장** — 정본의 기능 표면 칸 전수가 GUI 에서 어떻게 되나(pytmux-570 → pytmux-814 S15b).
//!
//! 정본 클라의 기능 진입점은 파이썬 객체를 주고받아 소켓을 못 건넌다. 칸마다 다섯 중 하나다:
//!
//! - [`Cell::Declared`] — 서버가 **선언형 다리**로 나른다(`plugin_surface.<칸>` · `plugin_cells` · `plugin_badges` … —
//!   와이어 이름은 D1 로 역사적 이름 그대로). 값은 다리 이름이고, 그 이름은 정본 서버에 실재해야 한다(픽스처 `bridges`).
//! - [`Cell::Ported`] — 손으로 옮겼다. 값은 `<크레이트 경로>::<그 파일에 있는 낱말>` — 시험이 파일을 열어 본다.
//! - [`Cell::Measured`] — 그 종류의 줄 **하나하나**는 다른 적합성 자가 잰다(값의 모양은 `Ported` 와 같다 — 그 자가
//!   사라지면 운다). S01 골든의 줄 종류에 쓴다.
//! - [`Cell::Missing`] — GUI 에 없다. **이슈 번호 없이는 못 선다** — 그 수에 상한이 있고 R7 의 닫힘 조건은 0 이다.
//! - [`Cell::NotClient`] — 클라에서 할 일이 GUI 에는 없다(사유).
//!
//! 칸 전수는 생성기가 정본에서 뽑는다(`scripts/gen_feature_surface.py` → `feature_surface.json`). 칸은
//! `(축, 열쇠, 기능)` 이다:
//!
//! | 축 | 열쇠 | 기능 칸 | 출처 |
//! |---|---|---|---|
//! | `client` | `clientfeatures` 의 함수 | 그 함수가 부르는 기능 | 정본 클라 → 기능 직접 호출(S12) |
//! | `entry` | `FeatureAppMixin` 의 메서드 | 그 메서드의 기능 | 기능 진입점(종전 `attach_client`) |
//! | `life`·`io`·`screens` | `featurecalls_*` 의 함수 | 그 함수가 부르는 기능 | 서버 → 기능 직접 호출(S09·S10·S11) |
//! | `route` | S11 라우팅 표 이름(`CELLS` …) | 그 표의 기능 | `featurecalls_screens` |
//! | `screen` | 담당 기능 | 화면 id | `featurecalls_screens.SCREEN_OWNERS` |
//! | `golden` | 줄 종류(`command` …) | 줄 | S01 표면 골든 |
//!
//! 기능이 안 걸리는 함수는 기능 칸이 `-` 다. 대장 줄의 열쇠·기능 칸에 `*` 를 쓰면 «그 축의 나머지 전부» 다 —
//! 구체 줄이 먼저고(`cell_of`), **둘 다 `*` 인 줄은 못 쓴다**(그러면 그 축은 무엇이 새로 와도 안 운다).
//! 정본에 칸이 하나 새로 생기면 `feature_surface_ledger.rs` 가 운다.
//!
//! ⚠ «옮겼다» 는 «같게 군다» 가 아니다 — `Ported` 칸의 동작 일치는 칸마다의 적합성 자가 잰다.

#![allow(dead_code)]

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Cell {
    Declared(&'static str),
    Ported(&'static str),
    Measured(&'static str),
    Missing(&'static str),
    NotClient(&'static str),
}

use Cell::{Declared, Measured, NotClient, Ported};

/// (축, 열쇠 또는 `*`, 기능 또는 `*`, 칸, 근거).
pub static LEDGER: &[(&str, &str, &str, Cell, &str)] = &[
    // ══ client — 정본 클라가 기능을 부르는 자리(`clientfeatures`) ═══════════════════════
    // ── 상태 세우기(종전 `attach_client`) — 그 상태가 닿는 다리로 센다 ─────────────────
    ("client", "init_state", "blocks", Ported("proto/src/blocks.rs::caps"), "블록 상태 — `blocks` 메시지를 받는 쪽"),
    ("client", "init_state", "calendar", Declared("plugin_native"), "달력 상태는 서버가 쥐고 셀·자료로 준다"),
    ("client", "init_state", "claude-code", Declared("plugin_badges"), "Claude 상태줄 칸·클릭존 — 배지 다리 + `proto::session` 클릭존"),
    ("client", "init_state", "claude-name-sync", Declared("plugin_screen"), "편집기 진입점 — 판 스펙"),
    ("client", "init_state", "claude-prompt-history", Ported("proto/src/prompt_bar.rs::client_render"), "이력 표·고정 바(pytmux-587)"),
    ("client", "init_state", "claude-resume", Declared("plugin_screen"), "피커 진입점 — 판 스펙"),
    ("client", "init_state", "clock", Declared("plugin_native"), "시계 상태는 서버가 쥔다"),
    ("client", "init_state", "ime-indicator", Ported("gui/src/ime.rs::oskbd"), "입력 소스 질의(pytmux-590)"),
    ("client", "init_state", "mdir", Declared("plugin_screen"), "목록 요청 글루 — 판 스펙"),
    ("client", "init_state", "ncd", Declared("plugin_screen"), "트리 요청 글루 — 판 스펙"),
    ("client", "init_state", "p4-show-submitted-changelists", Declared("plugin_screen"), "목록·상세 요청 — 판 스펙"),
    // (rec — 출력 캡처(REC)의 init_state·handle_command·statusbar_badges·status_tabs·entry 다섯 줄과 life `server_shutdown` ·
    //  io `rec_command`·`server_pty_output` — 는 pytmux-930 에서 REC 와 함께 걷었다. 정본이 더는 그 칸을 내지 않는다.)
    ("client", "unload", "ime-indicator", NotClient("폴링 타이머 해제 — GUI 폴링은 뷰 수명과 함께 끝나 내릴 것이 없다"), "기능 끄기는 서버가 셀을 멈춘다"),
    ("client", "caps", "blocks", Ported("proto/src/blocks.rs::caps"), "`hello` 의 `caps: [\"blocks\"]`"),
    // ── 명령 ───────────────────────────────────────────────────────────────────
    ("client", "handle_command", "blocks", Ported("base/src/keymap.rs::\"select-blocks\""), "블록 고르기 모드는 네이티브 액션"),
    ("client", "handle_command", "calendar", Ported("gui/src/session_view.rs::push_overlay_toggle"), "클라가 스스로 처리하는 명령(`client_cmds.json`)"),
    ("client", "handle_command", "claude-code", Declared("plugin_command_action"), "서버가 액션 이름을 받는다(`server_actions.json`)"),
    ("client", "handle_command", "claude-name-sync", Declared("plugin_screen"), "`plugin_open` → 판"),
    ("client", "handle_command", "claude-prompt-history", Declared("plugin_command_action"), "서버 액션"),
    ("client", "handle_command", "claude-resume", Declared("plugin_screen"), "`plugin_open` → 판"),
    ("client", "handle_command", "clock", Ported("gui/src/session_view.rs::push_overlay_toggle"), "오버레이 토글"),
    ("client", "handle_command", "ime-indicator", Declared("plugin_command_action"), "서버 액션(`cmdmap`)"),
    ("client", "handle_command", "mdir", Declared("plugin_screen"), "`plugin_open` → 판"),
    ("client", "handle_command", "ncd", Declared("plugin_screen"), "`plugin_open` → 판"),
    ("client", "handle_command", "p4-show-submitted-changelists", Declared("plugin_screen"), "`plugin_open` → 판"),
    // ── 메시지 ─────────────────────────────────────────────────────────────────
    ("client", "handle_message", "blocks", Ported("proto/src/blocks.rs::caps"), "`blocks` 메시지"),
    ("client", "handle_message", "*", Declared("plugin_screen"), "회신(목록·상세)이 판 스펙으로 온다 — 클라가 판을 짓지 않는다"),
    // ── blocks ────────────────────────────────────────────────────────────────
    ("client", "mode_key", "blocks", Ported("base/src/block.rs::SelectBlocks"), "블록 고르기 모드의 키"),
    ("client", "panes_changed", "blocks", Ported("gui/src/session_view.rs::drop_block_pick_unless_selecting"), "사라진 패널의 고르기 자리를 접는다(pytmux-605)"),
    ("client", "click", "*", Ported("gui/src/session_view.rs::client_click"), "블록 목록 클릭 · 고정 바 클릭 → 이력 판(pytmux-587)"),
    ("client", "hit", "*", Ported("gui/src/session_view.rs::client_hit"), "밑줄 후보 판정 · 바 밑 글은 밑줄 후보가 아니다(pytmux-541)"),
    ("client", "band_click", "blocks", Ported("gui/src/session_view.rs::fn block_band_at"), "시작 띠 클릭 → 그 블록 선택(pytmux-695)"),
    ("client", "statusbar_badges", "blocks", Ported("gui/src/session_view.rs::block_mode_badge"), "블록 모드 배지"),
    // ── 그림 ──────────────────────────────────────────────────────────────────
    ("client", "render", "blocks", Ported("gui/src/session_view.rs::fn block_bands"), "블록 칸 장식 · 시작 띠(pytmux-695) — 고정 바 뒤에 그린다"),
    ("client", "render", "claude-code", Ported("proto/src/session.rs::perm"), "푸터 클릭존(권한 모드·원격 제어 · pytmux-603)"),
    ("client", "render", "claude-prompt-history", Ported("proto/src/prompt_bar.rs::client_render"), "고정 바·미리보기(pytmux-587)"),
    ("client", "render", "ime-indicator", Declared("plugin_cells"), "캔버스 배지는 서버 셀"),
    // ── 오버레이(clock · calendar) — 서버가 셀로 그린다 ───────────────────────────────
    ("client", "overlay", "*", Declared("plugin_cells"), "패널 덮개 셀"),
    ("client", "close_overlay", "*", Declared("plugin_overlay_action"), "닫기 — 서버 액션"),
    ("client", "overlay_covers", "*", Declared("plugin_dim_panes"), "덮인 패널 — 서버가 알려 준다"),
    ("client", "overlay_key", "calendar", Declared("plugin_overlay_action"), "달력 월 이동 — `proto::session` 의 오버레이 키 규칙"),
    ("client", "tick", "ime-indicator", Ported("gui/src/ime.rs::_LINUX_MIN_GAP"), "입력 소스 폴링"),
    ("client", "tick", "*", Declared("plugin_cells"), "1초 갱신은 서버가 셀을 다시 보낸다"),
    // ── ime-indicator ─────────────────────────────────────────────────────────
    ("client", "key", "ime-indicator", Ported("gui/src/ime.rs::current_source_id"), "확정 키 휴리스틱이 메우던 «지금 입력기» 를 OS 질의로 낸다(창 앱은 늘 묻을 수 있다)"),
    ("client", "input_badge", "ime-indicator", Ported("gui/src/session_view.rs::fn ime_chip"), "판 안 입력줄 배지(pytmux-14·392)"),
    ("client", "status", "ime-indicator", Ported("proto/src/session.rs::fn absorb_ime_show"), "status 의 `ime_show` → 판 안 배지가 끄기를 따른다(pytmux-646)"),
    // 한/영 자동 전환(pytmux-868 · 869) — 상태 기계는 `base::ime_autoswitch::Tracker` 한 벌(답지로 묶인다).
    ("client", "autoswitch_key", "ime-indicator", Ported("gui/src/session_view.rs::fn autoswitch_key"), "패널 패스스루 키 → 낱말 버퍼 · 스페이스에 `ime-fix`(확정분은 `autoswitch_typed`)"),
    ("client", "autoswitch_paste", "ime-indicator", Ported("gui/src/session_view.rs::fn autoswitch_paste"), "붙여넣기는 버퍼를 비운다 — GUI 의 입력기 확정분은 붙여넣기가 아니라 `handle_typed` 로 온다"),
    ("client", "autoswitch_reset", "ime-indicator", Ported("gui/src/session_view.rs::fn autoswitch_reset"), "판 · 마우스 · 포커스 잃음 · 재접속이 버퍼를 비운다(§8.3)"),
    ("client", "autoswitch_target_changed", "ime-indicator", Ported("gui/src/session_view.rs::fn validate_ime_mode_change"), "Cancel a pending OS input mode change when the pane or popup changes (pytmux-870)"),
    ("client", "autoswitch_reply", "ime-indicator", Ported("gui/src/session_view.rs::fn autoswitch_reply"), "`ime_fix` 회신 → 배지 피드백 · 거절이면 되돌리기 창을 닫는다"),
    // ── claude-code · claude-prompt-history · rec ─────────────────────────────
    ("client", "status", "claude-code", Ported("base/src/hooks.rs::claude-limit"), "`claude-limit` 훅(pytmux-588)"),
    ("client", "status", "claude-prompt-history", Ported("proto/src/session.rs::ph_panes"), "`ph_panes`·`ph_max_lines`"),
    ("client", "statusbar", "claude-code", Declared("plugin_badges"), "상태줄 Claude 칸 · esc 하단 동선(pytmux-604)"),
    ("client", "statusbar_init", "*", Declared("plugin_badges"), "상태줄 칸의 자료"),
    ("client", "statusbar_update", "*", Declared("plugin_badges"), "상태줄 칸의 갱신"),
    ("client", "prompt_text", "claude-code", Ported("proto/src/session.rs::client_prompt_text"), "작성창 시드 — 입력박스 긁기"),
    ("client", "claude_edit_key", "claude-code", Ported("gui/src/session_view.rs::fn claude_edit_key"), "Claude 프롬프트 편집 키 번역 — 패스스루 직전(pytmux-851 · 자 = key_bytes_conformance)"),
    ("client", "prompt_sel_key", "claude-code", Ported("gui/src/session_view.rs::fn prompt_sel_key"), "Claude 프롬프트 직접 선택 — 패스스루 직전에 걸음으로(pytmux-853 · 자 = session_view_prompt_sel_tests)"),
    ("client", "prompt_mouse_down", "claude-code", Ported("gui/src/session_view.rs::fn prompt_mouse_down"), "입력박스 안 마우스 — 캔버스 누름 맨 앞에서 박스 안 왼쪽 누름을 잡고 그 밖은 선택을 먼저 푼다(pytmux-859 · 자 = session_view_pane_input_state_tests 의 마우스 줄)"),
    ("client", "prompt_mouse_move", "claude-code", Ported("gui/src/session_view.rs::fn handle_mouse_drag"), "입력박스 안 마우스 — 잡은 누름의 끌기(임계를 넘으면 drag · pytmux-859)"),
    ("client", "prompt_mouse_up", "claude-code", Ported("gui/src/session_view.rs::fn prompt_mouse_up"), "입력박스 안 마우스 — 뗌이 몸짓 하나(point·drag·word)가 된다(pytmux-859)"),
    ("client", "prompt_edit_reply", "claude-code", Ported("gui/src/session_view.rs::ServerMessage::PromptEdit"), "직접 편집 회신 — 초안 착지면 그 패널의 작성창 시드(pytmux-855 · 정본 `_compose_draft_force` = GUI `prompt_edit_draft`)"),
    ("client", "prompt_sel_release", "claude-code", Ported("gui/src/session_view.rs::fn prompt_sel_release"), "선택 문법 밖의 키 = 먼저 clear(pytmux-853)"),
    ("client", "prompt_sel_paint", "claude-code", Ported("gui/src/session_view.rs::fn overlay_prompt_selection"), "layout `psel` 칠하기(pytmux-853)"),
    ("client", "tab_glyph", "claude-code", Ported("proto/src/tabs.rs::client_tab_glyph"), "탭 글리프"),
    // ══ entry — 기능 진입점(`FeatureAppMixin` · 종전 `attach_client` 가 앱에 붙이던 것) ═════════
    ("entry", "*", "calendar", Ported("gui/src/session_view.rs::push_overlay_toggle"), "켜기·끄기·월 이동 — 오버레이 토글 + 서버 셀"),
    ("entry", "*", "clock", Ported("gui/src/session_view.rs::push_overlay_toggle"), "켜기·끄기 — 오버레이 토글 + 서버 셀"),
    ("entry", "*", "claude-code", Declared("plugin_screen"), "권한·원격 제어 판은 서버 화면 스펙 · 클릭존은 `proto::session` perm · 사용량 다시 부르기(`refresh_claude_usage`)는 표식 `do` → `FeatureDo` (모델·토큰 로그·한도·경고 판은 pytmux-884 에서 걷었다)"),
    ("entry", "*", "claude-name-sync", Declared("plugin_screen"), "편집기 — 판 스펙"),
    ("entry", "*", "claude-prompt-history", Declared("plugin_screen"), "이력 판 — 판 스펙"),
    ("entry", "*", "claude-resume", Declared("plugin_screen"), "세션 피커 — 판 스펙"),
    ("entry", "*", "mdir", Declared("plugin_screen"), "목록·조작·보기·압축 — 판 스펙"),
    ("entry", "*", "ncd", Declared("plugin_screen"), "트리·찾기 — 판 스펙"),
    ("entry", "*", "p4-show-submitted-changelists", Declared("plugin_screen"), "목록·상세 — 판 스펙"),
    // ══ life — 서버·패널 수명(`featurecalls_life`) — 서버 안에서 끝난다 ═════════════════════
    ("life", "server_opts_init", "*", NotClient("opts.json 읽기"), "서버 옵션 복원"),
    ("life", "server_opts_serialize", "*", NotClient("opts.json 쓰기"), "서버 옵션 저장"),
    ("life", "server_init", "*", NotClient("서버 기동"), "기능 상태 세우기"),
    ("life", "server_background", "*", NotClient("서버 백그라운드 작업"), "사용량·동기화 루프"),
    ("life", "pane_init", "*", NotClient("패널 상태"), "패널 생성"),
    ("life", "pane_reset", "*", NotClient("패널 상태"), "패널 초기화"),
    // (`pane_closing` — 닫히는 패널의 토큰 이관 — 은 pytmux-885 에서 그 훅과 함께 걷었다.)
    ("life", "pane_serialize", "*", NotClient("세션 유지 직렬화"), "재시작 보존"),
    ("life", "pane_restore", "*", NotClient("세션 유지 복원"), "재시작 보존"),
    ("life", "pane_env", "*", NotClient("자식 셸 환경"), "패널 환경 변수"),
    ("life", "pane_osc", "*", NotClient("PTY 출력 해석"), "OSC 7·133 — 결과는 cwd·블록으로 간다"),
    ("life", "pane_cwd", "*", NotClient("PTY 출력 해석"), "cwd 추정"),
    ("life", "pane_erased", "*", NotClient("PTY 출력 해석"), "화면 지움(ED 2/3·RIS) — 결과는 블록 목록으로 간다"),
    ("life", "pane_scrollback_dropped", "*", NotClient("패널 상태"), "clear-history — 결과는 블록 목록으로 간다"),
    ("life", "shell_launch", "*", NotClient("자식 셸 기동"), "셸 통합 주입"),
    ("life", "upstream_caps", "*", NotClient("서버끼리의 링크 hello"), "페더레이션"),
    // ══ io — 서버 입출력(`featurecalls_io`) ═══════════════════════════════════════════
    ("io", "server_status", "*", Ported("proto/src/message.rs::pub struct Status"), "status 프레임의 기능 칸"),
    ("io", "server_pane_overview", "*", Ported("proto/src/message.rs::pub struct TreePane"), "트리/개요 패널 정보의 Claude 칸"),
    ("io", "pane_blocks", "*", Ported("proto/src/blocks.rs::caps"), "블록 프레임"),
    ("io", "pane_blocks_changed", "*", Ported("proto/src/blocks.rs::caps"), "블록 프레임의 갱신 표식"),
    ("io", "server_layout_pane", "claude-code", Ported("proto/src/message.rs::pub psel"), "layout 패널 칸 `psel`(pytmux-853 · 프롬프트 선택 하이라이트)"),
    ("io", "pane_claude_tail", "*", Ported("proto/src/message.rs::claude_tail"), "트랜스크립트 꼬리"),
    ("io", "plugin_command_action", "*", Declared("plugin_command_action"), "명령 이름 → 서버 액션(pytmux-35)"),
    ("io", "retired_command", "*", Ported("base/src/cmdline.rs::RETIRED_REC_COMMANDS"), "REC 은퇴 명령 — 친 줄에 클라가 제 손으로 정본 글(`retired_notice`)로 답하고 서버로는 안 보낸다(pytmux-880 · 934)"),
    ("io", "claude_command", "*", Declared("plugin_command_action"), "서버 액션의 주인"),
    ("io", "prompthistory_command", "*", Declared("plugin_command_action"), "서버 액션의 주인"),
    ("io", "ime_command", "*", Declared("plugin_command_action"), "서버 액션의 주인"),
    ("io", "blocks_command", "*", Ported("proto/src/command.rs::ServerOption::ShellIntegration"), "셸 통합 끄기 — GUI 설정 화면·팔레트가 `set_shell_integration` 을 보낸다(pytmux-791)"),
    // (`io · claude_request` — 원격 토큰 팝업 조회 `request_token_log` 의 주인 — 은 pytmux-884 에서 걷었다.)
    // pytmux-857 정확 채널 — 클라 반쪽은 명령·회신·레이아웃 칸이고, 나머지 셋은 서버 안의 일이다.
    ("io", "claude_exact", "*", Ported("proto/src/command.rs::ClaudeExact"), "작성창 정확 채널 요청(`claude_exact`)"),
    ("io", "claude_exact_armed", "*", Ported("proto/src/message.rs::pub exact: bool"), "레이아웃 `exact` 칸"),
    ("io", "claude_exact_request", "*", NotClient("VISUAL 도우미의 claim/done — 클라를 안 지난다"), "도우미 IPC"),
    ("io", "claude_exact_forget", "*", NotClient("끊긴 클라의 일 거두기 — 서버 연결 정리"), "연결 정리"),
    ("io", "namesync_request", "*", Declared("plugin_screen"), "판 요청의 주인"),
    ("io", "resume_request", "*", Declared("plugin_screen"), "판 요청의 주인"),
    ("io", "mdir_request", "*", Declared("plugin_screen"), "판 요청의 주인"),
    ("io", "ncd_request", "*", Declared("plugin_screen"), "판 요청의 주인"),
    ("io", "p4changes_request", "*", Declared("plugin_screen"), "판 요청의 주인"),
    ("io", "server_scan", "*", NotClient("30Hz 스캔"), "결과는 status 로 간다"),
    ("io", "server_input", "*", NotClient("패널로 가는 입력 관찰"), "서버 안"),
    ("io", "server_input_filter", "*", NotClient("패널로 가는 입력 거르기"), "서버 안"),
    ("io", "server_paste", "*", NotClient("붙여넣기 관찰"), "서버 안"),
    ("io", "server_prompt_sel", "claude-code", Ported("proto/src/command.rs::PromptSel"), "`prompt_sel` 명령의 서버 몫(pytmux-853) — GUI 는 그 명령을 보낸다"),
    ("io", "server_prompt_edit", "claude-code", Ported("proto/src/command.rs::PromptEditOp"), "`prompt_edit_op` 명령의 서버 몫(pytmux-855) — GUI 는 그 명령을 보낸다"),
    ("io", "server_input_held", "claude-code", NotClient("직접 편집 입력 게이트(서버 안)"), "검증 뒤 차례대로 방출 — 클라는 평소대로 보낸다"),
    ("io", "server_paste_held", "claude-code", NotClient("직접 편집 입력 게이트 — 붙여넣기 판(서버 안)"), "검증 뒤 차례대로 방출"),
    ("io", "server_control", "*", NotClient("`pytmux cmd` 외부 CLI"), "클라 소켓 밖"),
    ("io", "server_wants_tick", "claude-code", NotClient("flush 루프 주차 판정(pytmux-901)"), "서버 안 — 와이어에 실리는 것이 없다"),
    // ══ screens — 서버가 지어 보내는 기제(`featurecalls_screens` · 이름 = 와이어 다리) ══════════
    ("screens", "plugin_screen", "*", Declared("plugin_screen"), "판 스펙"),
    ("screens", "plugin_screen_closed", "*", Declared("plugin_screen_closed"), "판이 값을 남기고 닫혔다(ncd → mdir)"),
    ("screens", "plugin_cells", "*", Declared("plugin_cells"), "셀 런"),
    ("screens", "plugin_dim_panes", "*", Declared("plugin_dim_panes"), "덮인 패널"),
    ("screens", "plugin_native", "*", Declared("plugin_native"), "네이티브 상태(달력·시계)"),
    ("screens", "plugin_triggers", "*", Declared("plugin_triggers"), "클릭존·키"),
    ("screens", "plugin_overlay_action", "*", Declared("plugin_overlay_action"), "오버레이 동작"),
    ("screens", "plugin_badges", "*", Declared("plugin_badges"), "상태줄 배지"),
    // ══ route · screen — S11 라우팅 표의 줄 ══════════════════════════════════════════
    ("route", "SCREEN_OWNERS", "*", Declared("plugin_screen"), "판의 담당"),
    ("route", "SCREEN_CLOSED", "*", Declared("plugin_screen_closed"), "닫힘을 듣는 기능"),
    ("route", "CELLS", "*", Declared("plugin_cells"), "셀을 내는 기능"),
    ("route", "DIM", "*", Declared("plugin_dim_panes"), "패널을 덮는 기능"),
    ("route", "NATIVE", "*", Declared("plugin_native"), "네이티브 상태를 내는 기능"),
    ("route", "TRIGGERS", "*", Declared("plugin_triggers"), "클릭존·키를 내는 기능"),
    ("route", "OVERLAY_ACTION", "*", Declared("plugin_overlay_action"), "오버레이 동작을 받는 기능"),
    ("route", "BADGES", "*", Declared("plugin_badges"), "배지를 내는 기능"),
    ("screen", "claude-code", "*", Declared("plugin_screen"), "그 기능이 담당하는 판 id — GUI 는 스펙을 받아 그린다"),
    ("screen", "claude-name-sync", "*", Declared("plugin_screen"), "그 기능이 담당하는 판 id — GUI 는 스펙을 받아 그린다"),
    ("screen", "claude-prompt-history", "*", Declared("plugin_screen"), "그 기능이 담당하는 판 id — GUI 는 스펙을 받아 그린다"),
    ("screen", "claude-resume", "*", Declared("plugin_screen"), "그 기능이 담당하는 판 id — GUI 는 스펙을 받아 그린다"),
    ("screen", "mdir", "*", Declared("plugin_screen"), "그 기능이 담당하는 판 id — GUI 는 스펙을 받아 그린다"),
    ("screen", "ncd", "*", Declared("plugin_screen"), "그 기능이 담당하는 판 id — GUI 는 스펙을 받아 그린다"),
    ("screen", "p4-show-submitted-changelists", "*", Declared("plugin_screen"), "그 기능이 담당하는 판 id — GUI 는 스펙을 받아 그린다"),
    // ══ golden — S01 표면 골든의 줄 종류 — 줄 하나하나는 옆의 자가 잰다 ══════════════════════
    ("golden", "command", "*", Measured("proto/tests/parity.rs::fn every_python_command_is_in_the_palette"), "팔레트 명령 전수"),
    ("golden", "completion", "*", Measured("proto/tests/parity.rs::fn every_python_command_is_in_the_palette"), "자동완성 후보 = 명령 이름"),
    ("golden", "command-cat", "*", Measured("proto/tests/category_conformance.rs::fn every_palette_entry_carries_the_canon_category"), "명령의 분류"),
    ("golden", "noarg", "*", Declared("plugin_surface.noarg"), "무인자 명령 — 기능 몫은 서버 표면으로 온다"),
    ("golden", "pane-scoped", "*", Measured("proto/tests/prompt_bar_conformance.rs::fn the_core_pane_scoped_table_is_the_canon_one"), "패널 범위 명령"),
    ("golden", "option", "*", Measured("proto/tests/prompt_choices_conformance.rs::fn the_choice_mode_gate_and_values_match_the_canon_prompt"), "선택지 명령"),
    ("golden", "option-choice", "*", Measured("proto/tests/prompt_choices_conformance.rs::fn the_choice_mode_gate_and_values_match_the_canon_prompt"), "선택지 값"),
    ("golden", "menu", "*", Measured("proto/tests/category_conformance.rs::fn every_menu_entry_matches_the_canon_item"), "메뉴 줄"),
    ("golden", "setting", "*", Measured("proto/tests/category_conformance.rs::fn every_setting_carries_the_canon_category"), "설정 줄"),
    ("golden", "setting-cat", "*", Measured("proto/tests/category_conformance.rs::fn settings_sidebar_follows_the_canon_order"), "설정 분류"),
    ("golden", "action", "*", Measured("proto/tests/category_conformance.rs::fn every_plugin_action_we_send_is_one_the_server_accepts"), "명령 → 서버 액션"),
    ("golden", "client-cap", "*", Ported("proto/src/blocks.rs::caps"), "hello 능력"),
    ("golden", "status", "*", Ported("proto/src/message.rs::pub struct Status"), "status 프레임 칸"),
    ("golden", "status-window", "*", Ported("proto/src/message.rs::pub struct Status"), "status 프레임의 창 칸"),
    ("golden", "overview", "*", Ported("proto/src/message.rs::pub struct TreePane"), "트리/개요 패널 칸"),
    ("golden", "relay", "*", NotClient("원격 페더레이션 중계 — 서버끼리의 일"), "중계 액션"),
    ("golden", "upstream-cap", "*", NotClient("서버끼리의 링크 hello"), "페더레이션 능력"),
    ("golden", "opts", "*", NotClient("서버가 디스크에 남기는 값(opts.json)"), "서버 옵션"),
    ("golden", "plugin-opts", "*", NotClient("서버가 디스크에 남기는 값(opts.json `plugin_opts`)"), "기능 옵션"),
    ("golden", "plugin-state", "*", NotClient("세션 유지 직렬화(패널 `plugin_state`)"), "패널 상태"),
];

/// 한 칸의 분류 — 구체 줄 → `(축, 열쇠, *)` → `(축, *, 기능)` 차례.
pub fn cell_of(axis: &str, key: &str, feature: &str) -> Option<(Cell, &'static str)> {
    let find = |k: &str, f: &str| LEDGER.iter().find(|(a, lk, lf, _, _)| *a == axis && *lk == k && *lf == f);
    find(key, feature)
        .or_else(|| find(key, "*"))
        .or_else(|| find("*", feature))
        .map(|(_, _, _, c, why)| (*c, *why))
}

/// 대장 줄이 그 칸을 덮나(`*` 를 풀어서).
pub fn row_covers(row: &(&str, &str, &str, Cell, &str), axis: &str, key: &str, feature: &str) -> bool {
    row.0 == axis && (row.1 == "*" || row.1 == key) && (row.2 == "*" || row.2 == feature)
}
