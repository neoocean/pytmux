//! 서버와 주고받는 메시지.
//!
//! 프로토콜은 pytmux 의 `pytmuxlib/serverio.py`(생산)와 `pytmuxlib/clientio.py`(소비)가
//! 권위다. 여기서는 **클라가 이해해야 하는 것만** 옮긴다 — 모르는 필드는 조용히 버린다
//! (서버가 필드를 늘려도 구 클라가 깨지지 않게).
//!
//! # 와이어의 `plugin_*` 이름은 역사적 이름이다 (S19 · pytmux/pytmux-818 · 결정 D1)
//!
//! 플러그인 개념은 2026-12 에 걷혔다(`pytmux/plugin_removal_scenario_2026-12-06`) — 서버의
//! 기능은 코어 패키지이고 GUI 쪽 Rust 이름도 `Feature*`·`Spec*` 으로 옮겼다(S15a).
//! 그래도 **소켓에 실리는 이름은 그대로 둔다**: 메시지 `plugin_screen`·`plugin_screen_close`·
//! `plugin_cells`, status 칸 `plugin_surface`·`plugin_badges`·`plugins`·`disabled_plugins`,
//! 액션 `plugin_cmd`·`plugin_open`·`plugin_action`·`plugin_overlay`·`plugin_overlay_action`
//! ([`crate::command`]), 능력 낱말 `plugin_surface`·`plugin_screen`([`CAPS`]), 저장 키
//! `plugin_state`·`plugin_opts`. 원격 페더레이션은 **판이 다른 서버끼리** 이 이름으로 말하고
//! 구판 클라도 이 이름으로 붙는다 — 바꾸면 혼합 판이 조용히 깨진다.
//!
//! 그래서 그 이름을 1:1 로 옮긴 Rust 식별자(`ServerMessage::PluginScreen`·`PluginCells`,
//! `Command::PluginOpen` 등, `session::PluginScreen` 과 그 부속 타입)도 와이어와 함께 남는다.
//! ⛔ **능력 협상 없이 개명하지 말 것** — 새 이름을 더하고 능력 낱말로 협상해 옛 이름을
//! 병행하는 길이 아니면 안 된다. 정본 쪽 같은 주석 = `pytmuxlib/protocol.py`(`PROTO_VERSION` 옆).

use serde::{Deserialize, Serialize};

/// 클라↔서버 와이어 프로토콜 버전.
///
/// 서버(`protocol.PROTO_VERSION`)와 **같아야 한다**. 불일치하면 서버가 명시적으로
/// 거절한다 — 조용한 오작동보다 낫다는 게 서버 쪽 설계 의도다.
pub const PROTO_VERSION: u32 = 1;

/// 한 프레임 페이로드 상한(64MiB). 서버의 `MAX_FRAME` 과 같다.
///
/// **값으로 공유되는 상수**라 한쪽만 바뀌면 조용히 깨진다. 그래서 적합성 테스트가
/// 이 값들을 직접 못박는다.
pub const MAX_FRAME: usize = 64 * 1024 * 1024;

/// 인증 전(핸드셰이크) 프레임 상한(64KiB). 서버의 `HANDSHAKE_MAX_FRAME` 과 같다.
pub const HANDSHAKE_MAX_FRAME: usize = 64 * 1024;

/// 패널 최소·최대 치수. 서버가 `clamp_dim` 으로 강제하는 범위와 같다.
pub const MIN_W: u16 = 3;
pub const MIN_H: u16 = 3;
pub const MAX_W: u16 = 2000;
pub const MAX_H: u16 = 2000;

/// 스타일 속성 묶음. 와이어에서는 JSON 객체이며, 기본 스타일이면 비어 있다.
///
/// 지금은 통째로 보관만 한다 — 화면에 **무슨 글자가 있는가**를 다루는 P2 에서는
/// 색이 필요 없고, 실제로 칠하는 것은 P3 의 일이다. 키를 미리 정의하지 않는 이유는
/// 서버가 속성을 늘려도 이 계층이 깨지지 않게 하기 위해서다.
pub type Style = serde_json::Map<String, serde_json::Value>;

/// 한 행의 스타일 런: 와이어에서 `[텍스트, 스타일객체]` 2원소 배열.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Run {
    pub text: String,
    pub style: Style,
}

impl Run {
    /// 스타일 없는 런. 테스트와 합성 결과 조립에 쓴다.
    pub fn plain(text: impl Into<String>) -> Self {
        Self {
            text: text.into(),
            style: Style::new(),
        }
    }
}

/// 화면 한 행 = 런들의 나열.
pub type Row = Vec<Run>;

/// 서버 → 클라 메시지.
///
/// `t` 필드로 갈린다. 모르는 종류는 [`ServerMessage::Unknown`] 으로 떨어져 **연결을
/// 끊지 않는다** — 서버가 새 메시지를 추가해도 구 클라는 무시하고 계속 돈다.
#[derive(Debug, Clone, Deserialize)]
#[serde(tag = "t")]
pub enum ServerMessage {
    #[serde(rename = "layout")]
    Layout(Layout),
    #[serde(rename = "screen")]
    Screen(Screen),
    /// **바뀐 행만** 실은 화면 갱신. 서버는 행 수가 그대로이고 바뀐 행이 70% 이하이면
    /// full 대신 이걸 보낸다(`serverio._screen_frame`).
    ///
    /// # 이걸 모르면 화면이 멎는다 (실측 2026-07-28)
    ///
    /// 이 변형이 없던 동안 델타는 [`ServerMessage::Unknown`] 으로 떨어져 **조용히**
    /// 버려졌다. 증상이 고약하다 — 낱글자 타이핑처럼 몇 줄만 바뀌는 것은 화면에 아예
    /// 안 나타나고, 명령 출력처럼 화면을 크게 갈아엎는 것은(70% 초과 → full) 정상으로
    /// 보인다. 그래서 "가끔 화면이 멎는다"로만 보였다.
    ///
    /// `cursor`·`wrap`·`top` 은 델타가 아니라 **매번 전체**가 온다(파이썬 클라와 같다).
    #[serde(rename = "screen-delta")]
    ScreenDelta(ScreenDelta),
    #[serde(rename = "tab_preview")]
    TabPreview(TabPreview),
    #[serde(rename = "status")]
    Status(Status),
    /// `request_tree` 회신 — 세션 → 탭 → 패널의 개요(패리티 G3b).
    #[serde(rename = "tree")]
    Tree(Tree),
    /// `request_buffers` 회신 — 페이스트 버퍼 목록.
    #[serde(rename = "buffers")]
    Buffers {
        #[serde(default)]
        items: Vec<BufferItem>,
    },
    /// `list_layouts` 회신 — 저장된 탭 배치 이름들(정본 `_open_choose_layout` 이 고르게 한다).
    #[serde(rename = "layouts")]
    Layouts {
        #[serde(default)]
        names: Vec<String>,
    },
    /// 패널의 블록 목록(§10-13). 서버는 `caps` 로 광고한 클라에게만 보낸다.
    #[serde(rename = "blocks")]
    Blocks {
        pane: i64,
        #[serde(default, deserialize_with = "de_blocks")]
        blocks: Vec<crate::blocks::Block>,
    },
    /// [`Command::CopyRange`](crate::command::Command::CopyRange) 의 회신 — 서버가
    /// 스크롤백에서 뽑아 준 선택 텍스트.
    ///
    /// **화면 상태가 아니다.** 이건 클립보드로 가야 하고 그건 외부 프로세스를 띄우는
    /// 일이라, 상태 누적기가 아니라 이벤트 루프가 받는다.
    ///
    /// 서버는 4MB 에서 자른다(`servercmd._COPY_RANGE_MAX`) — 잘렸다는 표시는 오지
    /// 않으므로 클라가 알 수 있는 것은 받은 길이뿐이다.
    #[serde(rename = "selection")]
    Selection {
        #[serde(default)]
        text: String,
    },
    /// 이 패널의 Claude 트랜스크립트 **원문 꼬리**(JSONL). 서버는 `caps` 로 광고한
    /// 클라에게만 보낸다.
    ///
    /// # 왜 원문인가
    ///
    /// 이걸로 채우려는 자리는 **원격 패널**이다 — 그 트랜스크립트는 상류 기계에 있어서
    /// 이 클라가 열 수 없다. 상류가 항목까지 만들어 보내는 길도 있었지만, 그러려면
    /// 파이썬에 표시용 파서를 새로 써야 하고 그 파서가 이 크레이트와 어긋나는 순간
    /// **같은 대화가 탭에 따라 달라 보인다**(설계문서 §7 P5 의 비용 재측정 · 사용자
    /// 결정 2026-07-28). 원문을 받으면 파서는 하나로 남는다.
    ///
    /// 상한은 상류가 건다(64KB/80줄) — 반대 근거는 '사적'이 아니라 **양**이었다.
    /// 페더레이션 경계에서 한 번 더 자른다(`serverremote._sanitize_claude_tail`).
    #[serde(rename = "claude")]
    Claude {
        pane: i64,
        #[serde(default)]
        tail: String,
    },
    /// 이 패널 셸의 작업 디렉터리. 서버는 `caps` 로 광고한 클라에게만 보낸다.
    ///
    /// 패널 글 안의 **상대경로를 푸는 기준**이다(§10-21ⓧ2 / pytmux-24). 값의 출처는
    /// 셸이 보낸 `OSC 7` 이라 프로브가 0 이다 — 서버가 pid 로 `/proc`·PEB·`lsof` 를
    /// 뒤지는 길은 동기 호출이라 레이아웃마다 부를 수 없다.
    ///
    /// 블록 목록과 **따로** 오는 이유는 크기다: 값은 문자열 하나인데 블록은 최대
    /// 500개라, 경로만 풀면 되는 클라가 그 목록을 다 받는 것이 `caps` 게이트가
    /// 막으려던 바로 그 비용이다.
    ///
    /// `cwd: null` 은 **모르게 됐다**는 뜻이다(셸 통합이 꺼졌거나 다른 셸로 바뀌었다).
    /// 그때는 기준을 버려야 한다 — 옛 기준으로 계속 풀면 조용히 틀린 경로를 복사한다.
    #[serde(rename = "cwd")]
    Cwd {
        pane: i64,
        #[serde(default)]
        cwd: Option<String>,
    },
    /// 패널 안 앱이 `OSC 52` 로 「이 글을 클립보드에 넣어라」 한 것. 서버는 `caps` 로
    /// 광고한 클라에게만 보낸다.
    ///
    /// `data` 는 **base64 원문 그대로**다 — 서버에는 OS 클립보드가 없으므로 풀지
    /// 않는다. 푸는 자리는 클라이고, 못 풀면(잘린 base64·비-UTF8) **조용히 버린다**:
    /// 앱이 보낸 쓰레기로 사용자의 클립보드가 깨지면 안 된다.
    ///
    /// ⛔ 읽기 요청(`OSC 52 ... ;?`)은 서버가 이미 걸러 여기 오지 않는다. 답하면
    /// 패널 안 아무 프로그램이나 사용자의 클립보드를 훔쳐 갈 수 있다.
    ///
    /// 왜 있나 = pytmux-420 ①: claude 의 fullscreen 렌더러가 광고하는
    /// «auto-copy on select» 는 ssh 아래에서 이 길 하나로만 나간다.
    #[serde(rename = "clipboard")]
    Clipboard {
        #[serde(default)]
        pane: i64,
        #[serde(default)]
        data: String,
        /// 누가 한 복사인가(pytmux-706). `"user"` 면 **사용자가 직접 누른 복사**(턴 목록 판의
        /// `c`·`p`·`r`)라 «N자 복사됨» 을 띄우고 페이스트 버퍼도 채우며, `set-clipboard off`
        /// 에 막히지 않는다(사용자 결정 Q2 2026-12-01 — 그 설정은 앱이 몰래 쓰는 것만 막는다).
        /// 없으면 종전대로 앱의 OSC 52 다.
        #[serde(default)]
        src: Option<String>,
    },
    /// 알릴 일(pytmux-788) — 패널 앱의 `OSC 9` / `OSC 777 notify`, 또는 **보고 있는 탭**의
    /// 실행된 BEL. 서버는 `caps` 에 `alert` 를 광고한 클라에게만 보낸다.
    ///
    /// 뒷탭의 벨은 여기로 안 온다 — status 의 `windows[].bell` 칸이 나르고 그 가장자리를
    /// [`crate::notify::NotifyWatcher`] 가 잰다(둘 다 오면 같은 벨이 두 번 뜬다).
    /// 글은 서버가 이미 제어 문자를 걷고 길이를 잘라 보낸다(`model.parse_osc_alert`).
    #[serde(rename = "alert")]
    Alert {
        #[serde(default)]
        pane: i64,
        /// `bell` · `osc`.
        #[serde(default)]
        kind: String,
        /// 그 패널이 사는 탭의 이름(팝업이면 빈 문자열) — 제목이 비면 이것을 쓴다.
        #[serde(default)]
        tab: String,
        #[serde(default)]
        title: String,
        #[serde(default)]
        body: String,
    },
    /// 서버가 연결을 정상 종료한다.
    #[serde(rename = "bye")]
    Bye,
    /// 작업 보존 재시작 통지(정본 `serverpersist.restart_server`) — 곧 끊기는 연결을 종료가
    /// 아니라 **다시 붙을 일**로 다루라는 뜻이다. `relaunch` 면 클라도 다시 띄운다
    /// (`cmd restart-all`). 이 변형이 없던 동안 `Unknown` 으로 버려졌다(pytmux-585).
    #[serde(rename = "restarting")]
    Restarting {
        #[serde(default)]
        relaunch: bool,
    },
    /// 서버가 지은 오류. 핸드셰이크 거절은 `msg` 가 아니라 `error` 낱말(`proto_mismatch` ·
    /// `auth_failed`)과 `server_proto` 로 온다 — 그 둘을 안 받던 동안 빈 알림이 떴다
    /// (pytmux-586 G5).
    #[serde(rename = "error")]
    Error {
        #[serde(default)]
        msg: String,
        #[serde(default)]
        error: Option<String>,
        #[serde(default)]
        server_proto: Option<u32>,
    },
    /// `request_restart_check` 회신 — 작업 보존 재시작이 안전한가.
    ///
    /// 필드가 여덟이고 **늘어날 수 있다**. 화면에는 사람이 읽을 줄로 풀어 보이므로
    /// 통째로 받아 둔다(모르는 필드를 버리면 서버가 늘렸을 때 그 줄이 안 보인다).
    #[serde(rename = "restart_check")]
    RestartCheck {
        #[serde(flatten)]
        fields: serde_json::Map<String, serde_json::Value>,
    },
    /// `request_version` 회신 — 서버 코드 버전·업타임·pid.
    #[serde(rename = "version")]
    Version {
        #[serde(default)]
        version: String,
        #[serde(default)]
        uptime: f64,
        #[serde(default)]
        pid: i64,
    },
    /// 서버가 사람에게 하는 말(remote-attach 결과 등).
    ///
    /// # 이걸 모르면 **아무 일도 안 일어난 것처럼 보인다**
    ///
    /// `remote-attach` 가 실패하면 서버는 이걸 보내고 끝낸다 — 오류 프레임이 아니다.
    /// 이 변형이 없던 동안 그건 `Unknown` 으로 떨어져 조용히 버려졌고, 사용자에게는
    /// "명령을 쳤는데 아무 일도 안 남"으로만 보였다(서버 쪽 주석이 그 갭을 기록해 둔
    /// 자리이기도 하다).
    #[serde(rename = "notice")]
    Notice {
        #[serde(default)]
        text: String,
        /// 등급 — `ok`/`info`/`warn`/`error`. 없거나 모르는 값이면 `info` 로 본다
        /// (구 서버와 같게 동작해야 한다).
        #[serde(default, rename = "sev")]
        sev: Option<String>,
        /// `text` 를 **우리 로케일로 다시 지을 재료**(로케일 ⓑ). 서버가 지은 글은
        /// 서버 프로세스의 로케일을 타므로, 자리가 있는 알림(`전송 에러 자동 재시도:
        /// '{msg}' 주입({n}회째 · 패널 {pane})`)은 원문이 키가 못 된다 — 원문 포맷과 값을 따로 받아
        /// [`crate::i18n_say`] 가 `tf` 로 짓는다.
        ///
        /// 서버는 `key`+`kw` 도 같이 싣지만 **그건 정본 클라의 도메인 키**다
        /// (우리 카탈로그는 한국어 원문이 키라 그 이름으로는 못 찾는다).
        #[serde(default)]
        i18n: crate::session::I18nMap,
        /// 정본 클라의 도메인 키(`rnotice.attach_fail` 등). 번역에는 안 쓴다(위) —
        /// **무슨 사건인가**를 가르는 데만 쓴다(pytmux-1004: 붙기 실패 → 인자 이력 정리).
        #[serde(default)]
        key: Option<String>,
        /// 그 키의 자리값(`target` 등).
        #[serde(default)]
        kw: std::collections::HashMap<String, serde_json::Value>,
    },
    /// 기능이 **무엇을 그릴지**(설계 Tier C · P4). 목록/글 두 모양뿐이고, 다음
    /// 동작은 클라가 `plugin_action` 으로 되묻는다 — 행동은 서버(=기능)가 정한다.
    #[serde(rename = "plugin_screen")]
    PluginScreen(crate::session::PluginScreen),
    /// 그 화면을 닫으라(기능이 흐름을 끝냈다).
    #[serde(rename = "enter_block_mode")]
    EnterBlockMode {
        pane: i64,
        start: usize,
        history_id: u64,
    },
    #[serde(rename = "plugin_screen_close")]
    PluginScreenClose {
        #[serde(default)]
        id: String,
    },
    /// 기능이 **화면에 얹을 글자**(설계 Tier B · P3 — 셀 기여).
    ///
    /// 정본은 시계·달력을 자기 프로세스에서 그린다. 우리는 파이썬을 못 읽으므로 서버가
    /// **무엇을 어디에 쓸지**를 런으로 준다 — 로직은 기능 한 벌로 남는다.
    #[serde(rename = "plugin_cells")]
    PluginCells(crate::session::PluginCells),
    /// 전역 검색(`search_all`) 회신 — 모든 로컬 탭·패널(+원격 중계)의 히트 목록
    /// (pytmux-27). 요청한 클라만 봐야 하므로(서버 `search_all` 은 HANDLED) 이 메시지가
    /// 왔다고 곧장 화면을 열지 않는다 — 뒤늦거나 남의 요청의 회신을 걸러야 한다
    /// (정본 `_want_search_all` 과 같은 게이트, 여는 판단은 뷰의 몫이다).
    #[serde(rename = "search_results")]
    SearchResults(crate::session::SearchResults),
    /// `debug_stats` 회신 — 서버가 제 프로세스를 잰 한 장(pytmux-382). 요청한 클라만
    /// 받는다(서버 `debug_stats` 는 HANDLED). `debug-stats` 판의 서버 절반이 이것이다.
    #[serde(rename = "debug_stats")]
    DebugStats {
        #[serde(default)]
        stats: crate::diag::ServerStats,
    },
    /// 서버가 아는 action·능력 낱말(pytmux-865) — hello 직후 **연결의 첫 프레임**으로 한 번 온다.
    /// 옛 서버는 안 보낸다(그때는 «새것을 하나도 모른다»). 계약 = [`crate::server_caps`].
    #[serde(rename = "server_caps")]
    ServerCaps(crate::server_caps::ServerCaps),
    /// 한/영 교정 `ime-fix` 의 회신(pytmux-867 계약 · 요청한 클라에게만). `ok` 가 거짓이면 서버가
    /// `fallback`(없으면 `then`)을 평소 입력으로 이미 보냈다 — 클라는 되돌리기 창을 닫고 피드백을
    /// 안 띄운다(pytmux-869). 종전에는 모르는 `t` 로 버려졌다.
    #[serde(rename = "ime_fix")]
    ImeFix {
        #[serde(default)]
        ok: bool,
        #[serde(default)]
        why: String,
        #[serde(default)]
        pane: Option<i64>,
        #[serde(default)]
        id: Option<u64>,
    },
    #[serde(rename = "ok")]
    Ok(serde_json::Value),
    #[serde(rename = "pong")]
    Pong {
        /// 우리가 ping 에 실어 보낸 monotonic 초 — 서버가 그대로 echo 한다.
        /// 지금 시각에서 빼면 그게 왕복 지연이다(클라 쪽 대기 장부가 필요 없다).
        #[serde(default)]
        ts: Option<f64>,
    },
    /// `request_content` 회신 — 콘텐츠 패널의 서버 자료(pytmux-746 · 시나리오
    /// `pytmux/info-tab-scenario-2026-12-05` §3.4). 콘텐츠 패널이 아니면 `data` 가 `null`.
    /// 원격 상류가 보낸 것일 수 있어 **불신 입력**이다 — [`crate::content::sanitize_data`] 를 지난 뒤에 쓴다.
    #[serde(rename = "content")]
    Content {
        pane: i64,
        #[serde(default)]
        kind: String,
        #[serde(default)]
        data: Option<serde_json::Value>,
    },
    /// kitty 그림의 **메타**(pytmux-793 S2) — `caps` 에 `img` 를 광고한 클라에만 온다.
    /// 바이트는 안 실린다(그건 `img-get` → `img-data`). 해시마다 연결당 한 번.
    #[serde(rename = "img-put")]
    ImgPut(crate::images::ImageMeta),
    /// 그 패널의 그림 배치 **전체 목록**(델타 아님 · 빈 목록 = 다 지워졌다). 바뀐 때만 온다.
    #[serde(rename = "img-place")]
    ImgPlace {
        pane: i64,
        /// 그 목록이 대체 화면의 것인가(main/alt 는 층이 따로다).
        #[serde(default)]
        alt: bool,
        #[serde(default)]
        placements: Vec<crate::images::Placement>,
    },
    /// 우리가 `img-get` 으로 청한 그림 바이트의 조각(base64 · 64KiB 씩 차례로).
    #[serde(rename = "img-data")]
    ImgData {
        hash: String,
        #[serde(default)]
        off: usize,
        #[serde(default)]
        total: usize,
        #[serde(default)]
        data: String,
    },
    /// 정확 채널 회신(pytmux-857 · 서버 `claude/exactedit.py`) — 우리가 보낸
    /// [`Command::ClaudeExactRead`](crate::command::Command::ClaudeExactRead)·`Write` 의 결과.
    /// 요청한 클라만 받는다. `req` 로 기다리던 요청인지 가른다(여는 판단은 뷰의 몫).
    #[serde(rename = "claude_exact")]
    ClaudeExact(ClaudeExactReply),
    /// 직접 편집 회신(pytmux-855 · 서버 `claude/promptedit.py` · `t` = [`crate::prompt_sel::EDIT_REPLY`]) —
    /// 요청한 클라만 받는다. `result` = ok·recovered·unverified·abort·draft. `draft` 면 `text`(기대 글)를
    /// 그 패널의 작성창 초안으로 쥔다(다음 esc Ins 의 시드 — 정본 `_compose_draft_force`).
    #[serde(rename = "prompt_edit")]
    PromptEdit(PromptEditReply),
    #[serde(other)]
    Unknown,
}

impl ServerMessage {
    pub(crate) fn from_payload(payload: &[u8]) -> Result<Self, serde_json::Error> {
        // Value 는 serde_json 의 내부 토큰($ 또는 이스케이프된 $로 시작)을
        // 일반 키와 다르게 읽는다. 그런 프레임은 종전 순서로 해석한다.
        if let Ok(json) = std::str::from_utf8(payload)
            && !json.contains(r#""$"#)
            && !json.contains(r#""\u0024"#)
            && let Ok(message) = serde_json::from_str(json)
        {
            return Ok(message);
        }
        // Value 는 중복 키의 마지막 값을 남긴다. 실패한 경우 그 규칙과 오류를 보존한다.
        serde_json::from_value(serde_json::from_slice(payload)?)
    }
}

/// `{"t":"prompt_edit","pane","op","result","branch","text"?}`.
#[derive(Debug, Clone, Default, PartialEq, Eq, Deserialize)]
pub struct PromptEditReply {
    #[serde(default)]
    pub pane: Option<i64>,
    #[serde(default)]
    pub op: String,
    #[serde(default)]
    pub result: String,
    #[serde(default)]
    pub branch: Vec<String>,
    #[serde(default)]
    pub text: Option<String>,
}

/// `{"t":"claude_exact","req","op","pane","ok","reason","text"}` — 와이어 글자 정본은 스펙
/// `pytmuxlib/spec/prompt_replace.json` 의 `exact` 칸([`crate::prompt_replace`] 이 대조된다).
#[derive(Debug, Clone, Default, PartialEq, Eq, Deserialize)]
pub struct ClaudeExactReply {
    #[serde(default)]
    pub req: Option<i64>,
    #[serde(default)]
    pub op: Option<String>,
    #[serde(default)]
    pub pane: Option<i64>,
    #[serde(default)]
    pub ok: bool,
    #[serde(default)]
    pub reason: String,
    /// 읽기 ok = 정확한 버퍼 · 쓰기 ok = 쓴 글 · `changed` = 지금 버퍼. 그 밖에는 `None`.
    #[serde(default)]
    pub text: Option<String>,
}

impl ServerMessage {
    /// 진단용 이름 한 낱말(와이어의 `t` 값과 같다).
    ///
    /// 내용은 안 싣는다 — 화면 한 판이 로그에 통째로 쏟아지고, 그 안에는 사용자의 글이
    /// 들어 있다. **무엇이 왔나**만 알면 "화면이 멎었다"의 층은 갈린다.
    pub fn kind(&self) -> &'static str {
        match self {
            Self::Layout(_) => "layout",
            Self::Screen(_) => "screen",
            Self::ScreenDelta(_) => "screen-delta",
            Self::TabPreview(_) => "tab_preview",
            Self::Status(_) => "status",
            Self::Tree(_) => "tree",
            Self::Buffers { .. } => "buffers",
            Self::Layouts { .. } => "layouts",
            Self::PluginScreen(_) => "plugin_screen",
            Self::PluginScreenClose { .. } => "plugin_screen_close",
            Self::EnterBlockMode { .. } => "enter_block_mode",
            Self::PluginCells(_) => "plugin_cells",
            Self::SearchResults(_) => "search_results",
            Self::ImeFix { .. } => "ime_fix",
            Self::DebugStats { .. } => "debug_stats",
            Self::Blocks { .. } => "blocks",
            Self::Selection { .. } => "selection",
            Self::Claude { .. } => "claude",
            Self::Cwd { .. } => "cwd",
            Self::Clipboard { .. } => "clipboard",
            Self::Alert { .. } => "alert",
            Self::Bye => "bye",
            Self::Restarting { .. } => "restarting",
            Self::Error { .. } => "error",
            Self::Notice { .. } => "notice",
            Self::Version { .. } => "version",
            Self::Content { .. } => "content",
            Self::ImgPut(_) => "img-put",
            Self::ImgPlace { .. } => "img-place",
            Self::ImgData { .. } => "img-data",
            Self::RestartCheck { .. } => "restart_check",
            Self::ServerCaps(_) => "server_caps",
            Self::Ok(_) => "ok",
            Self::Pong { .. } => "pong",
            Self::ClaudeExact(_) => "claude_exact",
            Self::PromptEdit(_) => "prompt_edit",
            // ★ 이 값이 로그에 보이면 **서버가 우리가 모르는 종류를 보내고 있다**는
            // 뜻이다. 그 메시지는 화면을 못 바꾸므로 증상은 "가끔 화면이 멎는다"가 된다.
            Self::Unknown => "unknown",
        }
    }
}

/// 패널 배치. 좌표·크기는 **서버가 이미 계산해서** 준다 — 클라는 배치만 한다.
///
/// `dividers` 는 **그리는 것이 아니라 마우스 히트테스트용**이다(파이썬 클라도
/// `_divider_at` 에서만 쓴다) — 경계선 자체는 패널마다 오는 [`PaneLayout::boxrect`] 로
/// 그린다.
#[derive(Debug, Clone, Default, Deserialize)]
pub struct Layout {
    pub cols: u16,
    pub rows: u16,
    #[serde(default)]
    pub panes: Vec<PaneLayout>,
    /// 현재 활성 패널의 id.
    #[serde(default)]
    pub active: i64,
    #[serde(default)]
    pub bordered: bool,
    #[serde(default)]
    pub border_status: bool,
    /// 패널 제목줄(pane-border-status 가 켜졌을 때만 채워져 온다).
    #[serde(default)]
    pub titlebars: Vec<TitleBar>,
    /// 분할 경계. 마우스로 잡아 끌 손잡이다.
    #[serde(default)]
    pub dividers: Vec<Divider>,
    /// 떠 있는 팝업 패널(`display-popup`). 없으면 `None`.
    ///
    /// **트리 밖이다** — `panes` 에 안 들어오고 여기로만 온다. 화면도 따로 오고
    /// (`screen` 메시지의 `pane` 이 이 id), 입력도 이 id 로 보내야 그 PTY 에 닿는다.
    #[serde(default)]
    pub popup: Option<PopupLayout>,
}

impl Layout {
    /// 키 입력이 갈 패널(팝업이 있으면 팝업, 아니면 활성 패널)의 kitty 키보드 플래그(pytmux-785).
    /// 칸이 없으면(옛 서버·앱이 안 켬) 0 = 레거시 바이트.
    pub fn input_kbd(&self) -> u8 {
        if let Some(p) = &self.popup {
            return p.kbd | p.kbd_ext;
        }
        self.panes.iter().find(|p| p.id == self.active).map_or(0, |p| p.kbd | p.kbd_ext)
    }

    /// 키 입력이 갈 패널의 xterm modifyOtherKeys 레벨(pytmux-893 · layout 칸 `mok`). [`Self::input_kbd`]
    /// 와 같은 길로 고른다. 칸이 없으면(옛 서버·앱이 안 켬) 0 = 레거시 바이트.
    pub fn input_mok(&self) -> u8 {
        if let Some(p) = &self.popup {
            return p.mok;
        }
        self.panes.iter().find(|p| p.id == self.active).map_or(0, |p| p.mok)
    }
}

/// 떠 있는 팝업 패널의 자리(서버 `_popup_layout`).
#[derive(Debug, Clone, Default, Deserialize)]
pub struct PopupLayout {
    pub id: i64,
    /// 상자(테두리 포함) 자리.
    pub x: u16,
    pub y: u16,
    pub w: u16,
    pub h: u16,
    /// 내용(테두리 안) 자리 — 화면을 여기에 얹는다.
    #[serde(default)]
    pub cx: u16,
    #[serde(default)]
    pub cy: u16,
    #[serde(default)]
    pub cw: u16,
    #[serde(default)]
    pub ch: u16,
    #[serde(default)]
    pub title: String,
    /// 팝업 안 앱의 마우스 트래킹(일반 패널의 `mouse`/`mouse_sgr` 와 같은 뜻).
    /// 구버전 서버는 이 칸을 안 싣는다 — 기본 0/false 는 "패스스루 없음"이라
    /// 종전 동작 그대로다(exit-empty 처럼 거짓말이 되는 기본값이 아니다).
    #[serde(default)]
    pub mouse: u8,
    #[serde(default)]
    pub mouse_sgr: bool,
    /// 팝업 안 앱이 켠 kitty 키보드 플래그(pytmux-785 · 일반 패널의 `kbd` 와 같은 뜻).
    #[serde(default)]
    pub kbd: u8,
    #[serde(default)]
    pub kbd_ext: u8,
    /// 팝업 안 앱이 켠 xterm modifyOtherKeys 레벨(pytmux-893 · 일반 패널의 `mok` 와 같은 뜻).
    #[serde(default)]
    pub mok: u8,
    /// 정확 채널이 서는 패널(pytmux-857) — 설정 `claude-edit-exact` 가 켜져 있고 그 셸에
    /// `VISUAL` 도우미가 심겼다. 옛 서버·기본 off = 칸 없음 = `false` → 작성창은 종전 경로다.
    #[serde(default)]
    pub exact: bool,
}

impl PopupLayout {
    /// 팝업 안 앱의 마우스 추적 상태(패스스루 판정용 — `PaneLayout::mouse_mode` 동형).
    pub fn mouse_mode(&self) -> crate::mouse::MouseMode {
        crate::mouse::MouseMode {
            track: self.mouse,
            sgr: self.mouse_sgr,
        }
    }
}

/// 분할 하나의 경계선. 좌우 분할이면 세로 한 칸 폭, 상하 분할이면 가로 한 칸 높이다.
#[derive(Debug, Clone, Default, Deserialize)]
pub struct Divider {
    /// 이 경계가 속한 분할의 id. 리사이즈 명령이 이것으로 대상을 가리킨다.
    pub split_id: i64,
    /// `"lr"`(좌우) 또는 `"tb"`(상하).
    #[serde(default)]
    pub orient: String,
    pub x: u16,
    pub y: u16,
    pub w: u16,
    pub h: u16,
    /// 이 분할이 차지한 전체 사각형 `[x, y, w, h]`.
    ///
    /// 비율을 계산하려면 경계선 자체가 아니라 **분할 전체**의 크기가 필요하다 —
    /// 마우스가 이 사각형 안 어디에 있는가가 곧 새 비율이다.
    #[serde(default)]
    pub rect: [u16; 4],
}

impl Divider {
    /// 이 경계를 마우스가 잡았는가(캔버스 좌표).
    pub fn contains(&self, x: u16, y: u16) -> bool {
        x >= self.x && x < self.x + self.w && y >= self.y && y < self.y + self.h
    }

    /// 마우스 위치가 뜻하는 새 비율. 파이썬 클라와 **같은 계산**이다
    /// (`clientwidgets.on_mouse_move`) — 두 클라의 드래그 감각이 갈리면 안 된다.
    ///
    /// 0.05~0.95 로 자르는 것도 같다. 끝까지 밀면 한쪽이 사라지는데, 그건 리사이즈가
    /// 아니라 패널 닫기라 다른 명령이어야 한다.
    pub fn ratio_at(&self, x: u16, y: u16) -> f64 {
        let [rx, ry, rw, rh] = self.rect;
        let (pos, origin, span) = if self.orient == "lr" {
            (x, rx, rw)
        } else {
            (y, ry, rh)
        };
        let avail = span.saturating_sub(1);
        let ratio = if avail == 0 {
            0.5
        } else {
            f64::from(pos.saturating_sub(origin)) / f64::from(avail)
        };
        ratio.clamp(0.05, 0.95)
    }
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct PaneLayout {
    pub id: i64,
    pub x: u16,
    pub y: u16,
    pub w: u16,
    pub h: u16,
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub active: bool,
    /// 이 패널을 감싸는 테두리 사각형 `[x, y, w, h]`. **내용 영역(`x`/`y`/`w`/`h`)보다
    /// 한 칸씩 큰** 바깥 사각형이다.
    ///
    /// 테두리를 안 그리는 배치(패널 하나 + `single-border` off)에서는 아예 안 온다 —
    /// 그때 내용이 화면을 꽉 쓴다. 이름이 `boxrect` 인 것은 `box` 가 Rust 예약어라서다.
    #[serde(default, rename = "box")]
    pub boxrect: Option<[u16; 4]>,
    /// 패널 안 프로그램이 켠 마우스 추적 레벨(0/1/2/3).
    ///
    /// **서버만 알 수 있는 값**이다 — 켜는 것은 패널 안 프로그램의 DECSET 이고, 그것을
    /// 보는 것은 PTY 출력을 파싱하는 쪽뿐이다. 서버가 광고를 낮춰 보낼 수도 있으므로
    /// (Windows 에서 3→2) 클라는 해석하지 말고 그대로 믿는다.
    #[serde(default)]
    pub mouse: u8,
    /// 1006(SGR 확장 좌표)을 켰는가.
    #[serde(default)]
    pub mouse_sgr: bool,
    /// **콘텐츠 패널**이면 그 종류(pytmux-746). 셸 PTY 가 없고 클라가 제 그림을 그린다.
    /// 옛 서버는 칸을 안 보낸다 — 그때 `None` = 셸 패널(종전과 같다).
    #[serde(default)]
    pub content: Option<ContentSpec>,
    /// 패널 안 앱이 `CSI > 1 u` 로 켠 kitty 키보드 플래그(pytmux-785 · 서버만 아는 값).
    /// 옛 서버·플래그 없음 = 칸 없음 = 0 = 레거시 바이트. 비트 1(구별)과 4(대체 키 · pytmux-893)를
    /// 읽는다 — 서버는 우리가 인코딩하는 비트만 싣는다(`model.KBD_SUPPORTED`).
    #[serde(default)]
    pub kbd: u8,
    #[serde(default)]
    pub kbd_ext: u8,
    /// 패널 안 앱이 `CSI > 4 ; 2 m` 로 켠 xterm modifyOtherKeys 레벨(pytmux-893 · 서버만 아는 값).
    /// 옛 서버·안 켬 = 칸 없음 = 0. kitty 플래그가 0 이 아닐 때는 안 본다
    /// ([`base::keys::encode_input`]).
    #[serde(default)]
    pub mok: u8,
    /// Claude 프롬프트 직접 선택의 하이라이트(pytmux-853) — 서버 엔진이 방송하는 셀 구간
    /// `(행, 열0, 열1)`(패널 내용 좌표 · 열1 배타). 선택이 없으면·옛 서버면 칸이 없다 = 빈 목록.
    /// 모양이 틀린 줄은 버린다([`crate::prompt_sel::parse_psel`]) — 레이아웃 전체를 못 읽게 두지 않는다.
    #[serde(default, deserialize_with = "crate::prompt_sel::de_psel")]
    pub psel: Vec<(u16, u16, u16)>,
    /// 직접 편집을 «되돌릴 수 있다»(pytmux-855 · `pundo`) — 직전 직접 편집이 끝나 정착한 글 그대로일 때만
    /// 칸이 선다. 그때 Ctrl+Z 가 편집 연산 `undo` 다. 옛 서버·기록 없음 = 칸 없음 = `false`.
    #[serde(default)]
    pub pundo: bool,
    /// 정확 채널이 서는 패널(pytmux-857) — 설정 `claude-edit-exact` 가 켜져 있고 그 셸에
    /// `VISUAL` 도우미가 심겼다. 옛 서버·기본 off = 칸 없음 = `false` → 작성창은 종전 경로다.
    #[serde(default)]
    pub exact: bool,
}

/// `layout.panes[i].content` — `{"kind":"about","args":{}}`.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct ContentSpec {
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub args: serde_json::Value,
}

impl PaneLayout {
    /// 이 패널의 마우스 추적 상태.
    pub fn mouse_mode(&self) -> crate::mouse::MouseMode {
        crate::mouse::MouseMode {
            track: self.mouse,
            sgr: self.mouse_sgr,
        }
    }
}

/// 패널 위에 얹히는 제목줄 한 개(pane-border-status).
#[derive(Debug, Clone, Default, Deserialize)]
pub struct TitleBar {
    pub x: u16,
    pub y: u16,
    pub w: u16,
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub active: bool,
}

/// 한 탭의 미리보기 스냅샷.
#[derive(Debug, Clone, Deserialize)]
pub struct TabPreview {
    pub wid: i64,
    pub cols: u16,
    pub rows: u16,
    pub panes: Vec<TabPreviewPane>,
}

/// 미리보기 안에서 한 패널의 위치와 화면 내용.
#[derive(Debug, Clone, Deserialize)]
pub struct TabPreviewPane {
    pub id: i64,
    pub x: u16,
    pub y: u16,
    pub w: u16,
    pub h: u16,
    #[serde(default, deserialize_with = "de_rows")]
    pub rows: Vec<Row>,
}

/// 한 패널의 화면 내용.
#[derive(Debug, Clone, Default, Deserialize)]
pub struct Screen {
    pub pane: i64,
    /// 넛지 원복 이후 PTY 출력을 처음 반영한 전환의 id.
    #[serde(default)]
    pub switch: Option<u64>,
    /// 대체 화면인가. 서버가 알려 주지 않으면 `None`.
    #[serde(default)]
    pub alt: Option<bool>,
    /// 행마다 `[텍스트, 스타일]` 런의 목록.
    #[serde(default, deserialize_with = "de_rows")]
    pub rows: Vec<Row>,
    /// `[x, y]` 또는 커서를 그리지 않을 때 `null`.
    #[serde(default)]
    pub cursor: Option<(u16, u16)>,
    /// 줄바꿈이 이어진 행 인덱스들(복사할 때 줄을 잇기 위한 정보).
    #[serde(default)]
    pub wrap: Vec<usize>,
    /// 스크롤백에서 이 뷰포트가 시작하는 절대 행 번호.
    #[serde(default)]
    pub top: usize,
    /// 라이브에서 위로 올라간 행수(`scr`). **0 이 아닐 때만** 온다.
    ///
    /// 터치 스크롤바가 썸 위치·점프 거리를 계산하는 데 쓴다(정본 `serverio` 주석 —
    /// 라이브에서는 필드가 아예 안 붙어 대역폭·와이어 골든이 불변이다). 구서버는 안
    /// 보내고, 그때 우리는 0 으로 읽는다 = "스크롤백 위로 안 올라갔다"이므로 바가
    /// 맨 아래를 가리킨다(정확도만 떨어지고 어긋나지 않는다).
    #[serde(default, rename = "scr")]
    pub scroll: usize,
    #[serde(default)]
    pub view: Option<FoldView>,
}

/// 접힌 화면의 표시 행마다 원본 절대 행 범위(양끝 포함)를 담는다.
#[derive(Debug, Clone, Default, Deserialize)]
pub struct FoldView {
    pub map: Vec<(usize, usize)>,
    pub folded: Vec<usize>,
}

/// `tree` 회신의 몸통. 표시용이라 **서버가 보내 준 그대로** 담는다.
#[derive(Debug, Clone, Default, Deserialize)]
pub struct Tree {
    #[serde(default)]
    pub sessions: Vec<TreeSession>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct TreeSession {
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub windows: Vec<TreeWindow>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct TreeWindow {
    #[serde(default)]
    pub index: usize,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub active: bool,
    #[serde(default)]
    pub pinned: bool,
    #[serde(default)]
    pub panes: Vec<TreePane>,
}

#[derive(Debug, Clone, Default, Deserialize, PartialEq)]
pub struct TreePane {
    #[serde(default)]
    pub id: i64,
    #[serde(default)]
    pub title: String,
    /// 지금 그 패널에서 도는 앱(`fg`). 빈 문자열이면 서버가 못 알아낸 것이다.
    #[serde(default)]
    pub cmd: String,
    /// ssh 등 **원격에서 도는** 앱인가(서버 판정 — 클라가 이름으로 짐작하지 않는다).
    #[serde(default)]
    pub remote: bool,
}

/// 페이스트 버퍼 한 칸. `preview` 는 서버가 첫 줄 50자로 잘라 준다.
#[derive(Debug, Clone, Default, Deserialize, PartialEq)]
pub struct BufferItem {
    #[serde(rename = "i")]
    pub index: usize,
    #[serde(default)]
    pub preview: String,
}

/// 한 패널의 **바뀐 행만** 담은 갱신([`ServerMessage::ScreenDelta`]).
#[derive(Debug, Clone, Default, Deserialize)]
pub struct ScreenDelta {
    pub pane: i64,
    /// 넛지 원복 이후 PTY 출력을 처음 반영한 전환의 id.
    #[serde(default)]
    pub switch: Option<u64>,
    /// 대체 화면인가. 서버가 알려 주지 않으면 `None`.
    #[serde(default)]
    pub alt: Option<bool>,
    /// `[행 번호, 그 행의 런들]` 목록. 번호는 **뷰포트 안 행 인덱스**다.
    #[serde(default, deserialize_with = "de_delta_rows")]
    pub rows: Vec<(usize, Row)>,
    #[serde(default)]
    pub cursor: Option<(u16, u16)>,
    /// 전체 목록이 매번 온다(델타가 아니다) — 통째로 교체한다.
    #[serde(default)]
    pub wrap: Vec<usize>,
    #[serde(default)]
    pub top: usize,
    /// 라이브에서 위로 올라간 행수(`scr`). **0 이 아닐 때만** 온다.
    ///
    /// 터치 스크롤바가 썸 위치·점프 거리를 계산하는 데 쓴다(정본 `serverio` 주석 —
    /// 라이브에서는 필드가 아예 안 붙어 대역폭·와이어 골든이 불변이다). 구서버는 안
    /// 보내고, 그때 우리는 0 으로 읽는다 = "스크롤백 위로 안 올라갔다"이므로 바가
    /// 맨 아래를 가리킨다(정확도만 떨어지고 어긋나지 않는다).
    #[serde(default, rename = "scr")]
    pub scroll: usize,
}

/// 상태줄·탭바 정보. 필드가 많고 자주 늘어나므로 통째로 보관하고 필요할 때 꺼낸다.
#[derive(Debug, Clone, Default, Deserialize)]
pub struct Status {
    #[serde(flatten)]
    pub fields: serde_json::Map<String, serde_json::Value>,
}

/// 와이어의 블록 목록을 타입 있는 형태로.
fn de_blocks<'de, D>(d: D) -> Result<Vec<crate::blocks::Block>, D::Error>
where
    D: serde::Deserializer<'de>,
{
    let raw: Vec<crate::blocks::BlockWire> = Vec::deserialize(d)?;
    Ok(raw.into_iter().map(Into::into).collect())
}

/// `[[텍스트, 스타일], ...]` 중첩 배열을 [`Row`] 목록으로 받는다.
fn de_rows<'de, D>(d: D) -> Result<Vec<Row>, D::Error>
where
    D: serde::Deserializer<'de>,
{
    let raw: Vec<Vec<(String, Style)>> = Vec::deserialize(d)?;
    Ok(raw
        .into_iter()
        .map(|row| {
            row.into_iter()
                .map(|(text, style)| Run { text, style })
                .collect()
        })
        .collect())
}

/// `[[행 번호, [[텍스트, 스타일], …]], …]` 를 `(행 번호, 행)` 목록으로 받는다.
fn de_delta_rows<'de, D>(d: D) -> Result<Vec<(usize, Row)>, D::Error>
where
    D: serde::Deserializer<'de>,
{
    let raw: Vec<(usize, Vec<(String, Style)>)> = Vec::deserialize(d)?;
    Ok(raw
        .into_iter()
        .map(|(y, row)| {
            (
                y,
                row.into_iter()
                    .map(|(text, style)| Run { text, style })
                    .collect(),
            )
        })
        .collect())
}

/// 이 클라가 이해하는 확장 기능. 서버는 **광고한 것만** 보낸다.
///
/// 광고하지 않으면 해당 메시지가 아예 오지 않는다 — 기능이 조용히 안 되는 것처럼
/// 보이므로 기본으로 전부 광고한다. 서버가 모르는 이름은 무시하므로 구버전 서버에
/// 붙어도 안전하다.
pub const CAPS: &[&str] = &[
    // 알릴 일(pytmux-788) — OSC 9/777 · 보고 있는 탭의 벨. 뷰가 OS 알림으로 띄운다.
    "alert",
    "blocks",
    "claude",
    "clipboard",
    "cwd",
    // kitty 그래픽 배치(pytmux-793 S2) — `img-put`·`img-place`·`img-data`. 픽셀을 그리는
    // 클라만 광고한다: 정본 Textual 은 못 그려(허용 갈림 ⓑ) 광고하지 않고, 그래서 저쪽
    // 프레임은 한 바이트도 안 바뀐다(`test_kitty_graphics` 의 S2 대조군).
    "img",
    // **네이티브 탈출구**(Tier D · pytmux-458): 아래 [`NATIVE_OVERLAYS`] 에 적힌
    // 오버레이는 서버가 격자 런 대신 **상태**를 준다. 정본은 이것을 광고하지 않는다 —
    // 격자 안에 살아서 그릴 다른 방법이 없기 때문이고, 그래서 저쪽 프레임의 바이트는
    // 종전 그대로다(대조군 시험이 그것을 잰다).
    "native_overlay",
    // 아래 둘은 역사적 이름이다 — 와이어 이름이라 개명하지 않는다(모듈 머리말 · D1).
    "plugin_surface",
    "plugin_screen",
];

/// **우리가 직접 그리는 오버레이의 등록표**(설계 §4.4 Tier D · pytmux-458).
///
/// # 왜 표가 있어야 하나
///
/// [`CAPS`] 의 `native_overlay` 는 *"내가 그리는 것이 있다"* 만 말한다. **무엇을** 그리고
/// **왜** 서버가 못 그리는지, 그리고 **그 클라가 아닌 곳에서는 무엇이 보이는지**는 그
/// 문자열이 못 나른다. 그 셋을 안 적으면 다음 사람은 「왜 이 오버레이만 다르게 오나」를
/// 코드로 되짚어야 하고, 그 사이 표는 조용히 는다.
///
/// ⛔ 이 표와 실제로 그리는 것이 갈리면 `native_escape_ledger.rs` 가 운다.
pub struct NativeOverlay {
    /// 서버가 보내는 `plugin_cells.native` 의 키(= 기능 이름).
    pub name: &'static str,
    /// **왜** 서버가 이것을 격자로 그리면 안 되나.
    pub why: &'static str,
    /// 이것을 광고하지 **않는** 클라에서는 무엇이 보이나 — 곧 정본의 그림이다.
    pub without: &'static str,
}

pub const NATIVE_OVERLAYS: &[NativeOverlay] = &[
    NativeOverlay {
        name: "calendar",
        why: "정본은 달 격자를 격자 글자로 그린다(블록 폰트 두 단 + 일반 그리드 + 좁으면 날짜 문자열 폴백). GUI 는 캔버스 위에 진짜 위젯을 얹을 수 있고 — 픽셀 단위 그림이라 pytmux-185 의 허용 갈림 ⓑ 다 — `‹ ›` 도 그려진 글자가 아니라 **실제 단추**가 된다. ⛔ 그래도 `offset` 은 서버 상태다: 단추는 종전과 같은 `plugin_overlay_action` 을 올리고, 몇 달인지는 서버가 정해 다음 프레임으로 되돌려준다(pytmux-460)",
        without: "종전대로 격자 글자 달력 + 서버가 준 `zones` 위의 `‹ ›` — 정본이 그리는 그것",
    },
    NativeOverlay {
        name: "clock",
        why: "정본은 격자 안에 살아 「큰 시계」를 블록 글자로밖에 못 만든다(70×12 큰 폰트 · 40×6 반칸 · 14×3 폴백). GUI 는 캔버스 위에 그릴 수 있고, 그것이 pytmux-185 의 허용 갈림 ⓑ(픽셀 단위 그림)다. 뜻·상태·입구는 그대로다 — 서버가 시각을 정하고(`clock_time`) 딤도 서버가 정한다(pytmux-459)",
        without: "종전대로 블록 글자 시계(서버 `plugin_cells.runs`) — 정본이 그리는 그것",
    },
];

/// 클라 → 서버 첫 프레임.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct Hello {
    pub t: &'static str,
    pub proto: u32,
    pub cols: u16,
    pub rows: u16,
    /// 이 클라가 이해하는 확장 기능([`CAPS`]).
    pub caps: &'static [&'static str],
    /// 연결 인증 토큰(Windows 루프백 TCP 에서 필수, Unix 소켓에서도 있으면 보낸다).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub token: Option<String>,
    /// 붙을 세션 이름. 없으면 서버가 기본 세션을 준다.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub session: Option<String>,
    /// 모호폭 모드 — wide 일 때만 `"wide"` 를 싣는다(정본 `_hello_msg` 와 같다 · pytmux-578).
    ///
    /// ⚠ 서버는 이 칸이 **없으면 narrow 로 되돌린다**(`serverio` hello 처리 — 서버 전역 하나,
    /// 마지막 hello/`set_ambig` 가 이긴다). 그래서 wide 인 클라가 이 칸을 빠뜨리면 붙는 순간
    /// 다른 클라가 세운 wide 까지 풀린다.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub ambig: Option<&'static str>,
    /// 셀 하나의 **장치 픽셀** 크기(pytmux-793 S2) — 서버가 kitty 그림 배치의 셀 수를 셈하고
    /// 패널 pty 의 `TIOCSWINSZ` 픽셀 칸·`CSI 14t/16t` 응답에 싣는다. 모르면 칸이 없다(정본 TUI 는
    /// 안 싣는다 — 서버는 그때 10×20 으로 셈하고 픽셀 칸을 0 으로 둔다).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cw: Option<u16>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub ch: Option<u16>,
}

impl Hello {
    pub fn new(cols: u16, rows: u16) -> Self {
        Self {
            t: "hello",
            proto: PROTO_VERSION,
            cols: cols.clamp(MIN_W, MAX_W),
            rows: rows.clamp(MIN_H, MAX_H),
            caps: CAPS,
            token: None,
            session: None,
            ambig: None,
            cw: None,
            ch: None,
        }
    }

    /// 셀 픽셀 크기를 싣는다(`None` 이면 칸 없음). 서버의 상한(`_MAX_CELL_PX`)을 넘는 값은 안 싣는다.
    pub fn with_cell(mut self, cell: Option<(u16, u16)>) -> Self {
        let cell = cell.filter(|&(w, h)| crate::command::cell_px_sane(w, h));
        self.cw = cell.map(|c| c.0);
        self.ch = cell.map(|c| c.1);
        self
    }

    /// 모호폭 모드를 싣는다(wide 면 `ambig:"wide"`, 아니면 칸 없음 — 정본과 같은 모양).
    pub fn with_ambig_wide(mut self, wide: bool) -> Self {
        self.ambig = wide.then_some("wide");
        self
    }

    pub fn with_token(mut self, token: Option<String>) -> Self {
        self.token = token;
        self
    }

    pub fn with_session(mut self, session: Option<String>) -> Self {
        self.session = session;
        self
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tab_preview_message_parses_screen_rows() {
        let raw = r#"{"t":"tab_preview","wid":17,"cols":12,"rows":4,"panes":[
            {"id":3,"x":2,"y":1,"w":6,"h":2,
             "rows":[[["hi",{}],["!",{"fg":"red","bold":true}]],[]]},
            {"id":4,"x":9,"y":0,"w":3,"h":4}
        ]}"#;
        let msg: ServerMessage = serde_json::from_str(raw).unwrap();
        assert_eq!(msg.kind(), "tab_preview");
        let ServerMessage::TabPreview(preview) = msg else {
            panic!("tab_preview 으로 안 갈렸다");
        };
        assert_eq!((preview.wid, preview.cols, preview.rows), (17, 12, 4));
        assert_eq!(preview.panes.len(), 2);
        let pane = &preview.panes[0];
        assert_eq!((pane.id, pane.x, pane.y, pane.w, pane.h), (3, 2, 1, 6, 2));
        assert_eq!(pane.rows[0][0].text, "hi");
        assert_eq!(pane.rows[0][1].text, "!");
        assert_eq!(pane.rows[0][1].style["fg"], "red");
        assert_eq!(pane.rows[0][1].style["bold"], true);
        assert!(pane.rows[1].is_empty());
        assert!(preview.panes[1].rows.is_empty());
    }

    #[test]
    fn screen_message_parses_wire_shape() {
        let raw = r#"{"t":"screen","pane":3,
            "rows":[[["hi",{}],["there",{"fg":"red","bold":true}]],[["",{}]]],
            "cursor":[2,1],"wrap":[0],"top":17}"#;
        let msg: ServerMessage = serde_json::from_str(raw).unwrap();
        let ServerMessage::Screen(screen) = msg else {
            panic!("screen 으로 안 갈렸다");
        };
        assert_eq!(screen.pane, 3);
        assert_eq!(screen.rows.len(), 2);
        assert_eq!(screen.rows[0][0].text, "hi");
        assert_eq!(screen.rows[0][1].style["fg"], "red");
        assert_eq!(screen.cursor, Some((2, 1)));
        assert_eq!(screen.wrap, vec![0]);
        assert_eq!(screen.top, 17);
    }

    #[test]
    fn screen_message_parses_fold_view() {
        let raw = r#"{"t":"screen","pane":3,"top":17,
            "view":{"map":[[17,17],[18,24]],"folded":[18]}}"#;
        let ServerMessage::Screen(screen) = serde_json::from_str(raw).unwrap() else {
            panic!("screen 으로 안 갈렸다");
        };
        let view = screen.view.unwrap();
        assert_eq!(view.map, vec![(17, 17), (18, 24)]);
        assert_eq!(view.folded, vec![18]);
    }

    #[test]
    fn cursor_may_be_absent() {
        let raw = r#"{"t":"screen","pane":1,"rows":[],"cursor":null}"#;
        let msg: ServerMessage = serde_json::from_str(raw).unwrap();
        let ServerMessage::Screen(screen) = msg else {
            panic!()
        };
        assert_eq!(screen.cursor, None);
    }

    #[test]
    fn unknown_message_kinds_do_not_break_the_client() {
        // 서버가 메시지를 추가해도 구 클라가 연결을 끊으면 안 된다.
        let msg: ServerMessage =
            serde_json::from_str(r#"{"t":"brand_new_thing","x":1}"#).unwrap();
        assert!(matches!(msg, ServerMessage::Unknown));
    }

    #[test]
    fn unknown_fields_in_known_messages_are_ignored() {
        let raw = r#"{"t":"layout","cols":80,"rows":24,"panes":[],
                     "active":1,"some_future_field":{"a":1}}"#;
        let msg: ServerMessage = serde_json::from_str(raw).unwrap();
        let ServerMessage::Layout(layout) = msg else {
            panic!()
        };
        assert_eq!(layout.cols, 80);
    }

    #[test]
    fn hello_serializes_the_shape_the_server_expects() {
        let hello = Hello::new(80, 24).with_token(Some("tok".into()));
        let json = serde_json::to_value(&hello).unwrap();
        assert_eq!(json["t"], "hello");
        assert_eq!(json["proto"], PROTO_VERSION);
        assert_eq!(json["cols"], 80);
        assert_eq!(json["token"], "tok");
        assert!(json.get("session").is_none(), "없는 필드는 안 보낸다");
        assert!(json.get("ambig").is_none(), "narrow 는 칸을 안 싣는다(정본과 같은 모양)");
        // 능력을 광고하지 않으면 서버가 그 프레임을 아예 안 보낸다 — 기능이 조용히
        // 안 되고, 증상은 "그 패널엔 아무것도 없다"와 구분되지 않는다.
        assert_eq!(
            json["caps"],
            serde_json::json!([
                "alert",
                "blocks",
                "claude",
                "clipboard",
                "cwd",
                // kitty 그림 배치(pytmux-793 S2) — 정본은 광고하지 않는다(갈림 ⓑ).
                "img",
                // Tier D 탈출구(pytmux-458) — 이것을 광고하면 서버가 등록표
                // ([`NATIVE_OVERLAYS`])의 오버레이에 대해 **런 대신 상태**를 준다.
                // 정본은 광고하지 않는다.
                "native_overlay",
                "plugin_surface",
                "plugin_screen"
            ])
        );
    }

    #[test]
    fn hello_carries_the_cell_size_only_when_known() {
        // 서버 `_cell_px_of`: 둘 다 1..=512 의 정수여야 받는다.
        let with = serde_json::to_value(Hello::new(80, 24).with_cell(Some((15, 30)))).unwrap();
        assert_eq!((with["cw"].as_u64(), with["ch"].as_u64()), (Some(15), Some(30)));
        let without = serde_json::to_value(Hello::new(80, 24).with_cell(None)).unwrap();
        assert!(without.get("cw").is_none() && without.get("ch").is_none(), "{without}");
        let silly = serde_json::to_value(Hello::new(80, 24).with_cell(Some((0, 30)))).unwrap();
        assert!(silly.get("cw").is_none(), "서버가 버릴 값을 실었다: {silly}");
    }

    #[test]
    fn hello_carries_ambig_wide_like_the_canon_hello() {
        // 정본 `_hello_msg`: `if cellwidth.ambiguous_wide(): hello["ambig"] = "wide"` (pytmux-578).
        let wide = serde_json::to_value(Hello::new(80, 24).with_ambig_wide(true)).unwrap();
        assert_eq!(wide["ambig"], "wide");
        let narrow = serde_json::to_value(Hello::new(80, 24).with_ambig_wide(false)).unwrap();
        assert!(narrow.get("ambig").is_none(), "{narrow}");
    }

    #[test]
    fn hello_clamps_dimensions_like_the_server_does() {
        // 서버가 clamp_dim 으로 자르므로 클라도 같은 범위로 보낸다 — 서로 다른 값을
        // 기준 삼으면 레이아웃이 어긋난다.
        let tiny = Hello::new(1, 1);
        assert_eq!((tiny.cols, tiny.rows), (MIN_W, MIN_H));
        let huge = Hello::new(9999, 9999);
        assert_eq!((huge.cols, huge.rows), (MAX_W, MAX_H));
    }

    /// pytmux-893 — layout 칸 `mok`(xterm modifyOtherKeys)와 kbd 의 대체 키 비트. 혼합 버전 둘 다:
    /// 옛 서버(칸 없음) → 0 · 새 서버의 칸 → 그 값(팝업이 있으면 팝업 것). 옛 클라는 모르는 칸을
    /// 무시한다(serde 기본 — `deny_unknown_fields` 가 없다)는 것도 함께 고정한다.
    #[test]
    fn layout_carries_mok_and_old_servers_mean_zero() {
        let lay = |raw: &str| -> Layout {
            let ServerMessage::Layout(l) = serde_json::from_str(raw).unwrap() else { panic!("layout") };
            l
        };
        let old = lay(r#"{"t":"layout","cols":80,"rows":24,"panes":[{"id":4,"x":0,"y":0,"w":80,"h":24,"kbd":1}],"active":4}"#);
        assert_eq!((old.input_kbd(), old.input_mok()), (1, 0));
        let new = lay(r#"{"t":"layout","cols":80,"rows":24,"panes":[{"id":4,"x":0,"y":0,"w":80,"h":24,"kbd":5,"mok":2}],"active":4}"#);
        assert_eq!((new.input_kbd(), new.input_mok()), (5, 2));
        let extended = lay(r#"{"t":"layout","cols":80,"rows":24,"panes":[{"id":4,"x":0,"y":0,"w":80,"h":24,"kbd_ext":26,"mok":1}],"active":4}"#);
        assert_eq!((extended.panes[0].kbd, extended.input_kbd(), extended.input_mok()), (0, 26, 1));
        let popup = lay(r#"{"t":"layout","cols":80,"rows":24,"panes":[{"id":4,"x":0,"y":0,"w":80,"h":24,"mok":2}],"active":4,
            "popup":{"id":9,"x":1,"y":1,"w":10,"h":5}}"#);
        assert_eq!(popup.input_mok(), 0, "팝업이 입력을 가져간다");
        // 다음 판의 서버가 더할 칸도 지금 클라를 안 깨뜨린다(옛 클라 ↔ 새 서버의 같은 성질).
        let future = lay(r#"{"t":"layout","cols":80,"rows":24,"panes":[{"id":4,"x":0,"y":0,"w":80,"h":24,"mok":2,"kbd_next":7}],"active":4}"#);
        assert_eq!(future.input_mok(), 2);
    }
}
