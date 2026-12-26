//! 패리티 게이트 — 파이썬 클라와의 격차를 **테스트가 센다**(로드맵 G0).
//!
//! # 왜 문서가 아니라 테스트인가
//!
//! "무엇이 남았나" 목록은 적는 순간부터 낡는다(pytmux HANDOFF §10 머리말이 경고하는
//! 패턴이고, 이 저장소도 이름 11개를 손으로 적어 두고 자기끼리 맞춰 보던 자리를 이미
//! 밟았다). 그래서 목록은 **파이썬 구현에서 뽑고**
//! (`scripts/gen_client_surface_fixture.py`) 여기서는 분류만 한다.
//!
//! 규칙 셋:
//!
//! 1. **빠짐도 군더더기도 없다.** 아래 표는 픽스처와 집합이 정확히 같아야 한다. 파이썬이
//!    명령을 하나 늘리면, 그것을 분류할 때까지 이 테스트가 운다.
//! 2. **점수는 양방향 래칫이다.** 덮은 수가 줄면 실패하고 **늘어도 실패한다** — 늘었으면
//!    같은 CL 에서 숫자를 고치게 해서 "언제 무엇이 늘었나"가 이력에 남는다(pytmux 의
//!    `test_wait_convention.py` 와 같은 장치).
//! 3. **`Done` 은 사용자가 실제로 부를 수 있을 때만**이다. 서버 명령이 배선돼 있어도
//!    부를 키·화면이 없으면 `Partial` 이다 — 그 구분이 없으면 진행률이 거짓말을 한다.
//!
//! # 모집단은 **픽스처 전수**다 (pytmux-455 · 2026-09-03)
//!
//! 종전에 이 래칫이 세던 다섯 칸은 2026-07-28 로드맵 G0 이 **손으로 고른 목록**이었다.
//! 줄은 이미 픽스처가 정했지만(`check_set`), **어느 칸을 세느냐**는 그때 굳은 채였고,
//! 정본이 그 뒤 늘린 표면은 픽스처 쪽 게이트가 잡아도 이 수에는 안 들었다 — 즉 「195/196」
//! 은 *«정본 전체 대 GUI»* 가 아니라 *«G0 목록 대 GUI»* 였다(비교표 1판 §4 가 «슬쩍 하면
//! 그 숫자의 뜻이 바뀐 것을 아무도 안 본다»며 별개 이슈로 남긴 그 일이다).
//!
//! 이제 [`POPULATION`] 과 [`NOT_SCORED`] 가 픽스처의 **모든 칸**을 나눠 갖고,
//! `the_ratchet_population_is_the_whole_fixture` 가 그 둘의 합이 픽스처와 같음을
//! 강제한다 — 정본이 칸을 하나 늘리면 「세나 안 세나」를 정할 때까지 게이트가 운다.
//!
//! 새 축 둘은 **재서 채운다**(사람이 `Cover` 를 안 적는다): 물음이 「그 이름을 받나」·
//! 「그 키가 무언가 하나」로 좁아 코드에 직접 물을 수 있어서다. 195 줄에 사유를 손으로
//! 적게 하면 그 사유는 다음 날 낡는다. 점수는 종전과 같은 양방향 래칫이다
//! ([`MEASURED_SCORE`]).
//!
//! 진행률: `cargo test -p proto --test parity -- --nocapture`

use std::collections::{BTreeMap, BTreeSet};

#[path = "common/divergence.rs"]
mod divergence;

use serde::Deserialize;

#[derive(Deserialize)]
struct Fixture {
    commands: BTreeMap<String, String>,
    prefix_keys: BTreeMap<String, String>,
    esc_keys: BTreeMap<String, String>,
    menu_items: Vec<String>,
    settings: BTreeMap<String, String>,
    set_options: Vec<String>,
    screens: Vec<String>,
    /// 정본이 **실제로 받는** 명령 이름(별칭·축약 포함 — 팔레트 목록보다 많다).
    client_cmds: Vec<String>,
    /// 정본 스크롤 모드가 **실제로 받는** 키.
    scroll_keys: Vec<String>,
}

fn fixture() -> Fixture {
    serde_json::from_str(include_str!("fixtures/client_surface.json"))
        .expect("픽스처를 읽을 수 없다 — scripts/gen_client_surface_fixture.py 로 다시 뽑을 것")
}

/// 이 항목을 네이티브 클라가 어디까지 갖고 있나.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Cover {
    /// 사용자가 실제로 부를 수 있다.
    Done,
    /// 절반만 — 명령은 배선됐는데 입구가 없거나, 조작의 일부만 된다.
    Partial,
    Missing,
}
use Cover::{Done, Missing, Partial};

/// 표면 하나 — 칸은 **GUI 하나**다.
///
/// # 왜 한 칸인가 (2026-08-01 에 되돌렸다)
///
/// 이 표는 잠깐 `tui`/`gui` 두 칸이었다(L2). Rust TUI 가 **지워지면서** 그 축이 사라졌다 —
/// 제품은 정본 Textual TUI 와 이 GUI 둘이고, 정본과의 대조가 곧 이 표다.
///
/// ★ **G1 재측정(2026-08-01) — 액션 축은 잰 값이다.** 3열로 쪼갤 때 tui 값을 그대로
/// 복사했으므로 "TUI 에만 있던 Done 이 섞여 있나"가 열려 있었다. 189줄을 눈으로 훑는
/// 대신 **액션 전수를 GUI 에 먹여** 뷰가 아무 일도 안 하는 것을 셌고
/// (`gui` 의 `every_action_does_something_in_this_view`), 죽은 액션은 둘뿐이었다 —
/// 둘 다 정당하다(`EnterScroll` 은 모드 전이 · `ToggleExpand` 는 블록 목록 데모 뷰의 것).
/// 리포트 = `docs/reports/2026-08-01-parity-ratchet-g1-remeasure.md`.
///
/// ★ **설정 36·화면 17 축도 쟀다(2026-08-02p).** 액션 축에 던진 질문을 두 축에 그대로
/// 던진 것이다 — 설정은 *"그 줄의 효과가 어딘가에 닿나"*(`base` 의
/// `every_setting_row_reaches_something_that_reads_it` — 36줄 전부 닿는다. 예외 둘은
/// 이미 알려진 특별 취급), 화면은 *"열 길이 있나"*(`gui` 의
/// `every_screen_has_a_way_to_open_it` — 액션으로 못 여는 셋은 전부 서버 회신이 연다).
/// 두 축 다 **손으로 적어 둔 예외 목록이 틀렸다**(설정 다섯이 거짓 사망 · 화면 여덟 중
/// 다섯은 이미 열렸다) — 기계로 재는 이유가 그것이다.
/// 리포트 = `docs/internal/client/reports/2026-08-02-locale-mdir-and-the-ruler.md`.
///
/// ⚠ 세 측정 다 재는 것은 **"무엇인가 한다"이지 "맞는 일을 한다"가 아니다**.
struct Item {
    name: &'static str,
    cover: Cover,
    /// 어떻게 되는가 · 무엇이 모자라나. **`Partial` 의 설명이 곧 다음 할 일**이다.
    note: &'static str,
}

const fn i(name: &'static str, cover: Cover, note: &'static str) -> Item {
    Item { name, cover, note }
}

/// 명령 팔레트에 뜨는 이름(`clientutil.COMMANDS`).
static COMMANDS: &[Item] = &[
    i("automatic-rename", Done, "팔레트"),
    i("bind-key", Done, "팔레트 → `[-n] 키 명령` (설정 파일에 남는다)"),
    i("break-pane", Done, "prefix !"),
    i("capture-pane", Done, "팔레트 - 보이는 영역 · -S 로 전체"),
    i("choose-buffer", Done, "prefix ="),
    i("choose-tree", Done, "prefix w"),
    i("clear-history", Done, "팔레트 - 스크롤백 비우기"),
    i("coalesce-repaints", Done, "팔레트"),
    i(
        "commands",
        Done,
        "팔레트(87/89 + 파이썬 설명·타이핑 필터) — 밖에 있는 것은 둘뿐이다: monitor-bell(§10-21ⓜ 로 화면에서 감춘 것이지 못 하는 것이 아니다) · debug-stats(파이썬 힙을 재는 명령이라 GUI 에는 잴 것이 없다 · pytmux-382). paste-clipboard 는 2026-08-23 에 들어왔다(pytmux-363)",
    ),
    i(
        "debug-stats",
        Done,
        "팔레트 → 이 클라의 런타임 판(pytmux-457). **항목이 1:1 이 아니다** — 저쪽은 \
         파이썬 힙·GC 세대를 재고 이쪽은 그린 프레임·프레임 간격·그린 칸·큐 깊이·RTT 를 \
         잰다(런타임이 다르다). 같아야 하는 것은 「같은 이름 · 같은 뜻(내 프로세스를 \
         잰다) · 같은 손(정본도 InfoScreen 이라 아무 키나 닫는다)」 셋이고, 그 셋은 \
         `screen_key_conformance`·`interaction` 이 잰다",
    ),
    i("detach-client", Done, "prefix d — 창을 닫는다"),
    i("display-message", Done, "팔레트 → 알림 이력에 남는다"),
    i("display-popup", Done, "팔레트 → 명령 물음 · 서버 라이브 PTY 팝업"),
    i("exit-empty", Done, "팔레트"),
    i("exit-bang", Done, "팔레트 · 선택지 on/off(pytmux-801)"),
    i("shell-integration", Done, "팔레트 · 선택지 on/off(pytmux-791)"),
    i("claude-restore", Done, "팔레트 · 선택지 on/off(pytmux-974)"),
    i("prompt-history-bar", Done, "팔레트 · 선택지 on/off(pytmux-801)"),
    i("help", Done, "팔레트로 간다 — 파이썬도 help·commands·?·list-commands 넷이 CommandListScreen 하나다"),
    i("if-shell", Done, "팔레트 → `조건 | 명령` · 성공하면 평소 경로로"),
    i("inactive-dim", Done, "팔레트 · 설정 화면"),
    i("inactive-dim-ratio", Done, "설정 화면 - Enter 로 올리고 한 바퀴"),
    i("join-pane", Done, "팔레트 → 탭 번호"),
    i("kill-pane", Done, "prefix x → 확인 화면 → y"),
    i("kill-server", Done, "팔레트 → 확인 화면 → y"),
    i("kill-tab", Done, "prefix & → 확인 화면 → y"),
    i("close-tab", Done, "팔레트·명령 줄 → close_window(앱이 돌면 서버가 묻는다 · 원격 탭은 원격 서버로 중계)"),
    i("lang", Done, "팔레트 → 인자 폼(한국어/English) · 즉시 적용 · .lang 영속(파이썬과 같은 파일)"),
    i("last-tab", Done, "prefix l · esc shift-G"),
    i("layout-load", Done, "팔레트 → 이름 입력(현재 탭 덮어쓰기)"),
    i("layout-load-new", Done, "팔레트 → 이름 입력(새 탭)"),
    i("layout-list", Done, "팔레트 → 저장 목록에서 골라 현재 탭(별칭 list-layouts · pytmux-537)"),
    i("layout-save", Done, "팔레트 → 이름 입력"),
    i("list-commands", Done, "팔레트로 간다(commands 와 같은 곳) — 86/87 + 설명"),
    i("list-keys", Done, "esc ? (도움말 화면)"),
    i("merge-remote-tab", Done, "피커 → h/v 방향 → 대상 패널 못박고 join_pane"),
    i("monitor-activity", Done, "팔레트 · 상태줄에 [활동감시]"),
    i("monitor-bell", Done, "팔레트 · 설정 줄(상태줄 표식은 없앴다 — 늘 켜 두는 값 · pytmux-709)"),
    i("mouse-help", Done, "팔레트 → 키 도움말(마우스 절 포함) — 파이썬도 list-keys 의 별칭이다(clientcmd 951)"),
    i("move-tab", Done, "prefix . (자리 입력)"),
    i("move-tab-first", Done, "팔레트"),
    i("move-tab-last", Done, "팔레트"),
    i("move-tab-left", Done, "팔레트 - 끝이면 아무 일도 안 한다"),
    i("move-tab-right", Done, "팔레트"),
    i("nest-auto-attach", Done, "팔레트"),
    i("new-claude-tab", Done, "esc c · 팔레트 — 지금 디렉토리에서 Claude Code 가 도는 새 탭(pytmux-137)"),
    i("new-tab", Done, "prefix c (지금 패널의 디렉토리에서)"),
    i("next-layout", Done, "prefix Space"),
    i("next-tab", Done, "prefix n · esc j / esc down"),
    i("paste-buffer", Done, "prefix ] (맨 앞 버퍼) · 번호 선택은 G3"),
    i("paste-clipboard", Done, "팔레트 · Ctrl+V(정본과 같다) · Cmd/Super+V · Ctrl+Shift+V — 글자는 그대로, 그림은 임시 파일 경로로(정본 계약)"),
    i("pin-tab", Done, "팔레트 - 켜기(뒤집기 아님)"),
    i("pin-toggle", Done, "prefix P"),
    i("pipe-pane", Done, "팔레트 → 명령 입력(비우면 끄기)"),
    i("previous-tab", Done, "prefix p · esc k / esc up"),
    i(
        "reconnect",
        Done,
        "팔레트(별칭 resync) — 정체된 소켓을 버리고 같은 엔드포인트에 다시 붙는다",
    ),
    i("redraw", Done, "prefix r"),
    i("remote-attach", Done, "팔레트 → host 입력"),
    i("remote-detach", Done, "팔레트 → host 입력(비우면 전부)"),
    i("remote-new-tab", Done, "팔레트 → host 입력"),
    i("rename-pane", Done, "prefix T · 팔레트 · 메뉴"),
    i("rename-tab", Done, "prefix , (입력 화면)"),
    i("resize-pane", Done, "prefix H J K L · prefix z (줌) · 경계선 드래그"),
    i("respawn-pane", Done, "팔레트 - 죽은 패널에 셸 다시"),
    i(
        "restart-all",
        Done,
        "팔레트 → 드라이런 → 안전하면 곧장, 실패하면 실패 항목을 적어 재확인 → 서버 재시작 + 클라 재기동",
    ),
    i(
        "restart-cold",
        Done,
        "팔레트 → 기본 취소인 위험 확인 → 서버·pty-host 종료 및 재기동 성공 후 GUI 재기동",
    ),
    i("restart-check", Done, "팔레트 - 드라이런 결과 화면(부작용 없음)"),
    i("restart-server", Done, "팔레트 → 드라이런 게이트 → 실행(파이썬과 같은 순서)"),
    i("restore-layout", Done, "팔레트 - 전체 배치 복원"),
    i("rotate-window", Done, "prefix Ctrl+o"),
    i("run-shell", Done, "팔레트 → 명령 · 결과 화면(40줄) — 스레드에서 돈다"),
    i("save-layout", Done, "팔레트 - 전체 배치 영속"),
    i("select-layout", Done, "프리셋 목록 화면 → 고르면 적용"),
    i("select-pane", Done, "prefix 화살표 · prefix o · prefix ; · 마우스 클릭"),
    i("select-tab", Done, "prefix 0~9"),
    i("send-escape", Done, "팔레트 · esc e · Shift+ESC"),
    i("send-keys", Done, "팔레트 → 키 표기(hello Enter · C-c)"),
    i("set", Done, "팔레트 → `옵션 값` 한 줄(설정 파일에 쓴다)"),
    i("set-hook", Done, "팔레트 → 입력 화면 · -u 로 풀기 · 설정 파일의 hook 줄도 읽는다"),
    i("settings", Done, "팔레트 · 화면에서 값을 바꾼다(33줄)"),
    i("show-hooks", Done, "읽는 화면 - 파이썬과 같은 `이벤트 → 명령` 줄"),
    i("show-options", Done, "팔레트 - 설정 화면을 연다"),
    i("single-border", Done, "팔레트 - 값 없이 서버가 뒤집는다"),
    i("source-file", Done, "팔레트 - 설정을 다시 읽고 이번 판에 적용"),
    i("split-window", Done, "prefix % (좌우) · prefix \" (상하)"),
    i("strip-box-drawing", Done, "설정 화면 - 붙여넣기에서 테두리 제거"),
    i("swap-pane", Done, "prefix { }"),
    i("swap-tab", Done, "팔레트 → 번호 입력"),
    i("synchronize-panes", Done, "팔레트 · 상태줄에 [동기화] 표식"),
    i("unbind-key", Done, "팔레트 → `[-n] 키`"),
    i("unpin-tab", Done, "팔레트 - 끄기"),
    i("version", Done, "팔레트 - 서버 버전·가동 시간"),
    i("about", Done, "팔레트 → 콘텐츠 탭(서버 open_content · pytmux-749)"),
    i("release-note", Done, "팔레트 → 콘텐츠 탭(서버 open_content kind=release-note · pytmux-843)"),
    i("vt-parser", Done, "설정 화면 → 다음 값 · 팔레트"),
    i("win-mouse-motion", Done, "팔레트 · 효과 = 서버 광고 캡(3→2) · GUI 는 1003 앱에 move(pytmux-581)"),
    i("window-size", Done, "설정 화면 → 다음 값 · 팔레트"),
    i("history-limit", Done, "설정 화면 → 다음 값 · 팔레트 · 명령줄 `history-limit <행수>`(pytmux-789)"),
];

/// prefix 모드 키(`clientutil.PREFIX_KEYS`).
static PREFIX_KEYS: &[Item] = &[
    i("p_P", Done, "탭 고정 토글"),
    i("p_T", Done, "prefix T - 패널 제목 입력"),
    i("p_amp", Done, "탭 닫기"),
    i("p_arrows", Done, "화살표로 패널 이동"),
    i("p_bang", Done, "패널을 새 탭으로"),
    i("p_c", Done, "새 탭"),
    i("p_co", Done, "Ctrl+o 패널 회전"),
    i("p_colon", Done, "prefix : — 명령 팔레트(치면 좁혀진다 · Enter 실행)"),
    i("p_comma", Done, "prefix , — 이름 입력 화면(현재 이름이 채워져 있다)"),
    i("p_d", Done, "detach = 이 클라 창을 닫는다"),
    i("p_dot", Done, "prefix . — 옮길 자리(번호) 입력"),
    i("p_dq", Done, "상하 분할"),
    i("p_enter", Done, "prefix Enter - 메뉴(30줄 · 파이썬 32줄 — 격차는 MenuScreen 이 센다)"),
    i("p_eq", Done, "prefix = — 버퍼 목록에서 골라 붙여넣기"),
    i("p_hjkl", Done, "H J K L 로 경계 밀기(3칸)"),
    i("p_l", Done, "직전 탭"),
    i("p_lb", Done, "prefix [ — 스크롤 모드"),
    i("p_np", Done, "n / p 로 다음·이전 탭"),
    i("p_num", Done, "0~9 로 탭 선택"),
    i("p_o", Done, "다음 패널"),
    i("p_pct", Done, "좌우 분할"),
    i("p_q", Done, "prefix q - 패널 번호 · 숫자로 그 패널"),
    i("p_r", Done, "화면 다시 그리기"),
    i("p_rb", Done, "] 로 버퍼 맨 앞 붙여넣기"),
    i("p_semi", Done, "직전 패널"),
    i("p_space", Done, "레이아웃 순환"),
    i("p_swap", Done, "{ } 로 이웃과 교환"),
    i("p_t", Done, "시계 오버레이 — clock 플러그인 화면 재현"),
    i("p_w", Done, "prefix w — 트리(개요) 목록에서 탭·패널 선택"),
    i("p_x", Done, "패널 닫기"),
    i("p_z", Done, "줌 토글"),
];

/// esc 모드 키(`clientutil.ESC_MODE_KEYS`).
static ESC_KEYS: &[Item] = &[
    i("e_P", Done, "esc P — 탭 고정(핀) 토글"),
    i("e_arrows", Done, "esc ←↑↓→ — 패널 이동(G1c) · **모드를 유지한다**(정본과 같다 — 연속으로 옮긴다)"),
    // esc b — 블록(명령 + 그 출력) 하나를 골라 `↑↓` 로 옮기고 `Ctrl+C` 로 복사한다.
    // ★ **정본이 우리를 뒤따라 온 줄**이다(pytmux-469 · 449 ⑴): 이 표면은 GUI 에 먼저
    //   섰고(pytmux-18), 갈림 대장이 그 줄을 「정본에도 낼 수 있는데 없다」로 들고
    //   있었다. 이제 양쪽에 있으므로 대장에서 빠지고 이 표에 든다.
    i("e_b", Done, "esc b — 블록 고르기 모드(↑↓ 이동 · Ctrl+C 복사 · Esc/q/Enter 나가기)"),
    i("e_bt", Done, "esc ` — 리터럴 백틱"),
    i("e_colon", Done, "esc : — 같은 팔레트"),
    i("e_down", Done, "↓ 최하단 → 하단 배지 포커스 · ←→ 순환 · Enter 실행"),
    i("e_e", Done, "esc e — 패널에 ESC"),
    // ⛔ **이 줄이 틀린 말을 적고 있었다**(정정 2026-09-02 · pytmux-33 ⓖ3): *"명령 모드에서
    //   두 번째 ESC 가 패널로 간다"*. 그것은 우리가 하던 일이고 **정본은 반대**를 사용자
    //   요청으로 못박아 두었다(`clientio._handle_esc_mode` · 56632 불변). 손으로 적는 칸은
    //   이렇게 낡는다 — 그래서 그 축을 재는 자를 따로 세웠다
    //   (`mode_transition_conformance.rs` 가 정본 소스에서 직접 뽑는다).
    i("e_esc", Done, "명령 모드에서 두 번째 ESC 는 **모드만 푼다**(패널로 안 보낸다 — 정본과 같다)"),
    // esc f — 열린 **모든 탭·패널**의 스크롤백을 한 번에 훑어 결과 목록을 띄우고 그
    // 자리로 점프한다(pytmux-27). `SearchResultsScreen` 줄과 짝이다.
    i("e_f", Done, "esc f — 전역 검색 물음(`search_all`)을 연다 · 메뉴 search_all 과 같은 자리"),
    i("e_help", Done, "esc ? — 키 도움말 화면"),
    i(
        "e_ins",
        Done,
        "esc Insert · Shift+Delete — 여러 줄 작성창(블록 선택 편집 → 투입)",
    ),
    i(
        "e_jump",
        Done,
        "esc Ctrl+↑/↓ — 이전·다음 프롬프트로 점프(스크롤 모드로 들어가 연타)",
    ),
    i("e_c", Done, "esc c — 지금 디렉토리에서 Claude Code 가 도는 새 탭(pytmux-137)"),
    i("e_n", Done, "esc n — 새 탭(G1c)"),
    i("e_num", Done, "esc 1~9 — 번호로 **비고정** 탭 전환(그룹 안 왼쪽부터 · pytmux-673)"),
    i("e_snum", Done, "esc Shift+1~9 — 번호로 **고정** 탭 전환(고정 구역 왼쪽부터 · pytmux-673)"),
    i("e_p", Done, "esc p — 상하 분할(G1c)"),
    i("e_sesc", Done, "Shift+ESC — 모드에 안 들어가고 패널에 ESC · **esc 모드 안에서도** 같다(정본과 같다)"),
    i("e_tab", Done, "esc Tab — 탭 스위처(Tab/↑↓ 고르기 · Enter 전환 · Esc 취소)"),
    i("e_tb", Done, "←→ · Enter · +/a · x/d · Shift+←→ 이동 · ↓/Esc 복귀"),
    i("e_up", Done, "↑ 최상단 → 탭바 포커스([+]·[x] 포함)"),
];

/// 설정 화면 항목(`clientutil.SETTINGS`).
static SETTINGS: &[Item] = &[
    i(
        "alt-scroll",
        Done,
        "설정 화면 - TUI 가 기동 때 ESC[?1007l 로 단말 대체 스크롤을 끄고 끝낼 때 되돌린다 · GUI 는 해당 없음",
    ),
    i("ambiguous-width", Done, "설정 화면 - unicode-width 의 CJK 판정을 쓴다(auto=narrow)"),
    i("automatic-rename", Done, "설정 화면 · 팔레트"),
    i("claude-command", Done, "설정 화면 → 동작 · `esc c` 가 실행할 명령(빈 값이면 셸만)"),
    i("coalesce-repaints", Done, "설정 화면 · 팔레트"),
    i("default-path", Done, "설정 화면 → 입력"),
    i("exit-empty", Done, "설정 화면 - 현재값도 status 의 exit_empty 로 온다(2026-07-30 서버 CL)"),
    i("exit-bang", Done, "설정 화면 - 현재값은 status 의 exit_bang(pytmux-801)"),
    i("shell-integration", Done, "설정 화면 - 현재값은 status 의 shell_integration(pytmux-791)"),
    i("claude-restore", Done, "설정 화면 - 현재값은 status 의 claude_restore(pytmux-974)"),
    i("prompt-history-bar", Done, "설정 화면 - 현재값은 status 의 prompt_history_bar · 끄면 고정 바를 안 그린다(pytmux-801)"),
    i("inactive-dim", Done, "설정 화면 · 팔레트 - 비활성 패널을 옅게"),
    i("inactive-dim-ratio", Done, "설정 화면 - Enter 로 올리고 한 바퀴"),
    i("language", Done, "설정 화면 「표시」 줄 · Enter 로 ko↔en · 영속은 lang 과 같은 길"),
    i("list-keys", Done, "설정 화면의 링크 - 키 도움말 화면"),
    i("copy-unwrap", Done, "설정 화면 - 복사할 때 앱이 접은 줄바꿈을 되돌린다(`proto::unwrap`)"),
    i("set-clipboard", Done, "설정 화면 - 패널 앱의 OSC 52 를 OS 클립보드에(pytmux-420 ①)"),
    i("claude-edit-keys", Done, "설정 화면 - Claude 프롬프트에서만 편집 키를 문서화된 키로(pytmux-851 · `proto::claude_edit`)"),
    i("claude-edit-undo-key", Done, "설정 화면 - off/ctrl+z · 옵트인 Ctrl+Z → Ctrl+_(pytmux-851)"),
    i("claude-edit-select", Done, "설정 화면 - off/copy/on · Shift 선택을 서버 엔진으로(pytmux-853 · `proto::prompt_sel`)"),
    i("claude-edit-ctrl-a", Done, "설정 화면 - line/smart/select-all · 연달아 두 번째 Ctrl+A = 전체 선택(pytmux-853)"),
    i("mode-keys", Done, "설정 화면 - vi/emacs 스크롤 키가 갈린다"),
    i("monitor-activity", Done, "설정 화면 · 팔레트"),
    i("monitor-bell", Done, "설정 화면 · 팔레트"),
    i("mouse", Done, "설정 화면 - 끄면 클라가 마우스를 아예 안 본다"),
    i("mouse-drag-copy", Done, "설정 화면"),
    i("mouse-drag-threshold", Done, "설정 화면 - 이 칸 수만큼 움직여야 선택이 시작된다"),
    i("nest-auto-attach", Done, "설정 화면 · 팔레트"),
    i("pane-border-status", Done, "설정 화면 · 팔레트"),
    i("prefix", Done, "설정 파일의 set prefix 를 읽는다(파이썬과 같은 파일·같은 탐색 순서)"),
    i(
        "remote-title",
        Done,
        "설정 화면 · 팔레트 - full/host/name · 원격 탭 제목을 **그릴 때만** 접는다(이름은 서버 계약이라 불변)",
    ),
    i(
        "set-titles",
        Done,
        "설정 화면 - TUI 는 OSC 2 로 단말 제목, GUI 는 창 제목 · 형식은 set-titles-string(#S:#I:#W)",
    ),
    i(
        "desktop-notify",
        Done,
        "설정 화면 - GUI 는 창이 뒤일 때 벨·Claude 턴 끝을 OS 알림으로(pytmux-788), TUI 는 값만 들고 바깥 단말 벨에 맡긴다",
    ),
    i("single-border", Done, "설정 화면 · 팔레트"),
    i("status-bg", Done, "상태줄 배경 - 이름(brightblue)·#rrggbb · 빈 값이면 테마"),
    i("status-fg", Done, "상태줄 글자색 - 같은 표기 · 빈 값이면 테마"),
    i("status-interval", Done, "설정 화면 → 다음 값 · 이 초마다 상태줄을 다시 그린다"),
    i("status-left", Done, "형식 문자열 - #S/#I/#W/#h/#H/#{pane_title} + strftime"),
    i("status-position", Done, "설정 화면 · 팔레트 - bottom(기본)/top · 배지줄이 곧 상태줄이다"),
    i("status-right", Done, "형식 문자열 - 파이썬 기본값을 그대로 편다"),
    i("strip-box-drawing", Done, "설정 화면"),
    i("synchronize-panes", Done, "설정 화면 · 팔레트"),
    i("tab-bar", Done, "설정 화면 - auto 면 탭 하나일 때 감춘다"),
    i("vt-parser", Done, "설정 화면 → 다음 값 · 팔레트"),
    i("win-mouse-motion", Done, "설정 화면 · 팔레트 · 효과 = 서버 광고 캡 · GUI move(pytmux-581)"),
    i("window-size", Done, "설정 화면 → 다음 값 · 팔레트"),
    i("history-limit", Done, "설정 화면 → 다음 값 · 팔레트 · 명령줄 `history-limit <행수>`(pytmux-789)"),
];

/// 팝업·모달 화면(`clientscreens.py` 의 `*Screen`).
static SCREENS: &[Item] = &[
    i(
        "ChooseBufferScreen",
        Done,
        "목록(index: preview)·Enter 붙여넣기·빈 상태 — 정본을 열어 보니 종전 사유(삭제·여러 줄 미리보기)가 파이썬에 없다(한 줄 preview·Enter 선택뿐)",
    ),
    i("ChooseLayoutScreen", Done, "프리셋 5개 - 파이썬과 같은 문구·값"),
    i(
        "ChooseTreeScreen",
        Done,
        "탭·패널 목록·이동 · d/x 로 그 자리 닫기(먼저 옮기고 확인 — 파이썬 on_key 동형). 종전 사유의 세션 조작·미리보기는 정본에 없었다",
    ),
    i(
        "CommandListScreen",
        Done,
        "그 화면의 역할을 팔레트가 한다 — 이름+파이썬 설명+타이핑 필터+실행(86/87 · 게이트가 지킨다). 카테고리 탭 대신 필터(모양 비목표)",
    ),
    i("CommandOptionsScreen", Done, "↑↓ 줄 · ←→ 값 · 만들어지는 명령줄이 보인다 · 18개 명령"),
    i(
        "ComposePromptScreen",
        Done,
        "박스·블록 선택·Enter 투입 · 프롬프트 인계(화면 긁기)와 투입 전 비우기까지",
    ),
    i("ConfirmScreen", Done, "y/Enter 예 · 그 외 아니오 · 파괴적 키(prefix x·&)가 이 위에 선다"),
    i(
        "InfoScreen",
        Done,
        "범용 1장 대신 전용 표면이 전부 대응 — options=설정 화면 · version·restart-check·run-shell·hooks·keys=전용 화면 · usage 류=알림(정본의 InfoScreen 용례 전수 대조)",
    ),
    i(
        "InfoTabsScreen",
        Done,
        "서버(RTT 60분 그래프 — ping/pong 실측)·세션 — 정본의 토큰 탭은 2026-06-12, REC 탭은 pytmux-930 에서 제거돼 없다",
    ),
    i(
        "MenuScreen",
        Done,
        "정본 줄 전부(파이썬 순서) — search 는 G9t 에서 서버 `search` 로, search_all 은 pytmux-27 에서 서버 `search_all` 로 배선",
    ),
    i("MergeRemoteTabScreen", Done, "같은 호스트의 다른 원격 탭 · h/v 로 방향"),
    i("NoticeHistoryScreen", Done, "등급 기호·색 · 새것이 위 · 상한 200"),
    i(
        "PromptScreen",
        Done,
        "한 줄 입력·확정·취소 + 인자 이력 후보(파이썬 arghist 와 같은 파일·같은 버킷 — ↑↓ 고르고 Tab 채움). 명령 이름 완성은 팔레트가 그 자리다",
    ),
    // 전역 검색 결과 판(pytmux-27) — 탭·패널·줄 미리보기 목록에서 Enter 로 그
    // 자리(탭+패널+스크롤)로 뛴다. 여는 길은 `esc f` 와 컨텍스트 메뉴 `search_all`.
    i("SearchResultsScreen", Done, "탭·패널·줄·미리보기 4열 · Enter 로 search_goto"),
    i("SettingsScreen", Done, "범주별 목록 — 파이썬 34줄 전부 대응(마지막 남았던 language 까지)"),
    i(
        "TabSwitcherScreen",
        Done,
        "탭 목록(시각 순서)·전환 · 패널 하위행을 tree 회신으로 뒤늦게 채우고(로컬·2패널 이상) 하위행 Enter 는 그 탭+그 패널로 — 파이썬 07-16 확장 동형",
    ),
    i("_SettingInputScreen", Done, "설정 값 입력 - 같은 Prompt 화면(prefix·default-path)"),
];

/// 평소 모드의 **키 반응**을 새로 만드는 기능(pytmux-872 · 한/영 자동 전환 시나리오 §11.6 ⑥).
///
/// 화면도 명령 이름도 아닌 표면이다 — 같은 스페이스·Backspace 가 조건부로 다르게 군다. 그래서 위 다섯
/// 표 어디에도 줄이 없고, 줄이 없으면 「GUI 에도 있나」를 아무도 안 센다. 모집단은 정본 앱을 눌러 뽑은
/// 답지(`fixtures/ime_autoswitch_contract.json` 의 `reactions`)이고, `Done` 의 근거는 그 답지를 두 클라에
/// 눌러 맞대는 자들이다(`interaction.rs` · `gui` 의 `session_view_autoswitch_contract_tests`).
static KEY_REACTIONS: &[Item] = &[i(
    "ime-autoswitch",
    Done,
    "평소 모드 스페이스 = 낱말 판정 → `ime-fix` · 직후 Backspace = 되돌리기 — 프리픽스·복사·esc·판에서는 안 타고      패널 전환·놓친 키가 버퍼를 비운다(정본 답지 26 시나리오 × 켬/끔을 GUI 가 단계마다 같게 낸다 · pytmux-872).      교정 뒤 OS 전환 예약·실패 표시를 두 클라에 연결했다. Windows GUI는 자기 창의 IMM 전환을 재판독으로 확인한다. 실제 키 입력 검증은 남아 있다(M3 · pytmux-870)",
)];

/// 표들의 이름과 알맹이 — 점수·분류·설명 검사가 **같은 목록**을 돈다.
///
/// 종전에는 테스트마다 다섯 줄을 다시 적었다. 표를 하나 더 만들면 어느 검사에는 넣고
/// 어느 검사에는 빠뜨리게 되고, 그러면 그 표는 조용히 검사 밖이다.
static TABLES: &[(&str, &[Item])] = &[
    ("commands", COMMANDS),
    ("prefix_keys", PREFIX_KEYS),
    ("esc_keys", ESC_KEYS),
    ("settings", SETTINGS),
    ("screens", SCREENS),
    ("key_reactions", KEY_REACTIONS),
];

/// 알맹이만(이름 없이) 도는 자리용.
static TABLES_ONLY: &[&[Item]] = &[COMMANDS, PREFIX_KEYS, ESC_KEYS, SETTINGS, SCREENS, KEY_REACTIONS];

/// 지금 점수. **양방향 래칫**이라 늘어도 줄어도 여기를 고쳐야 한다(모듈 문서 규칙 2).
///
/// `(표 이름, tui 덮음, tui 절반, gui 덮음, gui 절반)` — **뷰마다 한 쌍**이다(L2,
/// 계획 §6.1). 한 쌍만 두면 한 뷰가 뒤처지는 것을 이 숫자가 못 말한다: 실제로 GUI 가
/// 몇 달 뒤처져 있었고 그동안 점수는 만점이었다.
/// ⚠ **gui 칸은 아직 "잰 값"이 아니다**(2026-08-01). 3열로 쪼개기 전의 점수는 *정본 대
/// Rust 쪽 **아무** 뷰*였고(`CLIENT_PRODUCT_SET_2026-08-01.md` §4-G1), 쪼개면서 두 칸에
/// **같은 값을 넣었다**. 즉 지금 gui 칸은 "TUI 에만 있는 Done 을 GUI 것으로 셈하고 있을
/// 수 있다"는 종전 상태를 그대로 물려받았다.
///
/// 이 칸을 진짜로 재는 것(=표면 189개를 GUI 기준으로 전수 확인)이 **Rust TUI 퇴역의
/// 문턱**이다(같은 문서 §5 의 S3). 그때까지 이 숫자를 "GUI 가 다 된다"로 읽지 말 것.
static SCORE: &[(&str, usize, usize)] = &[
    // 89 → 90: `layout-list` 이 정본 COMMANDS 에 줄을 얻고 GUI 팔레트도 받는다(pytmux-537 ②).
    // 91 → 92: `about` 이 `version` 별칭에서 떨어져 고유 명령(콘텐츠 탭)이 됐다(pytmux-749).
    // 92 → 93: `history-limit` 이 정본 COMMANDS 에 줄을 얻고 GUI 도 받는다(pytmux-789).
    // 93 → 94: `exit-bang`(pytmux-801 · 플러그인 끄기를 대신하는 개별 옵션).
    // 94 → 96: `prompt-history-bar` · `namesync-auto`(pytmux-801 슬라이스 2).
    // 96 → 95: `plugins`(관리 화면)를 정본·GUI 둘 다에서 걷었다(pytmux-802 S03).
    // 95 → 96: `shell-integration`(pytmux-791 · 셸 통합 자동 주입 끄기).
    // 96 → 97: `release-note`(pytmux-843 · 릴리스 노트 콘텐츠 탭).
    // 97 → 98: `restart-cold`(pytmux-966).
    // 98 → 99: `claude-restore` 명령과 팔레트 선택지(pytmux-974).
    // 99 → 98: `namesync-auto` 를 정본·GUI 둘 다에서 걷었다(pytmux-1056 · 이름 동기화 은퇴 — 은퇴 안내로 답한다).
    ("commands", 98, 0),
    // 32 → 31: prefix R(토큰리밋 자동재개)를 정본·GUI 둘 다에서 걷었다(pytmux-526).
    ("prefix_keys", 31, 0),
    // 20 → 21: esc Shift+1~9(고정 탭 번호)가 정본·GUI 둘 다에 줄을 얻었다(pytmux-673).
    ("esc_keys", 21, 0),
    // 38 → 40: desktop-notify(pytmux-788) · history-limit(pytmux-789).
    // 40 → 41: exit-bang(pytmux-801).
    // 41 → 43: prompt-history-bar · namesync-auto(pytmux-801 슬라이스 2).
    // 43 → 42: `plugins` 링크 줄(관리 화면)을 정본·GUI 둘 다에서 걷었다(pytmux-802 S03).
    // 42 → 43: shell-integration(pytmux-791).
    // 43 → 45: claude-edit-keys · claude-edit-undo-key(pytmux-851).
    // 45 → 47: claude-edit-select · claude-edit-ctrl-a(pytmux-853).
    // 47 → 48: `claude-restore` 설정과 서버 현재값(pytmux-974).
    // 48 → 47: `namesync-auto` 설정 줄을 정본·GUI 둘 다에서 걷었다(pytmux-1056).
    ("settings", 47, 0),
    // 18 → 17: `PluginManagerScreen` 을 정본·GUI 둘 다에서 걷었다(pytmux-802 S03).
    ("screens", 17, 0),
    // 0 → 1: 한/영 자동 전환의 스페이스·Backspace 반응(pytmux-872 · 정본 답지와 GUI 를 단계마다 맞댄다).
    ("key_reactions", 1, 0),
];

// ══ 재서 채우는 축 둘 — 모집단이 **픽스처 전수**다(pytmux-455) ═════════════════
//
// # 왜 이 둘이 새로 들어왔나
//
// 위 다섯 표(`COMMANDS`·`PREFIX_KEYS`·`ESC_KEYS`·`SETTINGS`·`SCREENS`)의 **줄**은 이미
// 픽스처가 정한다(`check_set` 이 집합 동일을 강제한다). 그런데 **어느 칸을 세느냐**는
// 2026-07-28 로드맵 G0 이 손으로 고른 다섯이었고, 정본이 그 뒤 늘린 표면은 픽스처 쪽
// 게이트가 잡아도 **래칫의 수에는 안 들었다**. 그래서 「195/196」은 «정본 전체 대 GUI»가
// 아니라 «G0 목록 대 GUI»의 수였다(비교표 1판 §4 가 별개 이슈로 남긴 그 일이다).
//
// # 왜 이 둘만 «잰» 축인가
//
// 위 다섯은 사람이 `Cover` 를 적는다 — 「그 표면이 쓸 만하게 있나」는 눌러 봐야 아는
// 판단이라서다. 이 둘은 다르다: 물음이 **「그 이름을 받나」·「그 키가 무언가 하나」**로
// 좁아서 코드에 직접 물을 수 있고, 그래서 사람이 적을 것이 없다. 195 줄에 사유를 손으로
// 적게 하면 그 사유는 다음 날 낡는다.
//
// ⛔ 재는 축이라고 **판정이 약해지지 않는다** — 아래 `the_ratchet_population_is_the_whole_fixture`
// 가 「픽스처의 표면 칸은 전부 세거나 사유와 함께 빠진다」를 강제하고, 점수는 종전과
// 같은 양방향 래칫이다.

/// 정본이 받는 명령 이름 하나를 **우리도 받나**.
///
/// 정본 팔레트가 `split-window -h` 처럼 플래그를 품으므로 기본형으로 견준다
/// (`divergence_ledger` 가 정본 분류를 찾는 방식과 같아야 둘이 안 갈린다).
fn we_take_the_command(name: &str) -> bool {
    // 별칭도 **받는 것**이다(pytmux-470) — `killp` 를 치면 `kill-pane` 이 선다. 「무엇을
    // 받나」의 정본은 `base::resolve_command_name` 한 자리이고, 그 표가 정본과 같은지는
    // `command_alias_conformance.rs` 가 전수로 잰다.
    let canonical = base::resolve_command_name(name);
    base::PALETTE
        .iter()
        .any(|e| e.name == canonical || e.name.split(' ').next() == Some(canonical))
        // 팔레트 줄이 없는 이름 — 명령 줄 실행기가 받나(pytmux-576 · 감춘 `monitor-bell`, 인자로
        // 가르는 `setw`). 그 실행기가 **무엇을 내보내는지**는 `command_line_conformance.rs` 가 잰다.
        || base::cmdline::knows(name)
}

/// 정본 스크롤 모드의 키 하나를 **우리도 받나**(누르면 무언가 하나).
///
/// ⚠ **`mode-keys` 를 셋 다 물어본다.** 정본의 `j`/`k`·`ctrl+u`·`ctrl+v` 류는 그 설정에
/// 딸린 키이지 무조건 걸리는 키가 아니고(`SCROLL_BINDINGS` 머리말이 그 사정을 적는다),
/// 기본값만 물으면 **설정을 켠 사람에게는 되는 것**을 「없다」로 세게 된다 — 첫 회차에
/// 실제로 여덟을 그렇게 잘못 셌다.
fn we_take_the_scroll_key(name: &str) -> bool {
    let Some((key, mods)) = divergence::key_of(name) else {
        return false;
    };
    ["", "vi", "emacs"].iter().any(|mode_keys| {
        let mut state = base::keys::ModeState::default();
        state.enter_scroll();
        !matches!(
            state.press_in(mode_keys, key, mods),
            base::keys::KeyOutcome::Ignored
        )
    })
}

/// 재서 채운 한 축 — `(이름, 덮었나)`.
fn measured(names: &[String], take: impl Fn(&str) -> bool) -> Vec<(String, bool)> {
    names.iter().map(|n| (n.clone(), take(n))).collect()
}

/// 픽스처의 칸 중 **표면을 세는 것**과, 그것을 어느 축이 맡나.
///
/// ⛔ 여기 없는 칸이 픽스처에 생기면 아래 시험이 운다 — 그때 「세나 안 세나」를 정하게
/// 된다. 그것이 이 이슈가 요구한 «모집단 = 픽스처 전수»의 실체다: 새 표면이 조용히
/// 모집단 밖에 남는 길을 없앤다.
static POPULATION: &[(&str, &str)] = &[
    ("commands", "COMMANDS 표"),
    ("prefix_keys", "PREFIX_KEYS 표"),
    ("esc_keys", "ESC_KEYS 표"),
    ("settings", "SETTINGS 표"),
    ("screens", "SCREENS 표"),
    ("client_cmds", "재서 채운다(그 이름을 받나)"),
    ("scroll_keys", "재서 채운다(그 키가 무언가 하나)"),
];

/// 표면을 세지 **않는** 칸과 그 사유.
///
/// ⛔ 사유 없는 제외는 그냥 빠뜨린 것이다.
static NOT_SCORED: &[(&str, &str)] = &[
    (
        "menu_items",
        "명령의 **다른 입구**다 — 같은 일을 두 번 세면 진행률이 부풀고, F10 메뉴가 \
         덮는지는 `MENU_ITEMS` 를 그대로 쓰는 `keymap::menu_rows` 위에서 \
         `category_conformance`(항목·계층·차례)와 `divergence_ledger`(정본에 없는 항목 0)가 잰다",
    ),
    (
        "set_options",
        "`set` 명령의 **인자**다(표면이 아니라 그 표면이 받는 값). 그 옵션 전부를 \
         정본 파서(`load_config`·`apply_option`)가 읽는 대로 GUI 가 읽나는 \
         `config_grammar_conformance` 가 잰다(pytmux-567 — 이 칸 25개가 그 픽스처에 다 있다)",
    ),
    (
        "mouse_gestures",
        "`list-keys` 가 보여 주는 **도움말 문구**다 — 같은 제스처를 우리는 다르게 묶어 \
         적기도 해서(클릭을 휠 줄에) 글자 대조가 거짓 실패를 낳는다. 문구는 \
         `mouse_gesture_conformance` 가 **개수**로 재고, 제스처의 동작(서버로 나가는 것)은 \
         `session_view_mouse_conformance_tests` 가 정본 시나리오 전수로 잰다(pytmux-569)",
    ),
    (
        "command_help",
        "명령의 **설명문**이다(있나 없나가 아니라 무엇이라 적혔나) — `help_i18n` 이 잰다",
    ),
    (
        "command_help_en",
        "위의 영어 짝 — 같은 이유(`help_i18n` 이 ko 원문과 영어 번역을 한 번에 잰다)",
    ),
    (
        "esc_key_modes",
        "「그 키를 누르면 **모드가 어떻게 되나**」다 — 있나 없나는 `esc_keys` 가 이미          세고, 이쪽은 `mode_transition_conformance` 가 눌러서 잰다",
    ),
    (
        "prefix_key_modes",
        "위의 prefix 짝 — 같은 이유(`mode_transition_conformance` 가 prefix 모드도 눌러서 잰다)",
    ),
    (
        "client_cmd_groups",
        "`client_cmds` 와 **같은 이름들**이다 — 그것을 「어느 갈래에 묶였나 · 그 갈래가 \
         이름으로 다시 가르나」로 다시 적은 것이라 두 번 세면 진행률이 부푼다. 이 칸의 \
         쓰임은 세는 것이 아니라 **별칭 표가 정본과 같은지 대조하는 재료**이고, 그 \
         대조는 `command_alias_conformance` 가 전수로 한다(pytmux-470)",
    ),
];

/// 픽스처의 명령 전부가 팔레트에 실려 있는가 — `commands`/`list-commands` 의 Done 을
/// 지키는 게이트다(파이썬이 명령을 늘리면 팔레트가 따라잡을 때까지 여기가 운다).
///
/// 예외는 **하나**다 — `monitor-bell` 은 **사용자 결정으로 화면에서 감췄다**
/// (§10-21ⓜ — "당장은 지원하지 않겠다"). 못 하는 것이 아니라 **입구를 닫은** 것이다.
///
/// ★ **`paste-clipboard` 는 2026-08-23 에 이 목록에서 나갔다**(pytmux-159·363·364).
///   여기 「Ctrl+Shift+V 가 주 입구라 팔레트에는 없어도 된다」고 적혀 있었는데, 그 문장이
///   면제해 준 것은 **뷰별 능력이 아니라 결함 셋**이었다:
///   ⑴ 단축키를 모르는 사람에게는 기능이 없는 것과 같았고(실제로 그렇게 제보가 왔다),
///   ⑵ 정본이 정한 「`paste` 의 첫 후보는 클립보드」가 GUI 에서 뒤집혔고,
///   ⑶ 사유문이 말하던 **이미지**는 CL 71667 에 지워진 뒤 트리에 없었다.
///   ⇒ 예외 목록에 이름을 넣는 것은 **재는 것을 멈추는 일**이다. 사유가 「뷰별 능력」이
///   아니면 넣지 않는다.
/// 정본 목록에 있으나 **우리 팔레트에 안 싣는** 이름과 그 사유.
///
/// ⛔ 이름을 여기 넣는 것은 **재는 것을 멈추는 일**이다. 사유가 「뷰별 능력」이나
/// 「사용자가 입구를 닫았다」가 아니면 넣지 않는다(아래 ★ 가 그 조건을 못박는다).
const NOT_IN_PALETTE: &[&str] = &[
        // ★ `monitor-bell` 은 **2026-11-13 에 이 목록에서 나갔다**(pytmux-642 · 사람 결정 — 정본처럼 보인다).
        // ★ `debug-stats` 는 **2026-09-03 에 이 목록에서 나갔다**(pytmux-457).
        //   여기 적혀 있던 사유는 *"이 명령이 내는 표는 파이썬 클라 프로세스의 것이라
        //   GUI 에는 그 힙이 아예 없다 — 같은 이름을 실으면 누르면 아무것도 못 재는
        //   입구가 된다"* 였고, 그 문장이 스스로 조건을 적어 뒀다: *"GUI 가 제 런타임을
        //   재는 같은 화면을 갖게 되면 그때 이 줄을 지우고 COMMANDS 를 Done 으로."*
        //   그 화면이 `Screen::DebugStats` 다(그린 프레임·프레임 간격·그린 칸·큐 깊이·
        //   RTT·상주 메모리). ⇒ 사유가 사라졌으므로 면제도 사라진다.
];

#[test]
fn every_python_command_is_in_the_palette() {
    let have: BTreeSet<&str> = base::PALETTE
        .iter()
        .flat_map(|e| [e.name, e.name.split(' ').next().unwrap_or(e.name)])
        .collect();
    let missing: Vec<String> = fixture()
        .commands
        .keys()
        .filter(|name| !NOT_IN_PALETTE.contains(&name.as_str()) && !have.contains(name.as_str()))
        .cloned()
        .collect();
    assert!(
        missing.is_empty(),
        "파이썬 명령이 팔레트에 없다(실을 수 없으면 NOT_IN_PALETTE 에 이유와 함께): {missing:?}"
    );
}

fn split(items: &[Item]) -> (usize, usize) {
    (
        items.iter().filter(|x| x.cover == Done).count(),
        items.iter().filter(|x| x.cover == Partial).count(),
    )
}

fn check_set(label: &str, table: &[Item], fixture: impl Iterator<Item = String>) {
    let want: BTreeSet<String> = fixture.collect();
    let have: BTreeSet<&str> = table.iter().map(|x| x.name).collect();
    let missing: Vec<&String> = want.iter().filter(|n| !have.contains(n.as_str())).collect();
    let extra: Vec<&&str> = have.iter().filter(|n| !want.contains(**n)).collect();
    assert!(
        missing.is_empty(),
        "{label}: 파이썬에 있는데 이 표에 없다 {missing:?}\n\
         새로 생긴 것이면 분류(Done/Partial/Missing)를 적을 것 — 분류하지 않으면 \
         '남은 일'에서 조용히 빠진다."
    );
    assert!(
        extra.is_empty(),
        "{label}: 이 표에만 있고 파이썬에는 없다 {extra:?}\n\
         파이썬이 지운 것이면 여기서도 지운다(네이티브 전용 기능은 이 표가 아니라 \
         리포트에 적는다)."
    );
}

#[test]
fn every_surface_is_classified() {
    let fx = fixture();
    check_set("commands", COMMANDS, fx.commands.keys().cloned());
    check_set("prefix_keys", PREFIX_KEYS, fx.prefix_keys.keys().cloned());
    check_set("esc_keys", ESC_KEYS, fx.esc_keys.keys().cloned());
    check_set("settings", SETTINGS, fx.settings.keys().cloned());
    check_set("screens", SCREENS, fx.screens.iter().cloned());
    check_set("key_reactions", KEY_REACTIONS, key_reactions().into_iter());
}

/// 평소 모드의 키 반응을 새로 만드는 정본 기능 — 정본 앱을 눌러 뽑은 답지에서 읽는다(pytmux-872).
fn key_reactions() -> Vec<String> {
    let v: serde_json::Value = serde_json::from_str(include_str!("fixtures/ime_autoswitch_contract.json"))
        .expect("ime_autoswitch_contract.json — scripts/gen_ime_autoswitch.py 로 다시 뽑을 것");
    v["reactions"].as_array().expect("reactions").iter().map(|x| x.as_str().unwrap().to_owned()).collect()
}

#[test]
fn the_score_moves_only_on_purpose() {
    for (label, items) in TABLES {
        let (_, want_done, want_partial) = SCORE
            .iter()
            .find(|(name, ..)| name == label)
            .unwrap_or_else(|| panic!("{label} 이 SCORE 에 없다"));
        assert_eq!(
            split(items),
            (*want_done, *want_partial),
            "{label} 의 점수가 달라졌다 — 늘었으면 **같은 CL 에서** SCORE 를 고치고, \
             줄었으면 무엇이 사라졌는지 확인할 것"
        );
    }
}

#[test]
fn a_classified_item_says_how() {
    // Done/Partial 인데 설명이 없으면 그 분류는 다음 사람에게 아무 말도 안 한다 —
    // 특히 Partial 은 **무엇이 모자라나**가 곧 다음 할 일이다.
    for items in TABLES_ONLY {
        for item in *items {
            if item.cover != Missing {
                assert!(
                    !item.note.is_empty(),
                    "{}: {:?} 인데 설명이 없다",
                    item.name,
                    item.cover
                );
            }
        }
    }
}

#[test]
fn the_fixture_keeps_the_surfaces_we_do_not_score_yet() {
    // 메뉴 항목은 **명령의 다른 입구**이고 set 옵션은 `set` 명령의 인자라 따로 세지
    // 않는다. 그래도 픽스처에는 남긴다 — 파이썬이 그 표를 지우거나 이름을 바꾸면
    // diff 에 보여야 하고, 그때 세는 단위를 다시 정한다.
    let fx = fixture();
    assert!(!fx.menu_items.is_empty(), "메뉴 항목이 비었다");
    assert!(!fx.set_options.is_empty(), "set 옵션이 비었다");
}

/// 사유문이 「누가 잰다」고 이름 댄 자 — 백틱 안의 `…_conformance…`·`…_ledger`·`help_i18n`·
/// `…_tests` 꼴 이름 — 가 **실제 시험 파일**로 있나.
///
/// ⛔ 사유가 가리키는 자가 지워지거나 이름이 바뀌면, 그 칸은 «다른 자가 잰다»는 말만 남고
///    아무도 안 잰다(pytmux-599 재심에서 `options.rs`·`mouse_conformance` 만 대던 사유 둘이
///    그렇게 낡아 있었다). 칸마다 자가 **하나 이상** 이름으로 서야 한다.
#[test]
fn every_not_scored_reason_names_a_ruler_that_exists() {
    let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR"));
    let places = [root.join("tests"), root.join("../gui/src")];
    let is_ruler = |t: &str| {
        !t.is_empty()
            && t.chars().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_')
            && (t.contains("conformance")
                || t.ends_with("_ledger")
                || t.ends_with("_tests")
                || t == "help_i18n")
    };
    for (name, why) in NOT_SCORED {
        let rulers: Vec<&str> = why.split('`').skip(1).step_by(2).filter(|t| is_ruler(t)).collect();
        assert!(!rulers.is_empty(), "{name}: 사유가 재는 자를 이름으로 안 댄다 — {why}");
        for ruler in rulers {
            let found = places.iter().any(|dir| dir.join(format!("{ruler}.rs")).is_file());
            assert!(found, "{name}: 사유가 댄 자 `{ruler}` 가 시험 파일로 없다(proto/tests · gui/src)");
        }
    }
}

#[test]
fn the_ratchet_population_is_the_whole_fixture() {
    // ⛔ **이 이슈의 관문이다**(pytmux-455). 픽스처가 세는 표면 칸은 전부 축이 맡거나
    //    **사유와 함께** 빠져야 한다 — 그래야 정본이 표면 갈래를 하나 늘렸을 때
    //    래칫이 저절로 그 사실을 만난다.
    let raw: serde_json::Value = serde_json::from_str(include_str!(
        "fixtures/client_surface.json"
    ))
    .expect("픽스처를 못 읽는다");
    let keys: Vec<&String> = raw
        .as_object()
        .expect("픽스처가 객체가 아니다")
        .keys()
        .filter(|k| !k.starts_with('_'))
        .collect();
    let mut unclaimed: Vec<&str> = Vec::new();
    for key in &keys {
        let scored = POPULATION.iter().any(|(n, _)| *n == key.as_str());
        let excused = NOT_SCORED.iter().any(|(n, _)| *n == key.as_str());
        if !scored && !excused {
            unclaimed.push(key.as_str());
        }
    }
    assert!(
        unclaimed.is_empty(),
        "픽스처에 새 칸이 생겼는데 세지도 않고 사유도 없다: {unclaimed:?}\n\
         ⛔ 「세나 안 세나」를 정할 것 — 정하지 않으면 그 표면은 조용히 모집단 밖에 남고,\n\
         그때 진행률은 «정본 전체 대 GUI» 가 아니라 «옛 목록 대 GUI» 가 된다."
    );
    // 죽은 줄도 잡는다 — 정본이 칸을 지웠는데 우리 표에 남아 있으면 그 축은 아무것도
    // 안 세면서 이름만 있다.
    for (name, why) in POPULATION.iter().chain(NOT_SCORED) {
        assert!(!why.is_empty(), "{name}: 사유 없는 줄이다");
        assert!(
            keys.iter().any(|k| k.as_str() == *name),
            "정본 픽스처에 없는 칸이 목록에 남아 있다: {name}"
        );
    }
}

#[test]
fn the_measured_axes_cover_every_name_canon_shows_in_its_palette() {
    // 재는 축의 **알맹이**다. 별칭·축약은 못 받아도(아래 점수가 그것을 센다) 정본이
    // **팔레트에 보여 주는** 이름은 하나도 빠지면 안 된다 — 사용자가 저쪽 화면에서 읽고
    // 이쪽에서 치는 이름이 그것이다.
    let fx = fixture();
    let shown: BTreeSet<&str> = fx.commands.keys().map(String::as_str).collect();
    let missing: Vec<&String> = fx
        .client_cmds
        .iter()
        .filter(|n| {
            shown.contains(n.as_str())
                && !NOT_IN_PALETTE.contains(&n.as_str())
                && !we_take_the_command(n)
        })
        .collect();
    assert!(
        missing.is_empty(),
        "정본 팔레트에 뜨는 이름을 우리가 안 받는다: {missing:?}"
    );
}

#[test]
fn every_name_we_do_not_take_is_one_canon_never_shows() {
    // 못 받는 것이 **별칭·축약뿐**인가. 이 단언이 없으면 「106 개 못 받는다」가
    // 어느 부류인지 다음 사람이 다시 세어야 한다.
    let fx = fixture();
    let shown: BTreeSet<&str> = fx.commands.keys().map(String::as_str).collect();
    for (name, ok) in measured(&fx.client_cmds, |n| we_take_the_command(n)) {
        if !ok {
            assert!(
                !shown.contains(name.as_str()) || NOT_IN_PALETTE.contains(&name.as_str()),
                "{name:?} 는 정본 팔레트에 뜨는데 우리가 안 받는다 — 별칭도 아니고 \
                 `NOT_IN_PALETTE` 의 사유도 없다"
            );
        }
    }
}

/// 재서 채운 축의 지금 점수 — **양방향 래칫**이다(위 다섯 표와 같은 규칙).
///
/// `(축, 덮음, 전체)`. 정본이 이름을 늘리면 전체가 늘고, 우리가 하나를 받기 시작하면
/// 덮음이 는다 — **둘 다 이 수를 같은 CL 에서 옮기게** 해서 「언제 무엇이 움직였나」가
/// 이력에 남는다.
static MEASURED_SCORE: &[(&str, usize, usize)] = &[
    // 92 → 188: 정본 별칭 96 을 `base::COMMAND_ALIASES` 로 받는다([[pytmux-470]]).
    // 팔레트에 **뜨는** 89 는 그대로다 — 별칭은 찾는 길이지 보여 주는 이름이 아니다.
    //
    // 188 → 190: `layout-list`(+별칭 `list-layouts`)가 정본 COMMANDS 와 팔레트에 같이
    // 줄을 얻었다(pytmux-537 ②).
    //
    // 190 → 193: `pin` → `pin-tab` · `unpin` → `unpin-tab`(가르는 갈래 안의 작은 동의어
    // 갈래로 접는다) · `zoom` → `resize-pane -Z`(같은 이름의 정본 메뉴 항목과 같은 일)
    // ([[pytmux-576]] · 규칙과 액션 단언은 `command_alias_conformance.rs`).
    //
    // 남던 둘은 **이름 하나 → 이름 하나**로는 못 받았다 — 명령 줄 실행기(`base::cmdline` ·
    // [[pytmux-572]])가 받는다:
    //   · `monitor-bell` — 정본이 `"bell" in c` 로 다시 가르는 이름이다. 팔레트에서 **감춘
    //     줄**(`base::HIDDEN_SURFACES` · 사용자 결정)은 그대로 감추고, 치거나 `bind` 하면 먹는다.
    //   · `setw` — 이름이 아니라 **인자**로 가른다(`setw monitor-bell on`).
    // 195 → 196: `:menu` 가 정본 COMMANDS 와 클라이언트 실행기에 들어왔다(pytmux-715).
    // 198 → 199: `exit-bang` — 플러그인 끄기를 대신하는 개별 옵션(pytmux-801 · S02).
    // 199 → 201: `prompt-history-bar` · `namesync-auto`(pytmux-801 슬라이스 2).
    // 201 → 199: `plugins` · `plugin-manager` 를 정본 실행기에서 걷었다(pytmux-802 S03).
    // 199 → 200: `shell-integration`(pytmux-791).
    // 200 → 201: `release-note`(pytmux-843 · 릴리스 노트 콘텐츠 탭).
    // 201 → 202: `restart-cold`(pytmux-966).
    // 202 → 203: `claude-restore` 를 두 클라이언트 실행기에서 받는다(pytmux-974).
    // 203 → 202: `namesync-auto` 를 정본 실행기에서 걷었다(pytmux-1056 — 은퇴 안내는 기능 디스패치가 낸다).
    ("client_cmds", 202, 202),
    // ★ **첫 회차에 여덟이 공백으로 보였는데 오라클이 틀린 것이었다**(pytmux-455).
    //   `j`/`k`·`ctrl+u`·`ctrl+v` 류는 정본에서도 `mode-keys`(vi·emacs) 에 딸린 키인데
    //   기본값만 물었다 — 셋 다 물으니 전수다. 「없다」로 적었으면 있는 것을 다시
    //   만들 뻔했다.
    ("scroll_keys", 25, 25),
];

#[test]
fn the_measured_score_moves_only_on_purpose() {
    let fx = fixture();
    for (label, want_done, want_total) in MEASURED_SCORE {
        let (names, took): (&Vec<String>, Vec<(String, bool)>) = match *label {
            "client_cmds" => (
                &fx.client_cmds,
                measured(&fx.client_cmds, |n| we_take_the_command(n)),
            ),
            "scroll_keys" => (
                &fx.scroll_keys,
                measured(&fx.scroll_keys, |n| we_take_the_scroll_key(n)),
            ),
            other => panic!("{other} 축이 없다"),
        };
        let done = took.iter().filter(|(_, ok)| *ok).count();
        assert_eq!(
            (done, names.len()),
            (*want_done, *want_total),
            "{label} 의 점수가 달라졌다 — 늘었으면 **같은 CL 에서** MEASURED_SCORE 를 \
             고치고, 줄었으면 무엇이 사라졌는지 확인할 것"
        );
    }
}

#[test]
fn print_the_missing_scroll_keys() {
    // 게이트가 아니라 **자**다. 별칭이 아닌 진짜 공백이라 이름이 곧 다음 할 일이다.
    let fx = fixture();
    let missing: Vec<String> = measured(&fx.scroll_keys, |n| we_take_the_scroll_key(n))
        .into_iter()
        .filter(|(_, ok)| !ok)
        .map(|(n, _)| n)
        .collect();
    println!(
        "\n정본 스크롤 모드가 받는데 우리가 안 받는 키 {}: {missing:?}\n",
        missing.len()
    );
}

#[test]
fn print_the_score() {
    // `--nocapture` 로 보는 진행률. 실패하지 않는다 — 이건 게이트가 아니라 **자**다.
    //
    // ⚠ 이 수는 아직 GUI 기준으로 **잰 값이 아니다**(`SCORE`·`Item` 머리말).
    println!("\n패리티(로드맵 G0 기준 · 정본 대 GUI):");
    let (mut all_done, mut all_partial, mut total) = (0, 0, 0);
    for (label, items) in TABLES {
        let (done, partial) = split(items);
        all_done += done;
        all_partial += partial;
        total += items.len();
        println!(
            "  {label:<12} 덮음 {done:>3} · 절반 {partial:>3} · 남음 {:>3} (전체 {})",
            items.len() - done - partial,
            items.len()
        );
    }
    println!(
        "  {:<12} 덮음 {all_done:>3} · 절반 {all_partial:>3} · 남음 {:>3} (전체 {total})",
        "합계",
        total - all_done - all_partial
    );
    // ── 재서 채운 축(pytmux-455) — 모집단이 픽스처 전수다 ────────────────────
    let fx = fixture();
    println!("\n재서 채운 축(사람이 적는 것이 없다 · 모집단 = 픽스처 전수):");
    for (label, names, took) in [
        (
            "client_cmds",
            &fx.client_cmds,
            measured(&fx.client_cmds, |n| we_take_the_command(n)),
        ),
        (
            "scroll_keys",
            &fx.scroll_keys,
            measured(&fx.scroll_keys, |n| we_take_the_scroll_key(n)),
        ),
    ] {
        let done = took.iter().filter(|(_, ok)| *ok).count();
        println!(
            "  {label:<12} 덮음 {done:>3} · 남음 {:>3} (전체 {})",
            names.len() - done,
            names.len()
        );
    }
    println!(
        "\n  ⚠ `client_cmds` 는 팔레트 이름 · 별칭 표 · 명령 줄 실행기(`base::cmdline` — 감춘 `monitor-bell` · 인자로 \n\
           가르는 `setw`)가 받는 이름이다 — 그 줄이 **무엇을 내보내나**는 `command_line_conformance.rs` 가 잰다.\n\
           세는 단위가 「보여 주는 목록」에서 「받는 이름」으로 넓어진 것이 이 축의 뜻이다.\n"
    );
    println!("  모집단: 픽스처 칸 {} 중 축이 맡은 것 {} · 사유와 함께 뺀 것 {}\n",
        POPULATION.len() + NOT_SCORED.len(), POPULATION.len(), NOT_SCORED.len());
}
