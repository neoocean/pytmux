"""도구(옛 플러그인) 명령·선택지·메뉴·설정의 **정적 표** (pytmux-807 S08).

종전에는 기능마다 `PLUGIN.commands`·`noarg`·`command_options`·`option_state_keys`·
`completions`·`pane_scoped`·`menu_items`·`settings()` 를 들고, 레지스트리가 그것을 모아
코어 표에 붙였다. 정본 클라는 파이썬 객체로, GUI 는 서버 표면(`plugin_surface`)으로 —
길이 둘이었다. 이제 자료는 **이 한 벌**이고 정본 클라(`clientutil.TOOL_*` 재수출 ·
`ALL_*` 파생)와 서버 표면(`serverio._plugin_surface`)이 같은 표를 읽는다.

# 왜 `clientutil` 이 아니라 따로 사나

서버 프로세스도 이 표를 읽는다(`_plugin_surface`). `clientutil` 은 rich 를 싣고, 서버는
지금 rich 도 textual 도 안 싣는다 — 자료 한 벌 때문에 서버 무게를 늘리지 않으려고 의존
없는 모듈로 뗐다. 정본 클라 쪽 이름은 `clientutil` 이 그대로 재수출한다.

# 차례가 뜻이다

`TOOL_COMMANDS` 의 줄 차례는 옛 레지스트리가 내던 차례(`features.FEATURE_PACKAGES` 차례로
기능마다 이어 붙임) 그대로다 — 팔레트·`?` 목록·픽스처(`categories.json`)가 그 위에 서 있다.
`TOOL_COMMAND_OPTIONS`·`TOOL_MENU_ITEMS` 도 같다. 줄을 더하면 이 차례 안의 그 기능 자리에.

⚠ 이름은 코어 `clientutil.COMMANDS` 와 겹치지 않는다(겹침 0 · 기능끼리도 0).
"""
from __future__ import annotations


def onoff(args):
    """`on`/`off` 낱말 → `True`/`False`, 없으면 `None`(**서버가 토글한다**).

    # 왜 한 자리인가 (pytmux-35)

    기능마다 `cmdmap` 이 생기면서 같은 네 줄이 여러 벌 생길 참이었다. 이 함수가 갈리면 —
    한쪽만 `toggle` 을 받거나 한쪽만 대소문자를 무시하면 — **같은 명령이 클라마다 다르게
    동작한다.** 그것이 이 결함(pytmux-35)이 생긴 모양 그대로다.

    종전 자리는 레지스트리 모듈(`pytmuxlib/plugins/__init__.py`)이었다 — 레지스트리를 걷으면서
    (pytmux-812 S13) 명령 표가 사는 이 모듈로 왔다. 서버도 읽는 모듈이라 의존이 없다.
    """
    if "on" in args:
        return True
    if "off" in args:
        return False
    return None


# ---- blocks ----------------------------------------------------------------
#: `select-blocks` 의 설명 — 블록 고르기 도움말 문구와 같은 글이다(`blocks.clientside` 가
#: `klist.e_b`·`cmd.select-blocks` 로 등록한다).
SELECT_BLOCKS_HELP = ("블록 고르기(↑↓ 이동 · Shift+↑↓ 범위 · y/Ctrl+C 전체 복사 · "
                      "p 프롬프트 복사 · r 응답 복사 · z 접기/펼치기 · Z 모두 펼치기)")
_BLOCKS = [
    ("select-blocks", SELECT_BLOCKS_HELP, "복사/버퍼"),
    # 네이티브 클라의 `summary`(`base::PALETTE` · 분류 `설정/기타`)와 같은 이름·같은
    # 분류다(pytmux-538 · 449 ⑴ 의 «판은 뒤 CL»). 저쪽은 블록에 Claude 항목(Tier D
    # 트랜스크립트)을 더해 보이는데 그 항목은 정본에 짝이 없어 **블록 목록만** 낸다.
    ("summary", "블록 요약 판 — 활성 패널의 블록 목록(↑↓ 스크롤 · 아무 키나 닫기)",
     "설정/기타"),
]

# ---- calendar --------------------------------------------------------------
_CALENDAR = [
    ("calendar-mode", "현재 패널을 이번 달 달력으로 덮기(토글, ←/→ 이전·다음 달, ↑/↓ 연 이동, Home 오늘)", "설정/기타"),
    ("open-calendar", "현재 패널에 이번 달 달력 표시(이미 떠 있으면 유지)", "설정/기타"),
    ("close-calendar", "현재 패널의 달력 닫기", "설정/기타"),
]

# ---- claude-code -------------------------------------------------------------
#: Claude 명령 줄 — `pytmuxlib.claude` 가 ko 카탈로그(`cmd.<이름>`)를 이 줄에서 시드한다.
TOOL_COMMANDS_CLAUDE = [
    ("claude-settings", "Claude 설정 팝업 — 세션종료 토큰화면·"
                        "프롬프트 단위 클리어·장기턴/반복 경고", "Claude"),
    ("claude-token-log", "Claude 토큰 사용량 팝업 — 기간(시/일/주/월)·계정·세션 뷰 + "
                         "실측 한도·5h창(상태줄 사용량 클릭)",
                         "Claude"),
    ("claude-token-period", "Claude 토큰 사용량 — 기간별(시/일/주/월) 총계·막대"
                            "(별칭 token-period)", "Claude"),
    ("claude-token-sessions", "Claude 토큰 사용량 — 세션별 총계·막대"
                              "(별칭 token-sessions)", "Claude"),
    ("claude-warn-history", "Claude 경고 이력 — 날짜별로 접었다 펴는 목록"
                            "(별칭 claude-warns·warn-history)", "Claude"),
    ("claude-token-machines", "Claude 토큰 사용량 — 원산지 머신별 총계·막대"
                              "(별칭 token-machines · 동기화를 켰을 때 어디서 온 값인지)",
                              "Claude"),
    ("claude-usage", "사용량 다시 부르기 — OAuth 사용량 API 를 지금 불러 상태줄 한도 배지 갱신"
                     "(별칭 usage)", "Claude"),
    ("usage-panel", "Claude 토큰 사용 한도 팝업 — /usage(세션 5h·주 전체·주 Sonnet) "
                    "막대 그래프(별칭 usage-limits·limits)", "Claude"),
    ("claude-token-account", "활성 패널 Claude 계정 수동 지정 "
                             "(claude-token-account <이름>, 빈값=자동)",
                             "Claude"),
    ("prompt-clear", "프롬프트 단위 클리어 모드 토글(완료마다 문서화+/clear) [on|off]",
                     "Claude"),
    ("prompt-clear-message", "프롬프트 단위 클리어의 문서화 지시문 변경", "Claude"),
    ("prompt-clear-queue", "프롬프트 단위 클리어 큐에 명령 쌓기(빈값=목록, -c=비움)",
                           "Claude"),
    ("model", "모델·컨텍스트 변경 팝업(상태줄 모델 배지 클릭으로도 열림, /model 주입; "
              "별칭 model-config, claude-model)", "Claude"),
    ("auto-retry", "전송 에러(API error·rate limit) 시 1분 뒤 '계속' 자동 주입 on/off "
                   "(auto-retry on|off|toggle, 기본 on)", "Claude"),
    ("auto-token-on-exit", "Claude 세션 종료 시 토큰 사용량 화면(한도/usage) 자동 표시 "
                           "on/off (auto-token-on-exit on|off|toggle, 기본 on)",
                           "Claude"),
    ("claude-auto-redraw", "Claude 화면 깨짐 자동 완화 — off|idle(완료마다 재출력)|"
                           "corruption(깨짐 감지 시만) (claude-auto-redraw "
                           "off|idle|corruption|toggle, 기본 off)",
                           "Claude"),
    ("claude-token-sync", "여러 머신 간 Claude 토큰 사용량 동기화 — status | on <URL> | "
                          "off | enroll <코드> | invite | adopt <코드> | now | resync",
                          "Claude"),
    ("claude-detail", "Claude 플랜 전문·거부 사유 판 — 마지막 플랜과 마지막 막힌 호출을 "
                      "읽는다(별칭 plan-detail · GUI 는 esc v)", "Claude"),
    # pytmux-705: 세션 기록에서 지난 턴을 보는 판(fullscreen 에서도 · 설계
    # `pytmux/claude-turns-transcript-panel-design-2026-12-01`).
    ("turns", "Claude 턴 목록 판 — 세션 기록에서 지난 턴을 보고 고른다(별칭 claude-turns)",
              "Claude"),
    ("claude-auto-yes", "auto mode 인 패널이 yes/no 를 물으면 «맨 Yes» 를 자동 확정 "
                        "on/off — 이미 선택돼 있는 것만 Enter 로 확정한다 "
                        "(claude-auto-yes on|off|toggle, 기본 off)", "Claude"),
    ("claude-token-debug", "Claude 토큰 회계 진단 로그(<sock>.tokendbg.jsonl) on/off — §10-D 과소집계 "
                    "원인 판정용 진단(평시 OFF) (claude-token-debug on|off|toggle, 기본 off)",
                    "Claude"),
]

# ---- claude-name-sync · claude-prompt-history · claude-resume · usage-view -----
_NAMESYNC = [
    ("namesync", "디렉토리별 이름 동기화 규칙 — 지정 경로에서 Claude 실행 시 pytmux "
                 "탭/패널·Claude 세션 이름을 키워드로 자동 통일(별칭 nsync)", "Claude"),
]
_PROMPT_HISTORY = [
    ("prompt-history", "Claude 프롬프트 히스토리 팝업(`:`서 작성 중엔 직전 프롬프트 "
                       "미리보기; 별칭 prompts·ph)", "Claude"),
    ("prompt-history-lines", "프롬프트 미리보기 패널 최대 행수 설정 "
                             "(prompt-history-lines <1-3>; 별칭 ph-lines)", "Claude"),
]
#: `pytmuxlib.claude.resume` 이 ko 카탈로그를 이 줄에서 시드한다.
TOOL_COMMANDS_CLAUDE_RESUME = [
    ("claude-resume", "이 머신의 Claude Code 세션 목록 — ↑↓ 탐색·Enter 새 탭에서 리줌 "
                      "(별칭 claude-sessions·cr)", "Claude"),
]
_USAGE_VIEW = [
    ("usage-view", "Claude 사용 한도 + 다음 리셋 카운트다운 화면 "
                   "(usage-view [popup|tab|pane], 기본 popup; 별칭 token-viewer·usage-clock)",
     "Claude"),
]

# ---- clock · ime-indicator · mdir · ncd · p4 · rec ---------------------------
_CLOCK = [
    ("clock-mode", "현재 패널을 큰 시계로 덮기(토글, 패널 클릭/Shift+ESC 로 닫기)", "설정/기타"),
    ("open-clock", "현재 패널에 큰 시계 표시(이미 떠 있으면 유지)", "설정/기타"),
    ("close-clock", "현재 패널의 큰 시계 닫기", "설정/기타"),
]
_IME = [
    ("ime-indicator", "화면 우상단 IME(한/영) 상태 배지 표시 토글", "설정/기타"),
    ("ime-autoswitch", "한/영 자동 전환 — 스페이스 때 잘못된 자판으로 친 낱말을 고친다 "
                       "[on|suggest|off] (인자 없으면 켜기/끄기 토글, 기본 off)", "설정/기타"),
]
_MDIR = [
    ("mdir", "Mdir III 풍 파일 관리자 — 다열 리스트·태그·복사/이동/삭제·"
             "정렬/필터·뷰어·압축 보기·F10 트리·F4 패널 cd(별칭 m)", "탐색"),
]
_NCD = [
    ("ncd", "디렉토리 트리(Norton Change Directory 풍) — 루트→cwd 펼침·↑↓ 탐색·"
            "타이핑 찾기·Enter cd·⇧Enter/^O 새 패널(별칭 nc)", "탐색"),
]
_P4CHANGES = [
    ("p4changes", "현재 퍼포스 서버의 submitted changelists 목록을 띄운다 "
                  "(p4changes [N], 기본 50; ↑↓ 스크롤 · Enter 상세 · Esc 닫기; "
                  "별칭 submitted)", "Perforce"),
]
_REC = [
    ("capture-output", "패널 출력 캡처 토글 [on|off] (기본 off, 영속)", "모니터"),
    ("capture-toggle", "패널 출력 캡처 토글(별칭) [on|off]", "모니터"),
]

#: 도구 명령 (이름, 설명, 분류) — **옛 레지스트리 차례 그대로**(`features.FEATURE_PACKAGES`).
TOOL_COMMANDS = (_BLOCKS + _CALENDAR + TOOL_COMMANDS_CLAUDE + _NAMESYNC + _PROMPT_HISTORY
                 + TOOL_COMMANDS_CLAUDE_RESUME + _USAGE_VIEW + _CLOCK + _IME + _MDIR + _NCD
                 + _P4CHANGES + _REC)

#: 인자 없이 곧장 실행하는 이름(별칭 포함).
TOOL_NOARG = frozenset({
    # blocks
    "select-blocks", "summary",
    # calendar
    "calendar-mode", "calendar", "cal", "open-calendar", "open-cal", "close-calendar", "close-cal",
    # claude-code
    "claude-settings", "claude-detail", "plan-detail", "turns", "claude-turns",
    "claude-token-log", "claude-token-machines", "token-machines",
    "claude-warn-history", "claude-warns", "warn-history",
    "claude-token-period", "token-period",
    "claude-token-sessions", "token-sessions",
    "claude-usage", "usage", "usage-panel", "usage-limits", "limits",
    # claude-name-sync · claude-prompt-history · claude-resume · usage-view
    "namesync", "nsync",
    "prompt-history", "prompts", "ph",
    "claude-resume", "claude-sessions", "cr",
    "usage-view", "token-viewer", "usage-clock",
    # clock · ime-indicator · mdir · ncd · p4 · rec
    "clock-mode", "clock", "open-clock", "close-clock",
    "ime-indicator", "ime", "ime-autoswitch",
    "mdir", "m",
    "ncd", "nc",
    "p4changes", "submitted", "p4-changes",
    "capture-output", "capture-toggle",
})

#: 활성 패널에 적용되는 이름 — `:` 에서 작성 중이면 대상 패널을 밝힌다(코어 `PANE_SCOPED_CMDS` 의 짝).
TOOL_PANE_SCOPED = frozenset({
    "select-blocks", "summary",
    "calendar-mode", "calendar", "cal", "open-calendar", "open-cal", "close-calendar", "close-cal",
    "prompt-history", "prompts", "ph",     # 작성 중 대상 패널에 미리보기
    "usage-view",                          # pane 모드 대상(활성) 패널
    "clock-mode", "open-clock", "close-clock",
})

# 선택지 스키마 — 팔레트에서 on/off/토글을 키보드로 고른다(코어 `COMMAND_OPTIONS` 의 짝).
_ONOFF = [("토글", ""), ("켜기", "on"), ("끄기", "off")]
# `: claude-auto-redraw` 선택지 팝업 항목(빈 값="" = 서버가 다음 모드로 순환).
_REDRAW_CHOICES = [("순환", ""), ("끔", "off"), ("완료마다", "idle"),
                   ("깨짐감지", "corruption")]
#: 선택지 인자 명령 — 차례는 옛 레지스트리 병합 차례(claude-code · prompt-history · rec).
TOOL_COMMAND_OPTIONS = {
    "prompt-clear": [{"key": "state", "label": "클리어모드", "choices": _ONOFF}],
    "auto-retry": [{"key": "state", "label": "자동재시도", "choices": _ONOFF}],
    "claude-auto-redraw": [{"key": "state", "label": "깨짐완화",
                            "choices": _REDRAW_CHOICES}],
    "claude-auto-yes": [{"key": "state", "label": "자동예", "choices": _ONOFF}],
    "claude-token-debug": [{"key": "state", "label": "토큰진단로그",
                            "choices": _ONOFF}],
    # 미리보기 행수 picker(옵션 모달) — ←→ 로 1~3 선택.
    "prompt-history-lines": [{"key": "n", "label": "행수",
                              "choices": ["1", "2", "3"]}],
    "ph-lines": [{"key": "n", "label": "행수", "choices": ["1", "2", "3"]}],
    "capture-output": [{"key": "state", "label": "캡처", "choices": _ONOFF}],
    # 한/영 자동 전환(pytmux-868) — 값이 셋이다(suggest = 고치지 않고 배지로만 알린다).
    "ime-autoswitch": [{"key": "state", "label": "한/영 자동 전환",
                        "choices": [("토글", ""), ("켜기", "on"), ("제안만", "suggest"),
                                    ("끄기", "off")]}],
}

#: 선택지 명령 → 그 명령의 지금 값이 실리는 **status 칸 이름**(pytmux-634). 정본 클라는
#: `clientutil.tool_option_current` 가 그 칸을 앱 상태에서 읽고, GUI 는 서버가 표면
#: (`plugin_surface.command_options[].state`)에 칸 이름을 실어 준다.
TOOL_OPTION_STATE_KEYS = {
    "prompt-clear": "prompt_clear",
    "claude-auto-redraw": "claude_auto_redraw",
    "claude-auto-yes": "claude_auto_yes",
    "auto-retry": "claude_auto_retry",
    "claude-token-debug": "token_debug",
}

#: 컨텍스트 메뉴 «도구» 그룹 줄 [(key, 라벨)] — key 는 명령 이름이다(메뉴가 `_run_command(key)`
#: 로 디스패치한다). 라벨 번역은 그 기능이 `menu.<key>` 로 등록한다.
TOOL_MENU_ITEMS = [
    ("calendar-mode", "달력 오버레이 토글(현재 패널 이번 달)"),
    ("clock-mode", "시계 모드 토글(현재 패널 큰 시계)"),
]

#: `:settings` 줄 — 코어 `clientutil.SETTINGS` 와 같은 스키마. 링크 행을 고르면 그 명령을 돌려받아
#: 디스패치한다.
TOOL_SETTINGS = [
    {"key": "claude-settings", "cat": "Claude", "type": "link",
     "link": "claude-settings"},
    {"key": "model", "cat": "Claude", "type": "link", "link": "model"},
    {"key": "claude-token-log", "cat": "Claude", "type": "link",
     "link": "claude-token-log"},
]
#: 코어 `SETTINGS_CATS` 에 없던 분류(좌측 세로탭 '키' 앞에 이어 붙인다). 차례가 뜻이다.
TOOL_SETTINGS_CATS = ["Claude"]
