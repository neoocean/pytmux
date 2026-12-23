//! 명령이 바깥에 시키는 일과, 명령이 들고 다니는 클라 상태.

use std::collections::BTreeMap;

use serde_json::{Map, Value};

use crate::tree::{ClientView, PaneId, SessionId};

/// 붙어 있는 클라 하나. 코어가 매기고 다시 쓰지 않는다.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct ClientId(pub u64);

/// 명령 하나가 끝난 뒤 코어가 할 일.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Outcome {
    /// 요청 클라에 전체 재동기를 보낸다. `switched` 는 `redraw: true` 로 온 탭 전환이 실제로 탭을
    /// 바꿨다는 뜻이다 — 코어가 새로 보이는 패널을 흔든다.
    Full { switched: bool },
    /// 회신이 끝났다.
    Handled,
    /// 표에 없는 action 이거나 세션 없는 클라다. 정본도 회신하지 않는다.
    Ignored,
    /// 정본이 예외를 내는 인자이거나 셸을 못 띄웠다. 코어가 `error.log` 에 적는다. 연결은 산다.
    Failed(String),
    /// 아직 옮기지 않은 action. 코어가 알림으로 말한다.
    Unimplemented(&'static str),
}

/// 판을 연 순간에 잡은 닫을 대상.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct CloseAsk {
    pub action: &'static str,
    pub wid: i64,
    pub pane: Option<PaneId>,
}

/// 명령이 읽고 쓰는 클라 상태. 연결과 함께 사라진다.
#[derive(Clone, Debug)]
pub struct ClientState {
    pub id: ClientId,
    pub session: Option<SessionId>,
    pub view: ClientView,
    /// 대답을 기다리는 닫기 확인 판.
    pub close_ask: Option<CloseAsk>,
    /// 미리보기를 받는 탭.
    pub preview_wid: Option<i64>,
    /// 오버레이 이름 → 패널 → 그 기능의 상태.
    pub overlays: BTreeMap<String, BTreeMap<PaneId, Value>>,
    /// 클라만 아는 사실(입력기 한/영 등).
    pub facts: BTreeMap<String, String>,
    /// 다음 틱을 기다리지 않고 기능 셀을 다시 그린다. 코어가 그린 뒤 내린다.
    pub cells_dirty: bool,
}

impl ClientState {
    pub fn new(id: ClientId, session: Option<SessionId>, view: ClientView) -> Self {
        Self {
            id,
            session,
            view,
            close_ask: None,
            preview_wid: None,
            overlays: BTreeMap::new(),
            facts: BTreeMap::new(),
            cells_dirty: false,
        }
    }
}

/// 띄울 셸.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SpawnReq {
    /// 정본처럼 접지 않은 값이다. 최소 크기는 패널이 지킨다.
    pub cols: i32,
    pub rows: i32,
    /// None 이면 서버의 기본 디렉터리.
    pub cwd: Option<String>,
    /// None 이면 로그인 셸.
    pub cmd: Option<String>,
    /// `cmd` 가 끝난 뒤 셸이 남는다.
    pub keep_shell: bool,
}

/// 패널을 닫는 까닭. 세션 복원 장부가 어디까지 잊을지 이것으로 정한다.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum CloseScope {
    Pane,
    Tab(i64),
    /// 앱과 손자 프로세스까지 끝낸다.
    TabTree(i64),
    Session(String),
    Popup,
    /// 만들었지만 트리에 못 들어간 패널.
    Discarded,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Stop {
    /// 사람이 끄라고 했다.
    Kill,
    /// 세션이 하나도 없고 `exit_empty` 다.
    Empty,
    /// 다른 서버가 자리를 잇거나 이 상자가 내려간다. 되살릴 세션 기록을 남긴다.
    Preserve,
}

/// 코어만 아는 값으로 짓는 회신. `t` 칸은 명령이 붙인다.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Report {
    /// `version`·`uptime`·`pid`
    Version,
    /// 재시작 안전성 점검
    RestartCheck,
    /// `stats`
    DebugStats,
}

/// 명령이 시키는 바깥일. 트리·옵션·붙여넣기 버퍼는 명령이 직접 고친다.
///
/// 보내기는 줄에 넣기만 한다(막지 않는다). 파일 쓰기가 실패해도 명령은 산다.
pub trait Host {
    // ── 클라 ──
    /// 메시지 하나를 그 클라에만 보낸다.
    fn send(&mut self, client: ClientId, msg: Value);
    /// 전체 재동기(layout·screen·status)를 보낸다.
    fn send_full(&mut self, client: ClientId);
    /// 그 세션을 보는 클라 전부에 전체 재동기를 보내고 패널 포커스를 맞춘다.
    fn broadcast(&mut self, session: SessionId);
    /// 탭 미리보기 한 장을 바로 보낸다.
    fn send_tab_preview(&mut self, client: ClientId, wid: i64);

    // ── 패널의 수명 ──
    fn spawn_pane(&mut self, req: SpawnReq) -> Result<PaneId, String>;
    /// 콘텐츠 패널(PTY 없음)을 세운다. 번호는 셸 패널과 같은 줄에서 나온다.
    fn content_pane(
        &mut self,
        cols: i32,
        rows: i32,
        kind: &str,
        args: &Map<String, Value>,
    ) -> PaneId;
    /// PTY 를 끝내고 패널을 버린다. 콘텐츠 패널도 온다. 셸만 끝낸 패널 수를 돌려준다
    /// (`TabTree` 일 때만 뜻이 있다).
    fn close_panes(&mut self, panes: &[PaneId], scope: CloseScope) -> usize;
    /// 같은 패널 번호에 새 셸을 띄운다.
    fn respawn_pane(&mut self, pane: PaneId);

    // ── 패널의 값 ──
    fn pane_cwd(&mut self, pane: PaneId) -> Option<String>;
    /// 전경 명령의 이름을 새로 잰다.
    fn foreground(&mut self, pane: PaneId) -> Option<String>;
    fn pane_title(&self, pane: PaneId) -> String;
    fn set_pane_title(&mut self, pane: PaneId, title: &str);
    /// `tree` 메시지의 패널 칸.
    fn pane_overview(&self, pane: PaneId) -> Value;
    /// 화면의 줄들. `history` 면 스크롤백까지.
    fn pane_lines(&self, pane: PaneId, history: bool) -> Vec<String>;
    /// 절대 행 좌표 `(y, x)` 의 선택 글.
    fn extract_range(&self, pane: PaneId, from: (i64, i64), to: (i64, i64)) -> String;
    fn clear_history(&mut self, pane: PaneId);

    /// 코어가 직접 하는 action([`CORE_ACTIONS`](super::CORE_ACTIONS)). 회신도 코어가 한다.
    fn feature_cmd(&mut self, _client: ClientId, _action: &'static str, _msg: &Map<String, Value>) {}

    // ── 패널에 쓰기 ──
    /// 스크롤과 접힘을 풀어 바닥을 보인다.
    fn reset_view(&mut self, pane: PaneId);
    /// 붙여넣는다. 앱이 켰으면 괄호 붙여넣기로 감싼다.
    fn paste(&mut self, pane: PaneId, text: &str);
    /// 직접 편집이 입력을 붙들고 있으면 줄 세우고 true(정본 `promptedit.server_hold_paste`).
    fn hold_paste(&mut self, client: ClientId, pane: Option<PaneId>, text: &str) -> bool;
    fn write_pane(&mut self, pane: PaneId, bytes: &[u8]);
    /// 빈 글이면 끈다.
    fn pipe_pane(&mut self, pane: PaneId, cmd: &str);
    /// 앱이 다시 그리게 창 크기를 흔든다. None 이면 모든 패널.
    fn redraw(&mut self, panes: Option<&[PaneId]>);

    // ── 콘텐츠와 기능 ──
    /// 아는 콘텐츠 종류면 그 탭의 제목.
    fn content_title(&self, kind: &str) -> Option<String>;
    fn content_data(&mut self, kind: &str) -> Option<Map<String, Value>>;
    /// 기능 화면 요청 `{do, name|id, args, row, input}`. 받는 기능이 없으면 false.
    fn plugin_screen(&mut self, client: ClientId, session: SessionId, req: Value) -> bool;
    /// 켜진 오버레이에 온 클릭. `action` 은 서버가 클라에 준 이름이 그대로 돌아온 것이다.
    fn overlay_action(
        &mut self,
        session: SessionId,
        name: &str,
        pane: PaneId,
        action: &Value,
        state: &mut Value,
    );
    /// 프롬프트 단위 비우기를 켜고 끈다(None 이면 뒤집는다). 새 값을 돌려준다.
    fn set_prompt_clear(&mut self, pane: PaneId, value: Option<bool>) -> bool;
    /// 패널 하나짜리 탭의 이름을 사람이 바꿨다. Claude 패널이면 세션 이름도 맞춘다.
    fn tab_renamed(&mut self, pane: PaneId, name: &str);
    /// 원격 탭(병합 번호)의 고정. None 이면 뒤집는다.
    fn set_remote_pinned(&mut self, session: SessionId, index: i64, value: Option<bool>);

    // ── 파일 ──
    fn save_options(&mut self, opts: &Value);
    /// `claude_restore` 를 새로 정했다(저장한 뒤 부른다).
    fn claude_restore_changed(&mut self, on: bool);
    /// `layout.json`
    fn save_layout(&mut self, data: &Value) -> bool;
    fn load_layout(&mut self) -> Option<Value>;
    /// `<state_base>.slots.json`. 없거나 깨졌으면 빈 사전.
    fn load_slots(&mut self) -> Map<String, Value>;
    fn save_slots(&mut self, slots: &Map<String, Value>);
    fn home_dir(&self) -> Option<String>;

    // ── 서버 ──
    fn report(&mut self, what: Report) -> Map<String, Value>;
    /// 모든 클라에 `bye` 를 보내고 내려간다.
    fn stop(&mut self, why: Stop);
    /// 작업 보존 재시작. 못 하는 환경이면 false.
    fn restart(&mut self, relaunch_clients: bool) -> bool;
    /// 세션이 다 비었을 때 복원 장부로 되살린다. 되살릴 것이 있으면 true(서버를 끄지 않는다).
    fn restore_emptied(&mut self) -> bool;
}
