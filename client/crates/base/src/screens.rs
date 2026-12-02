//! 캔버스를 덮는 화면(팝업·모달)의 **스택과 키 라우팅** — 패리티 G2.
//!
//! # 왜 core 에 있나
//!
//! 화면이 열려 있는 동안 키가 어디로 가는지는 **두 뷰가 같아야 한다**. 뷰마다 적으면 한쪽
//! 에서만 `Esc` 가 안 먹거나, 한쪽에서만 화면 뒤 패널로 키가 새는 일이 생긴다 — 그리고 그
//! 증상은 조용하다. 그리기는 뷰의 몫이고, **무엇이 떠 있고 키를 누가 먹나**는 여기다.
//!
//! 실제로 이 저장소는 그 갈라짐을 이미 한 번 만들었다: 플랜·거부 화면이 GUI 와 TUI 에
//! 각각 `detail_open: bool` 로 들어 있었다(같은 규칙을 두 번 적은 것). G2 에서 그 둘을
//! 이 스택 하나로 합친다.
//!
//! # 규칙 셋
//!
//! 1. **열려 있으면 모든 키를 먹는다.** 화면 뒤 패널로 새는 키가 있으면 사용자는 자기가
//!    무엇을 조작하고 있는지 알 수 없다.
//! 2. **모르는 키는 삼킨다 — 아무 일도 안 한다.** ⚠ 2026-08-17(pytmux-273)까지는 여기가
//!    "방향키는 화면의 것, 나머지는 닫는다"였다 — 파이썬 클라의 `InfoScreen` 규약을 **모든
//!    화면의 기본값**으로 잘못 옮긴 것이다. 정본에서 "아무 키나 닫는다"를 실제로 갖는
//!    화면은 `InfoScreen` 계열(`Keys`·`Version`·`ShellOutput`·`RestartCheck`·`Hooks`)
//!    **하나뿐**이고, 그 다섯은 여전히 그렇게 군다(`press` 안에서 명시적으로 남겨 뒀다).
//!    그 밖의 화면(목록·확인·플러그인 판 등)은 정의된 키가 아니면 삼킨다 — 관계없는 키를
//!    눌렀다고 판이 조용히 사라지면 사용자는 자기가 뭘 잃었는지 모른다.
//! 3. **캔버스 크기는 안 건드린다.** 화면은 덮을 뿐이라 서버에 알린 격자가 그대로다
//!    (건드리면 서버 재배치가 따라오고, 닫을 때 화면이 한 번 더 출렁인다).

use crate::keys::{Key, Mods};

/// 팝업이 화면 **세로 어디에** 서는가. 가로는 정본이 전부 가운데라 축이 하나다.
///
/// 값의 뜻과 어느 화면이 어디인지는 [`Screen::anchor`] 가 표로 적어 둔다.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Anchor {
    /// 화면 위쪽부터. 읽는 판(정본 `InfoScreen`)과 메뉴 막대.
    Top,
    /// 화면 한가운데. 고르러 여는 판.
    Middle,
    /// 화면 바닥에 붙는다. 치던 흐름의 연장(`:` 프롬프트·팔레트).
    Bottom,
    /// **활성 패널의 커서 줄**에 선다 — 판이 그 줄을 덮고 위로 자란다.
    ///
    /// # 왜 「바닥」이 아닌가 (pytmux-370)
    ///
    /// 정본 `ComposePromptScreen` 의 CSS 는 `align: center bottom` 이라 오래 «바닥»으로
    /// 읽혔다. 그런데 그 화면은 `on_mount` 에서 **활성 패널의 안쪽 x·폭과 프롬프트
    /// 행**으로 margin 을 다시 계산한다 — CSS 의 `bottom` 은 「바닥에 붙인다」가 아니라
    /// 「바닥에서 위로 띄우는 기준」이고 실제 자리는 **커서 줄**이다.
    ///
    /// 그 한 낱말을 놓친 대가가 제보 그대로다: GUI 가 창 맨 아래 전폭 판으로 그렸고
    /// 사용자는 *"gui는 완전히 별도 위치에 팝업이 나타난다"* 고 적었다. 스크롤을 올렸거나
    /// 패널이 여럿이면 「바닥」과 「커서 줄」은 전혀 다른 자리다.
    ///
    /// ⚠ 이 값을 쓰는 뷰는 **패널 안쪽 사각형과 그 안 커서 행**이 필요하다. 못 재면
    /// [`Anchor::Bottom`] 으로 내려가는 것이 옳다 — 자리를 짐작해 그리면 그 그림이 새
    /// 거짓말이 된다.
    AtPaneCursor,
}

/// 떠 있을 수 있는 화면.
///
/// 목록이 여기 한 곳이라 뷰가 "모르는 화면"을 만날 수 없다(match 가 컴파일로 막는다).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Screen {
    /// 키 도움말 — prefix·esc·스크롤 모드의 표를 그대로 보인다.
    Keys,
    /// Claude 의 플랜 전문·거부 사유.
    /// 탭 스위처 — 열려 있는 탭을 **고르기만** 하다가 `Enter` 로 전환한다.
    ///
    /// 파이썬 클라와 같은 동선이다(`esc Tab` · Tab 다음 · Shift+Tab 이전 · Enter 확정 ·
    /// Esc 취소). 키 **뗌**으로 확정하는 Alt+Tab 동선은 터미널에서 불가능하다 — 터미널이
    /// 키 뗌을 보고하지 않는다.
    Tabs,
    /// 세션·탭·패널 개요(`prefix w`). 서버 `request_tree` 회신을 그린다.
    Tree,
    /// 페이스트 버퍼 목록(`prefix =`). 고른 것을 패널에 붙인다.
    Buffers,
    /// 한 줄 입력(`prefix ,` 이름 바꾸기 등). 무엇을 물었는지는 [`Prompt`] 가 안다.
    Prompt,
    /// 예/아니오 확인. **되돌릴 수 없는 것 앞에만** 세운다.
    Confirm,
    /// 명령 팔레트(`prefix :` · `esc :`). 이름을 쳐서 좁히고 골라 실행한다.
    ///
    /// 목록과 입력이 **한 화면에 함께 있는** 유일한 화면이다 — 글자는 필터로 쌓이고
    /// 방향키는 선택을 옮긴다.
    Commands,
    /// 서버·클라 버전(`version`). **읽는 화면**이라 아무 키나 닫는다.
    Version,
    /// 셸 명령의 결과(`run-shell`). 읽는 화면이다.
    ShellOutput,
    /// 재시작 점검 결과(`restart-check`). 읽는 화면이다.
    RestartCheck,
    /// 같은 원격의 다른 탭을 지금 탭에 패널로 합칠 대상 고르기(`merge-remote-tab`).
    ///
    /// 목록형이지만 **`h`/`v` 가 분할 방향을 바꾼다**(파이썬과 같다) — 고르기 전에
    /// 어느 쪽으로 붙일지 정해야 해서다.
    MergeRemote,
    /// 레이아웃 프리셋 목록(`select-layout`). 고르면 바로 적용된다.
    Layouts,
    /// **저장된** 레이아웃 슬롯 목록(`layout-load`·`layout-load-new` · 정본
    /// `ChooseLayoutScreen` · pytmux-623).
    ///
    /// 서버에 `list_layouts` 를 묻고 `layouts` 회신의 이름을 줄로 세운다. 비었으면 정본처럼
    /// 「(저장된 레이아웃 없음)」 한 줄이고, 그 줄의 `Enter` 는 닫기만 한다. 종전 GUI 는 이름을
    /// **치는** 물음(후보 단 입력)이라 손이 한 걸음 갈렸다(↑↓ **Tab** Enter).
    SavedLayouts,
    /// 지나간 알림들(`:notice-history`). 읽는 화면이지만 **`InfoScreen` 이 아니다** —
    /// 정본 `NoticeHistoryScreen` 은 `escape` 만 닫고 그 밖의 키는 삼킨다(pytmux-273 ②).
    ///
    /// 왜 필요한가: 알림은 상태줄에서 한 줄만, 그것도 다음 알림이 오면 사라진다.
    /// remote-attach 실패처럼 **놓치면 왜 안 됐는지 알 수 없는** 것이 그 줄로 온다.
    Notices,
    /// F10 메뉴(`prefix Enter`). 파이썬 `MENU_ITEMS` 와 **같은 문구**를 쓴다.
    ///
    /// 팔레트와 나란히 있는 이유: 팔레트는 **이름을 아는 사람**의 입구이고 메뉴는
    /// **모르는 사람**의 입구다. 파이썬 클라도 둘 다 갖는다.
    Menu,
    /// 플러그인 관리(파이썬의 `:plugins`). 설정 화면과 같은 규칙이다 — `Enter` 가
    /// 화면을 안 닫는다(여러 개를 연달아 켜고 끄는 화면이다).
    Plugins,
    /// **플러그인이 준 화면**(설계 Tier C · P4 — `mdir`·`p4changes` 등).
    ///
    /// 위 [`Screen::Plugins`] 와 이름이 비슷하지만 정반대다: 저쪽은 플러그인을 켜고 끄는
    /// **우리** 화면이고, 이쪽은 플러그인이 **무엇을 그릴지 준** 판이다. 내용·제목·키는
    /// 전부 서버가 준 스펙에 있고, 여기서는 "어떻게 움직이나"만 안다.
    PluginView,
    /// 선택지가 정해진 인자를 고르는 화면(파이썬 `CommandOptionsScreen` · 패리티 G8v).
    ///
    /// 다른 목록형과 갈리는 점 둘 — **↑↓ 는 줄을, ←→ 는 값을** 옮긴다(고르는 것이 줄이
    /// 아니라 값이다). 그리고 무엇을 고르고 있는지 화면 아래에 **만들어지는 명령줄**이
    /// 그대로 보인다.
    Options,
    /// 걸어 둔 이벤트 훅 목록(`show-hooks`). **읽는 화면**이라 아무 키나 닫는다.
    ///
    /// 파이썬은 범용 `InfoScreen` 에 `title="hooks"` 로 띄운다 — 우리는 화면 종류가
    /// 제목·키 안내를 들고 있으므로 한 갈래를 준다.
    Hooks,
    /// 탭으로 나뉜 **읽기 전용** 정보 팝업(파이썬 `InfoTabsScreen`).
    ///
    /// 다른 읽는 화면과 갈리는 점 하나 — **←→ 가 탭을 바꾼다**. 그래서 "아무 키나 닫기"가
    /// 아니라 방향키 넷이 자기 것이다.
    ///
    /// 파이썬은 상태줄의 두 버튼(REC 캡처·토큰 사용량)이 **한 팝업**을 열되 서로 다른 탭을
    /// 펴도록 통합한 것이다. 그 두 탭은 플러그인이 채운다 — 우리도 REC 캡처 탭을 서버가 준
    /// 자료로 짓는다(`proto::info` · 캡처를 켰을 때 맨 앞 · pytmux-589). 그 뒤에 코어가 늘
    /// 갖는 **서버**·**세션** 탭이 온다.
    InfoTabs,
    /// 여러 줄 작성창(파이썬 `ComposePromptScreen` · `esc Insert`).
    ///
    /// 다른 화면과 갈리는 점 둘 — **모든 키가 이 화면의 것**이다(수정키 조합도 · `Esc` 도).
    /// 그리고 닫는 방법이 둘이라 뜻이 다르다: `Enter` 는 쓴 것을 패널에 넣고, `Esc` `Esc`
    /// 는 안 넣는다(그래도 **초안은 남는다**). 편집 규칙은 [`crate::editor`] 가 든다.
    Compose,
    /// 설정(파이썬의 `:settings`). 지금 값을 보이고 **그 자리에서** 바꾼다.
    ///
    /// 다른 목록형과 갈리는 점 하나 — `Enter` 가 **화면을 안 닫는다**. 설정은 보통 두세
    /// 개를 연달아 바꾸고, 한 번에 하나씩 닫히면 그때마다 다시 열어야 한다. 그리고 값이
    /// 바뀐 것을 **같은 화면에서 확인**하는 것이 이 화면의 존재 이유다.
    Settings,
    /// 블록·Claude **요약 판**(§10-21ⓓ — 종전엔 화면 아래에 늘 붙어 있던 구역).
    ///
    /// 화면에서 뺀 이유는 제보 그대로다: *"이 판은 GUI 에만 있고 pytmux 사용에 직접적인
    /// 영향을 주지 않으므로, 화면에서 빼고 별도 명령어나 메뉴로 접근하게 한다."*
    /// 훑는 용도의 요약이 화면의 주인공(패널)을 밀어내던 자리다.
    Summary,
    /// 전역 검색 결과(파이썬 `SearchResultsScreen` · `search_all` 회신 — pytmux-27).
    ///
    /// 목록형이다 — 탭·패널·줄·미리보기 한 줄이 히트 하나. `Enter` 로 고르면 그 탭·
    /// 패널·스크롤로 뛴다(`search_goto`). 상한·누락 상류 안내는 **판 안**에 둔다(테두리
    /// 제목은 넘치면 조용히 잘려 no-silent-caps 를 어긴다 — 정본 `notes_text()` 와 같은 자리).
    SearchResults,
    /// **커서 판**(`esc :` → `cursor` · GUI 전용 · pytmux-375).
    ///
    /// 모양·두께·색·깜빡임·주기 다섯을 한 자리에 모으고 **바꾸는 즉시 보이는**
    /// 견본 한 칸을 함께 그린다. 설정 화면의 「표시」 분류를 찾아 내려가지 않아도
    /// 되게 하는 입구이고, 무엇보다 설정 판이 캔버스의 커서를 덮어 **바꾸면서
    /// 결과를 못 보던** 자리를 판 안의 견본으로 푼다(제보 2026-08-23).
    ///
    /// 손은 [`Screen::Settings`] 와 **같다**(↑↓ 줄 · ←→ 값 · Enter 바꾸기 ·
    /// Esc 닫기 · Enter 가 판을 안 닫는다). 같은 `press_settings` 를 타는 것이
    /// 그 계약이다 — 값 고르는 코드를 판마다 새로 적으면 두 판이 다르게 낡는다.
    /// 갈리는 것은 `Tab` 하나뿐이다(이 판에는 분류가 없다).
    ///
    /// ⛔ **모르는 키가 이 판을 닫으면 안 된다**(pytmux-374·273 이 걸린 함정) —
    /// `press_settings` 의 `_ => Consumed` 팔이 그것을 지키고, 그 사실은
    /// `proto/tests/interaction.rs` 가 실제로 눌러서 잰다.
    Cursor,
    /// **이 클라의 런타임 계측 판**(`debug-stats` · pytmux-457).
    ///
    /// 정본에도 **같은 이름**이 있고 같은 뜻이다 — *"내 프로세스를 잰다"*. 다만 재는
    /// 항목이 1:1 이 아니다(저쪽은 파이썬 힙 · 이쪽은 그린 프레임·글리프 캐시·씬
    /// 원소·큐 깊이·RTT). 그 갈림은 [[pytmux-185]] 의 ⓑ 로 대장에 적는다.
    ///
    /// 손은 정본과 **같다**: 정본은 이 표를 범용 `InfoScreen` 에 띄우므로
    /// (`clientcmd.py` 의 `push_screen(InfoScreen(..., title="debug-stats"))`)
    /// 아무 키나 닫고 `↑↓`·`PgUp/PgDn`·`Home/End` 가 굴린다. 그래서
    /// [`Screen::canon_class`] 가 `InfoScreen` 을 가리키고,
    /// `proto/tests/screen_key_conformance.rs` 가 그 손을 **눌러서** 지킨다.
    ///
    /// 값은 [`crate::diag::RuntimeStats`] 가 줄로 만든다 — 뷰는 모으기만 한다.
    DebugStats,
}

impl Screen {
    /// **전수 목록** — 화면 하나도 빠지지 않는다.
    ///
    /// 오라클용이다(`base::keymap::all_actions` 와 같은 자리·같은 이유): "이 화면을 열
    /// 길이 있나"를 재려면 목록이 있어야 하고, 목록을 크레이트마다 다시 적으면 그
    /// 목록들이 서로 다르게 낡는다.
    ///
    /// 빠짐은 **컴파일러가 막는다** — 아래 `match` 에 와일드카드가 없으므로 변형을
    /// 더하면 여기가 안 컴파일된다(그때 배열에도 더하게 된다).
    pub fn all() -> &'static [Screen] {
        // 이 match 는 값을 쓰려는 것이 아니라 **빠짐을 막으려고** 있다.
        const fn exhaustive(screen: Screen) -> usize {
            match screen {
                Screen::Keys => 0,
                Screen::Tabs => 1,
                Screen::Tree => 2,
                Screen::Buffers => 3,
                Screen::Prompt => 4,
                Screen::Confirm => 5,
                Screen::Commands => 6,
                Screen::Version => 7,
                Screen::ShellOutput => 8,
                Screen::RestartCheck => 9,
                Screen::MergeRemote => 10,
                Screen::Layouts => 11,
                Screen::Notices => 12,
                Screen::Menu => 13,
                Screen::Plugins => 14,
                Screen::PluginView => 15,
                Screen::Options => 16,
                Screen::Hooks => 17,
                Screen::InfoTabs => 18,
                Screen::Compose => 19,
                Screen::Settings => 20,
                Screen::Summary => 21,
                Screen::SearchResults => 22,
                Screen::Cursor => 23,
                Screen::DebugStats => 24,
                Screen::SavedLayouts => 25,
            }
        }
        const ALL: &[Screen] = &[
            Screen::Keys,
            Screen::Tabs,
            Screen::Tree,
            Screen::Buffers,
            Screen::Prompt,
            Screen::Confirm,
            Screen::Commands,
            Screen::Version,
            Screen::ShellOutput,
            Screen::RestartCheck,
            Screen::MergeRemote,
            Screen::Layouts,
            Screen::Notices,
            Screen::Menu,
            Screen::Plugins,
            Screen::PluginView,
            Screen::Options,
            Screen::Hooks,
            Screen::InfoTabs,
            Screen::Compose,
            Screen::Settings,
            Screen::Summary,
            Screen::SearchResults,
            Screen::Cursor,
            Screen::DebugStats,
            Screen::SavedLayouts,
        ];
        // 중복·자리 어긋남은 여기서 잡는다(빠짐은 위 match 가 이미 막았다).
        debug_assert!(
            ALL.iter().enumerate().all(|(i, s)| exhaustive(*s) == i),
            "Screen::all() 의 차례가 어긋났다 — 전수 목록이 아니다"
        );
        ALL
    }

    /// 화면 머리에 붙는 제목. 이름을 뷰가 지으면 같은 화면이 화면마다 달라 보인다.
    pub fn title(self) -> &'static str {
        crate::i18n::t(match self {
            Screen::Keys => "키 도움말",
            Screen::Tabs => "탭 전환",
            Screen::Tree => "트리 (개요)",
            Screen::Buffers => "버퍼 선택",
            Screen::Prompt => "입력",
            Screen::Confirm => "확인",
            Screen::Commands => "명령",
            Screen::Settings => "설정",
            // ★ 정본 글 그대로다(pytmux-648). `{…}` 자리는 뷰가 [`Screens::panel_title`] 로 채운다.
            Screen::Plugins => "플러그인 관리",
            // 제목의 주인은 **스펙**이다(플러그인이 정한다) — 뷰가 그것으로 덮어 그린다.
            // 여기 값은 스펙이 제목을 안 줬을 때의 폴백이다.
            Screen::PluginView => "플러그인 화면",
            Screen::Menu => "메뉴",
            Screen::Notices => "알림 이력 (최근 {n})",
            Screen::Hooks => "훅",
            // 정본 인자 폼 `screen.options_title` — 레이아웃 고르기도 정본은 같은 판(`select-layout` 의
            // 인자 폼)이다.
            Screen::Options | Screen::Layouts => "{cmd} 옵션 · ←→ 값 · Enter 실행 · Esc",
            // 정본 `screen.layout_load` — 고른 쪽(새 탭/덮어쓰기)에 맞는 제목은 뷰가
            // `Screens::saved_layouts_title` 로 덮어 그린다(정본 `_open_choose_layout`).
            Screen::SavedLayouts => "레이아웃 불러오기",
            Screen::Version => "버전",
            Screen::RestartCheck => "재시작 점검",
            // GUI 전용 판(pytmux-375) — 정본에 짝이 없어 옮겨 올 문구도 없다.
            Screen::Cursor => "커서",
            // ⚠ 정본 팔레트의 이름 그대로다 — 판 제목이 이름과 갈리면 「어느 명령이
            //   이 판을 열었나」를 사용자가 못 잇는다(pytmux-457).
            Screen::DebugStats => "debug-stats",
            Screen::ShellOutput => "셸 결과",
            Screen::MergeRemote => "원격 탭 머지 → {dir} · Enter 선택 · h/v 방향 · Esc",
            // 파이썬 `compose.title` 과 같은 문구다.
            Screen::Compose => "프롬프트 작성 (블록 선택 편집)",
            // 파이썬 `dialog.status_title` 과 같은 자리다.
            Screen::InfoTabs => "상태",
            // §10-21ⓓ — 종전 화면 아래 구역의 머리줄이 하던 말을 판 제목이 한다.
            Screen::Summary => "블록 · Claude 요약",
            // 진짜 제목(쿼리+건수)은 **회신이 준다**(같은 글 — `SearchResults::headline`) — 이건
            // 회신 오기 전·못 받았을 때의 폴백이다(PluginView 와 같은 자리).
            Screen::SearchResults => "전역 검색 «{q}» — {n}건 · 패널 {panes}개",
        })
    }

    /// 이 화면이 **어디에 서는가**(세로) — 정본 CSS `align` 을 그대로 옮긴 것.
    ///
    /// # 왜 화면마다 다른가 (정본이 정한 것)
    ///
    /// | 앵커 | 화면 | 왜 |
    /// |---|---|---|
    /// | [`Bottom`](Anchor::Bottom) | `:` 프롬프트 · 팔레트 · 작성창 | **치던 흐름의 연장**이다. 손과 눈이 방금 `:` 를 친 화면 아래에 있는데 판이 가운데나 위에 뜨면 시선이 한 번 튄다 |
    /// | [`Top`](Anchor::Top) | 읽는 판(훅·셸 결과·키 도움말) | 긴 글이라 **위에서 시작해야** 첫 줄이 늘 같은 자리다(정본 `InfoScreen`) |
    /// | [`Middle`](Anchor::Middle) | 나머지 — **고르러 여는** 판, 그리고 **짧은 읽는 판**(버전·재시작 점검) | 목록이 짧으면 판도 작고, 가운데가 눈의 기본 자리다 |
    ///
    /// # 읽는 판인데 가운데인 예외 둘 — 버전·재시작 점검(§10-21ⓐ3·ⓓ3)
    ///
    /// 위 표의 "긴 글이라 위에서 시작"은 **긴 글일 때만** 근거다. 이 둘은 길이가 정해져
    /// 있어(다섯 줄·열 줄 남짓) 위에 붙이면 화면 대부분이 빈 채로 남는다. 그래서
    /// **정본이 이 둘을 예외로 둔다** — `InfoScreen(..., center=True)`(`clientconn.py`
    /// 의 `_show_version_popup`·`_show_restart_check_popup`). 우리가 위에 세운 것은 그
    /// 예외를 안 옮긴 것이었다.
    ///
    /// 정본의 이 예외는 CSS 가 아니라 **호출 인자**라, 클래스 CSS 만 읽던 픽스처에는
    /// 안 잡혔다 — 그래서 잰 적이 없었다(`gen_screen_anchor_fixture.py` 의 `overrides`
    /// 가 이제 그 인자까지 뽑는다).
    ///
    /// # 왜 core 에 두나
    ///
    /// 뷰가 각자 정하면 **같은 화면이 클라마다 다른 데 뜬다** — 실제로 그랬다(2026-08-01
    /// 사용자 지시: "자잘한 레이아웃은 의도를 가지고 튜닝되어 있다"). 정본 값과의 대조는
    /// `screen_anchor_conformance.rs` 가 픽스처로 잰다.
    pub fn anchor(self) -> Anchor {
        match self {
            // 치던 흐름의 연장 — 정본 `align: center bottom`.
            Screen::Prompt | Screen::Commands => Anchor::Bottom,
            // 작성창만 그 위에서 **코드가 자리를 다시 잡는다**(위 `AtPaneCursor` 머리말 ·
            // 픽스처의 `code_placed` 가 정본에서 그 사실을 실측으로 뽑는다).
            Screen::Compose => Anchor::AtPaneCursor,
            Screen::Menu => Anchor::Top,
            // 읽는 판 — 정본은 전부 범용 `InfoScreen`(`align: center top`)으로 띄운다.
            // 우리는 화면 종류가 제목·키 안내를 들고 있어 갈래를 나눴을 뿐, 자리는 같다.
            Screen::Keys
            | Screen::Hooks
            | Screen::ShellOutput
            // 네이티브 전용(정본에 짝이 없다) — 플랜 전문·거부 사유도 **읽는 판**이라
            // 같은 관습을 따른다.
            // 런타임 계측도 **읽는 판**이고, 정본이 범용 `InfoScreen` 으로 띄우므로
            // 자리도 그 클래스 기본(`align: center top`)이다 — 앵커 픽스처가 그것을
            // 정본에서 뽑아 대조한다(pytmux-457).
            | Screen::DebugStats
            // 요약도 **읽는 판**이다 — 정본은 범용 `InfoScreen`(위 자리)에 띄운다(pytmux-538).
            | Screen::Summary => Anchor::Top,
            // 읽는 판인데 **짧아서** 가운데인 예외 — 정본도 이 둘만 `center=True` 다
            // (위 「예외」 · §10-21ⓐ3·ⓓ3). 재시작 점검은 그 위에 **고르는 판**이기도
            // 하다(단추가 있다) — 가운데가 두 번 맞는 자리다.
            Screen::Version | Screen::RestartCheck => Anchor::Middle,
            // 고르러 여는 판.
            Screen::Tabs
            | Screen::Tree
            | Screen::Buffers
            | Screen::Confirm
            | Screen::MergeRemote
            | Screen::Layouts
            | Screen::SavedLayouts
            | Screen::Notices
            | Screen::Plugins
            | Screen::Options
            | Screen::InfoTabs
            // 플러그인이 준 판도 **고르러 여는 판**이다(목록이든 글이든 그 흐름의 안이다).
            | Screen::PluginView
            | Screen::Settings
            // 검색 결과도 **고르러 여는 판**이다(목록 → Enter 로 그 자리로).
            | Screen::SearchResults
            // 커서 판도 **고르는 판**이다 — 설정 화면과 같은 손이니 같은 자리다.
            // ⚠ 정본에 짝이 없어 앵커 픽스처가 대조할 것이 없다(`canon_class` 가
            //   `None` 이라 적합성 테스트가 이 줄을 건너뛴다) — 그래서 근거는
            //   「같은 손을 가진 판과 같은 자리」 하나뿐이고, 그것을 여기 적는다.
            | Screen::Cursor => Anchor::Middle,
        }
    }

    /// 이 판이 화면 세로의 **몇 분의 몇**을 쓰나(§10-21 ⓗ·ⓢ·ⓥ·ⓐ2·ⓚ2).
    ///
    /// # 왜 이 값이 생겼나 — 제보 다섯이 한 이야기였다
    ///
    /// | 제보 | 증상 |
    /// |---|---|
    /// | ⓗ | 팔레트가 상하 전체를 쓴다 · 분류를 옮기면 높이가 변한다 |
    /// | ⓢ | 설정 판도 화면 전체 높이를 쓴다 |
    /// | ⓥ | 알림 이력을 굴리면 **판 크기가 변한다** |
    /// | ⓐ2⑴ | 상태 판이 고른 탭에 따라 커졌다 작아졌다 |
    /// | ⓚ2 | `p4changes` 판이 화면을 통째로 가린다 |
    ///
    /// 다섯 다 뿌리가 하나다: **판의 기하를 내용이 정한다**. 그래서 개별 처방이 아니라
    /// 규칙 하나를 둔다 — 높이는 여기가 정하고, 모자란 줄은 빈 자리로 두고, 넘치면
    /// 안에서 스크롤한다.
    ///
    /// # 왜 판마다 다른가
    ///
    /// ⓗ 는 팔레트를 **절반**이라고 못박았고, ⓢ 는 설정에 대해 "전체는 아니다"까지만
    /// 왔다. 그래서 공통 상한을 낮추되(2/3) 팔레트만 그 말대로 절반이다 — 기록이
    /// *"공통 상한을 낮추되 판별로 덮어쓸 수 있는 모양이 안전하다"* 고 적은 그대로다.
    pub fn height_ratio(self) -> (usize, usize) {
        match self {
            // 제보가 "높이는 화면의 절반"이라고 못박았다.
            Screen::Commands => (1, 2),
            _ => (2, 3),
        }
    }

    /// 프롬프트에서 **후보 목록이 입력 줄 위에** 오는가(정본 `#pcand` → `#prow` 차례).
    ///
    /// 정본이 이 차례를 컨테이너 흐름으로 못박은 이유: 둘 다 바닥 고정이라 적층 순서가
    /// Textual 버전에 따라 뒤집혔고, 그러면 **모바일에서 후보가 키보드에 가렸다**
    /// (사용자 요청). 자리(바닥)만 맞추고 차례가 뒤집히면 같은 자리에 다른 화면이 선다.
    ///
    /// 값이 상수인데 함수인 이유: 뷰 둘이 **같은 곳을 보게** 하려는 것이다. 각자 상수를
    /// 적으면 한쪽만 뒤집혀도 아무 소리가 안 난다.
    pub fn candidates_above_input(self) -> bool {
        true
    }

    /// 이 판이 **뒤를 가라앉히나**(딤 스크림) — pytmux-370.
    ///
    /// # 왜 core 가 드나
    ///
    /// 자리표(`anchor`)와 **같은 결**이다: 화면마다 다르고, 뷰가 각자 정하면 같은 화면이
    /// 클라마다 다르게 보인다. 종전 GUI 는 `screens.top()` 이 무엇이든 창 전체를 덮었다 —
    /// 화면별 갈래가 아예 없었다.
    ///
    /// # 작성창만 `false` 인 이유
    ///
    /// 정본은 작성창에서 아무것도 어둡게 하지 않는다. **위에 보이는 것을 보면서 쓰는
    /// 자리**이기 때문이다 — 뒤 글이 안 읽히면 그 화면의 값이 절반 사라진다.
    /// 제보(2026-08-23)가 첨부 다섯 장으로 그 차이를 보였다.
    ///
    /// ⚠ 나머지는 종전대로 `true` 다. 제보는 작성창 하나를 말했고, 딤을 모든 판에서
    /// 걷을지는 **이 이슈 밖**이다 — 자료로 두었으니 한 번에 한 화면씩 옮길 수 있다.
    pub fn dims_behind(self) -> bool {
        !matches!(self, Screen::Compose)
    }

    /// 정본에서 이 화면에 대응하는 **클래스 이름**. 네이티브 전용이면 `None`.
    ///
    /// 앵커 적합성 테스트가 이것으로 픽스처를 찾는다. 여럿이 한 정본 화면에 대응하는
    /// 것은 정상이다(읽는 판 다섯이 전부 `InfoScreen` 이다) — 정본은 범용 한 장에
    /// 제목만 갈아 끼우고, 우리는 화면 종류가 제목·키 안내를 들고 있다.
    /// 정본에서 이 판을 띄우는 **호출의 이름** — 클래스 CSS 를 덮어쓰는 인자가 있는
    /// 자리에만 있다(§10-21ⓐ3).
    ///
    /// 정본의 범용 `InfoScreen` 은 CSS 로 `align: center top` 인데, **호출이
    /// `center=True` 로 그것을 뒤집는 자리**가 있다. 클래스 CSS 만 읽던 픽스처는 그
    /// 예외를 통째로 못 봤고, 그래서 우리 버전 판이 정본과 다른 자리에 서는 것을 아무도
    /// 안 쟀다. 이름은 그 호출의 `title=` 인자다 — 정본에서 그 판을 가리키는 유일한 이름이다.
    pub fn canon_variant(self) -> Option<&'static str> {
        match self {
            Screen::Version => Some("version"),
            // 정본은 이 판의 제목을 카탈로그 키로 짓는다 — 그 키가 곧 이름이다.
            Screen::RestartCheck => Some("restartcheck.title"),
            _ => None,
        }
    }

    pub fn canon_class(self) -> Option<&'static str> {
        Some(match self {
            Screen::Keys
            | Screen::Hooks
            | Screen::Version
            | Screen::ShellOutput
            | Screen::RestartCheck
            // 정본은 이 표도 범용 `InfoScreen` 에 띄운다
            // (`clientcmd.py` → `InfoScreen(clientdiag.render(...), title="debug-stats")`).
            | Screen::DebugStats => "InfoScreen",
            // 정본은 이 판도 범용 `InfoScreen` 에 띄운다(pytmux-538 · `blocks` 플러그인
            // `summary` → `InfoScreen(summary_lines(...))`). 종전엔 «정본에 짝이 없다»였다.
            Screen::Summary => "InfoScreen",
            // 정본에 짝이 없다 — 정본의 커서는 **호스트 단말의 하드웨어 커서**라
            // 모양·색·깜빡임을 저쪽이 가질 수가 없다(`pytmux-161` · 갈림 대장
            // `proto/tests/common/divergence.rs` 의 설정 축이 같은 근거를 커서 설정들에 대해
            // 적는다). 판이 있을 리도 없다.
            Screen::Cursor => return None,
            Screen::Tabs => "TabSwitcherScreen",
            Screen::Tree => "ChooseTreeScreen",
            Screen::Buffers => "ChooseBufferScreen",
            Screen::Prompt => "PromptScreen",
            Screen::Confirm => "ConfirmScreen",
            Screen::Commands => "CommandListScreen",
            Screen::MergeRemote => "MergeRemoteTabScreen",
            // ⚠ 프리셋(`select-layout`)의 정본 짝은 `ChooseLayoutScreen` 이 **아니다** —
            //   정본은 `CommandOptionsScreen("select-layout", …)` 으로 고른다(client.py
            //   `layout_preset` 갈래). 종전 이 줄은 저장 슬롯 판의 클래스를 적고 있었다
            //   (pytmux-623 에서 진짜 짝 `SavedLayouts` 가 생기며 바로잡았다).
            Screen::Layouts => "CommandOptionsScreen",
            Screen::SavedLayouts => "ChooseLayoutScreen",
            Screen::Notices => "NoticeHistoryScreen",
            Screen::Menu => "MenuScreen",
            Screen::Plugins => "PluginManagerScreen",
            // 정본의 짝은 그 플러그인의 Textual 화면이라 이름이 하나로 안 정해진다.
            Screen::PluginView => return None,
            Screen::Options => "CommandOptionsScreen",
            Screen::InfoTabs => "InfoTabsScreen",
            Screen::Compose => "ComposePromptScreen",
            Screen::Settings => "SettingsScreen",
            Screen::SearchResults => "SearchResultsScreen",
        })
    }

    /// 머리줄에 붙는 **키 안내**. 화면 종류마다 키가 다르므로 여기서 갈라 준다.
    ///
    /// 뷰가 각자 적으면 한쪽 안내만 낡는다 — 그리고 안내가 틀리면 도움말이 없느니만
    /// 못하다(2026-07-29: 목록 화면에 "아무 키나 닫기"라고 적혀 있었는데 실제로는
    /// `Enter` 가 확정이었다).
    pub fn hint(self) -> &'static str {
        crate::i18n::t(match self {
            Screen::Keys => "(아무 키나 닫기 · ↑↓ 스크롤)",
            // ★ 판의 제목·꼬리줄은 **정본 글 그대로**다(pytmux-648 · 사람 결정 2026-11-13 — 정본에 그
            //   판의 글이 있으면 그 글). 괄호만 우리 꼬리줄 문법이다. 재는 자 =
            //   `proto/tests/screen_content_conformance.rs`(`titles_and_hints_match_the_canon_in_both_locales`).
            Screen::Tabs => "(Tab 다음 · Shift+Tab 이전 · Enter 전환 · Esc 취소)",
            Screen::Tree => "(↑↓ 고르기 · Enter 이동 · Esc 취소)",
            Screen::Buffers => "(↑↓ 고르기 · Enter 붙여넣기 · Esc 취소)",
            Screen::Prompt => "(Enter 확정 · Esc 취소)",
            // 정본과 같은 안내다(`↔ 이동 · Enter 확정 · y/n · Esc 취소`). Enter 가
            // **고른 버튼**을 누르는 것이라, 안내도 "Enter 예"라고 적으면 안 된다.
            Screen::Confirm => "(←→ 이동 · Enter 확정 · y/n · Esc 취소)",
            Screen::Commands => {
                "(타이핑 검색 · ←→/클릭 탭 · ↑↓ 명령 · Home/End 처음·끝 · Enter 선택 · Esc 닫기)"
            }
            Screen::Settings => {
                "(↑↓ 이동 · ←→ 값 변경 · Tab/클릭 카테고리 · Enter 입력/열기 · Esc 닫기)"
            }
            // 설정 화면과 같은 손인데 **분류가 없어** `Tab` 칸만 뺀다 — 안내에 적힌
            // 키가 안 먹으면 도움말이 없느니만 못하다(이 함수 머리말).
            Screen::Cursor => "(↑↓ 고르기 · ←→ 값 · Enter 바꾸기 · Esc 닫기)",
            // 정본 `InfoScreen` 의 손 그대로(아무 키나 닫고 넷이 굴린다).
            Screen::DebugStats => "(아무 키나 닫기 · ↑↓ 스크롤)",
            // Space 도 받는 것은 파이썬 클라와 같다 — 체크박스 목록의 손버릇이다.
            Screen::Plugins => "(Space/Enter 토글 · Esc 닫기 · 서버 기여 플러그인은 재시작에 완전 반영)",
            // 안내도 스펙이 준다(플러그인이 자기 키를 안다) — 이건 폴백이다.
            Screen::PluginView => "(↑↓ 이동 · Enter 실행 · Esc 닫기)",
            // 막대로 열릴 때의 키다. ↑ 는 목록을 펼친 뒤에만 행을 옮긴다.
            Screen::Menu => "(←→ 메뉴 이동 · ↓/Enter 목록 열기 · Esc/F10 닫기)",
            // 알림 이력은 `Esc` 만 닫고(pytmux-273 ②) 커서·`Enter` 펼치기·`c` 복사가 있다
            // (pytmux-539). 종전 꼬리줄 「아무 키나 닫기」는 273 뒤로 거짓말이었다 — 후 화면
            // (539 첨부)이 그 줄을 보여 줬다.
            Screen::Notices => "(↑↓ PgUp/PgDn Home/End 이동 · ⏎ 전문 · c 복사 · Esc 닫기)",
            Screen::Hooks => "(아무 키나 닫기 · ↑↓ 스크롤)",
            Screen::Layouts => "(↑↓ 고르기 · Enter 적용 · Esc 취소)",
            Screen::SavedLayouts => "(↑↓ 고르기 · Enter 불러오기 · Esc 취소)",
            // 「↑↓ 줄」 은 뺐다(pytmux-655 — 꼬리줄의 진실 자가 잡았다): 인자 폼은 전부 **한 줄**
            // 이라(`options::COMMAND_OPTIONS`) ↑↓ 가 할 일이 없다. 정본 제목과 같은 키만 말한다.
            Screen::Options => "(←→ 값 · Enter 실행 · Esc 취소)",
            Screen::Version => "(아무 키나 닫기)",
            Screen::RestartCheck => "(아무 키나 닫기 · ↑↓ 스크롤)",
            Screen::ShellOutput => "(아무 키나 닫기 · ↑↓ 스크롤)",
            Screen::MergeRemote => "(↑↓ 고르기 · h/v 방향 · Enter 합치기 · Esc 취소)",
            // 파이썬 `compose.hint`·`compose.hint_esc` 와 같은 문구다. `Esc` 를 누른
            // 뒤에는 **안내가 바뀌어야** 한다 — 종전 파이썬이 문구만 바꾸고 색을 안
            // 바꿨을 때 "esc 를 눌러도 모드 전환을 알 수 없다"는 보고가 왔다.
            Screen::Compose => {
                "(Enter 전송 · Shift+Enter 줄바꿈 · Esc 메뉴 · Shift+방향키/Ctrl+A 선택)"
            }
            // 정본 `screen.infotabs_sub` 와 **같은 말**이다(pytmux-373 ⑵) — 종전의
            // `↑↓ 스크롤` 은 우리 판이 실제로 하던 일이었지만 정본과 갈린 자리였고,
            // 이제 둘 다 «항목» 이다. 괄호는 이 판들의 우리 쪽 문법이다.
            Screen::InfoTabs => "(←→ 탭·닫기[x] · ↑↓ 항목 · Enter/Esc 닫기)",
            Screen::Summary => "(아무 키나 닫기 · ↑↓ 스크롤)",
            // 진짜 안내(상한·누락 상류)는 회신이 준다 — 이건 회신 오기 전의 폴백.
            Screen::SearchResults => "(↑↓ 이동 · Enter 그 자리로 · Esc 닫기)",
        })
    }

    /// `Esc` 메뉴 모드일 때의 안내(파이썬 `compose.hint_esc`).
    ///
    /// ⚠ 아래 셋은 const 라 여기서 [`crate::i18n::t`] 를 못 부른다 — **그리는 쪽이
    /// `t(...)` 로 감싼다**(번역은 `i18n/en_core.rs` 에 있다).
    pub const COMPOSE_HINT_ESC: &'static str =
        "ESC 메뉴 — : 명령 · Esc 취소 · 그 외 키 편집 복귀";

    /// `Esc` 메뉴 모드 배지(파이썬 `compose.esc_badge`).
    pub const COMPOSE_ESC_BADGE: &'static str = "ESC 모드";

    /// 빈 채로 보내려 했을 때의 알림(파이썬 `compose.empty`).
    pub const COMPOSE_EMPTY: &'static str = "(빈 내용 — 투입할 것이 없습니다)";
}

/// 키 하나를 화면이 어떻게 처리했나.
///
/// `Copy` 가 아닌 이유: 대답([`ScreenKey::Answered`])이 문자열을 들고 온다.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ScreenKey {
    /// 화면이 먹었다(스크롤 등). 패널로 보내지 않는다.
    Consumed,
    /// 이 키로 화면이 닫혔다. 역시 패널로 보내지 않는다 — **닫는 키가 패널에도 가면**
    /// 화면을 닫으려던 `q` 가 셸에 찍힌다.
    Closed,
    /// 물었던 것에 **대답이 나왔다**(그리고 화면은 닫혔다).
    ///
    /// 확인 화면의 대답은 `"y"` 하나뿐이다 — '아니오'는 [`ScreenKey::Closed`] 로 온다
    /// (아무 일도 안 일어나는 것이 곧 아니오다).
    Answered(Prompt, String),
    /// 목록에서 **고른** 것이 있다(그리고 화면은 닫혔다). 값은 목록 안 위치다.
    ///
    /// 무엇을 고른 것인지(탭 index·버퍼 번호…)는 **뷰가 안다** — core 는 목록의 내용을
    /// 모른다. 이 경계 덕에 목록형 화면이 늘어도 core 는 그대로다.
    Chosen(usize),
    /// 작성창에서 다 썼다 — 이 글을 패널에 넣는다(그리고 화면은 닫혔다).
    ///
    /// [`ScreenKey::Answered`] 와 갈라 둔 이유: 저쪽은 **한 줄**이고 무엇을 물었는지를
    /// 같이 든다. 이건 여러 줄이고 물음이 없다 — 패널에 그대로 들어갈 본문이다.
    Injected(String),
    /// 작성창에서 복사·잘라내기를 했다 — 이 글을 클립보드에 넣는다(화면은 그대로 · pytmux-711).
    CopyText(String),
    /// 작성창에서 붙여넣기를 했다 — OS 클립보드를 읽어 작성창에 넣는다(화면은 그대로).
    PasteClipboard,
    /// 트리에서 `d`/`x` 로 **그 줄을 닫겠다**고 했다(화면은 닫혔다 — 파이썬
    /// `ChooseTreeScreen.on_key` 와 같은 손). 값은 목록 안 위치 — 그 줄이 탭인지
    /// 패널인지는 뷰가 안다([`ScreenKey::Chosen`] 과 같은 경계). 뷰는 파이썬처럼
    /// **먼저 그 자리로 옮기고** 확인 화면을 세운다(확인 없는 닫기는 없다).
    TreeKill(usize),
    /// 골랐고 **화면은 그대로 있다**(설정 화면).
    ///
    /// [`ScreenKey::Chosen`] 과 나눠 둔 이유: 뷰가 이 둘을 같게 다루면 설정을 하나 바꿀
    /// 때마다 화면이 닫힌다. 값이 바뀐 것을 같은 화면에서 보는 것이 설정 화면의 요점이다.
    Applied(usize),
    /// 설정 화면에서 그 줄의 값을 **방향과 함께** 바꿨다(`←`/`→`).
    ///
    /// [`ScreenKey::Applied`] 와 갈라 둔 이유: 저쪽은 "골랐다"(Enter)라 방향이 없다.
    /// 한 값에 방향을 얹으면 목록형 화면들이 쓰는 `Applied` 의 뜻이 흐려진다.
    AppliedDir(usize, bool),
    /// 플러그인 판의 띠에서 **이웃 탭으로**(`true` = 다음 · `false` = 앞) — 판은 그대로
    /// 있고 어느 탭이 이웃인지는 **뷰가 안다**(띠는 스펙에 있다 · pytmux-516).
    ///
    /// [`ScreenKey::Chosen`] 과 갈라 둔 이유: 저쪽은 줄 번호이고 판을 닫는다. 이건
    /// 줄이 아니라 **방향**이고 판이 안 닫힌다 — 다음 판이 같은 자리에 선다.
    TabCycle(bool),
    /// **그 줄의 글을 복사하라** — 판은 그대로(알림 이력의 `c` · pytmux-539 · 정본
    /// `NoticeHistoryScreen.on_key` 의 `c`). 무엇이 그 줄인지는 뷰가 안다(알림 목록은
    /// 상태에 있다).
    CopyRow(usize),
    /// 타이핑 찾기가 **이 판 안에서 못 찾았다** — 이 질의를 서버에 물어라(정본 ncd
    /// `request_nc_find` · pytmux-612). 판은 그대로다. 누구에게 묻는지는 뷰가 안다(스펙).
    FindMiss(String),
    /// **이 명령 줄을 그대로 돌려라** — 판은 닫혔다(팔레트의 인자 자리 후보 · pytmux-621).
    ///
    /// 정본 `PromptScreen.on_input_submitted` 의 인자 모드는 고른 줄이 아니라 **줄 글**을
    /// 돌려준다(`dismiss(f"{cmd} {후보}")` 또는 친 그대로). 그 줄이 무엇을 뜻하는지는 명령 줄
    /// 실행기(`cmdline`)가 안다 — 뷰가 그 길로 넘긴다.
    RunLine(String),
}

/// 플러그인 판의 **타이핑 찾기** 선언(pytmux-611·612) — 스펙의 `typeahead` 를 core 말로.
///
/// core 는 스펙을 모르므로 뷰가 옮겨 담아 넘긴다([`Screens::set_plugin_find`]).
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct PluginFind {
    /// 찾기로 안 먹는 글자(그 글자는 삼킨다 — 정본 mdir `_RESERVED_CHARS`).
    pub reserved: String,
    /// `Esc` 가 찾기를 먼저 지우나(정본 mdir) — 아니면 늘 닫는다(정본 ncd).
    pub esc_clears: bool,
    /// 이 판 안에서 못 찾았을 때 서버에 묻는 최소 글자 수. `0` 이면 안 묻는다.
    pub ask_min: usize,
}

/// 타이핑 찾기의 **뛰기** — 정본 `_MdirView._jump`·`_NcdView._jump` 와 같은 규칙.
///
/// 지금 줄(`start`)부터 감아 돌며 **접두 일치를 먼저**, 없으면 **포함 일치**를 찾는다
/// (대소문자 무시). 빈 이름의 줄은 건너뛴다(mdir 의 `..`·드라이브). 못 찾으면 `None`.
///
/// ⛔ 규칙은 정본 순수 함수(`pytmuxlib/typeahead.py:find_jump`)가 쥐고, 같은 사례를
///    `proto/tests/typeahead_conformance.rs` 가 맞댄다 — 여기만 고치면 그 자가 운다.
pub fn typeahead_jump(names: &[String], start: usize, query: &str) -> Option<usize> {
    let n = names.len();
    if query.is_empty() || n == 0 {
        return None;
    }
    let q = query.to_lowercase();
    let start = start.min(n - 1);
    for prefix in [true, false] {
        for off in 0..n {
            let i = (start + off) % n;
            if names[i].is_empty() {
                continue;
            }
            let name = names[i].to_lowercase();
            if (prefix && name.starts_with(&q)) || (!prefix && name.contains(&q)) {
                return Some(i);
            }
        }
    }
    None
}

/// 플러그인 관리 판의 **이름 검색** — 정본 `PluginManagerScreen._matches` 와 같은 규칙
/// (pytmux-591). `items` 는 `(이름, 설명)` 이고 돌려주는 것은 걸린 줄의 **원래 번호**다.
///
/// - 검색어는 앞뒤 공백을 떼고 소문자로 본다. 비면 전부.
/// - 한글이 섞였으면 QWERTY 로 되돌려 이름과 맞댄다(IME 를 켠 채 친 `ㅔ4` = `p4`).
/// - 이름은 구분자(공백·`_`·`-`)를 무시하고 부분 일치, **또는** 설명이 (원래 검색어를)
///   부분 일치로 품으면 걸린다.
///
/// 정본과의 대조는 `proto/tests/plugin_filter_conformance.rs`(정본 `_matches` 를 직접 부른 픽스처).
pub fn plugin_filter(items: &[(&str, &str)], query: &str) -> Vec<usize> {
    let q = query.trim().to_lowercase();
    if q.is_empty() {
        return (0..items.len()).collect();
    }
    let has_hangul = q.chars().any(|c| {
        let o = c as u32;
        (0x1100..=0x11FF).contains(&o) || (0x3130..=0x318F).contains(&o) || (0xAC00..=0xD7A3).contains(&o)
    });
    let qn = if has_hangul { hangul_to_qwerty(&q).to_lowercase() } else { q.clone() };
    let sep = |s: &str| s.replace([' ', '_'], "-");
    let qs = sep(&qn);
    items
        .iter()
        .enumerate()
        .filter(|(_, (name, desc))| {
            sep(&name.to_lowercase()).contains(&qs) || desc.to_lowercase().contains(&q)
        })
        .map(|(i, _)| i)
        .collect()
}

/// 무엇을 묻고 있나. **대답을 어디에 쓸지**가 이 값에 달렸다.
///
/// core 는 대답을 명령으로 옮기지 않는다(서버 어휘를 모른다) — 뷰가 이 값을 보고 옮긴다.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Prompt {
    /// 지금 탭의 새 이름(`prefix ,`).
    RenameTab,
    /// 지금 탭을 옮길 자리(`prefix .`).
    MoveTab,
    /// 지금 패널을 닫을까(`prefix x`).
    KillPane,
    /// 지금 탭을 닫을까(`prefix &`).
    KillTab,
    /// 활성 패널의 새 제목(`prefix T`).
    RenamePane,
    /// 지금 탭과 맞바꿀 자리(`swap-tab`).
    SwapTab,
    /// **플러그인이 물은 것**(설계 Tier C · P5 — `prompt`·`confirm` 스펙).
    ///
    /// 왜 전용 화면을 안 만드나: 물음·확인은 이 클라가 이미 잘하는 일이다(입력 이력·
    /// 버튼 두 개·기본이 '아니오'). 플러그인이 물었다고 그 화면을 한 벌 더 만들면
    /// **되돌릴 수 없는 것 앞의 규칙**이 두 곳에 생긴다.
    PluginAsk,
    /// 패널 출력을 흘릴 명령(`pipe-pane`). **빈 대답은 끄기**다.
    PipePane,
    /// 합칠 패널이 있는 탭 번호(`join-pane`).
    JoinPane,
    /// 상태줄에 띄울 한 줄(`display-message`).
    DisplayMessage,
    /// 새 탭·분할이 시작할 자리(설정 `default-path`).
    DefaultPath,
    /// `esc c` 가 새 탭에서 실행할 명령(설정 `claude-command`). **빈 대답도 값이다** —
    /// 그때는 그냥 셸 탭이 열린다(`default-path` 와 달리 되돌리기가 아니다).
    ClaudeCommand,
    /// 상태줄 왼쪽/오른쪽 **형식 문자열**(`#S`·`%H:%M` — `proto::status`).
    StatusLeft,
    StatusRight,
    /// 상태줄 색 이름. 빈 값이면 테마 그대로다.
    StatusBg,
    StatusFg,
    /// 커서 색 이름(`pytmux/pytmux-161`). 상태줄 색과 **같은 표기**이고, 빈 값이면
    /// 테마 그대로다.
    CursorColor,
    /// 고정폭 글꼴 이름(pytmux-408) — 빈 값이면 자동.
    FontFamily,
    /// 한글·CJK 글꼴 이름(설정 `font-family-cjk`) — 빈 값이면 자동.
    FontFamilyCjk,
    /// `set <옵션> <값>` 한 줄.
    SetOption,
    /// `<이벤트> <명령>` 또는 `-u <이벤트>` — 이벤트 훅 걸기(`set-hook`).
    SetHook,
    /// 패널에 주입할 키들(`send-keys`).
    SendKeys,
    /// 팝업에서 띄울 명령(`display-popup`). 비우면 셸이다.
    DisplayPopup,
    /// 돌릴 셸 명령(`run-shell`).
    RunShell,
    /// `<조건> <명령>` — 조건이 성공하면 그 명령(`if-shell`).
    IfShell,
    /// `[-n] <키> <명령>` — 키에 명령 걸기.
    BindKey,
    /// 풀 키(`[-n] <키>`).
    UnbindKey,
    /// 저장할 배치 이름(`layout-save`).
    SaveTabLayout,
    /// 불러올 배치 이름 — 현재 탭을 덮어쓴다(`layout-load`).
    LoadTabLayout,
    /// 불러올 배치 이름 — **새 탭에** 연다(`layout-load-new`).
    LoadTabLayoutNew,
    /// 새 prefix 키(설정 화면). 대답은 tmux 표기(`C-a`)다.
    SetPrefix,
    /// 서버를 끝낼까(`kill-server`). **이 저장소에서 가장 비싼 확인**이다 — 이 하나가
    /// 다른 사람이 쓰고 있는 탭까지 통째로 내린다.
    KillServer,
    /// 서버를 재시작할까(`restart-server`). 셸은 살지만 화면이 끊겼다 돌아온다.
    RestartServer,
    /// 서버와 이 클라를 함께 재시작할까(`restart-all`).
    RestartAll,
    /// 어느 상자에 붙을까(`remote-attach`).
    RemoteAttach,
    /// 어느 상자에 새 셸을 띄울까(`remote-new-tab`).
    RemoteNewTab,
    /// 어느 원격을 뗄까(`remote-detach` — 비우면 전부).
    RemoteDetach,
    /// 스크롤백에서 찾을 글(`search` — 스크롤 모드 `/`). 위(과거) 방향부터 찾는다.
    SearchScrollback,
    /// 모든 로컬+원격 탭·패널에서 찾을 글(`search_all` — `esc f`·메뉴 · pytmux-27).
    SearchAll,
    /// **마지막 로컬 탭**을 닫는다 — 이걸 닫으면 서버가 통째로 끝난다.
    KillTabLast,
    /// 마지막 로컬 탭인데 **원격 탭도 열려 있다** — 그 보기까지 끊긴다.
    KillTabLastRemote,
    /// **고정 탭**을 닫는다(고정은 "상시 유지" 의도라 한 단계 더 막는다).
    KillTabPinned,
    /// 활성 탭이 **원격**(병합) 탭일 때의 「탭 닫기」 — 셸을 죽이지 않고 그 탭 하나만
    /// 뗀다(정본 `confirm_kill_tab` 의 첫 갈래 · `dialog.detach_remote_*` · pytmux-601).
    /// `{host}` 슬롯은 [`Screens::detail`] 이 채운다. 답은 뷰가 `RemoteDetach{host, index}`
    /// 로 옮긴다(호스트·자리는 확인 판을 연 순간에 잡는다 — 정본의 람다와 같다).
    DetachRemoteTab,
}

/// 탭 닫기 확인이 알아야 하는 사실들. 뷰가 채운다 — core 는 탭 목록을 모른다
/// (`chrome::ChromeCtx`·`MenuToggles` 와 같은 갈래).
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct TabFacts {
    /// **로컬** 탭 수. 원격(페더레이션) 탭은 세지 않는다 — 마지막 로컬 탭을 닫으면
    /// 서버 세션이 비어 앱이 통째로 끝나는데, 전체 수로 세면 원격 탭이 함께 열려 있을 때
    /// 그 경고가 빠진다(정본이 실제로 그 결함을 고쳤다).
    pub local: usize,
    pub has_remote: bool,
    pub active_pinned: bool,
    /// 활성 탭이 원격(병합) 탭이고 그 호스트를 안다(정본 `_active_remote_host()` 가 None 이 아님).
    pub active_remote: bool,
}

impl Prompt {
    /// 물음 **전수** — [`Screen::all`] 과 같은 장치다(pytmux-655). 아래 `match` 에 와일드카드가
    /// 없으므로 변형을 더하면 여기가 안 컴파일된다(그때 배열에도 더하게 된다). 「모든 물음이
    /// 영어로 나온다」 같은 자가 손 목록 대신 이것을 쓴다 — 손 목록은 새 물음을 조용히 빠뜨린다.
    pub fn all() -> &'static [Prompt] {
        const fn exhaustive(p: Prompt) -> usize {
            match p {
                Prompt::RenameTab => 0,
                Prompt::MoveTab => 1,
                Prompt::KillPane => 2,
                Prompt::KillTab => 3,
                Prompt::RenamePane => 4,
                Prompt::SwapTab => 5,
                Prompt::PluginAsk => 6,
                Prompt::PipePane => 7,
                Prompt::JoinPane => 8,
                Prompt::DisplayMessage => 9,
                Prompt::DefaultPath => 10,
                Prompt::ClaudeCommand => 11,
                Prompt::StatusLeft => 12,
                Prompt::StatusRight => 13,
                Prompt::StatusBg => 14,
                Prompt::StatusFg => 15,
                Prompt::CursorColor => 16,
                Prompt::FontFamily => 17,
                Prompt::SetOption => 18,
                Prompt::SetHook => 19,
                Prompt::SendKeys => 20,
                Prompt::DisplayPopup => 21,
                Prompt::RunShell => 22,
                Prompt::IfShell => 23,
                Prompt::BindKey => 24,
                Prompt::UnbindKey => 25,
                Prompt::SaveTabLayout => 26,
                Prompt::LoadTabLayout => 27,
                Prompt::LoadTabLayoutNew => 28,
                Prompt::SetPrefix => 29,
                Prompt::KillServer => 30,
                Prompt::RestartServer => 31,
                Prompt::RestartAll => 32,
                Prompt::RemoteAttach => 33,
                Prompt::RemoteNewTab => 34,
                Prompt::RemoteDetach => 35,
                Prompt::SearchScrollback => 36,
                Prompt::SearchAll => 37,
                Prompt::KillTabLast => 38,
                Prompt::KillTabLastRemote => 39,
                Prompt::KillTabPinned => 40,
                Prompt::DetachRemoteTab => 41,
                Prompt::FontFamilyCjk => 42,
            }
        }
        const ALL: &[Prompt] = &[
            Prompt::RenameTab,
            Prompt::MoveTab,
            Prompt::KillPane,
            Prompt::KillTab,
            Prompt::RenamePane,
            Prompt::SwapTab,
            Prompt::PluginAsk,
            Prompt::PipePane,
            Prompt::JoinPane,
            Prompt::DisplayMessage,
            Prompt::DefaultPath,
            Prompt::ClaudeCommand,
            Prompt::StatusLeft,
            Prompt::StatusRight,
            Prompt::StatusBg,
            Prompt::StatusFg,
            Prompt::CursorColor,
            Prompt::FontFamily,
            Prompt::SetOption,
            Prompt::SetHook,
            Prompt::SendKeys,
            Prompt::DisplayPopup,
            Prompt::RunShell,
            Prompt::IfShell,
            Prompt::BindKey,
            Prompt::UnbindKey,
            Prompt::SaveTabLayout,
            Prompt::LoadTabLayout,
            Prompt::LoadTabLayoutNew,
            Prompt::SetPrefix,
            Prompt::KillServer,
            Prompt::RestartServer,
            Prompt::RestartAll,
            Prompt::RemoteAttach,
            Prompt::RemoteNewTab,
            Prompt::RemoteDetach,
            Prompt::SearchScrollback,
            Prompt::SearchAll,
            Prompt::KillTabLast,
            Prompt::KillTabLastRemote,
            Prompt::KillTabPinned,
            Prompt::DetachRemoteTab,
            Prompt::FontFamilyCjk,
        ];
        assert!(
            ALL.iter().enumerate().all(|(i, p)| exhaustive(*p) == i),
            "Prompt::all() 의 차례가 어긋났다 — 전수 목록이 아니다"
        );
        ALL
    }
    /// 지금 상황에 맞는 「탭 닫기」 물음(정본 `client.py` 의 네 갈래와 같은 판정).
    ///
    /// 판정을 core 에 두는 이유는 늘 같다 — 두 뷰가 각자 갈래를 세면 한쪽 클라만
    /// 경고를 빠뜨린다. 그리고 **빠뜨리는 쪽이 하필 되돌릴 수 없는 자리**다.
    pub fn kill_tab(facts: &TabFacts) -> Prompt {
        // ★ 정본은 이 갈래를 **네 갈래보다 앞에** 둔다 — 원격 탭에서 `kill_window` 를 보내면
        // 서버가 거절한다(«원격 탭에서는 사용할 수 없는 명령입니다»). 로컬 탭이 하나뿐이어도
        // 닫히는 것은 원격 탭이라 «pytmux 종료» 를 물으면 안 된다.
        if facts.active_remote {
            return Prompt::DetachRemoteTab;
        }
        match (facts.local <= 1, facts.has_remote, facts.active_pinned) {
            (true, true, _) => Prompt::KillTabLastRemote,
            (true, false, _) => Prompt::KillTabLast,
            (false, _, true) => Prompt::KillTabPinned,
            _ => Prompt::KillTab,
        }
    }

    /// 확인 판의 **제목**(정본은 마지막 탭이면 `pytmux 종료` 로 바꾼다). 없으면 화면의
    /// 기본 제목(`확인`)을 쓴다.
    ///
    /// 제목을 바꾸는 것이 장식이 아닌 이유: 판을 여는 순간 **가장 먼저 읽히는 글**이
    /// 제목이다. 거기 "pytmux 종료" 가 있으면 본문을 다 읽기 전에 손이 멈춘다.
    pub fn confirm_title(self) -> Option<&'static str> {
        Some(crate::i18n::t(match self {
            Prompt::KillTabLast | Prompt::KillTabLastRemote => "pytmux 종료",
            Prompt::KillTabPinned => "고정 탭 닫기",
            // 정본 `dialog.detach_remote_title`.
            Prompt::DetachRemoteTab => "원격 탭 분리",
            Prompt::KillTab => "탭 닫기",
            Prompt::KillPane => "패널 닫기",
            Prompt::KillServer => "서버 종료",
            Prompt::RestartAll => "재시작 확인",
            _ => return None,
        }))
    }

    /// 확인 버튼 두 낱말 `[긍정, 부정]`.
    ///
    /// 왜 동사인가: `예`/`아니오` 는 물음을 다시 읽어야 무엇에 답하는지 안다. 동사는
    /// 버튼만 보고도 무슨 일이 나는지 읽힌다 — 되돌릴 수 없는 판에서 그 차이가 크다.
    /// 정본도 같다(`ConfirmScreen` 기본 `닫기`/`취소`, 호출부가 더 센 말을 덮어쓴다).
    pub fn confirm_labels(self) -> [&'static str; 2] {
        let yes = match self {
            // 정본 `dialog.kill_server_yes` — "닫기"로는 **무엇이** 닫히는지 안 보인다.
            Prompt::KillServer => "종료",
            Prompt::RestartAll => "재시작",
            _ => "닫기",
        };
        [crate::i18n::t(yes), crate::i18n::t("취소")]
    }

    /// 이 물음이 **되돌릴 수 없는가**(정본 `confirm_popup(..., danger=…)`).
    ///
    /// 정본은 이때 고른 버튼을 `$error`(붉은색)로 칠한다. 문구가 아니라 **색**인 이유:
    /// 판을 여는 사람은 본문을 다 읽지 않는다 — 그래서 정본은 제목을 바꾸고(우리도
    /// 그렇게 했다) 그 위에 색을 한 겹 더 얹는다. 두 신호가 같은 것을 말한다.
    ///
    /// ⚠ **아무 데나 붉게 칠하면 붉은색이 값을 잃는다.** 평범한 탭 닫기·패널 닫기는
    /// 되돌릴 수 있는 축(셸 하나)이라 정본도 안 칠한다 — 그 경계를 그대로 옮긴다.
    pub fn is_dangerous(self) -> bool {
        matches!(
            self,
            // 마지막 로컬 탭 = 앱이 통째로 끝난다 · 고정 탭 = "상시 유지" 의도를 깬다.
            Prompt::KillTabLast
                | Prompt::KillTabLastRemote
                | Prompt::KillTabPinned
                // 서버와 **모든** 탭·셸이 내려간다.
                | Prompt::KillServer
                // 서버를 내렸다 올린다 — 붙어 있는 다른 클라도 함께 끊긴다.
                | Prompt::RestartAll
        )
    }

    /// 물음 안의 `{name}` 슬롯을 [`Screens::detail`] 로 채우는 물음인가.
    ///
    /// 채우는 물음은 detail 을 **따로 줄로 보이면 안 된다** — 같은 낱말이 두 번 뜬다.
    pub fn detail_fills_a_slot(self) -> bool {
        matches!(self, Prompt::KillTabPinned | Prompt::DetachRemoteTab)
    }

    /// 화면에 적을 물음. 뷰가 각자 지으면 같은 물음이 화면마다 달라 보인다.
    pub fn question(self) -> &'static str {
        crate::i18n::t(match self {
            Prompt::RenameTab => "탭 이름:",
            Prompt::MoveTab => "옮길 자리(번호):",
            Prompt::KillPane => "이 패널을 닫을까요?",
            // 정본 `dialog.kill_tab_msg` 와 같은 자리다. 아래 셋은 **상황이 다르면 다른
            // 것을 잃는다**는 것을 적는다 — 되돌릴 수 없는 화면에서 문구가 상황을 모르면
            // 사용자는 무엇이 사라지는지 모른 채 누른다.
            // ★ 아래 넷은 정본 `dialog.*_msg` 글 그대로다(pytmux-595 — 정본에 같은 뜻의 글이 있으면
            //   그 글 · 재는 자 = `proto/tests/canon_phrase_conformance.rs`).
            Prompt::KillTab => "이 탭을 닫을까요? 탭의 셸이 종료됩니다.",
            Prompt::KillTabLast => "이 탭을 닫으면 pytmux 가 종료됩니다(모든 셸 종료). 닫을까요?",
            Prompt::KillTabLastRemote => {
                "이것이 마지막 로컬 탭입니다. 닫으면 pytmux 가 종료되고(모든 셸 종료) 열려 있는 원격 탭 보기도 함께 끊깁니다. 닫을까요?"
            }
            Prompt::KillTabPinned => {
                "고정 탭 '{name}' 을(를) 닫을까요? 고정 탭은 상시 유지용입니다 — 탭의 셸이 종료됩니다."
            }
            // 정본 `dialog.detach_remote_msg` 그대로(`{host}` 는 detail 이 채운다).
            Prompt::DetachRemoteTab => {
                "원격 탭 {host} 을(를) 분리할까요? 원격 셸은 그대로 두고 이 탭만 닫힙니다."
            }
            Prompt::RenamePane => "패널 제목:",
            Prompt::SwapTab => "맞바꿀 탭 번호:",
            // 문구의 주인은 **플러그인**이다(스펙의 `text`) — 뷰가 그것으로 덮어 그린다.
            // 여기 값은 스펙이 물음을 안 줬을 때의 폴백이다.
            Prompt::PluginAsk => "플러그인의 물음:",
            // 빈 대답이 **뜻을 갖는** 자리라 물음에 적는다(원격 떼기와 같은 부류).
            Prompt::PipePane => "출력을 흘릴 명령 (비우면 끄기):",
            Prompt::JoinPane => "합칠 패널이 있는 탭 번호:",
            Prompt::DisplayMessage => "띄울 메시지:",
            Prompt::DefaultPath => "새 탭이 시작할 자리 (current · home · 절대경로):",
            Prompt::ClaudeCommand => "esc c 가 실행할 명령 (비우면 셸만):",
            // 토큰을 물음에 적는다 — 문법을 모르면 무엇을 칠지 알 수 없고, 이 자리에
            // 도움말 화면을 하나 더 세울 만큼의 문법도 아니다.
            Prompt::StatusLeft => "상태줄 왼쪽 (#S 세션 · #I 탭 · #W 이름 · #h 호스트 · %H:%M):",
            Prompt::StatusRight => "상태줄 오른쪽 (#{pane_title} · #h · %H:%M %Y-%m-%d):",
            Prompt::StatusBg => "상태줄 배경색 (예: blue · brightblack · 비우면 테마):",
            Prompt::StatusFg => "상태줄 글자색 (비우면 테마):",
            Prompt::CursorColor => "커서 색 (예: blue · brightblack · #ff8800 · 비우면 테마):",
            Prompt::FontFamily => "고정폭 글꼴 (예: Cascadia Mono · Consolas · 비우면 자동):",
            Prompt::FontFamilyCjk => {
                "한글·CJK 글꼴 (예: D2Coding · Malgun Gothic · 비우면 자동 · Tab 자동완성):"
            }
            Prompt::SetOption => "설정 (예: mouse off · prefix C-a):",
            // 물음에 **발화하는 이벤트 이름을 적는다** — 목록을 따로 열지 않고도
            // 무엇을 걸 수 있는지 보이게 하는 자리다.
            Prompt::SetHook => {
                "훅 (client-attached · after-new-window · alert-bell) <명령> · 지우기 -u <이벤트>:"
            }
            Prompt::SendKeys => "보낼 키 (예: hello Enter · C-c):",
            Prompt::DisplayPopup => "팝업에서 띄울 명령 (비우면 셸):",
            Prompt::RunShell => "돌릴 셸 명령:",
            Prompt::IfShell => "조건 | 성공 명령 | 실패 명령(생략 가능) (예: git st | redraw | display-message):",
            Prompt::BindKey => "바인딩 ([-n] <키> <명령> · 예: r source-file):",
            Prompt::UnbindKey => "풀 키 ([-n] <키>):",
            Prompt::SaveTabLayout => "저장할 배치 이름:",
            // ★ 덮어쓴다는 말을 물음에 적는다 — 지금 배치가 사라지는 것을 모르고
            // 이름을 치는 사람이 있다.
            Prompt::LoadTabLayout => "불러올 배치 이름 (지금 탭을 덮어씁니다):",
            Prompt::LoadTabLayoutNew => "불러올 배치 이름 (새 탭으로):",
            Prompt::SetPrefix => "새 prefix 키 (C-a · M-x 표기):",
            // 정본 `dialog.kill_server_msg` 그대로(pytmux-595).
            Prompt::KillServer => "서버와 모든 탭·셸을 종료합니다. 이 pytmux 세션이 끝납니다. 계속할까요?",
            Prompt::RestartServer => "서버를 재시작할까요? (셸은 유지되고 화면이 잠깐 끊깁니다)",
            Prompt::RestartAll => "서버와 이 클라를 함께 재시작할까요? (셸은 유지됩니다)",
            Prompt::RemoteAttach => "붙을 상자 (host):",
            Prompt::RemoteNewTab => "새 셸을 띄울 상자 (host):",
            Prompt::RemoteDetach => "뗄 상자 (host · 비우면 전부):",
            // 파이썬 `search.prompt_up` 과 같은 문구 — ↑ 는 "위(과거)부터"라는 뜻이다.
            Prompt::SearchScrollback => "search ↑ (이전 방향)",
            // 파이썬 `search.all_prompt` 과 같은 문구.
            Prompt::SearchAll => "모든 탭·패널 검색",
        })
    }
}

/// 지금 떠 있는 화면들.
#[derive(Debug, Clone, Default)]
pub struct Screens {
    stack: Vec<Screen>,
    /// 맨 위 화면의 스크롤 위치(줄). 화면을 바꾸면 0으로 돌아간다.
    scroll: usize,
    /// 지금 묻고 있는 것(입력·확인 화면일 때만). 무엇을 물었는지 잊으면 대답을 어디에
    /// 쓸지 알 수 없다.
    asking: Option<Prompt>,
    /// 입력 화면에 지금까지 친 글자.
    typed: String,
    /// 입력 화면의 커서(글자 인덱스, pytmux-174) — 정본 Textual `Input` 처럼 중간에서
    /// 편집할 수 있어야 한다. `typed` 가 바뀌면 끝으로 옮긴다(새로 열거나 후보를 채울 때).
    prompt_cursor: usize,
    /// 커서와 짝을 이루는 선택 범위의 반대쪽 끝(글자 인덱스). `None` 이면 선택 없음
    /// (`Shift+`좌우/Home/End 로 생기고, 방향키만 누르면 풀린다).
    prompt_sel_anchor: Option<usize>,
    /// 확인 화면에서 고른 버튼([`CONFIRM_YES`]/[`CONFIRM_NO`]). 열 때마다 '아니오'다.
    confirm_pick: usize,
    /// 물음의 **인자 이력 후보**(최근-우선 전체 목록 — 파이썬 arghist).
    ///
    /// `None` 은 "아직 안 채웠다"다 — 이력의 주인(영속 파일)은 뷰가 알아서, 물음이
    /// 열린 뒤 첫 키 처리 진입점에서 [`Screens::set_prompt_history`] 로 채운다
    /// (core 는 IO 가 없다는 계약). 채웠는데 비면 이력 없는 평소 물음이다.
    prompt_history: Option<Vec<String>>,
    /// 후보가 **자동완성 목록**인가(글꼴 이름 — [`Screens::set_prompt_completions`]). 그때는
    /// 대소문자를 무시하고 낱말 머리까지 본다([`fold_matches`]) — 이력은 사람이 친 글
    /// 그대로라 글자 그대로 맞추지만, 상자의 글꼴 이름을 대소문자까지 외워 칠 사람은 없다.
    prompt_fold: bool,
    /// 지금 골라 둔 후보(필터된 목록 안 위치). `None` 이면 아무것도 안 골랐다 —
    /// Enter 는 친 글 그대로 간다.
    prompt_pick: Option<usize>,
    /// 원격 머지의 분할 방향(참 = 좌우). 화면 안에서 `h`/`v` 로 바꾼다.
    ///
    /// 여기 두는 이유: 두 뷰가 각자 들면 같은 화면이 화면마다 다른 방향으로 붙는다.
    merge_horizontal: bool,
    /// 목록형 화면의 선택 위치. 스크롤과 따로 두는 이유: 읽는 화면은 선택이 없고,
    /// 목록 화면은 **선택이 곧 커서**라 스크롤과 다른 값이다.
    selected: usize,
    /// 인자 폼이 다루고 있는 명령과 줄마다 고른 값(패리티 G8v).
    ///
    /// 여기 두는 이유는 다른 화면 상태와 같다 — 두 뷰가 각자 들면 **같은 화면이 뷰마다
    /// 다른 값을 보인다.**
    options: Option<&'static crate::options::CommandOptions>,
    option_sel: Vec<usize>,
    /// 작성창의 버퍼(패리티 `e_ins`). 화면이 떠 있을 때만 값이 있다.
    editor: Option<crate::editor::Editor>,
    /// 정보 팝업에서 펴 있는 탭(패리티 `InfoTabsScreen`).
    ///
    /// 스크롤과 따로 두는 이유는 목록 화면의 `selected` 와 같다 — **탭을 바꾸면 스크롤이
    /// 0으로 돌아가야** 하고, 둘을 한 값으로 쓰면 그 규칙을 적을 자리가 없다.
    info_tab: usize,
    /// 정보 팝업의 `←→` 포커스가 **오른쪽 위 닫기 `[x]`** 에 와 있나(pytmux-373 ⑵·⑷).
    ///
    /// 정본 `InfoTabsScreen` 의 `_sel` 이 `0..N-1 = 탭 · N = [x]` 한 값으로 도는 것을
    /// 여기서는 **탭 번호와 이 깃발 둘**로 나눠 든다. 한 값으로 들면 그 값이 탭 수를
    /// 알아야 하는데 탭 수는 뷰만 안다(REC 탭은 플러그인이 있을 때만 선다) — 지금도
    /// 접기는 [`wrap_info_focus`](Screens::wrap_info_focus) 가 뷰에게서 받아서 한다.
    info_close: bool,
    /// `←→` 를 **어느 쪽으로** 눌렀나(아직 안 옮긴 한 칸). `-1`·`0`·`+1`.
    ///
    /// ⛔ 여기서 곧장 옮기지 못하는 이유: 한 바퀴가 몇 칸인지(`탭 수 + 1`)를 core 가
    /// 모른다. 그래서 **방향만 적어 두고** 접기는 [`wrap_info_focus`] 가 뷰에게서 탭
    /// 수를 받아 한다. 종전에는 `usize::MAX` 를 "0에서 왼쪽으로 넘었다"의 표식으로 썼는데,
    /// 자리가 셋(`탭`·`[x]`·넘침)이 되자 **같은 표식이 두 뜻**이 됐다.
    info_move: i8,
    /// 정보 팝업을 **막 열었거나 탭을 막 바꿨다** — 커서를 아직 못 놓았다는 표식.
    ///
    /// 정본은 커서를 **첫 내용 줄**에 놓는다("정보가 먼저 보이게" — 동작 단추 위가
    /// 아니다). 그 자리는 동작이 몇 개인지에 달렸고 그 수는 뷰만 안다. 그래서 여기서는
    /// "아직 안 놓았다"만 들고, 자리는 [`place_info_cursor`](Screens::place_info_cursor)
    /// 가 뷰에게서 그 수를 받아 정한다.
    info_fresh: bool,
    /// 팔레트에서 펴 있는 카테고리 탭(0 = `전체`, 그 뒤가 [`crate::PALETTE_CATS`]).
    ///
    /// `info_tab` 과 갈라 두는 이유: 두 화면이 같은 값을 쓰면 팔레트를 닫았다 열 때 정보
    /// 팝업에서 보던 탭이 따라온다. 화면마다 자기 자리를 갖는 것이 이 구조체의 규칙이다.
    palette_tab: usize,
    /// 메뉴를 열면 막대 첫째 칸에 서고 목록은 닫혀 있다. 줄 커서는 `selected` 를 쓴다.
    menu_bar_index: usize,
    menu_list_open: bool,
    /// 확인 화면이 물음 위에 보일 글(재시작 드라이런의 실패 목록 등).
    detail: String,
    /// 지금 떠 있는 플러그인 화면이 **목록인가**(아니면 글이다). 뷰가 열 때 정한다 —
    /// 스펙은 proto 가 들고 core 는 그것을 모른다(`MenuToggles` 와 같은 갈래).
    plugin_list: bool,
    /// 그 판이 **다열**이면 `(열당 줄 수, 열 수)`, 아니면 `(0, 1)`(설계 §4.3 `panel`).
    ///
    /// # 왜 core 가 이 수를 드나
    ///
    /// **자리는 뷰가 재고 뜻은 여기서 정한다** — `PanelTarget` 과 같은 갈림이다. 한 열에
    /// 몇 줄이 들어가는지는 그리는 쪽만 알지만(칸 예산), *"←→ 는 한 열을 건넌다"* 는
    /// 손버릇이라 뷰마다 다시 적으면 그 순간 클라마다 갈린다.
    ///
    /// 뷰가 키를 먹기 **직전에** 넣는다 — 열 수는 창 크기와 함께 변하므로 열 때 한 번
    /// 잡아 두면 리사이즈 뒤의 ←→ 가 엉뚱한 줄로 뛴다.
    plugin_grid: (usize, usize),
    /// 그 판의 띠에 **뷰 탭**(액션 탭을 뺀 것)이 몇인가 — 둘 이상이면 순환할 것이 있다
    /// (pytmux-516 · 정본 토큰 팝업의 `#tktabs`). 띠가 없는 판은 `0`.
    ///
    /// `plugin_grid` 와 같은 갈림이다: 띠의 내용은 스펙(proto)이 들고 **키의 뜻**은
    /// 여기서 정한다 — `Tab`/`Shift+Tab` 은 늘 탭 순환이고 `←`/`→` 는 그 줄에 다른
    /// 뜻이 없을 때(다열 판의 열 이동 · 스펙이 묶은 키 — 그건 뷰가 먼저 본다) 탭 순환.
    /// 뷰가 키를 먹기 직전에 넣는다(`set_plugin_grid` 와 같은 때).
    plugin_tabs: usize,
    /// 그 판의 **타이핑 찾기** 선언(없으면 끔 · pytmux-611·612). 뷰가 키를 먹기 직전에
    /// 넣는다(`set_plugin_grid` 와 같은 때) — 선언과 줄 이름은 스펙(proto)이 든다.
    plugin_find_cfg: Option<PluginFind>,
    /// 찾기가 견줄 줄 이름들(빈 이름 = 그 줄은 건너뛴다). 뷰가 선언과 함께 넣는다.
    plugin_find_names: Vec<String>,
    /// 지금까지 친 찾기 글자(정본 `_find`).
    plugin_find: String,
    /// 마지막으로 서버에 물은 질의 — 같은 질의를 또 안 묻는다(정본 `_find_requested`).
    plugin_find_asked: String,
    /// 알림 이력에서 **펼친 줄들**(pytmux-539 · 정본 `NoticeHistoryScreen._expanded`).
    /// `Enter` 로 토글, 판을 닫으면 비운다(다음에 열 때 옛 펼침이 되살아나면 그것은
    /// 「내가 안 한 일」로 보인다).
    notice_open: std::collections::BTreeSet<usize>,
    /// 서버가 부는 **플러그인 표면**(설계 Tier A). 뷰가 매 프레임 옮겨 담는다.
    ///
    /// 왜 화면 상태에 두나: 메뉴의 층·설정의 분류 이동이 **이 목록의 길이와 분류**에
    /// 달려 있다(플러그인이 없으면 `플러그인` 그룹 자체가 없다). 뷰가 들고 있으면 키
    /// 처리와 그리기가 서로 다른 목록을 볼 수 있다 — 그때 증상은 "고른 줄과 실행된 줄이
    /// 다르다"라 눈으로는 못 찾는다.
    plugins: crate::plugins::PluginSurface,
    /// 마지막으로 작성창에 쓰던 글. **취소해도 남는다.**
    ///
    /// 파이썬 `_compose_draft` 와 같은 자리다. 왜 남기나: `Esc` 로 닫는 것은 "이 글을
    /// 패널에 안 넣겠다"이지 "쓴 것을 버리겠다"가 아니다. 안 남기면 길게 쓰다가 습관적으로
    /// `Esc` 를 두 번 누른 사람이 전부 잃는다.
    compose_draft: String,
    /// 설정·플러그인·커서 판의 **보이는 줄 수**와 **전체 줄 수**(pytmux-627 ①).
    ///
    /// 정본 설정 판(`#sets`)은 맨 `ListView` 라 `Home`·`End`·`PgUp`·`PgDn` 이
    /// `ScrollableContainer` 기본 바인딩 — **글만 굴리고 커서는 제자리**다. 그 손을 하려면
    /// 커서(`selected`)와 따로 사는 보기 자리(`scroll`)가 필요하고, 그 자리를 옮기려면
    /// 판의 높이와 길이를 알아야 한다. 둘 다 뷰만 안다 — `set_plugin_grid` 처럼 뷰가 키를
    /// 먹기 **직전에** 넣는다([`Screens::set_list_view`]).
    list_rows: usize,
    list_total: usize,
    /// 탭 스위처의 **탭 줄** 자리들(pytmux-636) — 정본 `TabSwitcherScreen.action_cycle` 은
    /// `Tab`/`Shift+Tab` 으로 패널 줄을 건너뛰고 탭 줄만 돈다. 어느 줄이 탭인지는 뷰가 안다.
    list_heads: Vec<usize>,
    /// 설정 판 «키» 탭의 줄들 — `(키, 하는 일)`(pytmux-592). 모델은
    /// [`crate::keymap::key_help_lines`] 한 벌이고(`Screen::Keys` 와 같은 줄) 뷰가 판을
    /// 열 때 사용자 바인딩과 함께 넣는다(core 에 IO 가 없다는 계약).
    key_rows: Vec<(String, String)>,
    /// 플러그인 관리 판의 **이름 검색**(정본 `PluginManagerScreen._query` · pytmux-591).
    plugin_query: String,
    /// 저장된 레이아웃 판의 이름들과 **어디로** 불러오나(참 = 새 탭 · pytmux-623).
    saved_layouts: Vec<String>,
    saved_layouts_new: bool,
    /// 팔레트 **인자 자리**가 볼 이력 — `(버킷, 최근-우선 목록)`(pytmux-621). 뷰가 팔레트를
    /// 열 때 자기 arghist 에서 채운다(core 에 IO 가 없다).
    palette_arghist: Vec<(String, Vec<String>)>,
    /// 인자 자리 후보에서 고른 줄(정본 `_sel` — 글이 바뀌면 0).
    palette_arg_pick: usize,
    /// 선택지 모드에서 고른 자리(pytmux-634 · 정본 `_choice_sel`). `None` = 아직 안 옮겼다 →
    /// 지금 설정값의 자리(정본 `_current_choice_idx` — 글이 바뀌면 그 자리로 돌아간다).
    palette_choice_pick: Option<usize>,
    /// 선택지 명령의 지금 값 `(명령, 값)` — 뷰가 키 직전에 넣는다(core 에 상태가 없다).
    palette_option_values: Vec<(String, String)>,
    /// 물음의 **흐린 제안**(정본 `SuggestFromList([지금 이름])` — 이름 바꾸기 · pytmux-621).
    ///
    /// 입력값이 아니다: 빈 칸이면 자리표시로 흐리게 보이고, 친 글이 그 접두면 나머지가 흐리게
    /// 따라붙으며, `Tab`/`→` 가 채운다. 치면 **덮어쓴다**(종전엔 지금 이름을 입력값으로 넣어
    /// 치면 덧붙었다).
    prompt_ghost: Option<String>,
}

impl Screens {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn top(&self) -> Option<Screen> {
        self.stack.last().copied()
    }

    /// 쌓여 있는 판의 **수**. 판을 여닫은 것이 거둬지나를 보는 가장 싼 값이다
    /// (`debug-stats` 가 쓴다 — 정본 `clientdiag.screen_depth` 와 같은 뜻).
    pub fn depth(&self) -> usize {
        self.stack.len()
    }

    pub fn is_open(&self) -> bool {
        !self.stack.is_empty()
    }

    pub fn scroll(&self) -> usize {
        self.scroll
    }

    pub fn selected(&self) -> usize {
        self.selected
    }

    /// 원격 머지의 분할 방향(참 = 좌우).
    pub fn merge_horizontal(&self) -> bool {
        self.merge_horizontal
    }

    /// 판 제목을 **채워서**(pytmux-648) — [`Screen::title`] 은 정본 글(자리표 `{…}` 포함)이고 여기서
    /// 자리를 채운다. 정본이 같은 자리에 넣는 값 그대로다:
    /// 알림 이력 `{n}` = 목록 길이 · 인자 폼 `{cmd}` = 그 명령(레이아웃 고르기는 `select-layout`) ·
    /// 원격 머지 `{dir}` = `가로 │`/`세로 ─`(정본 `screen.merge_remote_lr`/`_tb`). 전역 검색은 회신의
    /// 제목(`SearchResults::headline`)이 덮고, 회신 전에는 자리를 `…` 로 둔다.
    pub fn panel_title(&self, screen: Screen, notices: usize) -> String {
        // `title()` 은 이미 이 로케일의 글이다 — 자리표 이름은 두 언어가 같다(정본 카탈로그와 같다).
        let fill = |args: &[(&str, &str)]| {
            let mut out = screen.title().to_owned();
            for (name, value) in args {
                out = out.replace(&format!("{{{name}}}"), value);
            }
            out
        };
        match screen {
            Screen::Notices => fill(&[("n", &notices.to_string())]),
            Screen::Options => fill(&[("cmd", self.options.map_or("", |o| o.command))]),
            Screen::Layouts => fill(&[("cmd", "select-layout")]),
            Screen::MergeRemote => fill(&[(
                "dir",
                crate::i18n::t(if self.merge_horizontal { "가로 │" } else { "세로 ─" }),
            )]),
            Screen::SearchResults => fill(&[("q", "…"), ("n", "…"), ("panes", "…")]),
            _ => screen.title().to_owned(),
        }
    }

    /// 지금 무엇을 묻고 있나(입력·확인 화면일 때).
    pub fn asking(&self) -> Option<Prompt> {
        self.asking
    }

    /// 입력 화면에 지금까지 친 글자(**줄 통째** — 이름과 인자를 다 담는다).
    pub fn typed(&self) -> &str {
        &self.typed
    }

    /// 입력 화면의 커서 위치(글자 인덱스, pytmux-174) — 뷰가 그 자리에 커서를 그린다.
    pub fn prompt_cursor(&self) -> usize {
        self.prompt_cursor
    }

    /// 입력 화면의 선택 범위 — 정렬된 `(시작, 끝)` 글자 인덱스. 없으면(또는 폭이
    /// 0이면) `None` — 뷰가 그 범위만 배경을 칠한다.
    pub fn prompt_selection(&self) -> Option<(usize, usize)> {
        self.prompt_sel_anchor
            .map(|a| if a <= self.prompt_cursor { (a, self.prompt_cursor) } else { (self.prompt_cursor, a) })
            .filter(|(s, e)| s != e)
    }

    fn prompt_chars(&self) -> Vec<char> {
        self.typed.chars().collect()
    }

    /// 친 줄의 **이름 쪽**(첫 공백 앞) — 팔레트가 거를 때 쓴다(pytmux-7).
    pub fn typed_filter(&self) -> &str {
        split_first_space(&self.typed).0
    }

    /// 친 줄의 **인자 쪽**(첫 공백 뒤). 인자를 안 쳤으면 빈 문자열이다.
    pub fn typed_arg(&self) -> &str {
        split_first_space(&self.typed).1
    }

    /// 인자 폼을 연다. 표에 없는 이름이면 **아무 일도 안 한다**(`false`).
    ///
    /// 열지 않고 조용히 넘기는 이유: 빈 폼을 띄우면 사용자는 고를 것이 없는 화면 앞에서
    /// `Esc` 를 찾게 된다. 표에 없다는 것은 우리가 그 값을 보낼 수 없다는 뜻이다.
    pub fn open_options(&mut self, command: &str) -> bool {
        let Some(options) = crate::options::options_for(command) else {
            return false;
        };
        self.open(Screen::Options);
        self.options = Some(options);
        self.option_sel = vec![0; options.specs.len()];
        true
    }

    /// 인자 폼이 다루고 있는 명령(없으면 `None`).
    pub fn options(&self) -> Option<&'static crate::options::CommandOptions> {
        self.options
    }

    /// 줄마다 지금 고른 값의 번호.
    pub fn option_sel(&self) -> &[usize] {
        &self.option_sel
    }

    /// 명령 팔레트를 연다(필터는 비어 있고 **`전체` 탭**부터다).
    ///
    /// 왜 `전체` 부터인가: 이름을 아는 사람의 화면이라 대개 바로 치기 시작한다. 카테고리
    /// 탭에서 시작하면 친 글자가 그 탭에만 걸려 "그런 명령이 없다"로 보인다(파이썬도
    /// `_ci = 0` 으로 연다 — "바로 전부 탐색").
    pub fn open_palette(&mut self) {
        self.open(Screen::Commands);
        self.palette_tab = 0;
        self.palette_arg_pick = 0;
        self.palette_choice_pick = None;
    }

    /// 팔레트에서 펴 있는 카테고리 탭(0 = `전체`).
    pub fn palette_tab(&self) -> usize {
        self.palette_tab
    }

    /// 지금 탭이 거르는 카테고리(`전체` 면 `None`) — 뷰가 목록을 만들 때 쓴다.
    ///
    /// `'static` 이 아닌 이유: 플러그인이 낸 분류(`탐색`·`Perforce`)는 서버가 주는
    /// 런타임 값이다. 정적 표만 돌려주면 그 탭들은 목록을 못 거른다.
    pub fn palette_cat(&self) -> Option<&str> {
        self.palette_tab
            .checked_sub(1)
            .and_then(|i| self.plugins.palette_cats().get(i).copied())
    }

    /// 작성창을 연다. `seed` 가 비면 **직전 초안**으로 시작한다(파이썬과 같다).
    ///
    /// 시드를 인자로 받는 이유: 활성 패널 프롬프트에 들어 있는 글을 인계해 오는 것은
    /// **화면을 긁어야** 아는 일이고, 그건 뷰의 몫이다(core 는 화면을 모른다).
    pub fn open_compose(&mut self, seed: &str) {
        let seed = if seed.is_empty() {
            self.compose_draft.clone()
        } else {
            seed.to_owned()
        };
        self.open(Screen::Compose);
        self.editor = Some(crate::editor::Editor::new(&seed));
    }

    /// 정보 팝업에서 펴 있는 탭 번호.
    pub fn info_tab(&self) -> usize {
        self.info_tab
    }

    /// 정보 팝업을 연다. 탭 내용은 **뷰가 안다**(core 는 서버도 호스트도 모른다).
    pub fn open_info_tabs(&mut self) {
        self.open(Screen::InfoTabs);
        self.info_tab = 0;
        self.info_close = false;
        self.info_move = 0;
        self.info_fresh = true;
    }

    /// `←→` 포커스가 **닫기 `[x]`** 에 와 있나(pytmux-373 ⑷).
    pub fn info_close_focused(&self) -> bool {
        self.info_close
    }

    /// 정보 팝업의 **몇 번째 줄**에 커서가 있나 — 동작 단추와 내용 줄을 잇달아 센 자리다.
    pub fn info_row(&self) -> usize {
        self.selected
    }

    /// `←→` 포커스를 **탭 `len` 개 + 닫기 `[x]` 한 자리**에 맞춰 한 칸 옮긴다.
    ///
    /// 몇 개인지 아는 것은 그리는 쪽이라 여기서 받는다(목록 화면의 `clamp_selection`,
    /// 플러그인 판의 `set_plugin_grid` 와 같은 규약). 자리 셈은 정본
    /// `InfoTabsScreen._sel` 과 같다: `0..len-1` = 탭 · `len` = `[x]` · 한 바퀴 순환.
    ///
    /// 양쪽으로 도는 것이 요점이다 — 탭이 둘뿐일 때 끝에서 막히면 어느 쪽 화살표가
    /// 살아 있는지 매번 시험해야 한다.
    ///
    /// ⛔ 종전 이름은 `wrap_info_tab` 이었고 **아무도 안 불렀다**(GUI 는 렌더에서
    /// `info_tab().min(len-1)` 로 잘랐다). 그 자름은 접기가 아니라서, 오른쪽 끝에서
    /// `→` 를 몇 번 더 누르면 `info_tab` 만 커지고 화면은 안 움직였고 그 뒤 `←` 를
    /// 눌러도 한참 제자리였다. 이제 **키를 받은 자리와 프레임마다** 부른다(pytmux-373).
    pub fn wrap_info_focus(&mut self, len: usize) {
        if len == 0 {
            self.info_tab = 0;
            self.info_close = false;
            self.info_move = 0;
            return;
        }
        let slots = len + 1;    // 탭 `len` 개 + `[x]` 하나
        let now = if self.info_close { len } else { self.info_tab.min(len - 1) };
        let slot = match self.info_move {
            m if m > 0 => (now + 1) % slots,
            m if m < 0 => (now + slots - 1) % slots,
            _ => now,
        };
        self.info_move = 0;
        self.info_close = slot == len;
        if self.info_close {
            return;    // 내용은 그대로 두고 `[x]` 만 강조한다(정본과 같다)
        }
        if self.info_tab != slot {
            // 탭이 실제로 바뀌었으면 스크롤·커서를 되돌린다 — 안 그러면 짧은 탭이
            // **빈 화면**으로 뜨고, 커서가 없는 줄을 가리킨다.
            self.scroll = 0;
            self.info_fresh = true;
            self.info_tab = slot;
        }
    }

    /// 정보 팝업의 커서를 **줄 수에 맞춘다** — 막 열렸으면 첫 내용 줄에 놓는다.
    ///
    /// `actions` 는 그 탭의 동작 단추 수(목록 맨 위에 선다), `rows` 는 단추까지 포함한
    /// 전체 줄 수다. 정본이 커서를 `lv.index = len(acts)` 로 놓는 그 자리와 같다.
    pub fn place_info_cursor(&mut self, actions: usize, rows: usize) {
        if rows == 0 {
            self.selected = 0;
            self.info_fresh = false;
            return;
        }
        if self.info_fresh {
            self.selected = actions.min(rows - 1);
            self.info_fresh = false;
        } else {
            self.selected = self.selected.min(rows - 1);
        }
    }

    /// 지금 작성창의 버퍼(떠 있을 때만).
    pub fn editor(&self) -> Option<&crate::editor::Editor> {
        self.editor.as_ref()
    }

    /// 붙여넣기를 작성창으로 돌린다. 작성창이 없으면 `false` — 그때는 평소대로 패널이다.
    ///
    /// 이 갈래가 없으면 팝업을 띄운 채 붙여넣은 글이 **뒤 셸에 찍힌다**(파이썬이
    /// `_active_compose_screen` 으로 라우팅하는 자리와 같다).
    pub fn paste_into_compose(&mut self, text: &str) -> bool {
        // 팔레트가 위에 떠 있어도(작성창 → `Esc` `:`) 작성창으로 간다 — 파이썬도 스택
        // 어디서든 작성창을 찾아 넣는다. 그것이 `paste-image` 동선의 요점이다.
        match self.editor.as_mut() {
            Some(editor) => {
                editor.insert_str(text);
                true
            }
            None => false,
        }
    }

    /// 한 줄 입력을 연다. `seed` 는 미리 채워 둘 값(이름 바꾸기의 현재 이름 등).
    ///
    /// 미리 채우는 이유: 이름을 **바꾸는** 것이지 새로 짓는 것이 아니다 — 빈 칸에서
    /// 시작하면 한 글자만 고치려는 사람이 전체를 다시 쳐야 한다.
    pub fn ask(&mut self, prompt: Prompt, seed: &str) {
        self.open(Screen::Prompt);
        self.asking = Some(prompt);
        self.typed = seed.to_owned();
        // 커서는 **끝**에서 시작한다(정본 Textual `Input` 과 같다) — 이름을 고치는
        // 사람은 대개 뒤에 이어 치거나 지운다.
        self.prompt_cursor = self.typed.chars().count();
        self.prompt_sel_anchor = None;
        // 앞선 확인 화면의 상세를 **버린다**. 물음 판도 상세를 그리므로(`render_prompt`),
        // 안 버리면 "이 탭을 닫으면 …" 같은 붉은 경고가 엉뚱한 물음 위에 남는다.
        self.detail.clear();
        // 이력은 **미채움**으로 연다 — 뷰가 다음 진입점에서 자기 arghist 로 채운다
        // (`asking_unfilled` 문서). 그래서 40여 개의 ask 호출부가 그대로다.
        self.prompt_history = None;
        self.prompt_fold = false;
        self.prompt_pick = None;
        self.prompt_ghost = None;
    }

    /// 지금 값을 **흐린 제안**으로 띄우는 물음(정본 `open_prompt(..., suggest=cur)` · pytmux-621).
    ///
    /// 입력 칸은 **빈 채로** 연다 — 치면 덮어쓰고, `Tab`/`→` 가 제안을 채운다. 정본이 이렇게
    /// 바꾼 까닭은 「initial 로 미리 채우면 타이핑이 덧붙던 문제」다(`clientcmd.open_prompt`).
    pub fn ask_with_ghost(&mut self, prompt: Prompt, ghost: &str) {
        self.ask(prompt, "");
        self.prompt_ghost = (!ghost.is_empty()).then(|| ghost.to_owned());
    }

    /// 물음의 흐린 제안 전체(없으면 `None`). 그리는 쪽: 빈 칸이면 이 글이 자리표시다.
    pub fn prompt_ghost(&self) -> Option<&str> {
        self.prompt_ghost.as_deref()
    }

    /// 지금 친 글에 붙는 **제안**(Textual `SuggestFromList` 와 같은 규칙) — 친 글이 비지 않고
    /// 제안이 그 글로 시작하면(대소문자 무시) 제안 전체, 아니면 `None`.
    pub fn prompt_suggestion(&self) -> Option<&str> {
        let ghost = self.prompt_ghost.as_deref()?;
        if self.typed.is_empty() {
            return None;
        }
        ghost.to_lowercase().starts_with(&self.typed.to_lowercase()).then_some(ghost)
    }

    /// 물음 위에 **플러그인이 준 글**을 함께 세운다(설계 Tier C).
    ///
    /// [`Self::ask`] 와 가른 이유: 저쪽 40여 개 호출부의 물음은 `Prompt::question` 이
    /// 정하고, 이쪽은 **문구의 주인이 플러그인**이다. 같은 함수에 빈 인자를 하나 더
    /// 다는 것보다 그 차이가 이름에 보이는 편이 낫다.
    pub fn ask_with_detail(&mut self, prompt: Prompt, seed: &str, detail: String) {
        self.ask(prompt, seed);
        self.detail = detail;
    }

    /// 인자 이력이 있는 물음(파이썬 arghist — remote-attach 의 호스트 등).
    ///
    /// `history` 는 최근-우선 전체 목록이다. 화면에는 친 글로 **좁혀진** 것만 보이고
    /// (`prompt_matches`), `↑`/`↓` 로 고르고 `Tab`/`→` 가 입력칸에 채운다 — Enter 는
    /// 언제나 **입력칸의 글**을 보낸다(후보는 제안이지 강제가 아니다).
    pub fn ask_with_history(&mut self, prompt: Prompt, seed: &str, history: Vec<String>) {
        self.open(Screen::Prompt);
        self.asking = Some(prompt);
        self.typed = seed.to_owned();
        self.prompt_cursor = self.typed.chars().count();
        self.prompt_sel_anchor = None;
        self.prompt_history = Some(history);
        self.prompt_fold = false;
        self.prompt_pick = None;
        self.prompt_ghost = None;
    }

    /// 이력을 **아직 안 채운** 열린 물음. 뷰의 키 처리 진입점이 이걸 보고 한 번 채운다.
    pub fn asking_unfilled(&mut self) -> Option<Prompt> {
        (matches!(self.top(), Some(Screen::Prompt)) && self.prompt_history.is_none())
            .then_some(self.asking)
            .flatten()
    }

    /// 열린 물음의 이력 후보를 채운다(최근-우선 전체 목록 — 좁히기는 core 가 한다).
    pub fn set_prompt_history(&mut self, history: Vec<String>) {
        self.prompt_history = Some(history);
        self.prompt_pick = None;
    }

    /// 열린 물음의 후보를 **자동완성 목록**으로 채운다(글꼴 이름 — 뷰가 상자에서 훑은 것).
    ///
    /// 이력과 같은 손(`↑`/`↓` 고르기 · `Tab`/`→` 채우기 · Enter 는 입력칸 그대로)이고, 좁히는
    /// 규칙만 [`fold_matches`] 다. 아무것도 안 쳤으면 후보를 안 띄운다 — 상자의 글꼴 수백 개 중
    /// 앞 다섯은 아무 뜻이 없다(지금 값은 흐린 제안이 이미 보여 준다).
    pub fn set_prompt_completions(&mut self, names: Vec<String>) {
        self.prompt_history = Some(names);
        self.prompt_fold = true;
        self.prompt_pick = None;
    }

    /// 친 글로 좁혀진 이력 후보(최근-우선 · 최대 5). 물음 화면이 아니면 비어 있다.
    ///
    /// 다섯인 이유: 후보는 **기억을 되살리는** 것이지 목록을 훑는 것이 아니다 —
    /// 파이썬도 후보 영역을 작게 자른다(MAX_CAND).
    pub fn prompt_matches(&self) -> Vec<&str> {
        if !matches!(self.top(), Some(Screen::Prompt)) {
            return Vec::new();
        }
        let all = self.prompt_history.as_deref().unwrap_or_default();
        if self.prompt_fold {
            return fold_matches(all, &self.typed).into_iter().take(5).collect();
        }
        all
            .iter()
            .filter(|h| h.starts_with(&self.typed) && h.as_str() != self.typed)
            .take(5)
            .map(String::as_str)
            .collect()
    }

    /// 지금 골라 둔 후보 위치(`prompt_matches` 안 색인).
    pub fn prompt_pick(&self) -> Option<usize> {
        self.prompt_pick
    }

    /// 예/아니오를 묻는다. **되돌릴 수 없는 것 앞에만** 세운다.
    pub fn confirm(&mut self, prompt: Prompt) {
        self.confirm_with(prompt, String::new());
    }

    /// 확인 화면에서 지금 고른 버튼([`CONFIRM_YES`]/[`CONFIRM_NO`]) — 뷰가 강조에 쓴다.
    pub fn confirm_pick(&self) -> usize {
        self.confirm_pick
    }

    /// 확인 화면의 버튼 낱말들(`[예, 아니오]`).
    ///
    /// 뷰가 각자 적으면 같은 대화가 화면마다 다른 낱말을 보인다. 정본은 여기에 상황별
    /// 동사(`닫기`)를 쓰는데, 그건 물음마다 다른 글이라 다음 슬라이스로 미룬다 —
    /// 지금은 두 뷰가 **같은 낱말·같은 자리**를 갖는 것이 먼저다.
    pub fn confirm_buttons(&self) -> [&'static str; 2] {
        self.asking
            .map(Prompt::confirm_labels)
            .unwrap_or([crate::i18n::t("예"), crate::i18n::t("아니오")])
    }

    /// 지금 판에 적을 물음 — 슬롯이 있으면 [`Self::detail`] 로 채운 글.
    ///
    /// 왜 여기서 채우나: [`Prompt::question`] 은 `&'static str` 이라 그때그때 다른 값을
    /// 못 담는다. 그렇다고 뷰가 채우면 **두 뷰의 문장이 갈라진다**.
    pub fn confirm_question(&self) -> String {
        let Some(prompt) = self.asking else {
            return String::new();
        };
        // 플러그인이 물은 것은 **그 플러그인이 문구를 정한다**(스펙의 `title`). 여기
        // 폴백("플러그인이 물었다:")만 보이면 사람은 무엇을 지우는지 모른 채 누른다.
        if prompt == Prompt::PluginAsk
            && let Some(first) = self.detail.lines().next()
            && !first.is_empty()
        {
            return first.to_owned();
        }
        if prompt == Prompt::DetachRemoteTab {
            crate::i18n::tf(prompt.question(), &[("host", &self.detail)])
        } else if prompt.detail_fills_a_slot() {
            crate::i18n::tf(prompt.question(), &[("name", &self.detail)])
        } else {
            crate::i18n::t(prompt.question()).to_string()
        }
    }

    /// 물음 **위에 따로** 보일 여러 줄(없으면 빈 글). 슬롯 채우기용 detail 은 여기 안 온다.
    pub fn confirm_detail(&self) -> &str {
        match self.asking {
            Some(p) if p.detail_fills_a_slot() => "",
            // 플러그인 물음은 **첫 줄이 물음으로 올라갔다** — 여기서 또 그리면 같은 글이
            // 두 번 뜬다. 남은 줄(지울 이름들 등)만 상세로 내려온다.
            Some(Prompt::PluginAsk) => match self.detail.split_once('\n') {
                Some((_, rest)) => rest,
                None => "",
            },
            _ => &self.detail,
        }
    }

    /// 지금 판이 되돌릴 수 없는 것 앞에 서 있나 — 뷰가 버튼 색을 고르는 데 쓴다.
    pub fn confirm_is_dangerous(&self) -> bool {
        self.asking.is_some_and(Prompt::is_dangerous)
    }

    /// 지금 확인 판에 적을 제목(없으면 `None` — 뷰가 화면 기본 제목을 쓴다).
    pub fn confirm_title(&self) -> Option<&'static str> {
        self.asking.and_then(Prompt::confirm_title)
    }

    /// 물음 위에 **그때그때 다른 글**을 함께 보이는 판(재시작 드라이런의 실패 목록).
    ///
    /// [`Prompt::question`] 은 정적이다 — 화면마다 같은 물음이라야 하기 때문이다. 그런데
    /// "무엇이 실패했나"는 매번 다르고, **그것을 보고 사용자가 판단한다.** 그 글을 물음에
    /// 접어 넣을 수 없으므로 자리를 하나 더 준다.
    pub fn confirm_with(&mut self, prompt: Prompt, detail: String) {
        self.open(Screen::Confirm);
        self.asking = Some(prompt);
        self.detail = detail;
        // 포커스는 늘 **'아니오'에서 시작**한다(정본과 같다) — 이 화면의 취지다.
        self.confirm_pick = CONFIRM_NO;
    }

    /// 확인 화면이 물음 위에 보일 글(없으면 빈 문자열).
    pub fn detail(&self) -> &str {
        &self.detail
    }

    /// 선택 위치를 목록 길이에 맞춰 자른다. 길이를 아는 것은 그리는 쪽이다.
    ///
    /// **목록이 줄었을 때가 진짜 이유다** — 탭이 하나 닫히면 선택이 목록 밖을 가리키고,
    /// 그대로 `Enter` 를 치면 없는 탭으로 전환하려 든다.
    pub fn clamp_selection(&mut self, len: usize) {
        self.selected = self.selected.min(len.saturating_sub(1));
    }

    /// 커서를 그 줄에 놓는다 — **목록의 주인이 자리를 정하는** 자리용(플러그인 화면 스펙).
    ///
    /// 평소 목록은 커서가 이 클라의 것이라 서버가 건드리지 않는다. 플러그인 화면은
    /// 다르다: 어느 디렉터리로 들어갔는지·태그를 찍고 다음 줄로 내려갈지를 **스펙을
    /// 만든 쪽**이 안다. 그 칸(`PluginScreen::selected`)을 아무도 안 읽던 동안 목록을
    /// 갈아 끼워도 커서는 옛 자리에 남아 있었다.
    pub fn select_row(&mut self, row: usize) {
        self.selected = row;
        self.scroll = 0;
    }

    /// 목록형 화면인가(선택 커서를 그리는가).
    pub fn is_list(screen: Screen) -> bool {
        matches!(
            screen,
            Screen::Tabs
                | Screen::Tree
                | Screen::Buffers
                | Screen::Commands
                | Screen::Settings
                | Screen::Plugins
                | Screen::Menu
                | Screen::Layouts
                | Screen::SavedLayouts
                | Screen::MergeRemote
                | Screen::SearchResults
        )
    }

    /// 화면을 연다. **같은 화면이 이미 맨 위면 닫는다**(토글).
    ///
    /// 토글인 이유: 이 화면들을 여는 것은 키 하나(`?`·`p`)이고, 같은 키를 다시 누르는 것이
    /// 사용자가 기대하는 닫기다. 스택에 같은 화면이 두 번 쌓이면 `Esc` 를 두 번 눌러야
    /// 빠져나오는데, 그건 아무도 예상하지 않는다.
    pub fn open(&mut self, screen: Screen) {
        self.scroll = 0;
        self.selected = 0;
        self.asking = None;
        self.typed.clear();
        self.menu_bar_index = 0;
        self.menu_list_open = false;
        // 지난 확인의 상세가 남으면 **다음 물음 위에 엉뚱한 글**이 붙는다.
        self.detail.clear();
        // 플러그인 검색도 판을 열 때마다 비어서 시작한다(정본 `compose` 의 `_query = ""`).
        self.plugin_query.clear();
        self.palette_choice_pick = None;
        if self.top() == Some(screen) {
            self.stack.pop();
            return;
        }
        self.stack.push(screen);
    }

    /// 탭 스위처를 **정본과 같은 자리에서** 연다(§10-21ⓔ2).
    ///
    /// # 왜 첫 선택이 0 이 아닌가
    ///
    /// 정본이 일부러 **다음 탭**에 놓는다 — *"첫 화면부터 다음 탭이 선택돼 있어
    /// `esc Tab Enter` 가 곧 '다음 탭으로 전환'이다"*(`client.py::open_tab_switcher`,
    /// 사용자 요청 2026-07-15 · Alt+Tab 동선). 우리 `open` 은 무조건 `selected = 0`
    /// 이라 같은 손버릇이 다른 탭을 골랐다.
    ///
    /// # 왜 core 가 정하나
    ///
    /// 뷰가 열 때마다 자기 셈으로 커서를 옮기면 두 클라가 갈린다. 뜻은 여기서 정하고
    /// 뷰는 줄 목록만 준다.
    ///
    /// # 탭이 하나뿐이면 안 연다
    ///
    /// 고를 것이 없는 목록을 띄우는 것은 "아무 일도 안 일어난다"와 같다(정본은 그때
    /// 활성 탭을 깜빡여 알린다). 안 열었으면 `false` 를 돌려주니 뷰가 그 신호를 쓴다.
    /// `rows` 는 줄마다 **(이 줄이 탭인가, 활성 탭인가)** 다.
    ///
    /// 두 값을 다 받는 이유: 스위처 목록에는 탭 줄 밑에 **패널 하위행**이 섞인다. 탭만
    /// 세지 않으면 "탭이 둘 이상인가" 판정이 틀리고, 탭만 건너뛰지 않으면 "다음 탭"이
    /// 같은 탭의 패널이 되어 Alt+Tab 동선이 무너진다.
    pub fn open_tab_switcher(&mut self, rows: &[(bool, bool)]) -> bool {
        if rows.iter().filter(|(is_tab, _)| *is_tab).count() < 2 {
            return false;
        }
        self.open(Screen::Tabs);
        self.selected = Self::next_tab_row(rows);
        true
    }

    /// 활성 탭 **다음 탭 줄**의 자리(정본 `initial = (pos + 1) % len`).
    fn next_tab_row(rows: &[(bool, bool)]) -> usize {
        let at = rows.iter().position(|(is_tab, active)| *is_tab && *active);
        // 활성 탭을 못 찾으면 첫 줄 — 종전 동작 그대로다(무엇도 안 고른 것보다 낫다).
        let Some(at) = at else { return 0 };
        // 그 다음의 **탭 줄**로 간다(패널 하위행은 건너뛴다). 한 바퀴 돌아 제자리면
        // 그대로 둔다 — 탭이 하나뿐인 경우는 위에서 이미 걸렀다.
        for step in 1..=rows.len() {
            let i = (at + step) % rows.len();
            if rows[i].0 {
                return i;
            }
        }
        at
    }

    /// 맨 위 화면을 닫는다. 닫을 것이 있었으면 `true`.
    pub fn close_top(&mut self) -> bool {
        self.scroll = 0;
        self.selected = 0;
        self.asking = None;
        self.typed.clear();
        self.prompt_cursor = 0;
        self.prompt_sel_anchor = None;
        self.menu_bar_index = 0;
        self.menu_list_open = false;
        self.detail.clear();
        self.plugin_find.clear();
        self.plugin_find_asked.clear();
        self.stack.pop().is_some()
    }

    /// 스크롤 위치를 내용 길이에 맞춰 자른다. 길이를 아는 것은 그리는 쪽이다.
    pub fn clamp_scroll(&mut self, max: usize) {
        self.scroll = self.scroll.min(max);
    }

    /// 화면이 열려 있을 때의 키. 열려 있지 않으면 `None` — 그때는 평소 경로다.
    ///
    /// 규칙 2가 여기 있다: 방향키·페이지 키는 화면의 것이고 **나머지는 닫는다**.
    pub fn press(&mut self, key: Key, mods: Mods) -> Option<ScreenKey> {
        if !self.is_open() {
            return None;
        }
        // ★ 작성창은 **모든 키**가 자기 것이다 — `Ctrl+A`(전체 선택)·`Ctrl+J`(줄바꿈)까지.
        // 그래서 아래 "수정키 조합은 화면이 알 바 아니다" 규칙보다 **먼저** 본다. 순서를
        // 뒤집으면 편집 중 `Ctrl+A` 가 화면을 닫는다.
        if matches!(self.top(), Some(Screen::Compose)) {
            return Some(self.press_compose(key, mods));
        }
        // 입력 화면에서는 수정키 조합도 **입력의 일부일 수 있다**(Shift+글자). 대문자는
        // 이미 글자로 오므로 여기서는 Ctrl/Alt 만 거른다 — 그건 여전히 화면 밖의 것이다.
        if matches!(self.top(), Some(Screen::Prompt)) && !mods.ctrl && !mods.alt {
            return Some(self.press_prompt(key));
        }
        // ★ 플러그인 판은 **모르는 수정키 조합을 삼킨다**(pytmux-611) — 정본 판들
        //   (`_MdirView`·`_NcdView`·`_ChangesView`…)은 제 것 아닌 Ctrl/Alt 조합을 그냥
        //   흘려보내고 판은 그대로다. 스펙이 묶은 조합(`ctrl-o`·`alt-c`)은 뷰가 여기
        //   오기 전에 가로챈다(`key_action`). 아래 「닫는다」를 그대로 두면 Mdir 에서
        //   `Ctrl+X` 한 번에 판이 통째로 사라진다.
        if mods != Mods::NONE && matches!(self.top(), Some(Screen::PluginView)) {
            self.plugin_find.clear();
            return Some(ScreenKey::Consumed);
        }
        // 수정키가 붙은 조합은 화면이 알 바가 아니다 — 닫고 나서 다시 누르게 한다.
        if mods != Mods::NONE {
            self.close_top();
            return Some(ScreenKey::Closed);
        }
        // 팔레트는 목록 + 입력이 한 화면에 있다 — 글자는 필터로, 방향키는 선택으로.
        if matches!(self.top(), Some(Screen::Commands)) && !mods.ctrl && !mods.alt {
            return Some(self.press_palette(key));
        }
        // 입력·확인은 **대답을 받는** 화면이라 규칙이 또 다르다.
        match self.top() {
            Some(Screen::Prompt) => return Some(self.press_prompt(key)),
            Some(Screen::Confirm) => return Some(self.press_confirm(key)),
            _ => {}
        }
        // 원격 머지는 목록형이지만 `h`/`v` 를 **자기 키로** 먹는다.
        if matches!(self.top(), Some(Screen::MergeRemote)) {
            match key {
                Key::Char('h') => {
                    self.merge_horizontal = true;
                    return Some(ScreenKey::Consumed);
                }
                Key::Char('v') => {
                    self.merge_horizontal = false;
                    return Some(ScreenKey::Consumed);
                }
                _ => return Some(self.press_list_canon(key)),
            }
        }
        // 트리는 목록형이지만 `d`/`x` 를 **자기 키로** 먹는다(그 줄 닫기).
        if matches!(self.top(), Some(Screen::Tree))
            && matches!(key, Key::Char('d') | Key::Char('x'))
        {
            let row = self.selected;
            self.close_top();
            return Some(ScreenKey::TreeKill(row));
        }
        // 메뉴는 목록형이지만 **계층**이 있다(그룹으로 들어가고 나온다).
        if matches!(self.top(), Some(Screen::Menu)) {
            return Some(self.press_menu(key));
        }
        // 정보 팝업은 **←→ 가 탭**이고 ↑↓ 는 스크롤이다.
        if matches!(self.top(), Some(Screen::InfoTabs)) {
            return Some(self.press_info_tabs(key));
        }
        // 인자 폼은 ↑↓ 가 줄, ←→ 가 값이다.
        if matches!(self.top(), Some(Screen::Options)) {
            return Some(self.press_options(key));
        }
        // 플러그인이 준 화면 — 목록이면 고르는 화면, 글이면 읽는 화면이다.
        // 그 갈림은 **스펙**에 있고 뷰가 열 때 알려 준다(core 는 스펙을 안 든다).
        if matches!(self.top(), Some(Screen::PluginView)) {
            if self.plugin_list
                && let Some(found) = self.press_plugin_find(key)
            {
                return Some(found);
            }
            // ★ **탭 띠가 있는 판은 `Tab`/`Shift+Tab` 이 탭 순환**이다(pytmux-516 ·
            //   정본 `TokenLogScreen.on_key` 와 같은 규칙 — 같은 CL 에 둘 다 섰다).
            //   `←`/`→` 도 그 줄에 다른 뜻이 없으면 같다: 다열 판의 열 이동(아래)이
            //   먼저이고, 스펙이 묶은 키(기간 트리의 펼침·접힘 · 한도 고르개의 값)는
            //   뷰가 여기 오기 전에 가로챈다(`key_action`). 그래서 여기 닿은 ←→ 는
            //   **뜻이 없던 키**다 — 종전에는 `press_list` 가 삼켰다(「아무 일도 안
            //   난다」가 제보의 그 증상이다).
            if self.plugin_tabs > 1 {
                let (_, cols) = self.plugin_grid;
                let column_move = self.plugin_list && cols > 1;
                match key {
                    Key::Tab => return Some(ScreenKey::TabCycle(true)),
                    Key::BackTab => return Some(ScreenKey::TabCycle(false)),
                    Key::Right if !column_move => return Some(ScreenKey::TabCycle(true)),
                    Key::Left if !column_move => return Some(ScreenKey::TabCycle(false)),
                    _ => {}
                }
            }
            if self.plugin_list {
                // ★ **다열 판은 한 열이 한 묶음**이다(설계 §4.3 `panel` · pytmux-126).
                //   정본 mdir 의 손 그대로 ←→ 가 한 열, PgUp/PgDn 이 한 판을 건넌다 —
                //   열 채움이 세로 우선이라 ↑↓ 만으로도 전부 닿지만, 열이 셋이면 끝까지
                //   가는 데 세 배가 걸린다.
                //   ⛔ 위쪽 상한은 여기서 안 건다 — 줄 수를 아는 것은 스펙을 든 뷰이고
                //      (`press_list` 도 같은 규약이다) 그리는 자리가 그 값을 자른다.
                let (per_col, cols) = self.plugin_grid;
                if cols > 1 && per_col > 0 {
                    match key {
                        Key::Left => {
                            self.selected = self.selected.saturating_sub(per_col);
                            return Some(ScreenKey::Consumed);
                        }
                        Key::Right => {
                            // `End` 가 두고 간 `usize::MAX` 위에서도 눌린다 — 넘치지 않게
                            // 포화한다(`press_settings` 와 같은 규약 · 검수 2026-09-05 G-2).
                            self.selected = self.selected.saturating_add(per_col);
                            return Some(ScreenKey::Consumed);
                        }
                        Key::PageUp => {
                            self.selected = self.selected.saturating_sub(per_col * cols);
                            return Some(ScreenKey::Consumed);
                        }
                        Key::PageDown => {
                            self.selected = self.selected.saturating_add(per_col * cols);
                            return Some(ScreenKey::Consumed);
                        }
                        _ => {}
                    }
                }
                return Some(self.press_list(key));
            }
            return Some(match key {
                Key::Up => {
                    self.scroll = self.scroll.saturating_sub(1);
                    ScreenKey::Consumed
                }
                Key::Down => {
                    self.scroll += 1;
                    ScreenKey::Consumed
                }
                Key::PageUp => {
                    self.scroll = self.scroll.saturating_sub(PAGE);
                    ScreenKey::Consumed
                }
                Key::PageDown => {
                    self.scroll += PAGE;
                    ScreenKey::Consumed
                }
                // 정본 글 판(`p4` 상세 `_TextView.on_key`)은 Home/End 로 처음·끝에 간다
                // (pytmux-613). 끝이 어디인지는 그리는 쪽이 안다 — `usize::MAX` 를 두면
                // 뷰가 내용 길이로 접는다(`settle_plugin_scroll`).
                Key::Home => {
                    self.scroll = 0;
                    ScreenKey::Consumed
                }
                Key::End => {
                    self.scroll = usize::MAX;
                    ScreenKey::Consumed
                }
                Key::Escape => {
                    self.close_top();
                    ScreenKey::Closed
                }
                // 정본에 이 규약을 갖는 화면은 `InfoScreen` 하나뿐이다(pytmux-273) —
                // 이 판(플러그인이 준 읽기 전용 화면, 예: usage 팝업)은 그 계열이 아니라
                // 모르는 키를 **삼킨다**(아무 일도 안 함). 관계없는 키를 눌렀다고 판이
                // 조용히 사라지면 사용자가 무엇을 잃었는지 모른다.
                _ => ScreenKey::Consumed,
            });
        }
        // 플러그인 관리 판은 **글자가 이름 검색**이다(정본 `PluginManagerScreen.on_key` ·
        // pytmux-591): `space` 는 토글(검색에 안 붙는다) · `backspace` 는 한 글자 지우기 ·
        // 찍히는 글자 하나는 검색에 붙이고 커서를 맨 위로(정본 `_rebuild` 의 `index = 0`).
        // `←`/`→` 는 정본에서 아무 일도 안 한다 — 종전에는 `press_settings` 를 타고
        // `AppliedDir` 를 내 **설정 판 같은 번호 줄의 값**을 바꿨다(덤으로 찾은 결함).
        if matches!(self.top(), Some(Screen::Plugins)) {
            match key {
                Key::Char(' ') => return Some(ScreenKey::Applied(self.selected)),
                Key::Char(c) if !c.is_control() => {
                    self.plugin_query.push(c);
                    self.selected = 0;
                    self.scroll = 0;
                    return Some(ScreenKey::Consumed);
                }
                Key::Backspace => {
                    if self.plugin_query.pop().is_some() {
                        self.selected = 0;
                        self.scroll = 0;
                    }
                    return Some(ScreenKey::Consumed);
                }
                Key::Left | Key::Right => return Some(ScreenKey::Consumed),
                _ => {}
            }
        }
        // 설정·플러그인·커서 판은 목록형이지만 `Enter` 가 화면을 안 닫는다(위 참조).
        if matches!(
            self.top(),
            Some(Screen::Settings | Screen::Plugins | Screen::Cursor)
        ) {
            return Some(self.press_settings(key));
        }
        // 목록형 화면은 **고르는** 화면이라 같은 키가 다른 일을 한다.
        if self.top().is_some_and(Self::is_list) {
            return Some(self.press_list_canon(key));
        }
        // 알림 이력은 **커서가 있는 읽기 판**이다(pytmux-539) — 굴리는 판도 고르는 판도
        // 아닌 셋째 손이라 따로 둔다.
        if matches!(self.top(), Some(Screen::Notices)) {
            return Some(self.press_notices(key));
        }
        match key {
            Key::Up => {
                self.scroll = self.scroll.saturating_sub(1);
                Some(ScreenKey::Consumed)
            }
            Key::Down => {
                self.scroll += 1;
                Some(ScreenKey::Consumed)
            }
            Key::PageUp => {
                self.scroll = self.scroll.saturating_sub(PAGE);
                Some(ScreenKey::Consumed)
            }
            Key::PageDown => {
                self.scroll += PAGE;
                Some(ScreenKey::Consumed)
            }
            // 정본 `InfoScreen._NAV_KEYS` 는 up/down/pageup/pagedown 과 **함께
            // home/end 를 먹는다**(pytmux-273 ①) — 우리는 그 넷만 받아 home/end 가
            // `_` 로 떨어져 판을 닫고 있었다. 닿는 화면: Keys·Version·ShellOutput·
            // RestartCheck·Hooks(전부 `canon_class` 가 InfoScreen).
            Key::Home
                if matches!(
                    self.top(),
                    Some(
                        Screen::Keys
                            | Screen::Version
                            | Screen::ShellOutput
                            | Screen::RestartCheck
                            | Screen::Hooks
                            | Screen::DebugStats
                            | Screen::Summary
                    )
                ) =>
            {
                self.scroll = 0;
                Some(ScreenKey::Consumed)
            }
            Key::End
                if matches!(
                    self.top(),
                    Some(
                        Screen::Keys
                            | Screen::Version
                            | Screen::ShellOutput
                            | Screen::RestartCheck
                            | Screen::Hooks
                            | Screen::DebugStats
                            | Screen::Summary
                    )
                ) =>
            {
                // 총 줄 수를 core 는 모른다(뷰가 그린다·`PageDown` 과 같은 경계) — 큰 값을
                // 넣어 두면 `skip()` 이 나머지를 전부 건너뛰어 사실상 "끝"이 된다.
                self.scroll = usize::MAX / 2;
                Some(ScreenKey::Consumed)
            }
            Key::Escape => {
                self.close_top();
                Some(ScreenKey::Closed)
            }
            // 나머지(InfoScreen 계열 등)는 정본 그대로 아무 키나 닫는다(규칙 2).
            _ => {
                self.close_top();
                Some(ScreenKey::Closed)
            }
        }
    }
}

impl Screens {
    /// 인자 폼의 키(패리티 G8v). **↑↓ 는 줄, ←→ 는 값**이다.
    ///
    /// 값은 **순환한다**(끝에서 한 번 더 누르면 처음으로). 선택지가 둘뿐인 자리가 많아
    /// 끝에서 막히면 `←`·`→` 중 어느 쪽이 살아 있는지 매번 시험해야 한다.
    fn press_options(&mut self, key: Key) -> ScreenKey {
        let rows = self.option_sel.len();
        match key {
            Key::Down if rows > 0 => {
                self.selected = (self.selected + 1).min(rows - 1);
                ScreenKey::Consumed
            }
            Key::Up => {
                self.selected = self.selected.saturating_sub(1);
                ScreenKey::Consumed
            }
            Key::Left | Key::Right => {
                let Some(options) = self.options else {
                    return ScreenKey::Consumed;
                };
                let row = self.selected.min(rows.saturating_sub(1));
                let Some(spec) = options.specs.get(row) else {
                    return ScreenKey::Consumed;
                };
                let count = spec.choices.len();
                if count > 0 && let Some(sel) = self.option_sel.get_mut(row) {
                    *sel = if key == Key::Right {
                        (*sel + 1) % count
                    } else {
                        (*sel + count - 1) % count
                    };
                }
                ScreenKey::Consumed
            }
            Key::Enter => {
                let picked = self.selected;
                self.close_top();
                ScreenKey::Chosen(picked)
            }
            Key::Escape => {
                self.close_top();
                ScreenKey::Closed
            }
            // ★ **모르는 키는 삼킨다**(pytmux-454 · 정본 `CommandOptionsScreen.on_key` 를
            //   AST 로 읽어 잡았다). 정본은 `escape`·`enter`·`←→` 넷만 `event.stop()` 하고
            //   그 밖의 키는 `ListView` 로 흘러가 **판을 안 닫는다** — 우리는 여기서
            //   닫고 있었다. pytmux-181·273 이 목록·설정 판에서 없앤 그 팔이다.
            _ => ScreenKey::Consumed,
        }
    }
}

impl Screens {
    /// 정보 팝업의 키(패리티 `InfoTabsScreen`).
    /// **←→ 탭 + 닫기 `[x]` · ↑↓ 항목 · Enter 실행/닫기 · 그 외 닫기.**
    ///
    /// # ↑↓ 가 스크롤이 아니라 «항목» 이다 (pytmux-373 ⑵·⑶)
    ///
    /// 정본은 이 판의 본문이 `ListView` 라 `↑↓` 가 **항목 커서**를 옮기고, 맨 위 항목
    /// 둘이 `▸ [c] 캡처 켜기/끄기`·`▸ [o] 기록 폴더 열기` 라는 **누를 수 있는 줄**이다.
    /// 우리는 그것을 흐린 글자 한 줄로 그리고 `↑↓` 는 글을 굴렸다 — 그래서 꼬리줄의
    /// `↑↓ 항목` 이 거짓이었고, 그 둘을 **키로 직접 치는 수밖에** 없었다.
    ///
    /// 커서가 예산 밖으로 나가면 뷰가 그만큼 굴린다(플러그인 목록 판과 같은 처방) —
    /// 곧 굴리기가 사라진 것이 아니라 **커서의 부수 효과**가 됐다.
    ///
    /// # 자리 셈
    ///
    /// 줄 수를 아는 것은 뷰다(탭마다 다르다). 그래서 여기서는 **한 칸씩 올리고 내리기만**
    /// 하고, 범위 맞추기는 [`place_info_cursor`](Screens::place_info_cursor) 가,
    /// `←→` 의 접기는 [`wrap_info_focus`](Screens::wrap_info_focus) 가 뷰에게서 수를
    /// 받아 한다(목록 화면의 `clamp_selection` 과 같은 규약).
    fn press_info_tabs(&mut self, key: Key) -> ScreenKey {
        match key {
            // ⛔ **여기서 옮기지 않는다** — 한 바퀴가 몇 칸인지는 뷰만 안다. 방향만
            //    적어 두고 `wrap_info_focus` 가 접는다(그 함수의 머리말).
            Key::Right | Key::Tab => {
                self.info_move = 1;
                ScreenKey::Consumed
            }
            Key::Left | Key::BackTab => {
                self.info_move = -1;
                ScreenKey::Consumed
            }
            Key::Up => {
                self.selected = self.selected.saturating_sub(1);
                ScreenKey::Consumed
            }
            Key::Down => {
                // `End` 가 두고 간 `usize::MAX` 위에서도 눌린다 — 포화한다(검수 G-2).
                self.selected = self.selected.saturating_add(1);
                ScreenKey::Consumed
            }
            Key::PageUp => {
                self.selected = self.selected.saturating_sub(INFO_TABS_PAGE);
                ScreenKey::Consumed
            }
            Key::PageDown => {
                self.selected = self.selected.saturating_add(INFO_TABS_PAGE);
                ScreenKey::Consumed
            }
            Key::Home => {
                self.selected = 0;
                ScreenKey::Consumed
            }
            Key::End => {
                // 끝이 몇 번째인지는 뷰가 안다 — `place_info_cursor` 가 잘라 준다.
                self.selected = usize::MAX;
                ScreenKey::Consumed
            }
            // `[x]` 에 포커스가 있으면 닫고, 아니면 **뷰가 판정한다**: 고른 줄이 동작
            // 단추면 그 동작을 돌리고(판은 그대로), 그냥 줄이면 닫는다(정본과 같은 손).
            // ⛔ 여기서 닫아 버리면 동작 단추를 눌러도 판이 사라져 결과를 볼 곳이 없다.
            // 정본은 `enter` 와 `space` 를 같은 팔에 둔다 — 목록에서 손이 가는 두 키다.
            Key::Enter | Key::Char(' ') => {
                if self.info_close {
                    self.close_top();
                    ScreenKey::Closed
                } else {
                    ScreenKey::Applied(self.selected)
                }
            }
            _ => {
                self.close_top();
                ScreenKey::Closed
            }
        }
    }

    /// 작성창의 키(패리티 `e_ins`). 편집은 [`crate::editor`] 가 하고 여기서는 **화면이
    /// 어떻게 되는가**만 옮긴다.
    ///
    /// 닫는 길이 둘이고 뜻이 다르다: `Enter` 는 쓴 것을 패널에 넣고, `Esc` `Esc` 는 안
    /// 넣는다. **어느 쪽이든 초안은 남긴다** — `Esc` 는 "안 넣겠다"이지 "버리겠다"가 아니다.
    fn press_compose(&mut self, key: Key, mods: Mods) -> ScreenKey {
        let Some(editor) = self.editor.as_mut() else {
            // 버퍼 없이 화면만 떠 있는 상태는 만들지 않는다(`open_compose` 가 늘 함께
            // 세운다). 그래도 여기 오면 닫는 편이 키를 삼킨 채 굳는 것보다 낫다.
            self.close_top();
            return ScreenKey::Closed;
        };
        match editor.press(key, mods) {
            crate::editor::EditorKey::Consumed => ScreenKey::Consumed,
            crate::editor::EditorKey::Inject => {
                let text = editor.text();
                self.compose_draft = text.clone();
                self.close_compose();
                ScreenKey::Injected(text)
            }
            crate::editor::EditorKey::Cancel => {
                self.compose_draft = editor.text();
                self.close_compose();
                ScreenKey::Closed
            }
            // 팔레트를 **위에 얹는다** — 작성창은 스택에 남고, 거기서 무엇을 실행하든
            // 끝나면 다시 작성창이 최상단이다(파이썬 `open_command` 와 같다).
            crate::editor::EditorKey::OpenPalette => {
                self.open_palette();
                ScreenKey::Consumed
            }
            crate::editor::EditorKey::Copy(text) => ScreenKey::CopyText(text),
            crate::editor::EditorKey::Paste => ScreenKey::PasteClipboard,
        }
    }

    /// 작성창을 닫으면서 버퍼도 치운다. 안 치우면 다음에 열 때 지난 커서·선택이 살아난다.
    fn close_compose(&mut self) {
        self.editor = None;
        self.close_top();
    }
}

/// 팔레트 **선택지 모드**의 지금 모습(pytmux-634 · 정본 `PromptScreen._choices`/`_choice_sel`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PaletteChoices {
    /// 명령 이름(소문자 — 정본 `_hint_cmd`).
    pub cmd: String,
    /// `(보임, 값)` — 보임은 이미 번역했다.
    pub choices: Vec<(String, String)>,
    /// 강조된 자리.
    pub pick: usize,
}

impl PaletteChoices {
    /// `Enter` 가 실행할 줄 — 정본 `_run_choice`: 값이 비면(토글·보이는 영역) 이름만.
    pub fn line(&self) -> String {
        match self.choices.get(self.pick) {
            Some((_, v)) if !v.is_empty() => format!("{} {v}", self.cmd),
            _ => self.cmd.clone(),
        }
    }
}

/// 목록 판의 항해 키가 정본에서 **무엇을 하나**(pytmux-636) — 정본 화면이 쓰는 목록 위젯이 정한다.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ListNav {
    /// 맨 `ListView`(Textual 8.2.5 — 그 `BINDINGS` 는 enter/up/down 뿐): `Home`·`End`·`PgUp`·
    /// `PgDn` 은 `ScrollableContainer` 의 `scroll_*`/`page_*` — **글만 굴리고 커서는 제자리**,
    /// `↑↓` 는 끝에서 멈춘다, `Tab` 은 포커스 이동(판에 포커스가 하나라 무동작).
    Scroll,
    /// `_CycleListView`: `↑↓` 는 끝에서 **돈다**, `Home`/`End` = 커서 처음/끝, `PgUp`/`PgDn` =
    /// 커서 ± 보이는 줄 수(끝에서 멈춘다).
    Cycle,
    /// 그 밖(정본 짝이 맨 목록 위젯이 아닌 판 — 팔레트·메뉴·프리셋·플러그인 판) — 종전 손.
    Legacy,
}

impl ListNav {
    /// 판 → 정본 목록 위젯의 손. 답지는 `gen_screen_keys.py` 의 `list_nav` 칸이고
    /// `screen_key_conformance` 가 이 표와 맞댄다.
    pub fn of(screen: Screen) -> ListNav {
        match screen {
            // ChooseTreeScreen · ChooseBufferScreen · ChooseLayoutScreen · MergeRemoteTabScreen
            Screen::Tree | Screen::Buffers | Screen::SavedLayouts | Screen::MergeRemote => {
                ListNav::Scroll
            }
            // TabSwitcherScreen · SearchResultsScreen 은 `_CycleListView` 다.
            Screen::Tabs | Screen::SearchResults => ListNav::Cycle,
            _ => ListNav::Legacy,
        }
    }
}

impl Screens {
    /// 탭 스위처의 탭 줄 자리를 넣는다(뷰가 키를 먹기 직전 · `set_list_view` 와 같은 때).
    pub fn set_list_heads(&mut self, heads: Vec<usize>) {
        self.list_heads = heads;
    }

    /// 목록 판의 키 — 정본 목록 위젯의 손([`ListNav`])으로 가른다(pytmux-636).
    fn press_list_canon(&mut self, key: Key) -> ScreenKey {
        let Some(screen) = self.top() else {
            return self.press_list(key);
        };
        // 레이아웃 프리셋: 정본은 `select-layout` 의 **인자 폼**이라 `←→` 가 값을 돌린다(제목도
        // 「←→ 값 · Enter 실행」 이다 · pytmux-655). 우리 판은 목록이라 `←→` 를 «앞·다음 값» 으로
        // 받는다(돌아간다 — 정본 인자 폼의 순환과 같다). `↑↓` 는 종전대로 더 받는다.
        if screen == Screen::Layouts && matches!(key, Key::Left | Key::Right) {
            let n = self.list_total;
            if n == 0 {
                return self.press_list(if key == Key::Right { Key::Down } else { Key::Up });
            }
            let last = n - 1;
            let cur = self.selected.min(last);
            self.selected = match key {
                Key::Right => if cur >= last { 0 } else { cur + 1 },
                _ => if cur == 0 { last } else { cur - 1 },
            };
            self.follow_cursor();
            return ScreenKey::Consumed;
        }
        match ListNav::of(screen) {
            ListNav::Legacy => self.press_list(key),
            ListNav::Scroll => match key {
                Key::Down => {
                    self.selected = self.selected.saturating_add(1);
                    if self.list_total > 0 {
                        self.selected = self.selected.min(self.list_total - 1);
                    }
                    self.follow_cursor();
                    ScreenKey::Consumed
                }
                Key::Up => {
                    self.selected = self.selected.saturating_sub(1);
                    self.follow_cursor();
                    ScreenKey::Consumed
                }
                // 정본: 포커스 이동 — 판의 포커스가 하나뿐이라 아무 일도 없다.
                Key::Tab | Key::BackTab => ScreenKey::Consumed,
                Key::Home => {
                    self.scroll = 0;
                    ScreenKey::Consumed
                }
                Key::End => {
                    self.scroll = self.max_list_top();
                    ScreenKey::Consumed
                }
                Key::PageUp => {
                    self.scroll = self.scroll.saturating_sub(self.list_rows.max(1));
                    ScreenKey::Consumed
                }
                Key::PageDown => {
                    self.scroll =
                        self.scroll.saturating_add(self.list_rows.max(1)).min(self.max_list_top());
                    ScreenKey::Consumed
                }
                _ => self.press_list(key),
            },
            ListNav::Cycle => {
                let n = self.list_total;
                let last = n.saturating_sub(1);
                let cur = self.selected.min(last);
                match key {
                    Key::Down if n > 0 => {
                        self.selected = if cur >= last { 0 } else { cur + 1 };
                    }
                    Key::Up if n > 0 => {
                        self.selected = if cur == 0 { last } else { cur - 1 };
                    }
                    Key::Home => self.selected = 0,
                    Key::End if n > 0 => self.selected = last,
                    Key::PageUp => self.selected = cur.saturating_sub(self.list_rows.max(1)),
                    Key::PageDown if n > 0 => {
                        self.selected = cur.saturating_add(self.list_rows.max(1)).min(last);
                    }
                    // 탭 스위처: 탭 줄만 돈다(정본 `action_cycle` — 다음 탭 줄, 없으면 첫 탭 줄).
                    // 탭 줄을 아직 못 받았으면(뷰가 안 넣었다) 줄마다 탭이라고 본다 — 종전 손.
                    Key::Tab | Key::BackTab if screen == Screen::Tabs && self.list_heads.is_empty() => {
                        return self.press_list(key);
                    }
                    Key::Tab | Key::BackTab if screen == Screen::Tabs => {
                        let heads = &self.list_heads;
                        self.selected = if key == Key::Tab {
                            heads.iter().copied().find(|&i| i > cur).unwrap_or(heads[0])
                        } else {
                            heads
                                .iter()
                                .rev()
                                .copied()
                                .find(|&i| i < cur)
                                .unwrap_or(heads[heads.len() - 1])
                        };
                    }
                    // 검색 결과: 포커스 이동 — 판의 포커스가 하나뿐이라 아무 일도 없다.
                    Key::Tab | Key::BackTab => {}
                    // 줄 수를 아직 못 받았으면(뷰가 `set_list_view` 를 안 불렀다) 종전 손.
                    Key::Down | Key::Up | Key::End | Key::PageDown => {
                        return self.press_list(key);
                    }
                    _ => return self.press_list(key),
                }
                self.follow_cursor();
                ScreenKey::Consumed
            }
        }
    }

    /// 목록형 화면의 키. 파이썬 클라의 탭 스위처와 같은 동선이다.
    ///
    /// `Tab`/`↓` 다음 · `Shift+Tab`/`↑` 이전 · `Enter` 확정 · 그 외 취소.
    /// **확정과 취소를 가르는 것이 요점**이다 — 고르는 동안에는 아무 일도 일어나지 않고,
    /// `Esc` 로 나가면 원래 탭이 그대로다(파이썬 클라와 같다).
    fn press_list(&mut self, key: Key) -> ScreenKey {
        match key {
            Key::Down | Key::Tab => {
                self.selected = self.selected.saturating_add(1);
                ScreenKey::Consumed
            }
            Key::Up | Key::BackTab => {
                self.selected = self.selected.saturating_sub(1);
                ScreenKey::Consumed
            }
            Key::Enter => {
                let picked = self.selected;
                self.close_top();
                ScreenKey::Chosen(picked)
            }
            // 항해 키 넷 — 정본에 있는 것을 여기도 준다(pytmux-417 ①). 정본 ncd 는
            // `home`/`end`/`pageup`/`pagedown` 을 다 받고 힌트에도 적어 둔다
            // (`plugins/ncd/screen.py`). 종전에 이 넷은 아래 `_` 로 떨어져 **삼켜졌고**,
            // 그래서 증상이 「닫힌다」가 아니라 「아무 일도 안 난다」였다.
            // ⚠ 이것은 ncd 만의 일이 아니다 — `press_list` 를 지나는 **모든 목록형
            //   플러그인 판**이 같이 안 먹고 있었다. 한 함수라 한 번에 낫는다.
            // ★ pytmux-273 이 「모르는 키가 판을 닫는다」를 없앴고(닫힘→삼킴),
            //   pytmux-374 가 설정 판에 이 넷의 **뜻**을 넣었다. 목록형은 첫 절반만
            //   받고 둘째 절반을 못 받은 자리였다.
            Key::Home => {
                self.selected = 0;
                ScreenKey::Consumed
            }
            Key::End => {
                // 끝이 몇 번째인지는 **뷰가 안다** — 여기서 `usize::MAX` 를 두면 그리는
                // 쪽이 목록 길이로 자른다(`press_settings`·`press_info_tabs` 와 같은 규약).
                self.selected = usize::MAX;
                ScreenKey::Consumed
            }
            Key::PageUp => {
                self.selected = self.selected.saturating_sub(PAGE);
                ScreenKey::Consumed
            }
            Key::PageDown => {
                self.selected = self.selected.saturating_add(PAGE);
                ScreenKey::Consumed
            }
            Key::Escape => {
                self.close_top();
                ScreenKey::Closed
            }
            // 목록형 화면은 정본 `InfoScreen` 계열이 아니다(pytmux-181·273) — 관계없는
            // 키(문자 키·좌우 등)를 눌렀다고 조용히 닫히면 사용자가 의도치 않게 화면을
            // 잃는다. 정의된 키가 아니면 **삼킨다**.
            _ => ScreenKey::Consumed,
        }
    }
}

/// 떠 있는 판 **안의** 클릭 대상.
///
/// # 왜 core 가 아나
///
/// 자리는 뷰(레이아웃)가 재지만 **뜻은 여기서 정한다** — 크롬 클릭(`chrome::ClickTarget`)과
/// 같은 갈림이다. 두 뷰가 각자 해석하면 "설정 탭을 눌렀을 때 무슨 일이 나나"가 클라마다
/// 달라진다.
///
/// # 왜 이 넷뿐인가
///
/// 판 안에서 **키로 할 수 있는 일과 같은 것**만 둔다. 클릭이 키보다 더 할 수 있으면 그건
/// 도움말이 거짓말이 되는 길이다.
/// 명령 한 줄을 **이름과 인자**로 가른다 — 첫 공백에서 자른다.
///
/// # 왜 이 규칙의 주인이 core 인가 (pytmux-7)
///
/// 같은 줄을 세 곳이 읽는다: 팔레트가 거를 이름 · 훅이 돌릴 명령([`crate::hooks::resolve`])
/// · 뷰가 색을 달리 칠할 두 조각. 자리마다 자르면 **팔레트 목록과 입력줄이 갈린다** —
/// 사용자에게는 "이름은 맞는데 안 걸린다"로 보이고 그건 조용한 어긋남이다.
///
/// ⚠ 인자 쪽은 **더 안 쪼갠다**. 여러 낱말이면 통째로 하나다(`run-shell echo hi`) —
/// "무엇이 값인가"는 명령마다 다르고 그 지식은 여기 없다.
pub fn split_first_space(line: &str) -> (&str, &str) {
    match line.find(' ') {
        Some(i) => (&line[..i], line[i + 1..].trim_start()),
        None => (line, ""),
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PanelTarget {
    /// 설정 화면 왼쪽 세로 탭 `i` 번째(`config::SETTINGS_CATS` 의 자리).
    SettingsCat(usize),
    /// 팔레트 카테고리 탭 `i` 번째(0 = `전체`).
    PaletteTab(usize),
    /// Status 판(정보 탭) `i` 번째. 키로는 `←→` 가 같은 일을 한다(pytmux-9 ⑶).
    InfoTab(usize),
    /// Status 판의 **닫기** — 오른쪽 위 `[x]` 와 바닥 「닫기」 막대 둘이 같은 표적이다
    /// (정본 `itclose`·`itclosebtn` · pytmux-373 ⑵·⑷).
    InfoClose,
    /// 메뉴 막대의 `i` 번째 칸.
    MenuBar(usize),
    /// 열린 목록의 `row` 번째 줄.
    Row(usize),
    /// 확인 화면의 버튼([`CONFIRM_YES`]/[`CONFIRM_NO`]).
    ConfirmButton(usize),
    /// 설정 화면의 `row` 번째 줄 — **고르기만** 한다(§10-21ⓣ).
    ///
    /// [`Row`](PanelTarget::Row) 과 갈라 두는 이유: 저쪽은 고르고 **곧장 `Enter`** 인데,
    /// 설정에서 그러면 이름을 눌렀을 뿐인데 값이 바뀐다. 값을 바꾸는 것은 값칸의 일이다.
    SettingRow(usize),
    /// 설정 값칸의 **화살표**(스테퍼 `‹`·`›`) 또는 토글을 눌렀다 — 평소 `←→` 와 같은 길.
    SettingStep { row: usize, forward: bool },
    /// 설정 값칸의 **낱말을 직접 찍었다**(셀렉터).
    ///
    /// 키에는 없는 길이다: 화살표는 한 칸씩 도는데 마우스는 목표를 바로 가리킬 수 있다.
    /// 그래도 **값을 정하는 것은 core** 다([`crate::config::setting_pick_at`]) — 뷰는
    /// "몇 번째 낱말을 눌렀나"만 넘긴다.
    SettingChoice { row: usize, index: usize },
    /// 판 안 **단추**(§10-21ⓓ3 — 재시작 점검 판의 「지금 재시작」).
    ///
    /// 무엇이 일어나는지는 [`crate::Action`] 이 그대로 들고 있다 — 클릭에만 있는
    /// 지름길이 아니라 **팔레트·키가 이미 가는 그 길**이다. 그래서 확인 화면이나 드라이런
    /// 게이트를 건너뛰는 갈래가 생기지 않는다.
    Button(crate::Action),
}

/// 판 안 클릭이 그다음 **무엇이 되는가**.
///
/// 뜻을 bool 하나로 적던 자리다("`Enter` 를 태울까"). 설정 값칸이 생기면서 갈래가
/// 넷이 됐고, bool 로는 "←로 한 칸"과 "세 번째 낱말"을 구분할 수 없다.
///
/// ★ 갈래가 늘어도 **실행 경로는 키와 한 벌**이다 — 아래 셋 다 키가 이미 가는 길이고
/// (`Enter`·`←→`·값 고르기), 클릭에만 있는 지름길은 없다.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PanelEffect {
    /// 커서만 옮겼다.
    Moved,
    /// 평소 `Enter` 경로를 그대로 탄다.
    Enter,
    /// 평소 `←→` 경로를 그대로 탄다(`true` = 오른쪽).
    Dir(bool),
    /// 설정 줄 `row` 의 `index` 번째 값을 골랐다 — 키의 값 고르기와 같은 표를 지난다.
    Pick { row: usize, index: usize },
    /// 판 안 단추를 눌렀다 — **평소 액션 경로**를 그대로 탄다(팔레트·키와 같은 길).
    Act(crate::Action),
}

impl Screens {
    /// 판 안을 클릭했다 — **커서를 그리로 옮기고**, 이어서 무엇이 되는지를 돌려준다.
    ///
    /// 클릭을 "옮기고 누르기"로 쪼개는 이유: 실행 경로가 키와 **한 벌**이 된다. 클릭에만
    /// 있는 지름길을 만들면 확인 화면을 건너뛰거나(파괴적 동작!) 층을 잘못 들어가는
    /// 갈래가 생긴다.
    pub fn panel_click(&mut self, target: PanelTarget) -> PanelEffect {
        match target {
            // §10-21ⓣ — 이름칸을 눌렀다. **값은 안 건드린다**(그건 값칸의 일이다).
            PanelTarget::SettingRow(row) => {
                self.selected = row;
                PanelEffect::Moved
            }
            PanelTarget::SettingStep { row, forward } => {
                self.selected = row;
                PanelEffect::Dir(forward)
            }
            PanelTarget::SettingChoice { row, index } => {
                self.selected = row;
                PanelEffect::Pick { row, index }
            }
            PanelTarget::SettingsCat(i) => {
                // 사이드바는 코어 분류 **뒤에 플러그인 분류**가 이어진 목록이다(정본과
                // 같은 차례) — 정적 표만 보면 `Claude` 탭 클릭이 조용히 무시된다.
                // 맨 끝 «키» 탭도 같은 목록에 든다(pytmux-592).
                let cats = self.settings_cats();
                let Some(cat) = cats.get(i) else {
                    return PanelEffect::Moved;
                };
                if let Some(row) = self.settings_cat_first(cat) {
                    self.selected = row;
                    // 정본 `_jump_to_cat` 은 그 분류의 첫 줄을 창의 맨 위로 굴린다.
                    self.scroll = row.min(self.max_list_top());
                }
                PanelEffect::Moved
            }
            PanelTarget::PaletteTab(i) => {
                if i > self.plugins.palette_cats().len() {
                    return PanelEffect::Moved;
                }
                self.palette_tab = i;
                self.selected = 0;
                PanelEffect::Moved
            }
            PanelTarget::InfoTab(i) => {
                // 탭 수는 뷰가 안다(내용이 정한다 — REC 탭은 플러그인이 있을 때만 선다).
                // 그래서 여기서는 자리만 세우고, 범위 맞추기는 `wrap_info_focus` 가 한다.
                self.info_tab = i;
                self.info_close = false;
                self.info_move = 0;
                self.scroll = 0;    // 다른 탭의 스크롤 자리를 물려받으면 빈 화면이 뜬다
                self.info_fresh = true;    // 커서도 그 탭의 첫 내용 줄로
                PanelEffect::Moved
            }
            // 오른쪽 위 `[x]` 와 바닥 「닫기」 막대 — **평소 `Enter` 경로**를 그대로 탄다
            // (클릭에만 있는 지름길을 안 만든다). 포커스를 먼저 그리로 옮기므로 그
            // `Enter` 는 위 갈래에서 닫기가 된다.
            PanelTarget::InfoClose => {
                self.info_close = true;
                self.info_move = 0;
                PanelEffect::Enter
            }
            PanelTarget::MenuBar(i) => {
                if self.top() == Some(Screen::Menu) && i < self.menu_bar_labels().len() {
                    if self.menu_list_open && i == self.menu_bar_index {
                        self.close_menu_list();
                    } else {
                        self.open_menu_list(i);
                    }
                }
                PanelEffect::Moved
            }
            PanelTarget::Row(row) => {
                if self.top() == Some(Screen::Menu)
                    && !self.menu_rows().get(row).is_some_and(crate::MenuRow::selectable)
                {
                    return PanelEffect::Moved;
                }
                self.selected = row;
                PanelEffect::Enter
            }
            PanelTarget::ConfirmButton(button) => {
                self.confirm_pick = button.min(CONFIRM_NO);
                PanelEffect::Enter
            }
            // 판을 **닫지 않는다** — 재시작 점검은 누른 결과(드라이런 결과·알림)를 그
            // 자리에서 다시 보이는 판이다. 닫으면 방금 무엇이 됐는지 볼 곳이 없다.
            PanelTarget::Button(action) => PanelEffect::Act(action),
        }
    }

    /// 펼친 기존 그룹의 키. 메뉴 머리줄을 그리는 뷰가 쓴다.
    pub fn menu_group(&self) -> Option<&'static str> {
        if !self.menu_list_open() {
            return None;
        }
        crate::keymap::menu_bar(self.plugins.menu_items.len())
            .get(self.menu_bar_index)
            .copied()
            .filter(|group| *group != "pytmux")
    }

    /// 메뉴 막대에 그릴 이름들(로케일 적용).
    pub fn menu_bar_labels(&self) -> Vec<&'static str> {
        crate::keymap::menu_bar(self.plugins.menu_items.len())
            .into_iter()
            .map(|group| if group == "pytmux" { group } else { crate::menu_group_label(group) })
            .collect()
    }

    /// 메뉴 막대에서 고른 칸.
    pub fn menu_bar_index(&self) -> usize {
        self.menu_bar_index
    }

    /// 막대 아래 목록이 떠 있나.
    pub fn menu_list_open(&self) -> bool {
        self.top() == Some(Screen::Menu) && self.menu_list_open
    }

    /// 열린 목록의 줄들. 뷰는 `Enter` 전에 받아 두고 `Chosen` 의 번호로 줄을 찾는다.
    pub fn menu_rows(&self) -> Vec<crate::MenuRow> {
        if self.menu_list_open() {
            crate::keymap::menu_bar_rows(self.menu_bar_index, self.plugins.menu_items.len())
        } else {
            Vec::new()
        }
    }

    /// 열린 목록의 줄 커서.
    pub fn menu_cursor(&self) -> Option<usize> {
        self.menu_list_open().then_some(self.selected)
    }

    /// 목록을 펼쳐 둔 동안에만 마우스가 가리킨 막대 칸으로 옮긴다.
    pub fn menu_bar_hover(&mut self, i: usize) {
        if self.menu_list_open() && i != self.menu_bar_index && i < self.menu_bar_labels().len() {
            self.open_menu_list(i);
        }
    }

    /// 플러그인이 준 화면을 연다. `is_list` 면 고르는 화면, 아니면 읽는 화면이다.
    ///
    /// 이미 떠 있으면 **다시 열지 않는다** — 같은 판의 갱신(목록 새로고침)이 스크롤과
    /// 선택을 0 으로 되돌리면 사용자는 자기가 보던 자리를 잃는다.
    pub fn open_plugin_view(&mut self, is_list: bool) {
        self.plugin_list = is_list;
        if self.top() != Some(Screen::PluginView) {
            self.open(Screen::PluginView);
        }
    }

    /// 다열 판의 기하를 넣는다 — `(열당 줄 수, 열 수)`. 다열이 아니면 `(0, 1)`.
    ///
    /// ⛔ 여기서 커서를 안 건드린다. 창이 좁아져 열이 줄었다고 골라 둔 줄이 움직이면
    /// 사용자는 리사이즈만 했는데 다른 것을 지우게 된다.
    pub fn set_plugin_grid(&mut self, per_col: usize, cols: usize) {
        self.plugin_grid = (per_col, cols.max(1));
    }

    /// 그 판의 띠에 뷰 탭이 몇인지 넣는다(pytmux-516). 띠가 없으면 `0`.
    ///
    /// `set_plugin_grid` 와 같은 때(키를 먹기 직전)에 넣는다 — 띠는 판마다 다르고
    /// 같은 `PluginView` 변형이 그 판들을 다 맡으므로 열 때 한 번으로는 낡는다.
    pub fn set_plugin_tabs(&mut self, count: usize) {
        self.plugin_tabs = count;
    }

    /// 그 판의 **타이핑 찾기** 선언과 줄 이름들을 넣는다(pytmux-611·612). 선언이 없으면
    /// `None` — 그 판의 표 밖 글자는 종전대로 삼킨다.
    ///
    /// `set_plugin_grid` 와 같은 때(키를 먹기 직전)에 넣는다. 선언이 사라지면(다른 판으로
    /// 바뀌었다) 친 글자도 버린다 — 남기면 다음 판의 첫 글자가 옛 질의에 붙는다.
    pub fn set_plugin_find(&mut self, cfg: Option<PluginFind>, names: Vec<String>) {
        if cfg.is_none() {
            self.plugin_find.clear();
            self.plugin_find_asked.clear();
        }
        self.plugin_find_cfg = cfg;
        self.plugin_find_names = names;
    }

    /// 지금까지 친 찾기 글자(비면 찾는 중이 아니다) — 그리는 쪽이 꼬리줄에 보인다.
    pub fn plugin_find(&self) -> &str {
        &self.plugin_find
    }

    /// 찾기 글자를 버린다 — 스펙이 묶은 액션 키가 나갔을 때(정본 `_set_find("")`).
    pub fn clear_plugin_find(&mut self) {
        self.plugin_find.clear();
    }

    /// 이 키가 **찾는 중의 찾기 몫**인가 — 그러면 스펙의 키 표보다 먼저다.
    ///
    /// 정본 mdir 의 `Backspace` 는 찾는 중이면 한 글자 지우기이고 아니면 상위 디렉터리다
    /// (`_MdirView.on_key`). 뷰는 스펙의 `backspace` 를 먼저 보므로, 이 물음 없이는 찾는
    /// 중의 Backspace 가 디렉터리를 바꾼다.
    pub fn plugin_find_owns(&self, key: Key, mods: Mods) -> bool {
        if mods != Mods::NONE || self.plugin_find.is_empty() || self.plugin_find_cfg.is_none() {
            return false;
        }
        match key {
            Key::Backspace => true,
            Key::Escape => self.plugin_find_cfg.as_ref().is_some_and(|c| c.esc_clears),
            _ => false,
        }
    }

    /// 타이핑 찾기 판에서의 키 — 찾기가 먹었으면 `Some`, 아니면 `None`(종전 길로).
    fn press_plugin_find(&mut self, key: Key) -> Option<ScreenKey> {
        let cfg = self.plugin_find_cfg.clone()?;
        match key {
            Key::Char(c) if !c.is_control() => {
                if cfg.reserved.contains(c) {
                    return Some(ScreenKey::Consumed);
                }
                self.plugin_find.push(c);
                Some(self.plugin_find_jump(&cfg))
            }
            Key::Backspace if !self.plugin_find.is_empty() => {
                self.plugin_find.pop();
                Some(self.plugin_find_jump(&cfg))
            }
            Key::Escape if cfg.esc_clears && !self.plugin_find.is_empty() => {
                self.plugin_find.clear();
                Some(ScreenKey::Consumed)
            }
            // 그 밖의 키(이동·Enter·Esc)는 **찾기를 지우고** 제 일을 한다(정본
            // `_set_find("")`·`_reset_find()`).
            _ => {
                self.plugin_find.clear();
                self.plugin_find_asked.clear();
                None
            }
        }
    }

    /// 친 글자로 뛴다. 이 판 안에 없고 선언이 허락하면 서버에 물으라고 돌려준다.
    fn plugin_find_jump(&mut self, cfg: &PluginFind) -> ScreenKey {
        if self.plugin_find.is_empty() {
            return ScreenKey::Consumed;
        }
        if let Some(i) = typeahead_jump(&self.plugin_find_names, self.selected, &self.plugin_find) {
            self.selected = i;
            return ScreenKey::Consumed;
        }
        if cfg.ask_min > 0
            && self.plugin_find.chars().count() >= cfg.ask_min
            && self.plugin_find != self.plugin_find_asked
        {
            self.plugin_find_asked = self.plugin_find.clone();
            return ScreenKey::FindMiss(self.plugin_find.clone());
        }
        ScreenKey::Consumed
    }

    /// 알림 이력에서 그 줄이 **펼쳐져** 있나(pytmux-539).
    pub fn notice_open(&self, row: usize) -> bool {
        self.notice_open.contains(&row)
    }

    /// 알림 이력의 키(pytmux-539) — 정본 `NoticeHistoryScreen` 과 같은 손.
    ///
    /// 정본은 `ListView` 라 **커서**가 있고(`↑↓`·`PgUp/PgDn`·`Home/End` — `_NoticeList`
    /// 가 스크롤 바인딩을 커서 이동으로 덮는다), `c` 가 고른 알림의 전문을 복사하며
    /// `Enter` 가 그 줄을 펼치고 접는다(`on_list_view_selected`). `Esc` 만 닫고 그 밖의
    /// 키는 **무시한다**(pytmux-273 ②). 종전 우리 판은 커서 없이 굴리기만 했고 `c`·`Enter`
    /// 가 없었다 — `interaction.rs` 가 「닫기 여부 축 밖의 기능 공백」으로 적어 둔 그 둘이다.
    fn press_notices(&mut self, key: Key) -> ScreenKey {
        match key {
            Key::Up => {
                self.selected = self.selected.saturating_sub(1);
                ScreenKey::Consumed
            }
            Key::Down => {
                self.selected = self.selected.saturating_add(1);
                ScreenKey::Consumed
            }
            Key::PageUp => {
                self.selected = self.selected.saturating_sub(PAGE);
                ScreenKey::Consumed
            }
            Key::PageDown => {
                self.selected = self.selected.saturating_add(PAGE);
                ScreenKey::Consumed
            }
            Key::Home => {
                self.selected = 0;
                ScreenKey::Consumed
            }
            Key::End => {
                // 끝이 몇 번째인지는 뷰가 안다(`press_list` 와 같은 규약).
                self.selected = usize::MAX;
                ScreenKey::Consumed
            }
            Key::Enter => {
                let row = self.selected;
                if !self.notice_open.remove(&row) {
                    self.notice_open.insert(row);
                }
                ScreenKey::Consumed
            }
            Key::Char('c') => ScreenKey::CopyRow(self.selected),
            Key::Escape => {
                self.notice_open.clear();
                self.close_top();
                ScreenKey::Closed
            }
            // 정본은 모르는 키를 무시한다(pytmux-273 ②) — 닫지 않는다.
            _ => ScreenKey::Consumed,
        }
    }

    /// 서버가 부는 플러그인 표면을 갈아 끼운다(뷰가 상태 변화 때 부른다).
    ///
    /// 값이 그대로면 아무것도 안 한다 — 매 프레임 부르는 자리라, 같은 값을 다시 넣어
    /// 화면 상태(고른 줄 등)를 흔들 이유가 없다.
    pub fn set_plugins(&mut self, surface: crate::plugins::PluginSurface) {
        if self.plugins != surface {
            let old_count = self.plugins.menu_items.len();
            let new_count = surface.menu_items.len();
            self.plugins = surface;
            if self.top() == Some(Screen::Menu) && old_count != new_count {
                let old_bar = crate::keymap::menu_bar(old_count);
                let new_bar = crate::keymap::menu_bar(new_count);
                let group = old_bar[self.menu_bar_index];
                if let Some(i) = new_bar.iter().position(|&item| item == group) {
                    self.menu_bar_index = i;
                    if group == "plugin" && self.menu_list_open {
                        self.clamp_selection(new_count);
                        self.follow_cursor();
                    }
                } else {
                    self.menu_bar_index = new_bar.len() - 1;
                    self.close_menu_list();
                }
            }
        }
    }

    /// 지금 아는 플러그인 표면.
    pub fn plugins(&self) -> &crate::plugins::PluginSurface {
        &self.plugins
    }

    // ── 설정 판의 줄 전체(코어 · 플러그인 · «키» 탭 — pytmux-592) ────────────────

    /// «키» 탭의 줄을 넣는다(뷰가 설정 판을 열 때 `keymap::key_help_lines(binds)`).
    pub fn set_settings_key_rows(&mut self, rows: Vec<(String, String)>) {
        self.key_rows = rows;
    }

    /// 설정 판의 **전체 줄 수** — 코어 + 플러그인 + «키» 탭.
    pub fn settings_total(&self) -> usize {
        self.plugins.settings_len() + self.key_rows.len()
    }

    /// 그 줄이 «키» 탭의 줄이면 `(키, 하는 일)`.
    pub fn settings_key_row(&self, row: usize) -> Option<&(String, String)> {
        self.key_rows.get(row.checked_sub(self.plugins.settings_len())?)
    }

    /// «키» 탭의 줄인가.
    pub fn is_key_row(&self, row: usize) -> bool {
        self.settings_key_row(row).is_some()
    }

    /// 설정 **사이드바 차례** — 정본 `cat_order` 그대로(코어 · 플러그인 분류 · 맨 끝 `키`).
    pub fn settings_cats(&self) -> Vec<&str> {
        let mut cats = self.plugins.setting_cats();
        if !self.key_rows.is_empty() {
            cats.push(crate::config::KEYS_CAT);
        }
        cats
    }

    /// `row` 번째 줄이 속한 분류의 사이드바 번호.
    pub fn settings_cat_of(&self, row: usize) -> Option<usize> {
        if self.is_key_row(row) {
            return Some(self.settings_cats().len() - 1);
        }
        self.plugins.setting_cat_of(row)
    }

    /// 그 분류의 첫 줄(사이드바 클릭·`Tab` 이 뛸 곳 — 정본 `_cat_first`).
    pub fn settings_cat_first(&self, cat: &str) -> Option<usize> {
        if cat == crate::config::KEYS_CAT && !self.key_rows.is_empty() {
            return Some(self.plugins.settings_len());
        }
        self.plugins.setting_cat_first(cat)
    }

    /// `Tab`/`Shift+Tab` 으로 분류를 넘길 때 갈 줄. 끝에서 돈다(정본 `% len`).
    pub fn settings_cat_step(&self, row: usize, forward: bool) -> usize {
        let cats = self.settings_cats();
        if cats.is_empty() {
            return row;
        }
        let now = self.settings_cat_of(row).unwrap_or(0);
        let len = cats.len();
        let next = if forward { (now + 1) % len } else { (now + len - 1) % len };
        self.settings_cat_first(cats[next]).unwrap_or(row)
    }

    // ── 저장된 레이아웃 판(pytmux-623 · 정본 `ChooseLayoutScreen`) ───────────────

    /// 서버가 준 저장 슬롯 이름으로 판을 연다. `new` 면 새 탭으로, 아니면 지금 탭을 덮어쓴다.
    pub fn open_saved_layouts(&mut self, names: Vec<String>, new: bool) {
        self.open(Screen::SavedLayouts);
        self.saved_layouts = names;
        self.saved_layouts_new = new;
    }

    /// 판의 줄들(비었으면 뷰가 정본의 「(저장된 레이아웃 없음)」 한 줄을 그린다).
    pub fn saved_layouts(&self) -> &[String] {
        &self.saved_layouts
    }

    /// 판 제목 — 정본 `screen.layout_to_new` / `screen.layout_to_over`.
    pub fn saved_layouts_title(&self) -> &'static str {
        crate::i18n::t(if self.saved_layouts_new {
            "레이아웃 → 새 탭"
        } else {
            "레이아웃 → 현재 탭 덮어쓰기"
        })
    }

    /// 고른 줄 → `(이름, 새 탭인가)`. 빈 목록의 안내 줄이면 `None`(정본: 닫기만 한다).
    pub fn saved_layout_pick(&self, row: usize) -> Option<(String, bool)> {
        self.saved_layouts.get(row).map(|n| (n.clone(), self.saved_layouts_new))
    }

    // ── 팔레트 인자 자리 후보(pytmux-621 · 정본 `_arg_candidates`) ───────────────

    /// 팔레트가 볼 인자 이력을 넣는다 — `(버킷, 최근-우선 목록)`.
    pub fn set_palette_arghist(&mut self, hist: Vec<(String, Vec<String>)>) {
        self.palette_arghist = hist;
    }

    /// 지금 친 줄이 **인자 자리**면 그 후보(정본 `_arg_candidates`). 아니면 `None`.
    pub fn palette_args(&self) -> Option<crate::promptargs::ArgCands> {
        crate::promptargs::arg_candidates(&self.typed, |bucket| {
            self.palette_arghist
                .iter()
                .find(|(b, _)| b == bucket)
                .map(|(_, v)| v.clone())
                .unwrap_or_default()
        })
    }

    /// 인자 후보에서 고른 줄.
    pub fn palette_arg_pick(&self) -> usize {
        self.palette_arg_pick
    }

    // ── 팔레트 선택지 모드(pytmux-634 · 정본 `PromptScreen._refresh_hint`) ───────────────

    /// 선택지 명령의 지금 값을 넣는다 — `(명령, 값)`. 뷰가 키 직전에 부른다.
    pub fn set_palette_option_values(&mut self, values: Vec<(String, String)>) {
        self.palette_option_values = values;
    }

    /// 친 줄이 **선택지 모드**면 그 선택지 — 정본 게이트 다섯 그대로다:
    /// ① 첫 낱말이 명령 이름 그대로(대소문자 무시) ② 뒤에 인자가 없음(공백만 허용)
    /// ③ 인자 자리 후보가 떠 있지 않음 ④ 그 이름 말고 **부분일치하는 명령이 없음**(정본
    /// `_refresh_cands` 가 후보를 숨기는 조건 — 그래서 `inactive-dim` 은 `inactive-dim-ratio`
    /// 와 겹쳐 선택지 모드에 못 든다) ⑤ 선택지 표(코어 + `select-layout` + 플러그인 표면)에 있음.
    pub fn palette_choices(&self) -> Option<PaletteChoices> {
        if self.top() != Some(Screen::Commands) {
            return None;
        }
        let stripped = self.typed.trim_start();
        let first = stripped.split_whitespace().next()?;
        if !stripped[first.len()..].trim().is_empty() {
            return None;
        }
        if self.palette_args().is_some_and(|a| !a.items.is_empty()) {
            return None;
        }
        let name = first.to_lowercase();
        let norm = |s: &str| s.to_lowercase().replace([' ', '_'], "-");
        let qs = norm(&name);
        // 이름 풀 = 정본 `COMMANDS` 의 이름들 — 우리 팔레트 줄은 인자까지 단 줄(`split-window -h`)
        //   이 있으니 첫 낱말만 세고, 같은 이름이 둘(코어 표 + 플러그인 표면)이어도 한 명령이다.
        //   코어 선택지 명령 자신도 넣는다(팔레트에서 숨긴 이름 — `monitor-bell` — 도 정본
        //   `COMMANDS` 에 있다). ⚠ 플러그인 선택지 이름은 **안 넣는다** — 명령으로 등록 안 된
        //   별칭(`ph-lines`)은 정본에서 완성 명령이 아니라(`_cmd_desc` 가 `None`) 모드에 못 든다.
        let pool: std::collections::BTreeSet<&str> = crate::keymap::PALETTE
            .iter()
            .map(|e| split_first_space(e.name).0)
            .chain(self.plugins.commands.iter().map(|c| c.name.as_str()))
            .chain(crate::options::COMMAND_OPTIONS.iter().map(|o| o.command))
            .chain(std::iter::once("select-layout"))
            .collect();
        let mut hits = pool.into_iter().filter(|n| norm(n).contains(&qs));
        let only = hits.next()?;
        if hits.next().is_some() || norm(only) != qs {
            return None;
        }
        let choices: Vec<(String, String)> = if let Some(opts) = crate::options::options_for(&name)
        {
            opts.specs
                .first()?
                .choices
                .iter()
                .map(|c| (crate::i18n::t(c.label).to_owned(), c.value.to_owned()))
                .collect()
        } else if name == "select-layout" {
            crate::keymap::LAYOUT_PRESETS
                .iter()
                .map(|(label, value)| (crate::i18n::t(label).to_owned(), (*value).to_owned()))
                .collect()
        } else {
            let opt = self.plugins.command_options.iter().find(|o| o.name == name)?;
            opt.choices
                .iter()
                .map(|(label, value)| (crate::i18n::t(label).to_owned(), value.clone()))
                .collect()
        };
        if choices.is_empty() {
            return None;
        }
        // 정본 `_current_choice_idx` — 지금 값과 같은(대소문자 무시) 선택지, 모르면 첫째.
        let current = self
            .palette_option_values
            .iter()
            .find(|(n, _)| *n == name)
            .and_then(|(_, v)| {
                let v = v.to_lowercase();
                choices.iter().position(|(_, c)| !c.is_empty() && c.to_lowercase() == v)
            })
            .unwrap_or(0);
        let pick = self.palette_choice_pick.unwrap_or(current).min(choices.len() - 1);
        Some(PaletteChoices { cmd: name, choices, pick })
    }

    // ── 플러그인 관리 판의 이름 검색(pytmux-591) ────────────────────────────────

    /// 지금까지 친 검색 글자(정본 `#plgsearch` 의 값).
    pub fn plugin_query(&self) -> &str {
        &self.plugin_query
    }

    /// 막대 아래에 목록을 펴고 첫 선택 가능 줄에 선다.
    fn open_menu_list(&mut self, i: usize) {
        self.menu_bar_index = i;
        self.menu_list_open = true;
        self.selected = self.menu_rows().iter().position(crate::MenuRow::selectable).unwrap_or(0);
        self.scroll = 0;
    }

    /// 목록을 접어도 막대에서 고른 칸은 남긴다.
    fn close_menu_list(&mut self) {
        self.menu_list_open = false;
        self.selected = 0;
        self.scroll = 0;
    }

    /// 메뉴 막대와 그 아래 펼친 목록의 키.
    fn press_menu(&mut self, key: Key) -> ScreenKey {
        match key {
            Key::Left | Key::Right => {
                let last = crate::keymap::menu_bar(self.plugins.menu_items.len()).len() - 1;
                let next = if key == Key::Left {
                    self.menu_bar_index.saturating_sub(1)
                } else {
                    (self.menu_bar_index + 1).min(last)
                };
                if next != self.menu_bar_index && self.menu_list_open {
                    self.open_menu_list(next);
                } else {
                    self.menu_bar_index = next;
                }
            }
            Key::Escape | Key::Function(10) => {
                if self.menu_list_open {
                    self.close_menu_list();
                } else {
                    self.close_top();
                    return ScreenKey::Closed;
                }
            }
            Key::Down | Key::Enter if !self.menu_list_open => {
                self.open_menu_list(self.menu_bar_index);
            }
            Key::Up | Key::Down if self.menu_list_open => {
                let rows = self.menu_rows();
                let mut selectable = rows.iter().enumerate().filter(|(_, row)| row.selectable());
                let next = if key == Key::Down {
                    selectable.find(|(i, _)| *i > self.selected)
                } else {
                    selectable.rfind(|(i, _)| *i < self.selected)
                };
                if let Some((i, _)) = next {
                    self.selected = i;
                    self.follow_cursor();
                }
            }
            Key::Enter => {
                let picked = self.selected;
                let keep_open = match self.menu_rows().get(picked) {
                    Some(crate::MenuRow::Item(entry)) => crate::keymap::menu_is_toggle(entry.key),
                    Some(crate::MenuRow::Plugin(_)) => false,
                    _ => return ScreenKey::Consumed,
                };
                if !keep_open {
                    self.close_top();
                }
                return ScreenKey::Chosen(picked);
            }
            // 목록의 보기만 굴린다 — 커서는 제자리다(pytmux-641 ①).
            Key::Home | Key::End | Key::PageUp | Key::PageDown if self.menu_list_open => {
                let page = self.list_rows.max(1);
                let max = self.menu_rows().len().saturating_sub(page);
                self.scroll = match key {
                    Key::Home => 0,
                    Key::End => max,
                    Key::PageUp => self.scroll.saturating_sub(page),
                    _ => self.scroll.saturating_add(page).min(max),
                };
            }
            _ => {}
        }
        ScreenKey::Consumed
    }

    /// 설정 화면의 키. 목록과 같지만 **`Enter` 가 닫지 않는다**.
    ///
    /// `Tab`/`Shift+Tab` 은 **카테고리 이동**이다(파이썬 설정 화면과 같은 동선 —
    /// `screen.settings_sub` 힌트의 "Tab/클릭 카테고리"). 줄 하나씩이 아니라 다음
    /// 카테고리의 첫 줄로 뛴다: 34줄을 Tab 으로 훑는 손은 없다.
    ///
    /// # 모르는 키는 «닫기» 가 아니라 «삼키기» 다 (pytmux-374 ⑵)
    ///
    /// 정본 `SettingsScreen.on_key` 가 `event.stop()` 하는 키는 넷뿐이고
    /// (`escape` · `enter` · `left`/`right` · `tab`/`shift+tab`) **그 밖의 키는 멈추지
    /// 않는다** — 그대로 Textual `ListView` 로 흘러가고, 판이 닫히는 일은 없다.
    /// 곧 「제 것 아닌 키가 판을 닫는다」는 정본 규약이 아니고, pytmux-273 이
    /// `press_list` 에서 쓸고 간 것도 같은 부류다. 설정·플러그인은 그 **위에서**
    /// 갈라져 나와(`press` 의 `Screen::Settings | Screen::Plugins` 분기) 그 처방 밖에
    /// `_ => close_top()` 이 그대로 남아 있었다.
    ///
    /// # `Home`·`End`·`PageUp`·`PageDown` (pytmux-374 ⑶)
    ///
    /// 닫기만 끊으면 이 넷은 **죽은 채로** 남는다(제보가 신고한 것이 그 상태다).
    /// 정본에서 이 넷을 처리하는 것은 `ListView`(→ `ScrollableContainer`)의 기본
    /// 바인딩이고, 거기서는 **커서가 아니라 글이** 움직인다(`scroll_home`·`scroll_end`·
    /// `page_up`·`page_down` — 목록 커서 `index` 는 제자리다).
    ///
    /// ★ **이제 정본과 같다 — 커서는 제자리, 창만 굴린다**(pytmux-627 ①). 종전에는
    /// 「커서와 따로 사는 스크롤이 없다」며 커서를 옮겼는데, 그 사유는 허용 부류(ⓐⓑⓒ)가
    /// 아니었다. 보기 자리는 `scroll` 이 들고, 그 상한은 뷰가 [`Screens::set_list_view`]
    /// 로 알려 준 판 높이·줄 수로 잰다. `End` 로 끝을 본 뒤의 `←→` 는 정본처럼 **커서
    /// 줄**의 값을 바꾼다(그 줄이 창 밖이어도 — 정본 `ListView.index` 와 같다).
    fn press_settings(&mut self, key: Key) -> ScreenKey {
        // «키» 탭의 줄은 **읽기 전용 레퍼런스**다(정본 `keyref` — `_activate`·`_cycle` 이
        // 그 줄에 아무 일도 안 한다 · pytmux-592). 값을 고르는 키는 거기서 삼킨다.
        let on_key_row = self.top() == Some(Screen::Settings) && self.is_key_row(self.selected);
        match key {
            Key::Down => {
                // 줄 수를 아직 못 받았으면(뷰가 `set_list_view` 를 안 불렀다) 넘치지만
                // 않게 둔다 — 접는 것은 그때 뷰다(`clamp_selection`).
                self.selected = self.selected.saturating_add(1);
                if self.list_total > 0 {
                    self.selected = self.selected.min(self.list_total - 1);
                }
                self.follow_cursor();
                ScreenKey::Consumed
            }
            Key::Up => {
                self.selected = self.selected.saturating_sub(1);
                self.follow_cursor();
                ScreenKey::Consumed
            }
            // ★ 커서 판에는 **분류가 없다**(다섯 줄이 한 무리다 · pytmux-375).
            //   아래 분류 이동은 `selected` 를 **설정 화면 전체 목록의 색인**으로 읽는데,
            //   이 판의 `selected` 는 0~4 (판 안 줄 번호)라 그대로 태우면 커서와 아무
            //   상관 없는 설정으로 선택이 튄다. 안내에도 `Tab` 이 없으므로 **삼킨다**
            //   (닫지 않는다 — 머리말 ⑵).
            Key::Tab | Key::BackTab if self.top() != Some(Screen::Settings) => {
                ScreenKey::Consumed
            }
            // 분류 이동은 **플러그인 줄과 «키» 탭까지 포함한** 목록 위에서 돈다 — 안 그러면
            // `Claude`·`키` 탭이 사이드바에 보이는데 Tab 으로는 못 간다. 정본
            // `_jump_to_cat` 은 그 분류의 첫 줄을 **창의 맨 위로** 굴린다(`top=True`).
            Key::Tab | Key::BackTab => {
                self.selected = self.settings_cat_step(self.selected, key == Key::Tab);
                self.scroll = self.selected.min(self.max_list_top());
                ScreenKey::Consumed
            }
            Key::Right | Key::Left | Key::Enter | Key::Char(' ') if on_key_row => {
                ScreenKey::Consumed
            }
            // ←→ 는 **값 변경**이다(정본 힌트의 셋째 칸). `Enter` 와 갈라 두는 이유는
            // 선택지가 셋 이상인 줄 때문이다 — 한 방향뿐이면 하나 지나쳤을 때 한 바퀴를
            // 더 돌아야 한다.
            Key::Right => ScreenKey::AppliedDir(self.selected, true),
            Key::Left => ScreenKey::AppliedDir(self.selected, false),
            // Space 는 체크박스 목록의 손버릇이다(파이썬 플러그인 화면과 같다). 설정
            // 화면에서도 같은 뜻이라 갈라 두지 않는다.
            Key::Enter | Key::Char(' ') => ScreenKey::Applied(self.selected),
            // ★ 항해 키 넷은 **글만 굴린다 — 커서는 제자리**다(pytmux-627 ①). 정본 `#sets`·
            //   `#plglist` 는 맨 `ListView` 라(그 BINDINGS 는 enter/up/down 뿐 — Textual 8.2.5
            //   실측) 이 넷이 `ScrollableContainer` 의 `scroll_home`/`scroll_end`/`page_up`/
            //   `page_down` 으로 간다. 종전 우리는 커서를 옮겼다(「커서와 따로 사는 스크롤이
            //   없다」는 사유는 허용 부류가 아니었다). 커서를 둔 채 아래를 훑어보는 손이
            //   정본 사용자의 것이다.
            //   ⚠ **커서 판은 예외다** — 정본에 짝이 없는 GUI 판(pytmux-375)이고 줄이 다섯뿐이라
            //   굴릴 것이 없다. 정본 손을 그 판에 얹으면 네 키가 아무 일도 안 하는 판이 된다 —
            //   그 판은 종전대로 커서를 옮긴다(`Allowed(NativeOnly)` · interaction.rs).
            Key::Home | Key::End | Key::PageUp | Key::PageDown
                if self.top() == Some(Screen::Cursor) =>
            {
                self.selected = match key {
                    Key::Home => 0,
                    Key::End => usize::MAX,
                    Key::PageUp => self.selected.saturating_sub(PAGE),
                    _ => self.selected.saturating_add(PAGE),
                };
                ScreenKey::Consumed
            }
            Key::Home => {
                self.scroll = 0;
                ScreenKey::Consumed
            }
            Key::End => {
                self.scroll = self.max_list_top();
                ScreenKey::Consumed
            }
            Key::PageUp => {
                self.scroll = self.scroll.saturating_sub(self.list_rows.max(1));
                ScreenKey::Consumed
            }
            Key::PageDown => {
                self.scroll = self.scroll.saturating_add(self.list_rows.max(1)).min(self.max_list_top());
                ScreenKey::Consumed
            }
            Key::Escape => {
                self.close_top();
                ScreenKey::Closed
            }
            // 정본이 **멈추는** 키는 여섯뿐이고(`escape`·`enter`·`←→`·`tab`/`shift+tab`)
            // 나머지는 흘려보낸다 — 흘려보낸 키가 판을 닫지는 않는다(머리말 ⑵).
            // 목록형이 `press_list` 에서 하는 것과 같은 팔이다.
            _ => ScreenKey::Consumed,
        }
    }

    /// 판의 보이는 줄 수와 전체 줄 수를 넣는다(뷰가 키를 먹기 **직전에** — pytmux-627 ①).
    ///
    /// 커서도 전체 줄 수로 접는다 — 목록이 줄었으면(플러그인 검색으로 걸렀거나) 옛 자리가
    /// 목록 밖을 가리킨다.
    pub fn set_list_view(&mut self, rows: usize, total: usize) {
        self.list_rows = rows;
        self.list_total = total;
        self.selected = self.selected.min(total.saturating_sub(1));
        self.scroll = self.scroll.min(self.max_list_top());
    }

    /// 보기 자리(창의 첫 줄)의 상한.
    fn max_list_top(&self) -> usize {
        self.list_total.saturating_sub(self.list_rows.max(1))
    }

    /// 커서가 움직였으면 **보이게 최소로** 굴린다 — 정본 `ListView` 가 강조 줄을
    /// `scroll_to_widget` 으로 끌어오는 것과 같다(위로 넘으면 맨 위에, 아래로 넘으면 맨 아래에).
    pub fn follow_cursor(&mut self) {
        let rows = self.list_rows.max(1);
        if self.selected < self.scroll {
            self.scroll = self.selected;
        } else if self.selected >= self.scroll + rows {
            self.scroll = self.selected + 1 - rows;
        }
    }

    /// 팔레트 커서가 움직였다 — 줄 수를 알면 끝(`usize::MAX`)을 접고 커서가 보이게 굴린다
    /// (정본 `ListView` 의 `index` 변경 = `scroll_to_widget`). 줄 수를 모르면 종전대로 둔다.
    fn follow_palette_cursor(&mut self) {
        if self.list_total == 0 {
            return;
        }
        self.selected = self.selected.min(self.list_total - 1);
        self.follow_cursor();
    }

    /// 설정·플러그인 판의 창 첫 줄(`scroll` 을 그 판의 보기 자리로 쓴다).
    pub fn list_top(&self) -> usize {
        self.scroll
    }
}

// 두벌식 자모 → QWERTY 영문(정본 `pytmuxlib/clientutil.py` `_JAMO` 와 동형, pytmux-176).
fn jamo_to_qwerty_char(j: char) -> Option<char> {
    Some(match j {
        'ㅂ' => 'q', 'ㅈ' => 'w', 'ㄷ' => 'e', 'ㄱ' => 'r', 'ㅅ' => 't',
        'ㅛ' => 'y', 'ㅕ' => 'u', 'ㅑ' => 'i', 'ㅐ' => 'o', 'ㅔ' => 'p',
        'ㅁ' => 'a', 'ㄴ' => 's', 'ㅇ' => 'd', 'ㄹ' => 'f', 'ㅎ' => 'g',
        'ㅗ' => 'h', 'ㅓ' => 'j', 'ㅏ' => 'k', 'ㅣ' => 'l', 'ㅋ' => 'z',
        'ㅌ' => 'x', 'ㅊ' => 'c', 'ㅍ' => 'v', 'ㅠ' => 'b', 'ㅜ' => 'n',
        'ㅡ' => 'm',
        // 시프트(쌍자음/이중모음) → 대문자 영문
        'ㅃ' => 'Q', 'ㅉ' => 'W', 'ㄸ' => 'E', 'ㄲ' => 'R', 'ㅆ' => 'T',
        'ㅒ' => 'O', 'ㅖ' => 'P',
        _ => return None,
    })
}

// 복합 자모(겹받침·이중모음) → 그것을 만드는 두벌식 낱자 시퀀스(정본 `_COMPOUND_JAMO`).
fn compound_jamo_parts(j: char) -> Option<[char; 2]> {
    Some(match j {
        'ㅘ' => ['ㅗ', 'ㅏ'], 'ㅙ' => ['ㅗ', 'ㅐ'], 'ㅚ' => ['ㅗ', 'ㅣ'],
        'ㅝ' => ['ㅜ', 'ㅓ'], 'ㅞ' => ['ㅜ', 'ㅔ'], 'ㅟ' => ['ㅜ', 'ㅣ'],
        'ㅢ' => ['ㅡ', 'ㅣ'],
        'ㄳ' => ['ㄱ', 'ㅅ'], 'ㄵ' => ['ㄴ', 'ㅈ'], 'ㄶ' => ['ㄴ', 'ㅎ'],
        'ㄺ' => ['ㄹ', 'ㄱ'], 'ㄻ' => ['ㄹ', 'ㅁ'], 'ㄼ' => ['ㄹ', 'ㅂ'],
        'ㄽ' => ['ㄹ', 'ㅅ'], 'ㄾ' => ['ㄹ', 'ㅌ'], 'ㄿ' => ['ㄹ', 'ㅍ'],
        'ㅀ' => ['ㄹ', 'ㅎ'], 'ㅄ' => ['ㅂ', 'ㅅ'],
        _ => return None,
    })
}

fn jamo_to_q(j: char, out: &mut String) {
    if let Some(parts) = compound_jamo_parts(j) {
        for p in parts {
            out.push(jamo_to_qwerty_char(p).unwrap_or(p));
        }
    } else {
        out.push(jamo_to_qwerty_char(j).unwrap_or(j));
    }
}

const HANGUL_CHO: [char; 19] = [
    'ㄱ', 'ㄲ', 'ㄴ', 'ㄷ', 'ㄸ', 'ㄹ', 'ㅁ', 'ㅂ', 'ㅃ', 'ㅅ',
    'ㅆ', 'ㅇ', 'ㅈ', 'ㅉ', 'ㅊ', 'ㅋ', 'ㅌ', 'ㅍ', 'ㅎ',
];
const HANGUL_JUNG: [char; 21] = [
    'ㅏ', 'ㅐ', 'ㅑ', 'ㅒ', 'ㅓ', 'ㅔ', 'ㅕ', 'ㅖ', 'ㅗ', 'ㅘ',
    'ㅙ', 'ㅚ', 'ㅛ', 'ㅜ', 'ㅝ', 'ㅞ', 'ㅟ', 'ㅠ', 'ㅡ', 'ㅢ', 'ㅣ',
];
// 0 번째는 종성 없음(정본 `_JONG` 의 `_` 자리).
const HANGUL_JONG: [Option<char>; 28] = [
    None, Some('ㄱ'), Some('ㄲ'), Some('ㄳ'), Some('ㄴ'), Some('ㄵ'), Some('ㄶ'),
    Some('ㄷ'), Some('ㄹ'), Some('ㄺ'), Some('ㄻ'), Some('ㄼ'), Some('ㄽ'), Some('ㄾ'),
    Some('ㄿ'), Some('ㅀ'), Some('ㅁ'), Some('ㅂ'), Some('ㅄ'), Some('ㅅ'), Some('ㅆ'),
    Some('ㅇ'), Some('ㅈ'), Some('ㅊ'), Some('ㅋ'), Some('ㅌ'), Some('ㅍ'), Some('ㅎ'),
];

/// 한글(두벌식 IME 로 잘못 입력된 영문)을 QWERTY 영문으로 되돌린다 — 정본
/// `pytmuxlib/clientutil.py` `hangul_to_qwerty` 와 동형(pytmux-176). 완성형 음절은
/// 초/중/종성으로 분해, 낱자/복합자모는 표로 변환. 비-한글은 그대로 둔다.
pub(crate) fn hangul_to_qwerty(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for ch in text.chars() {
        let o = ch as u32;
        if (0xAC00..=0xD7A3).contains(&o) {
            let s = o - 0xAC00;
            let (cho, jung, jong) = (s / 588, (s / 28) % 21, s % 28);
            jamo_to_q(HANGUL_CHO[cho as usize], &mut out);
            jamo_to_q(HANGUL_JUNG[jung as usize], &mut out);
            if let Some(j) = HANGUL_JONG[jong as usize] {
                jamo_to_q(j, &mut out);
            }
        } else if jamo_to_qwerty_char(ch).is_some() || compound_jamo_parts(ch).is_some() {
            jamo_to_q(ch, &mut out);
        } else {
            out.push(ch);
        }
    }
    out
}

/// 자동완성 후보 좁히기(글꼴 이름) — 친 글로 **시작하는** 이름(대소문자 무시)을 먼저, 그다음
/// 둘째 낱말부터 그 글로 시작하는 이름(`mono` → `Cascadia Mono`)을 잇는다. 차례는 받은 목록의
/// 차례를 지킨다. 친 글과 **글자까지 같은** 이름은 뺀다(이미 채웠다 — 이력과 같은 규칙).
/// 빈 글은 후보가 없다.
#[must_use]
pub fn fold_matches<'a>(names: &'a [String], typed: &str) -> Vec<&'a str> {
    let want = typed.trim().to_lowercase();
    if want.is_empty() {
        return Vec::new();
    }
    let keep = |n: &&String| n.as_str() != typed;
    let head = names.iter().filter(keep).filter(|n| n.to_lowercase().starts_with(&want));
    let word = names.iter().filter(keep).filter(|n| {
        let l = n.to_lowercase();
        !l.starts_with(&want) && l.split(' ').skip(1).any(|w| w.starts_with(&want))
    });
    head.chain(word).map(String::as_str).collect()
}

impl Screens {
    /// 한 줄 입력의 키. 글자는 쌓고, `Enter` 는 확정, `Esc` 는 취소다.
    fn press_prompt(&mut self, key: Key) -> ScreenKey {
        // ★ 흐린 제안(이름 바꾸기 · pytmux-621) — 정본 `PromptScreen.on_key` 의 `tab` 팔
        //   (제안이 있고 값과 다르면 채운다)과 Textual `Input.action_cursor_right`(커서가 끝이고
        //   제안이 있으면 받아들인다). 제안이 없으면 두 키는 아래 평소 팔로 간다.
        if let Some(sug) = self.prompt_suggestion().map(str::to_owned) {
            let at_end = self.prompt_cursor >= self.prompt_chars().len();
            let take = match key {
                Key::Tab => sug != self.typed,
                Key::Right => at_end && self.prompt_selection().is_none(),
                _ => false,
            };
            if take {
                self.typed = sug;
                self.prompt_cursor = self.typed.chars().count();
                self.prompt_sel_anchor = None;
                return ScreenKey::Consumed;
            }
        }
        // 이력 후보가 떠 있으면 ↑↓ 는 고르기, Tab/→ 는 채우기다(파이썬 arghist 의
        // 손 — 후보가 없으면 이 키들은 아래 기본 팔로 떨어져 종전과 같다).
        let matches = self.prompt_matches().len();
        if matches > 0 {
            match key {
                Key::Down => {
                    self.prompt_pick =
                        Some(self.prompt_pick.map_or(0, |p| (p + 1) % matches));
                    return ScreenKey::Consumed;
                }
                Key::Up => {
                    self.prompt_pick =
                        Some(self.prompt_pick.map_or(matches - 1, |p| (p + matches - 1) % matches));
                    return ScreenKey::Consumed;
                }
                Key::Tab | Key::Right => {
                    let pick = self.prompt_pick.unwrap_or(0);
                    if let Some(text) = self.prompt_matches().get(pick) {
                        self.typed = (*text).to_owned();
                        self.prompt_cursor = self.typed.chars().count();
                        self.prompt_sel_anchor = None;
                    }
                    self.prompt_pick = None;
                    return ScreenKey::Consumed;
                }
                _ => {}
            }
        }
        match key {
            Key::Char(c) => {
                let mut chars = self.prompt_chars();
                if let Some((s, e)) = self.prompt_selection() {
                    chars.splice(s..e, std::iter::once(c));
                    self.prompt_cursor = s + 1;
                } else {
                    chars.insert(self.prompt_cursor.min(chars.len()), c);
                    self.prompt_cursor += 1;
                }
                self.typed = chars.into_iter().collect();
                self.prompt_sel_anchor = None;
                // 글자가 바뀌면 좁혀진 목록도 바뀐다 — 낡은 선택을 버린다.
                self.prompt_pick = None;
                ScreenKey::Consumed
            }
            Key::Backspace => {
                let mut chars = self.prompt_chars();
                if let Some((s, e)) = self.prompt_selection() {
                    chars.splice(s..e, std::iter::empty());
                    self.prompt_cursor = s;
                } else if self.prompt_cursor > 0 && self.prompt_cursor <= chars.len() {
                    chars.remove(self.prompt_cursor - 1);
                    self.prompt_cursor -= 1;
                }
                self.typed = chars.into_iter().collect();
                self.prompt_sel_anchor = None;
                self.prompt_pick = None;
                ScreenKey::Consumed
            }
            // 커서 이동 넷 + Shift 짝(선택, pytmux-174) — 정본 Textual `Input` 이 이미
            // 하는 편집이다. 방향키만 누르면 선택이 풀린다(정본과 같다).
            Key::Left => {
                self.prompt_cursor = self.prompt_cursor.saturating_sub(1);
                self.prompt_sel_anchor = None;
                ScreenKey::Consumed
            }
            Key::Right => {
                self.prompt_cursor = (self.prompt_cursor + 1).min(self.prompt_chars().len());
                self.prompt_sel_anchor = None;
                ScreenKey::Consumed
            }
            Key::Home => {
                self.prompt_cursor = 0;
                self.prompt_sel_anchor = None;
                ScreenKey::Consumed
            }
            Key::End => {
                self.prompt_cursor = self.prompt_chars().len();
                self.prompt_sel_anchor = None;
                ScreenKey::Consumed
            }
            Key::ShiftLeft => {
                self.prompt_sel_anchor.get_or_insert(self.prompt_cursor);
                self.prompt_cursor = self.prompt_cursor.saturating_sub(1);
                ScreenKey::Consumed
            }
            Key::ShiftRight => {
                self.prompt_sel_anchor.get_or_insert(self.prompt_cursor);
                self.prompt_cursor = (self.prompt_cursor + 1).min(self.prompt_chars().len());
                ScreenKey::Consumed
            }
            Key::ShiftHome => {
                self.prompt_sel_anchor.get_or_insert(self.prompt_cursor);
                self.prompt_cursor = 0;
                ScreenKey::Consumed
            }
            Key::ShiftEnd => {
                self.prompt_sel_anchor.get_or_insert(self.prompt_cursor);
                self.prompt_cursor = self.prompt_chars().len();
                ScreenKey::Consumed
            }
            Key::Enter => {
                let answer = std::mem::take(&mut self.typed);
                let asked = self.asking;
                self.close_top();
                match asked {
                    Some(prompt) => ScreenKey::Answered(prompt, answer),
                    // 무엇을 물었는지 모르면 대답을 쓸 데가 없다 — 조용히 닫는다.
                    None => ScreenKey::Closed,
                }
            }
            Key::Escape => {
                // **친 글자는 버린다** — 반쯤 친 이름이 남아 있다가 다음에 열 때
                // 튀어나오면 사용자가 자기가 뭘 하는지 모른다.
                self.close_top();
                ScreenKey::Closed
            }
            // 그 밖의 키(pytmux-174·273)는 삼킨다 — 정본 `Input` 위젯도 모르는 키에
            // 아무 일도 안 한다. 편집 중 화면이 조용히 사라지는 쪽이 훨씬 나쁘다.
            _ => ScreenKey::Consumed,
        }
    }

    /// 팔레트의 키. 글자는 **필터**로 쌓이고 방향키는 선택을 옮긴다.
    ///
    /// 필터가 바뀌면 선택을 맨 위로 되돌린다 — 안 그러면 세 글자를 친 뒤 남은 항목이
    /// 하나인데 선택은 5번째를 가리키고 있어 `Enter` 가 아무 일도 안 한다.
    fn press_palette(&mut self, key: Key) -> ScreenKey {
        // 탭 수 = `전체` + 카테고리들. 순환한다(정본 CommandListScreen 과 같다 — 탭이
        // 여덟이라 끝에서 막히면 어느 화살표가 살아 있는지 매번 시험해야 한다).
        let tabs = self.plugins.palette_cats().len() + 1;
        // ★ **인자 자리 후보**(pytmux-621 · 정본 `PromptScreen` 의 인자 모드). 후보가 떠 있으면
        //   ↑↓ 는 후보를 **돌고**(정본 `% len`) Tab 은 `명령 후보` 로 채우고 Enter 는 줄을
        //   실행한다 — 부분 인자가 없으면 강조 후보로, 있으면 친 그대로(정본
        //   `on_input_submitted` 의 두 갈래 · 후보는 Tab 으로만 채운다).
        if let Some(args) = self.palette_args().filter(|a| !a.items.is_empty()) {
            let n = args.items.len();
            let pick = self.palette_arg_pick.min(n - 1);
            match key {
                Key::Down => {
                    self.palette_arg_pick = (pick + 1) % n;
                    return ScreenKey::Consumed;
                }
                Key::Up => {
                    self.palette_arg_pick = (pick + n - 1) % n;
                    return ScreenKey::Consumed;
                }
                Key::Tab => {
                    self.typed = format!("{} {}", args.cmd, args.items[pick].0);
                    self.palette_arg_pick = 0;
                    self.palette_choice_pick = None;
                    return ScreenKey::Consumed;
                }
                Key::Enter => {
                    let line = if crate::promptargs::has_partial_arg(&self.typed) {
                        self.typed.clone()
                    } else {
                        format!("{} {}", args.cmd, args.items[pick].0)
                    };
                    self.close_top();
                    return ScreenKey::RunLine(line);
                }
                _ => {}
            }
        }
        // ★ **선택지 모드**(pytmux-634 · 정본 `PromptScreen.on_key` 의 `_choices` 갈래). 이름만
        //   친 선택지 명령이면 ←↑ 이전 · →↓ 다음(끝에서 돈다 · 정본 `% len`)이고 `Enter` 가
        //   고른 값으로 **바로 실행**한다(정본 `_run_choice`). 그동안 ←→ 는 분류 탭이 아니다
        //   (사람 결정 2026-11-13). `Tab`·`Home`·`End` 는 정본 입력칸 몫이라 보이는 일이 없다 —
        //   삼킨다. 글자·`Backspace`·`Esc` 는 아래 종전 갈래(글이 바뀌면 지금 값 자리로).
        if let Some(ch) = self.palette_choices() {
            let n = ch.choices.len();
            match key {
                Key::Left | Key::Up => {
                    self.palette_choice_pick = Some((ch.pick + n - 1) % n);
                    return ScreenKey::Consumed;
                }
                Key::Right | Key::Down => {
                    self.palette_choice_pick = Some((ch.pick + 1) % n);
                    return ScreenKey::Consumed;
                }
                Key::Tab | Key::BackTab | Key::Home | Key::End => return ScreenKey::Consumed,
                Key::Enter => {
                    let line = ch.line();
                    self.close_top();
                    return ScreenKey::RunLine(line);
                }
                _ => {}
            }
        }
        match key {
            // 끝에 친 `?` 는 **명령 목록을 연다**(정본 `on_input_changed` — `?` 를 떼고
            // `CommandListScreen` 을 띄운다). 우리 팔레트는 그 목록을 **이미** 보이고 있으므로
            // `?` 를 필터에 붙이지 않는 것이 같은 결과다 — 붙이면 「맞는 명령이 없다」가 된다.
            Key::Char('?') => ScreenKey::Consumed,
            Key::Char(c) => {
                self.palette_arg_pick = 0;
                self.palette_choice_pick = None;
                self.typed.push(c);
                // 팔레트는 이미 고정 ':' 프리픽스를 화면에 그리고 있다(정본
                // `on_input_changed`, pytmux-175) — 맨 앞에서부터 이어지는 ':' 는
                // 버리고(중간에 친 ':' 는 보존) 필터에 반영한다.
                if self.typed.starts_with(':') {
                    self.typed = self.typed.trim_start_matches(':').to_owned();
                }
                // 한글 IME 를 켠 채 명령 이름을 치면 자모/음절이 그대로 들어온다
                // (pytmux-176) — 정본 `hangul_to_qwerty` 와 동치인 변환으로 되돌린다.
                // 공백이 섞이면(=인자 구간) 건드리지 않아 한글 인자는 보존된다.
                if !self.typed.contains(' ') {
                    self.typed = hangul_to_qwerty(&self.typed);
                }
                self.selected = 0;
                self.rehome_palette_tab();
                ScreenKey::Consumed
            }
            Key::Backspace => {
                self.typed.pop();
                self.palette_arg_pick = 0;
                self.palette_choice_pick = None;
                self.selected = 0;
                self.rehome_palette_tab();
                ScreenKey::Consumed
            }
            // ←→ 가 카테고리 탭이다(정본과 같은 손). 설정 화면이 `Tab` 을 쓰는 것과
            // 갈리는 것도 정본 그대로다 — 팔레트는 `Tab` 을 이미 ↓ 로 쓰고 있다.
            Key::Right => {
                self.palette_tab = (self.palette_tab + 1) % tabs;
                self.selected = 0;
                self.scroll = 0;
                ScreenKey::Consumed
            }
            Key::Left => {
                self.palette_tab = (self.palette_tab + tabs - 1) % tabs;
                self.selected = 0;
                self.scroll = 0;
                ScreenKey::Consumed
            }
            Key::Down | Key::Tab => {
                self.selected = self.selected.saturating_add(1);
                self.follow_palette_cursor();
                ScreenKey::Consumed
            }
            Key::Up | Key::BackTab => {
                self.selected = self.selected.saturating_sub(1);
                self.follow_palette_cursor();
                ScreenKey::Consumed
            }
            // 항해 키 둘 — 정본 `CommandListScreen.on_key` 의 `home`·`end` 팔이다
            // (커서를 첫/마지막 줄로 옮기고 **판은 그대로 둔다**). 종전에는 아래 `_` 로
            // 떨어져 **팔레트가 닫혔다**(pytmux-454 가 정본을 AST 로 읽어 잡았다).
            // 끝이 몇 번째인지는 뷰가 안다 — `press_list` 와 같은 규약으로 `usize::MAX`.
            Key::Home => {
                self.selected = 0;
                self.follow_palette_cursor();
                ScreenKey::Consumed
            }
            Key::End => {
                self.selected = usize::MAX;
                self.follow_palette_cursor();
                ScreenKey::Consumed
            }
            // ★ `PgUp`/`PgDn` 은 **보기만 굴린다**(pytmux-641 ① · 정본 `CommandListScreen` 의 목록은
            //   맨 `ListView` 라 이 둘이 `ScrollableContainer.page_up/page_down` — 커서 제자리).
            //   종전에는 아래 `_` 로 떨어져 아무 일도 안 했다.
            Key::PageUp => {
                self.scroll = self.scroll.saturating_sub(self.list_rows.max(1));
                ScreenKey::Consumed
            }
            Key::PageDown => {
                self.scroll =
                    self.scroll.saturating_add(self.list_rows.max(1)).min(self.max_list_top());
                ScreenKey::Consumed
            }
            Key::Enter => {
                let picked = self.selected;
                self.close_top();
                ScreenKey::Chosen(picked)
            }
            Key::Escape => {
                self.close_top();
                ScreenKey::Closed
            }
            // ★ **모르는 키는 삼킨다**(pytmux-454). 정본은 글자·`backspace`·방향키·
            //   `home`/`end`/`enter`/`escape` 밖의 키에 아무 일도 안 한다 — 친 필터를
            //   잃지 않는 것이 이 판의 요점이다.
            _ => ScreenKey::Consumed,
        }
    }

    /// 친 글자가 **지금 탭에만 안 걸리면** 걸리는 첫 탭으로 옮겨 준다(정본 `_rebuild`).
    ///
    /// 이게 없으면 `패널` 탭에서 `kill-tab` 을 치는 순간 화면이 "맞는 명령이 없다"가 되고,
    /// 사용자는 이름을 잘못 안 줄 안다 — 실제로는 옆 탭에 있다.
    fn rehome_palette_tab(&mut self) {
        // 걸러진 목록이 바뀌었다 — 보기도 맨 위부터(커서가 0 으로 돌아가는 것과 짝 · pytmux-641).
        self.scroll = 0;
        // 플러그인 줄도 함께 센다 — `mdir` 을 치면 `탐색` 탭으로 옮겨 가야 한다.
        self.palette_tab =
            self.plugins.palette_tab_with_results(self.palette_tab, &self.typed, |_| None);
    }

    /// 예/아니오. **버튼 둘**을 ←→ 로 오가고 `Enter` 는 고른 버튼을 누른다(정본과 같다).
    /// `y`/`n` 은 그 위의 지름길이고, 그 밖의 키는 전부 아니오다.
    ///
    /// **기본이 '아니오'인 것이 요점**이다 — 이 화면은 되돌릴 수 없는 것 앞에 서므로,
    /// 헷갈려서 아무 키나 눌렀을 때 일어나는 일이 "아무 일도 안 남"이어야 한다.
    ///
    /// ⚠ 2026-07-31 에 **`Enter` 의 뜻이 바뀌었다**: 종전에는 Enter 가 곧 '예'였다.
    /// 정본은 포커스가 '아니오'에서 시작하므로 Enter 도 '아니오'다 — 되돌릴 수 없는
    /// 화면에서 가장 반사적으로 눌리는 키가 '예'인 것은 이 화면의 취지와 어긋났다.
    /// 예로 확정하려면 `y` 를 치거나 ←/→ 로 '예' 버튼을 고르고 Enter 를 친다.
    fn press_confirm(&mut self, key: Key) -> ScreenKey {
        // 버튼은 둘뿐이라 방향키·Tab 은 전부 "반대쪽으로".
        if matches!(key, Key::Left | Key::Right | Key::Tab | Key::BackTab) {
            self.confirm_pick = 1 - self.confirm_pick;
            return ScreenKey::Consumed;
        }
        // 정본 `ConfirmScreen.on_key` 는 `escape`·`y/Y`·`n/N`·`enter`·`left/right/tab`
        // 만 먹는다(pytmux-273 ③) — 그 밖의 키는 갈래가 없어 화면이 그대로 남는다.
        // ⚠ 종전에는 이 다섯 밖의 모든 키가 "아니오"로 닫혔다: 위험 자체는 낮지만
        // (둘 다 '예'로는 안 간다), 되돌릴 수 없는 것 앞에서 오타 하나로 물음이
        // 사라지면 사용자는 자기가 무엇을 답했는지 모른다.
        let close_as = match key {
            Key::Char('y') | Key::Char('Y') => Some(true),
            Key::Char('n') | Key::Char('N') | Key::Escape => Some(false),
            Key::Enter => Some(self.confirm_pick == CONFIRM_YES),
            _ => None,
        };
        let Some(yes) = close_as else {
            return ScreenKey::Consumed;
        };
        let asked = self.asking;
        self.close_top();
        match (yes, asked) {
            (true, Some(prompt)) => ScreenKey::Answered(prompt, String::from("y")),
            _ => ScreenKey::Closed,
        }
    }
}

/// 확인 화면의 '예' 버튼 자리.
pub const CONFIRM_YES: usize = 0;
/// 확인 화면의 '아니오' 버튼 자리 — **여기서 시작한다**.
pub const CONFIRM_NO: usize = 1;

/// 페이지 키가 움직이는 줄 수. 화면 높이를 아는 것은 뷰지만, 그 값을 물어 오게 하면
/// 두 뷰가 다른 값을 쓰기 시작한다 — 읽는 화면이라 고정값으로 충분하다.
const PAGE: usize = 10;

/// 정보 팝업(`InfoTabs`)의 `PageUp`/`PageDown` 한 번에 **몇 줄** — 정본 `InfoTabsScreen.on_key`
/// 가 `action_cursor_up/down` 을 다섯 번 부른다(`for _ in range(5)`). 판 공통 상수(`PAGE`)와
/// 갈라 두는 이유는 그 판만 정본이 다른 수를 쓰기 때문이다(pytmux-539 · 종전엔 10 이었고
/// `interaction.rs` 가 「안 쟀다」로 적어 뒀다).
const INFO_TABS_PAGE: usize = 5;

#[cfg(test)]
#[path = "screens_tests.rs"]
mod tests;
