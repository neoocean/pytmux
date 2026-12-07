"""경량 다국어화(i18n) 카탈로그 — 한국어(ko)·영어(en) (docs/IMPROVEMENT §6).

설계 의도(왜 gettext 가 아닌가):
  사용자 표면 문자열은 수백 규모라 gettext 의 .po/.mo 빌드 파이프라인은 과하다.
  키→로케일별 번역 dict + `str.format` 으로 충분하고, 의존성 0 에 디버깅이 쉽다.

핵심 규약:
  * **원본 언어는 한국어(ko).** 코드에 박혀 있던 리터럴이 곧 ko 값이다. 따라서 en
    번역이 빠진 키는 ko 로 폴백한다 — 단계적 롤아웃(§6 ①~⑤) 중 일부만 번역돼도
    영어 사용자는 "번역된 곳은 영어 + 나머지는 한국어" 로 우아하게 degrade 한다.
  * **로케일은 클라이언트-로컬**이다. 화면 문자열은 클라가 렌더하고, 로케일은
    per-user(같은 서버에 ko/en 사용자가 동시에 attach 가능)라서 서버 전역 옵션으로
    두지 않는다. 그래서 프로토콜·서버 opts 변경이 전혀 없다(서버 리팩터와 비충돌).
  * 번역 대상은 **사용자가 보는 표면만**. 코드 주석·로그(error.log)·내부 키는 비번역.

로케일 우선순위(resolve): 런타임 `lang` 명령(클라 영속) > `pytmux.conf` `lang` > 환경
`LANG`/`LC_ALL`(`ko*`→ko, 그 외→en). 명령 영속은 load_persisted/save_persisted 가 담당.

플러그인은 자기 카탈로그를 `register()` 로 병합한다(코어가 모르는 문자열도 같은 `t()`
경로로 번역 — delete-to-disable 일관). 키 충돌 시 나중 등록이 이긴다(플러그인 우선).
"""
from __future__ import annotations

import os
import re
from typing import Dict, Optional

from . import ipc

# 지원 로케일. 첫 항목이 원본/폴백 언어(ko).
LOCALES = ("ko", "en")
_FALLBACK = "ko"

# locale -> {key: text}. 코어 시드 + 플러그인 register() 가 채운다.
_CATALOG: Dict[str, Dict[str, str]] = {loc: {} for loc in LOCALES}

# 현재 활성 로케일(클라 프로세스 1개당 1개라 모듈 전역으로 충분).
_locale = _FALLBACK


def register(catalog: Dict[str, Dict[str, str]]) -> None:
    """카탈로그를 병합한다. catalog = {"ko": {key: text, ...}, "en": {...}}.

    코어 시드와 플러그인이 같은 함수를 쓴다. 같은 키를 다시 등록하면 덮어쓴다
    (플러그인이 코어 문자열을 자기 맥락에 맞게 바꿀 수 있게 — 의도된 동작)."""
    for loc, items in catalog.items():
        if loc not in _CATALOG:
            _CATALOG[loc] = {}
        _CATALOG[loc].update(items)


def set_locale(loc: str) -> str:
    """활성 로케일을 바꾼다. 미지원 값이면 폴백(ko)으로. 적용된 로케일을 반환."""
    global _locale
    _locale = loc if loc in _CATALOG and loc in LOCALES else _FALLBACK
    return _locale


def get_locale() -> str:
    return _locale


def available() -> tuple:
    return LOCALES


def t(key: str, default: Optional[str] = None, **kw) -> str:
    """키를 현재 로케일 문자열로. 없으면 ko 폴백, 그래도 없으면 default(또는 키 자체).

    default 는 카탈로그에 키가 전혀 없을 때 쓸 대체 문자열(예: 플러그인이 아직 카탈로그를
    등록 안 한 명령 설명은 원본 한국어를 그대로 보이게). 미지정이면 키 자체(개발 중 가시).
    kw 가 있으면 `str.format(**kw)` 로 치환한다(예: t("foo", n=3) → "...{n}..." 포맷).
    포맷 실패(키 불일치 등)는 원문을 그대로 돌려 렌더가 죽지 않게 한다."""
    s = _CATALOG.get(_locale, {}).get(key)
    if s is None:
        s = _CATALOG.get(_FALLBACK, {}).get(key)
    if s is None:
        s = default if default is not None else key
    if kw:
        try:
            return s.format(**kw)
        except (KeyError, IndexError, ValueError):
            return s
    return s


def has(key: str) -> bool:
    """카탈로그에 그 키가 있나(어느 로케일이든)."""
    return any(key in cat for cat in _CATALOG.values())


_SIMPLE_FIELD_RE = re.compile(r"\{(\w+)\}")


def safe_format(s: str, kw: Dict[str, object], limit: int = 2000) -> str:
    """`{이름}` 자리만 채운다 — 속성·첨자·서식 지정(`{x.__class__}`·`{x:>9999999}`)은
    글자 그대로 둔다. **남이 지은 형식 문자열**(서버가 보낸 기본 글)에 쓴다(검수
    2026-09-04 S4). 결과는 `limit` 자로 자른다."""
    out = _SIMPLE_FIELD_RE.sub(
        lambda m: str(kw[m.group(1)]) if m.group(1) in kw else m.group(0), str(s))
    return out if len(out) <= limit else out[:limit] + "…"


def phrase(key: str, default: Optional[str] = None, **kw) -> tuple:
    """서버가 지은 글 + **클라가 자기 로케일로 다시 지을 재료**를 함께 돌려준다.

    돌려주는 것 = `(text, spec)`.
      * `text` — 이 프로세스 로케일로 지은 글([`t`] 그대로). 구버전 클라와 정본이 쓴다.
      * `spec` — `{"fmt": <한국어 원문 포맷>, "args": {이름: 값}}`.

    # 왜 필요한가 (로케일 ⓑ)

    Tier B(셀·상태줄 기여)·Tier C(화면 스펙)가 생기면서 **서버가 지은 글**이 클라에
    실려 오기 시작했다. 그 글은 서버 프로세스의 로케일을 타므로, 서버가 ko 면 영어
    사용자도 한국어를 본다 — 이 모듈 머리말의 *"로케일은 클라이언트-로컬"* 규약이
    거기서 깨진다.

    **고정 리터럴**은 클라가 한국어 원문을 키로 번역해 이미 풀렸다(로케일 ⓐ). 남은 것이
    `{pct}%/5h 사용` 처럼 **자리가 있는 글**이다 — 값이 매번 달라 원문이 키가 못 된다.
    그래서 원문 포맷과 값을 **따로** 실어 보내고 클라가 자기 표에서 포맷을 번역한 뒤
    치환한다(Rust `base::i18n::tf` 가 정확히 그 함수다).

    이 모양은 새로 지은 것이 아니다 — 원격 알림(`rnotice.*`)이 이미 *"서버는 키 + 포맷
    인자만 실어 보내고 클라가 t() 로 번역한다"* 로 돌고 있다. 여기서는 키 대신 **한국어
    원문**을 싣는데, 우리 네이티브 클라의 카탈로그가 원문을 키로 쓰기 때문이고, 덕분에
    **못 찾는 클라는 한국어 원문으로 우아하게 degrade** 한다(구버전 호환이 공짜다).

    `text` 를 계속 싣는 이유도 그것이다: `fmt` 를 모르는 클라는 종전과 한 글자도 다르지
    않은 것을 본다 → 프로토콜 버전을 안 연다.

    ⚠ **`args` 에는 로케일 중립인 값만 넣는다** — 수·시각·이름·경로. 번역 대상을 인자로
    넘기면 클라가 **자기 로케일 포맷에 서버 로케일 조각을 끼워** 언어가 섞인다
    (실측 위험: 라벨을 `label=t(…)` 인자로 넘긴 카운트다운 배지가 영어 클라에
    `⏳ 자동재개 30s (input=cancel)` 를 만들었다 — 그 배지는 pytmux-526 에서 기능째
    걷혔다). 번역이 필요한 조각은
    **포맷 문자열 안에** 넣고 그 판을 키로 따로 둔다.
    """
    ko = _CATALOG.get(_FALLBACK, {}).get(key)
    if ko is None:
        ko = default if default is not None else key
    return t(key, default, **kw), {
        "fmt": ko,
        "args": {name: str(value) for name, value in kw.items()},
    }


def resolve(config_lang: Optional[str], env: Optional[Dict[str, str]] = None) -> str:
    """명령 영속을 제외한 초기 로케일을 정한다: config `lang` > 환경 `LANG`/`LC_ALL`.

    config_lang 이 지원 로케일이면 그것을, 아니면 환경 변수가 `ko` 로 시작하면 ko,
    그 외(미설정 포함 — 영어권 기본)는 en. C/POSIX 로케일도 en 으로 떨어진다."""
    if config_lang and config_lang.lower() in LOCALES:
        return config_lang.lower()
    env = env if env is not None else os.environ
    raw = (env.get("LC_ALL") or env.get("LANG") or "").lower()
    return "ko" if raw.startswith("ko") else "en"


# ─────────────────────────────────────────────────────────────────────────────
# 런타임 `lang` 명령 선택의 클라이언트-로컬 영속(opts.json 과 별개의 작은 파일).
# 서버 opts 가 아니라 클라 측에 두는 이유는 로케일이 per-user 이기 때문(위 모듈 docstring).
# 경로는 상태 디렉터리(엔드포인트별)라 같은 서버에 붙는 클라끼리 공유되지만, 값은 마지막
# `lang` 선택이라 단일 사용자 기준으로 충분하다(per-client 분리는 후속 여지).
# ─────────────────────────────────────────────────────────────────────────────
def _lang_file(sock_path: str) -> str:
    return ipc.state_base(sock_path) + ".lang"


def load_persisted(sock_path: str) -> Optional[str]:
    """영속된 로케일 선택을 읽는다. 없거나 미지원이면 None(→ resolve 로 결정)."""
    try:
        with open(_lang_file(sock_path), "r", encoding="ascii") as f:
            v = f.read().strip()
    except (OSError, UnicodeError):
        # 비-ASCII 로 깨진 파일의 UnicodeDecodeError 는 OSError 가 아니다 — 종전에는
        # 그 하나로 클라 기동(`PytmuxApp.__init__`)이 죽었다(검수 pytmux-34 #17).
        return None
    return v if v in LOCALES else None


def save_persisted(sock_path: str, loc: str) -> None:
    """로케일 선택을 영속(best-effort). 실패는 조용히 무시(런타임엔 이미 적용됨)."""
    try:
        with open(_lang_file(sock_path), "w", encoding="ascii") as f:
            f.write(loc)
    except OSError:
        pass


# ─────────────────────────────────────────────────────────────────────────────
# 코어 시드 카탈로그(§6 ①). 단계 ②~⑤ 에서 표면 문자열을 이리로 옮겨 키를 늘린다.
# 지금은 프레임워크 검증용 최소 셋 + `lang` 명령 자체의 피드백만 담는다.
# 키 규약: "<도메인>.<이름>" (예: capture.status_on). 포맷 인자는 {name} 형식.
# ─────────────────────────────────────────────────────────────────────────────
register({
    "ko": {
        "lang.changed": "언어: {name}",
        "lang.usage": "사용법: lang ko|en",
        "lang.name.ko": "한국어",
        "lang.name.en": "English",
        "capture.tab": "출력 캡처(REC)",
        "capture.status_on": "상태: ON (캡처 중)",
        "capture.status_off": "상태: OFF",
        "ui.search": "검색…",
        # §10-21ⓧ2 — 패널 글의 경로를 눌러 전체 경로를 복사했을 때.
        "span.copied": "경로를 복사했다: {path}",
        # pytmux-783 — OSC 8 링크를 눌렀을 때. 낱말은 GUI(`act_on_span`)와 같다.
        "span.link_opened": "링크를 열었습니다: {url}",
        "span.link_failed": "링크를 열지 못했습니다: {url}",
        "ui.cmd_mode_badge": "CMD(←↑↓→ 이동, : 명령) ",
        # pytmux-467(449 ⑷): prefix 를 누르고 **다음 키를 기다리는 중**이라는 표식.
        # 낱말은 GUI 칩과 같은 것을 쓴다(`base::keys::InputMode::badge`) — 같은 상태가
        # 클라마다 다른 낱말로 보이면 그것부터가 갈림이다.
        "ui.block_mode_badge": "[block] ",
        "blocks.none_shell": "이 패널에는 블록이 없다 — 셸 통합(OSC 133)이 명령 경계를 알려 줘야 생긴다",
        "blocks.none_claude": "이 패널에는 아직 고를 턴이 없다 — 프롬프트를 한 번 보내면 턴 단위로 골라진다",
        "blocks.none_claude_no_scrollback": "이 Claude 패널에는 스크롤백이 없습니다 — fullscreen(대체 화면)이면 pytmux가 턴을 나눌 수 없으니 Claude의 transcript 모드를 쓰세요",
        # 블록 요약 판(pytmux-538 · blocks 플러그인 `summary`)
        "blocks.summary_head": "▾ 블록 {n}개",
        "blocks.summary_title": "블록 요약",
        "blocks.summary_no_cmd": "(명령 미상)",
        "ui.prefix_mode_badge": "[prefix] ",
    },
    "en": {
        "lang.changed": "Language: {name}",
        "lang.usage": "usage: lang ko|en",
        "lang.name.ko": "한국어",
        "lang.name.en": "English",
        "capture.tab": "Output capture (REC)",
        "capture.status_on": "Status: ON (capturing)",
        "capture.status_off": "Status: OFF",
        "ui.search": "Search…",
        "span.copied": "Copied path: {path}",
        "span.link_opened": "Opened link: {url}",
        "span.link_failed": "Could not open link: {url}",
        "ui.cmd_mode_badge": "CMD(←↑↓→ move, : cmd) ",
        "ui.block_mode_badge": "[block] ",
        "blocks.none_shell": "No blocks in this pane \u2014 shell integration (OSC 133) must report command boundaries",
        "blocks.none_claude": "No turns to pick yet \u2014 send one prompt and turns become selectable",
        "blocks.none_claude_no_scrollback": "This Claude pane has no scrollback \u2014 in fullscreen (alternate screen), pytmux can't split turns. Use Claude's transcript mode.",
        "blocks.summary_head": "\u25be {n} blocks",
        "blocks.summary_title": "Block summary",
        "blocks.summary_no_cmd": "(command unknown)",
        "ui.prefix_mode_badge": "[prefix] ",
    },
})

# §6 ⑤ 사용량 트리(core clientscreens.usage_bar_lines) — Claude /usage 한도 표시.
# Claude 도메인이지만 core 코드라 core 시드에 둔다(라벨 폭은 _char_cells 로 로케일 적응).
register({
    "ko": {
        "usage.session_5h": "세션 5h",
        "usage.week_all": "주 전체",
        "usage.week_sonnet": "주 Sonnet",
        "usage.exit_title": "Claude 세션 종료 · 사용량(/usage)",
        "usage.exit_session_tokens": "이 세션 토큰",
        "usage.used": "사용",
        "usage.account": "계정(/usage): {acct}",
        "usage.account_unknown": "계정(/usage): 미확인 (폰 앱과 같은 계정인지 확인)",
        "usage.ago_hm": "{h}시간 {m}분",
        "usage.ago_m": "{m}분",
        "usage.measured_ago": "({ago} 전 실측 — 갱신은 [u]/claude-usage)",
    },
    "en": {
        "usage.session_5h": "Session 5h",
        "usage.week_all": "Week all",
        "usage.week_sonnet": "Week Sonnet",
        "usage.exit_title": "Claude session ended · usage (/usage)",
        "usage.exit_session_tokens": "This session tokens",
        "usage.used": "used",
        "usage.account": "Account (/usage): {acct}",
        "usage.account_unknown": "Account (/usage): unknown (verify it matches your phone app)",
        "usage.ago_hm": "{h}h {m}m",
        "usage.ago_m": "{m}m",
        "usage.measured_ago": "(measured {ago} ago — refresh: [u]/claude-usage)",
    },
})

# §6 ⑤+ 다이얼로그 본문 — client.py confirm/InfoScreen 이 넘기는 메시지·제목.
register({
    "ko": {
        "dialog.kill_pytmux_msg": "이 탭을 닫으면 pytmux 가 종료됩니다(모든 셸 종료). 닫을까요?",
        "dialog.kill_pytmux_remote_msg": "이것이 마지막 로컬 탭입니다. 닫으면 pytmux 가 종료되고(모든 셸 종료) 열려 있는 원격 탭 보기도 함께 끊깁니다. 닫을까요?",
        "dialog.kill_pytmux_title": "pytmux 종료",
        "dialog.kill_tab_msg": "이 탭을 닫을까요? 탭의 셸이 종료됩니다.",
        "dialog.kill_tab_title": "탭 닫기",
        "dialog.kill_pinned_msg": "고정 탭 '{name}' 을(를) 닫을까요? 고정 탭은 상시 유지용입니다 — 탭의 셸이 종료됩니다.",
        "dialog.kill_pinned_title": "고정 탭 닫기",
        "dialog.detach_remote_msg": "원격 탭 {host} 을(를) 분리할까요? 원격 셸은 그대로 두고 이 탭만 닫힙니다.",
        "dialog.detach_remote_title": "원격 탭 분리",
        "dialog.kill_server_msg": "서버와 모든 탭·셸을 종료합니다. 이 pytmux 세션이 끝납니다. 계속할까요?",
        "dialog.kill_server_title": "서버 종료",
        "dialog.kill_server_yes": "종료",
        "dialog.restart_confirm_title": "재시작 확인",
        "dialog.restart_yes": "재시작",
        "dialog.status_title": "상태",
        "dialog.status_tab_server": "서버",
    },
    "en": {
        "dialog.kill_pytmux_msg": "Closing this tab will quit pytmux (all shells end). Close?",
        "dialog.kill_pytmux_remote_msg": "This is the last local tab. Closing it quits pytmux (all shells end) and also disconnects your open remote tab views. Close?",
        "dialog.kill_pytmux_title": "Quit pytmux",
        "dialog.kill_tab_msg": "Close this tab? The tab's shells will end.",
        "dialog.kill_tab_title": "Close tab",
        "dialog.kill_pinned_msg": "Close pinned tab '{name}'? Pinned tabs are meant to stay — the tab's shells will end.",
        "dialog.kill_pinned_title": "Close pinned tab",
        "dialog.detach_remote_msg": "Detach remote tab {host}? The remote shell stays running; only this tab closes.",
        "dialog.detach_remote_title": "Detach remote tab",
        "dialog.kill_server_msg": "This kills the server and all tabs/shells. This pytmux session will end. Continue?",
        "dialog.kill_server_title": "Kill server",
        "dialog.kill_server_yes": "Kill",
        "dialog.restart_confirm_title": "Restart confirmation",
        "dialog.restart_yes": "Restart",
        "dialog.status_title": "Status",
        "dialog.status_tab_server": "Server",
    },
})

# §6 ④ 모달 스크린 — 명령목록·옵션·정보·확인·버퍼/레이아웃 피커의 furniture(제목·
# 서브타이틀·빈 상태·네비 힌트·버튼). 다이얼로그 본문(메시지)은 호출부(client.py)가
# 넘기므로 별도 단계에서 다룬다.
register({
    "ko": {
        "screen.empty": "(없음)",
        "screen.close": "닫기",
        "screen.cancel": "취소",
        "screen.info": "정보",
        "screen.confirm": "확인",
        "screen.no_search_results": "(검색 결과 없음)",
        "screen.command_list": "명령 목록",
        "screen.cmdlist_sub": "타이핑 검색 · ←→/클릭 탭 · ↑↓ 명령 · Home/End 처음·끝 · Enter 선택 · Esc 닫기",
        "screen.options_title": "{cmd} 옵션 · ←→ 값 · Enter 실행 · Esc",
        "screen.infotabs_sub": "←→ 탭·닫기[x] · ↑↓ 항목 · Enter/Esc 닫기",
        "screen.confirm_sub": "←→ 이동 · Enter 확정 · y/n · Esc 취소",
        "screen.no_buffers": "(버퍼 없음)",
        "screen.tab_switcher": "탭 전환",
        "screen.tab_switcher_sub": "Tab 다음 · Shift+Tab 이전 · Enter 전환 · Esc 취소",
        "screen.layout_load": "레이아웃 불러오기",
        "screen.no_layouts": "(저장된 레이아웃 없음)",
        "screen.save_layout_prompt": "레이아웃 이름으로 저장",
        "screen.layout_to_new": "레이아웃 → 새 탭",
        "screen.layout_to_over": "레이아웃 → 현재 탭 덮어쓰기",
        "screen.merge_remote_title": "원격 탭 머지 → {dir} · Enter 선택 · h/v 방향 · Esc",
        "screen.merge_remote_lr": "가로 │",
        "screen.merge_remote_tb": "세로 ─",
        "screen.notice_history_title": "알림 이력 (최근 {n})",
        "screen.notice_history_hint": "↑↓ PgUp/PgDn Home/End 이동 · ⏎ 전문 · c 복사 · Esc 닫기",
        "screen.notice_history_empty": "(지나간 알림 없음)",
        "screen.layout_preset": "레이아웃 프리셋",
        "search.prompt_up": "search ↑ (이전 방향)",
        "search.scrollback": "스크롤백 검색",
        "search.all_prompt": "모든 탭·패널 검색",
        "screen.search_all_title": "전역 검색 «{q}» — {n}건 · 패널 {panes}개",
        "screen.search_all_cut": "상한 {cap}건에서 잘렸다(검색어를 좁힐 것)",
        "screen.search_all_pane_cut": "패널 {n}개는 {per}건까지만 실었다",
        "screen.search_all_sub": "↑↓ 이동 · Enter 그 자리로 · Esc 닫기",
        # 원격 팬아웃 요약(pytmux-27 ②) — 빠진 곳을 반드시 말한다.
        "screen.search_all_remote": "원격 {ok}/{total}곳",
        "screen.search_all_remote_miss": "빠진 곳 — {names}",
        "screen.search_all_st_timeout": "무응답",
        "screen.search_all_st_down": "끊김",
        "screen.search_all_st_skipped": "상한이 먼저 찼다",
        "screen.search_all_st_hops": "홉 상한",
        "screen.search_all_st_hidden": "숨긴 탭 {n}건",
        "screen.search_all_st_dropped": "상한에 걸려 {n}건 못 실었다",
        "screen.more_up": "  ↑ 더 …",
        "screen.more_down": "  ↓ 더 …",
        "screen.arg_recent": "이전 입력",
        "screen.arg_choice": "선택지",
        # 통합 설정 화면(:settings)
        "screen.settings_title": "설정",
        "screen.settings_sub": "↑↓ 이동 · ←→ 값 변경 · Tab/클릭 카테고리 · Enter 입력/열기 · Esc 닫기",
        "setting.open": "열기",
        "setting.unset": "미설정",
        "setting.unknown": "미상(서버)",
        "setting.restart": "재시작 시 발효",
        # 설정 값 표시 라벨(저장값→사람친화 라벨; 미등록값은 원값 그대로)
        "setval.on": "켜짐",
        "setval.off": "꺼짐",
        # `mouse-drag-copy` 의 세 번째 값 — 평드래그는 앱에, 복사는 Shift 로.
        "setval.shift": "Shift 로",
        "setval.always": "항상",
        "setval.auto": "자동",
        "setval.top": "위",
        "setval.bottom": "아래",
        "setval.ko": "한국어",
        "setval.en": "English",
        # 설정 카테고리
        "setcat.표시": "표시",
        "setcat.입력": "입력/키",
        "setcat.동작": "동작",
        "setcat.상태줄": "상태줄",
        "setcat.고급": "고급/기능",
        # '키' 탭(읽기 전용 키 레퍼런스 — `_build_keys_category`). 종전엔 이 줄이 없어
        # en 로케일에서도 '키'가 그대로 샜다(pytmux-592 에서 짝을 채웠다).
        "setcat.키": "키",
        # 설정 라벨(setting.<key>)
        "setting.inactive-dim": "비활성 패널 흐리게",
        "setting.inactive-dim-ratio": "흐리게 세기",
        "setting.tab-bar": "탭 바 표시",
        "setting.status-position": "상태줄 위치",
        "setting.remote-title": "원격 탭 제목",
        "setting.single-border": "단일 패널 테두리",
        "setting.pane-border-status": "패널 헤더 표시",
        "setting.language": "언어",
        "setting.mouse": "마우스",
        "setting.mouse-drag-copy": "드래그 복사(외곽선 없이)",
        "setting.mouse-drag-threshold": "드래그 인정 최소 이동(칸)",
        "setting.copy-unwrap": "복사 시 접힌 줄 펴기",
        "setting.set-clipboard": "앱의 복사를 클립보드에(OSC 52)",
        "setting.mode-keys": "복사 모드 키",
        "setting.alt-scroll": "휠 스크롤백(1007)",
        "setting.prefix": "prefix 키",
        "setting.strip-box-drawing": "붙여넣기 테두리 제거",
        "setting.default-path": "새 패널 시작 경로",
        "setting.claude-command": "Claude 탭 실행 명령(esc c)",
        "setting.set-titles": "터미널 제목 설정",
        "setting.desktop-notify": "OS 알림(벨·Claude 턴 끝)",
        "setting.status-interval": "상태줄 갱신 주기(초)",
        "setting.automatic-rename": "탭 자동 이름",
        "setting.monitor-activity": "활동 모니터",
        "setting.monitor-bell": "벨 모니터",
        "setting.synchronize-panes": "입력 동기화",
        "setting.coalesce-repaints": "리페인트 합치기",
        "setting.nest-auto-attach": "중첩 자동 승격",
        "setting.exit-empty": "세션 0개 시 종료",
        "setting.exit-bang": "Claude exit! 로 탭 닫기",
        "setting.shell-integration": "셸 통합 자동 주입",
        "setting.prompt-history-bar": "Claude 최근 프롬프트 고정 바",
        "setting.namesync-auto": "Claude 이름 자동 통일(namesync)",
        "setting.vt-parser": "VT 파서 백엔드",
        # 종전에는 이 셋이 없어 설정 판이 옵션 키 그대로 떴다(pytmux-660) — GUI 가 쓰던 글을 정본에 싣는다.
        "setting.ambiguous-width": "모호폭 문자 처리",
        "setting.win-mouse-motion": "Windows 마우스 이동 추적",
        "setting.window-size": "창 크기 규칙",
        "setting.history-limit": "스크롤백 행 수(새 패널부터)",
        "setting.status-left": "상태줄 왼쪽 포맷",
        "setting.status-right": "상태줄 오른쪽 포맷",
        "setting.status-bg": "상태줄 배경색",
        "setting.status-fg": "상태줄 글자색",
        # (setting.token-saver/model/token-log 는 claude-code 플러그인이
        #  i18n.register 로 등록 — 'Claude' 설정 카테고리 이전, delete-to-disable.)
        "setting.list-keys": "키 바인딩 목록…",
    },
    "en": {
        "screen.empty": "(none)",
        "screen.close": "Close",
        "screen.cancel": "Cancel",
        "screen.info": "Info",
        "screen.confirm": "Confirm",
        "screen.no_search_results": "(no results)",
        "screen.command_list": "Commands",
        "screen.cmdlist_sub": "Type to search · ←→/click tabs · ↑↓ commands · Home/End first·last · Enter select · Esc close",
        "screen.options_title": "{cmd} options · ←→ value · Enter run · Esc",
        "screen.infotabs_sub": "←→ tabs·close[x] · ↑↓ items · Enter/Esc close",
        "screen.confirm_sub": "←→ move · Enter confirm · y/n · Esc cancel",
        "screen.no_buffers": "(no buffers)",
        "screen.tab_switcher": "Switch tab",
        "screen.tab_switcher_sub": "Tab next · Shift+Tab prev · Enter switch · Esc cancel",
        "screen.layout_load": "Load layout",
        "screen.no_layouts": "(no saved layouts)",
        "screen.save_layout_prompt": "Save layout as name",
        "screen.layout_to_new": "Layout → new tab",
        "screen.layout_to_over": "Layout → overwrite current tab",
        "screen.merge_remote_title": "Merge remote tab → {dir} · Enter select · h/v dir · Esc",
        "screen.merge_remote_lr": "side │",
        "screen.merge_remote_tb": "stack ─",
        "screen.notice_history_title": "Notice history (last {n})",
        "screen.notice_history_hint": "↑↓ PgUp/PgDn Home/End move · ⏎ full text · c copy · Esc close",
        "screen.notice_history_empty": "(no past notices)",
        "screen.layout_preset": "Layout preset",
        "search.prompt_up": "search ↑ (previous)",
        "search.scrollback": "Scrollback search",
        "search.all_prompt": "Search all tabs/panes",
        "screen.search_all_title": "Search all «{q}» — {n} hits · {panes} panes",
        "screen.search_all_cut": "cut at the {cap} cap (narrow the query)",
        "screen.search_all_pane_cut": "{n} pane(s) capped at {per}",
        "screen.search_all_sub": "↑↓ move · Enter jump there · Esc close",
        "screen.search_all_remote": "remote {ok}/{total}",
        "screen.search_all_remote_miss": "missing — {names}",
        "screen.search_all_st_timeout": "no reply",
        "screen.search_all_st_down": "link down",
        "screen.search_all_st_skipped": "cap filled first",
        "screen.search_all_st_hops": "hop cap",
        "screen.search_all_st_hidden": "{n} in hidden tab(s)",
        "screen.search_all_st_dropped": "{n} dropped at the cap",
        "screen.more_up": "  ↑ more …",
        "screen.more_down": "  ↓ more …",
        "screen.arg_recent": "recent",
        "screen.arg_choice": "choice",
        # Unified settings screen (:settings)
        "screen.settings_title": "Settings",
        "screen.settings_sub": "↑↓ move · ←→ change · Tab/click category · Enter edit/open · Esc close",
        "setting.open": "open",
        "setting.unset": "unset",
        "setting.unknown": "unknown (server)",
        "setting.restart": "takes effect on restart",
        "setval.on": "on",
        "setval.off": "off",
        "setval.shift": "on Shift",
        "setval.always": "always",
        "setval.auto": "auto",
        "setval.top": "top",
        "setval.bottom": "bottom",
        "setval.ko": "Korean",
        "setval.en": "English",
        "setcat.표시": "Display",
        "setcat.입력": "Input/Keys",
        "setcat.동작": "Behavior",
        "setcat.상태줄": "Status bar",
        "setcat.고급": "Advanced/Features",
        "setcat.키": "Keys",
        "setting.inactive-dim": "Dim inactive panes",
        "setting.inactive-dim-ratio": "Dim strength",
        "setting.tab-bar": "Tab bar",
        "setting.status-position": "Status bar position",
        "setting.remote-title": "Remote tab title",
        "setting.single-border": "Single-pane border",
        "setting.pane-border-status": "Pane header",
        "setting.language": "Language",
        "setting.mouse": "Mouse",
        "setting.mouse-drag-copy": "Drag-to-copy (no borders)",
        "setting.mouse-drag-threshold": "Drag threshold (cells)",
        "setting.copy-unwrap": "Unwrap folded lines on copy",
        "setting.set-clipboard": "App copies reach the clipboard (OSC 52)",
        "setting.mode-keys": "Copy-mode keys",
        "setting.alt-scroll": "Wheel scrollback (1007)",
        "setting.prefix": "Prefix key",
        "setting.strip-box-drawing": "Strip pane borders on paste",
        "setting.default-path": "New-pane start path",
        "setting.claude-command": "Claude tab command (esc c)",
        "setting.set-titles": "Set terminal title",
        "setting.desktop-notify": "Desktop notifications (bell, Claude turn end)",
        "setting.status-interval": "Status update interval (s)",
        "setting.automatic-rename": "Tab auto-rename",
        "setting.monitor-activity": "Activity monitor",
        "setting.monitor-bell": "Bell monitor",
        "setting.synchronize-panes": "Synchronize input",
        "setting.coalesce-repaints": "Coalesce repaints",
        "setting.nest-auto-attach": "Nested auto-attach",
        "setting.exit-empty": "Exit on empty",
        "setting.exit-bang": "Close tab on Claude exit!",
        "setting.shell-integration": "Auto shell integration",
        "setting.prompt-history-bar": "Pin latest Claude prompt",
        "setting.namesync-auto": "Auto-unify Claude names (namesync)",
        "setting.vt-parser": "VT parser backend",
        "setting.ambiguous-width": "Ambiguous-width chars",
        "setting.win-mouse-motion": "Windows mouse motion",
        "setting.window-size": "Window size rule",
        "setting.history-limit": "Scrollback rows (new panes)",
        "setting.status-left": "Status-left format",
        "setting.status-right": "Status-right format",
        "setting.status-bg": "Status background",
        "setting.status-fg": "Status foreground",
        # (setting.token-saver/model/token-log registered by the
        #  claude-code plugin via i18n.register — 'Claude' settings category moved.)
        "setting.list-keys": "Key bindings…",
    },
})

# §6 ② 상태줄·경고·헤더 — 클라 transient 알림(display_message)/종료 메시지/캡처 정보.
register({
    "ko": {
        # 연결/재접속/재시작 상태 알림
        "msg.connect_failed": "pytmux: 서버에 연결할 수 없습니다",
        "msg.reconnect_failed": "pytmux: 서버 재접속 실패",
        "msg.restart_done": "pytmux: 서버 재시작 완료 — 재접속됨",
        "msg.restart_done_win_noclient": "pytmux: 전체 재시작 완료 — 세션 보존 (Windows: 클라 코드는 미갱신, 반영하려면 pytmux 재실행)",
        "msg.reconnect_failed_net": "pytmux: 재접속 실패 — 네트워크 확인",
        "msg.reconnected_resync": "pytmux: 재접속됨 — 화면 재동기",
        "msg.server_restarting": "pytmux: 서버 재시작 중…",
        "msg.server_terminated": "pytmux: 서버가 종료되었습니다",
        "msg.server_lost": "pytmux: 서버 연결이 끊겼고 재접속에 실패했습니다 — 서버 프로세스가 외부에서 강제 종료됐는지 확인하세요(pythonw 일괄 kill 등)",
        # 핸드셰이크 거절(pytmux-586 G5) — 종전엔 이 둘도 server_lost 로 끝나 «외부 kill» 을 의심하게 했다.
        "msg.proto_mismatch": "pytmux: 서버와 프로토콜 버전이 다릅니다(서버 {server} · 클라 {client}) — 서버와 클라를 같은 판으로 맞추세요",
        "msg.auth_failed": "pytmux: 서버가 인증을 거부했습니다 — 토큰이 맞지 않습니다(다른 사용자의 서버이거나 토큰 파일이 지워졌습니다)",
        "msg.restart_dryrun": "pytmux: 재시작 전 드라이런 점검 중…",
        "msg.server_restart": "pytmux: 서버 재시작…",
        "msg.config_warn_more": " 외 {n}건",
        # 클립보드/복사
        "msg.paste_in_progress": "클립보드 붙여넣기 중… 잠시만요 (ESC 로 빠져나가기)",
        "msg.paste_image_path": "클립보드 이미지 → 경로 붙여넣기: {path}",
        "msg.paste_image_remote": "클립보드 이미지 → 원격 전송 후 경로 붙여넣기: {path}",
        "msg.paste_image_remote_fail": "이미지 원격 전송 실패(scp 오류) — 로컬 경로 붙여넣기: {path}",
        "msg.paste_image_app": "이미지 붙여넣기 → 내부 앱(Alt+V)",
        "msg.paste_image_compose_fail": "작성창엔 이미지를 넣을 수 없음(경로 저장 실패)",
        "msg.clipboard_empty": "클립보드가 비어있거나 읽을 수 없음",
        "msg.copied_chars": "{n} chars 복사됨",
        "msg.clipboard_suffix": " (클립보드)",
        "msg.clipboard_failed_suffix": " (pytmux 버퍼만 — OS 클립보드 실패)",
        # 컴포즈 오버레이(블록 선택 작성창 → 활성 패널 bracketed 투입)
        "compose.title": "프롬프트 작성 (블록 선택 편집)",
        "compose.hint": "Enter 전송 · Shift+Enter 줄바꿈 · Esc 메뉴 · Shift+방향키/Ctrl+A 선택",
        "compose.hint_esc": "ESC 메뉴 — : 명령(paste-image 등) · Esc 취소 · 그 외 키 편집 복귀",
        "compose.esc_badge": "ESC 모드",
        "compose.empty": "(빈 내용 — 투입할 것이 없습니다)",
        # 캡처(REC)
        "msg.captured_chars": "{n} chars 버퍼에 캡처됨",
        "msg.capture_toggle": "출력 캡처 {state} (상태줄 REC)",
        "msg.inactive_dim": "비활성 패널 흐리게 {state}",
        "msg.inactive_dim_ratio": "비활성 패널 흐리게 세기 {ratio}",
        "msg.inactive_dim_ratio_bad": "세기는 0~0.8 사이 숫자여야 합니다",
        "msg.mouse_drag_threshold": "드래그 인정 최소 이동 {n}칸",
        "msg.mouse_drag_threshold_bad": "최소 이동은 1~20 사이 숫자여야 합니다",
        "msg.strip_box_drawing": "붙여넣기 시 테두리 제거 {state}",
        "msg.copy_unwrap": "복사 시 접힌 줄 펴기 {state}",
        "msg.setting_save_failed": "설정 파일 저장 실패: {err}",
        "msg.open_capture_dir": "기록 폴더 열기",
        "msg.no_capture_dir": "열 기록 폴더가 없습니다(캡처 꺼짐)",
        # 진단/기타
        "msg.mouse_log": "마우스 진단 로그: {path}",
        "msg.bad_tab_index": "탭 번호 범위 초과: {v}",
        # 서버가 「아무도 이 화면을 안 집었다」를 말하는 자리(`servercmd` ·
        # `plugins/__init__`). 서버발 알림이라 클라가 키로 번역한다 —
        # 종전에는 카탈로그에 줄이 없어 `t()` 가 서버의 한국어 `text` 로 떨어졌고,
        # 영어 사용자에게 그대로 한국어로 떴다(pytmux-34 전수 스윕).
        "msg.plugin_screen_missing": "{name}: 이 기능은 화면 스펙을 제공하지 않습니다",
        # close-tab(pytmux-727) 이 패널 일부를 셸만 끝냈을 때(서버발 알림 · 키로 번역).
        "msg.close_tab_shell_only": "탭을 닫았지만 패널 {n}개는 셸만 끝냈습니다 — 그 안의 앱·자식 프로세스가 남았을 수 있습니다",
        # 콘텐츠 탭(pytmux-742) 서버발 알림 — 키로 번역.
        "msg.content_tab_refused": "콘텐츠 탭에서는 이 조작을 할 수 없습니다",
        "msg.content_kind_unknown": "알 수 없는 콘텐츠 종류입니다: {kind}",
        "msg.search_bad_regex": "잘못된 정규식입니다: {err}",
        "word.toggle": "토글",
    },
    "en": {
        "msg.connect_failed": "pytmux: cannot connect to server",
        "msg.reconnect_failed": "pytmux: server reconnect failed",
        "msg.restart_done": "pytmux: server restarted — reconnected",
        "msg.restart_done_win_noclient": "pytmux: full restart done — session preserved (Windows: client code not updated; relaunch pytmux to apply)",
        "msg.reconnect_failed_net": "pytmux: reconnect failed — check network",
        "msg.reconnected_resync": "pytmux: reconnected — resyncing screen",
        "msg.server_restarting": "pytmux: server restarting…",
        "msg.server_terminated": "pytmux: server has terminated",
        "msg.server_lost": "pytmux: lost the server connection and could not reconnect — check whether the server process was killed externally (e.g. a blanket pythonw kill)",
        "msg.proto_mismatch": "pytmux: protocol version differs from the server (server {server} · client {client}) — run the same version of server and client",
        "msg.auth_failed": "pytmux: the server refused authentication — the token does not match (another user's server, or the token file was removed)",
        "msg.restart_dryrun": "pytmux: pre-restart dry-run check…",
        "msg.server_restart": "pytmux: restarting server…",
        "msg.config_warn_more": " +{n} more",
        "msg.plugin_screen_missing":
            "{name}: this feature provides no screen spec",
        "msg.content_tab_refused": "This action is not available in a content tab",
        "msg.content_kind_unknown": "Unknown content kind: {kind}",
        "msg.search_bad_regex": "Invalid regular expression: {err}",
        "msg.close_tab_shell_only":
            "Tab closed, but {n} pane(s) only had their shell ended — apps or child processes inside may still be running",
        "msg.paste_in_progress": "Pasting clipboard… please wait (ESC to abort)",
        "msg.paste_image_path": "Clipboard image → pasted path: {path}",
        "msg.paste_image_remote": "Clipboard image → transferred to remote, pasted path: {path}",
        "msg.paste_image_remote_fail": "Image remote transfer failed (scp error) — pasted local path: {path}",
        "msg.paste_image_app": "Image paste → inner app (Alt+V)",
        "msg.paste_image_compose_fail": "Can't add image to compose (path save failed)",
        "msg.clipboard_empty": "Clipboard is empty or unreadable",
        "msg.copied_chars": "{n} chars copied",
        "msg.clipboard_suffix": " (clipboard)",
        "msg.clipboard_failed_suffix": " (pytmux buffer only — OS clipboard failed)",
        "compose.title": "Compose prompt (block-select editing)",
        "compose.hint": "Enter send · Shift+Enter newline · Esc menu · Shift+arrows/Ctrl+A select",
        "compose.hint_esc": "ESC menu — : command (paste-image etc.) · Esc cancel · any key resume",
        "compose.esc_badge": "ESC MODE",
        "compose.empty": "(empty — nothing to inject)",
        "msg.captured_chars": "{n} chars captured to buffer",
        "msg.capture_toggle": "Output capture {state} (status REC)",
        "msg.inactive_dim": "Inactive-pane dim {state}",
        "msg.inactive_dim_ratio": "Inactive-pane dim strength {ratio}",
        "msg.inactive_dim_ratio_bad": "Strength must be a number between 0 and 0.8",
        "msg.mouse_drag_threshold": "Drag threshold {n} cell(s)",
        "msg.mouse_drag_threshold_bad": "Threshold must be a number between 1 and 20",
        "msg.strip_box_drawing": "Strip pane borders on paste {state}",
        "msg.copy_unwrap": "Unwrap folded lines on copy {state}",
        "msg.setting_save_failed": "Failed to save config file: {err}",
        "msg.open_capture_dir": "Opening capture folder",
        "msg.no_capture_dir": "No capture folder to open (capture off)",
        "msg.mouse_log": "Mouse debug log: {path}",
        "msg.bad_tab_index": "Tab number out of range: {v}",
        "word.toggle": "toggle",
    },
})

# §2.2 마우스 기능 발견성 — list-keys 팝업이 1급 마우스 제스처를 노출(구현됐으나
# ?목록·메뉴 어디에도 안 떠 사장됐던 것). 키 자체는 비번역(예: "Shift").
register({
    "ko": {
        "keys.title": "키 · 마우스",
        "keys.mouse_header": "마우스 제스처",
        "keys.g_click": "휠 — 스크롤백 스크롤 · 클릭 — 패널 포커스",
        "keys.g_divider": "경계선 드래그 — 패널 크기 조절",
        "keys.g_header": "패널 헤더(위 테두리) 드래그 — 패널을 들어 다른 패널과 "
                         "swap · 탭으로 이동 · [+]에 놓아 새 탭",
        # 평드래그=선택→복사, Shift+드래그=앱에 전달(p4 65423 에서 뒤바뀐 뒤 이 문구만
        # 옛 동작으로 남아 있었다 — clientcmd 의 default 는 고쳤지만 t() 는 등록된
        # 번역을 우선하므로 사용자에겐 계속 옛 안내가 보였다).
        "keys.g_drag": "왼쪽 드래그 — 텍스트 선택 → 클립보드 복사"
                       "(최소 이동 mouse-drag-threshold)",
        "keys.g_shift": "Shift+드래그 — 내부 앱에 마우스 전달"
                        "(에디터 패널 스플리터 등)",
        "keys.g_tab": "탭 드래그 — 탭 재정렬 · 패널 위로 끌어 분할",
        "keys.user_header": "사용자 키 바인딩",
        "keys.none": "(없음)",
    },
    "en": {
        "keys.title": "Keys & Mouse",
        "keys.mouse_header": "Mouse gestures",
        "keys.g_click": "Wheel — scroll scrollback · Click — focus pane",
        "keys.g_divider": "Drag divider — resize panes",
        "keys.g_header": "Drag pane header (top border) — pick up the pane: swap "
                         "with another · move to a tab · drop on [+] for a new tab",
        "keys.g_drag": "Left-drag — select text → copy to clipboard "
                       "(minimum travel: mouse-drag-threshold)",
        "keys.g_shift": "Shift+drag — forward the drag to the app inside "
                        "(e.g. an editor's pane splitter)",
        "keys.g_tab": "Drag tab — reorder · drop onto a pane to split",
        "keys.user_header": "User key bindings",
        "keys.none": "(none)",
    },
})

# §6 추가(2026-06-17): 그동안 한국어 리터럴로 박혀 있던 클라 팝업/안내 — 자동재개(AR)
# 설명, restart 드라이런/재확인, version·서버정보 팝업, remote/vt-parser 안내. 영어
# 로케일에서 한국어로 새던 표면을 t() 경로로 전환(완전 ko/완전 en).
register({
    "ko": {
        # 자동 재개(AR) 설명 팝업
        # restart 재확인(드라이런 FAIL)
        "restart.label_all": "전체 재시작", "restart.label_server": "서버 재시작",
        "restart.fail_header": "드라이런 FAIL — {label} 안전 점검에서 문제가 있습니다:",
        "restart.cannot": "재시작할 수 없다 — {why}. 창을 닫고 pytmux 를 다시 띄우면 새 코드로 뜬다(그때 패널은 사라진다)",
        "restart.cannot_why_unknown": "이 서버는 자기를 다시 띄울 수 없다",
        "jump.no_scrollback": "뛸 프롬프트가 없다 — 이 패널은 스크롤백이 비어 있다(Claude 가 fullscreen 이면 스티키 바를 누르거나 transcript 모드의 이전·다음 프롬프트 키를 쓴다)",
        "restart.fail_item": "  [FAIL] {lbl}",
        "restart.confirm_q": "그래도 재시작할까요?",
        # restart-check 드라이런 결과 팝업
        "restartcheck.safe": "✅ 안전 — restart-all 수행 가능",
        "restartcheck.unsafe": "⚠️ 주의 — 아래 FAIL 항목 확인 후 진행",
        "restartcheck.item": "  [{res}] {label}",
        "restartcheck.serialize_err": "        직렬화 오류: {err}",
        "restartcheck.srv_ver": "  서버 버전: 실행={run}  디스크={disk}",
        "restartcheck.updated": "  → 재시작 시 갱신됨", "restartcheck.same": "  (동일)",
        "restartcheck.cli_ver": "  클라 버전: 실행={run}  디스크={disk}",
        "restartcheck.note": "  (버전 차이는 위험이 아니라 '재시작이 새 코드를 로드'를 뜻함)",
        "restartcheck.title": "restart-check (드라이런)",
        # 점검 항목 라벨(clientutil._restart_check_eval · 검수 pytmux-34 #15 — 종전 하드코딩).
        # ko 문구는 Rust `en_core.rs` 의 원문 키와 같게 둔다(두 클라가 같은 화면).
        "restartcheck.lbl_reexec": "서버 re-exec 지원(POSIX·이벤트루프)",
        "restartcheck.lbl_relaunch_win": "서버 재기동 지원(pty-host 인수인계)",
        "restartcheck.lbl_sessions": "복원할 세션 존재",
        "restartcheck.lbl_serialize": "상태 직렬화 round-trip",
        "restartcheck.lbl_fd": "패널 master fd 보유 ({n}/{total})",
        "restartcheck.lbl_client": "클라이언트 relaunch 인자 해석",
        # 재접속·전체 재시작·휠 스크롤백 알림(검수 pytmux-34 #15 — 종전 하드코딩)
        "msg.reconnecting": "pytmux: 재접속 중…",
        "msg.reconnecting_auto": "pytmux: 재접속 중… (자동 회복)",
        "msg.full_restart": "pytmux: 전체 재시작 — 서버 재시작 + 클라 재기동…",
        "msg.alt_scroll_on": "휠 스크롤백: pytmux 처리(1007 끔)",
        "msg.alt_scroll_off": "휠 스크롤백: 터미널 기본",
        # version 팝업
        "version.header": "pytmux 버전 / 업타임",
        "version.client": "  클라이언트  {ver:<14}  업타임 {up}",
        "version.server": "  서버        {ver:<14}  업타임 {up}",
        "version.pid": "  (서버 pid {pid})",
        # §10-21ⓐ3 — 이 클라가 무엇인가(서버는 원격일 수 있어 OS 가 다를 수 있다).
        "version.build": "  (빌드 {name})",
        # 서버 정보(host status) 탭
        "hoststatus.host": "호스트: {host}",
        "hoststatus.conn": "연결: {kind}",
        "hoststatus.conn_remote": "원격(ssh)", "hoststatus.conn_local": "로컬",
        "hoststatus.sock": "소켓: {sock}",
        "hoststatus.rtt": "RTT: {rtt} ms (임계 {thr} ms)",
        "hoststatus.rtt_graph": "RTT 그래프 (최근 60분):",
        "hoststatus.rtt_axis_start": "-60분",
        "hoststatus.rtt_axis_now": "지금",
        "hoststatus.rtt_stats": "peak {peak} ms · 평균 {avg} ms · 표본 {n}개",
        "hoststatus.rtt_legend": "· 측정 없음(클라 미가동/끊김 구간)",
        "hoststatus.resp": "응답성: {state}",
        "hoststatus.resp_degraded": "저하(degraded) — 빨간 외곽선",
        "hoststatus.resp_ok": "정상",
        "hoststatus.degraded_hint": "degraded 고착 시 reconnect / resync 명령으로 재접속",
        # remote / vt-parser / display-popup 안내
        "msg.remote_attach_usage": "사용법: remote-attach <host> [via <중계상자>]",
        "msg.remote_newtab_usage": "사용법: remote-new-tab <host>",
        "msg.merge_remote_not_remote": "원격 탭을 보고 있을 때만 원격 탭을 머지할 수 있습니다",
        "msg.merge_remote_no_peers": "같은 원격 서버의 머지할 다른 탭이 없습니다",
        "msg.vt_parser_usage": "vt-parser: pyte | native 중 하나를 지정하세요",
        "msg.vt_parser_set": "vt-parser={val} 설정됨 — 재시작(restart-server) 시 발효",
        "msg.display_no_output": "(출력 없음)",
        "ui.notice_close": " {message}  ⏎ 닫기 ",
    },
    "en": {
        "restart.label_all": "full restart", "restart.label_server": "server restart",
        "restart.fail_header": "Dry-run FAIL — {label} safety check found problems:",
        "restart.cannot": "Cannot restart — {why}. Close the window and start pytmux again to run the new code (the panes will be gone then)",
        "restart.cannot_why_unknown": "this server cannot relaunch itself",
        "jump.no_scrollback": "No prompt to jump to — this pane has no scrollback (in Claude fullscreen, click its sticky bar or use the transcript mode prompt keys)",
        "restart.fail_item": "  [FAIL] {lbl}",
        "restart.confirm_q": "Restart anyway?",
        "restartcheck.safe": "✅ Safe — restart-all can proceed",
        "restartcheck.unsafe": "⚠️ Caution — review FAIL items below before proceeding",
        "restartcheck.item": "  [{res}] {label}",
        "restartcheck.serialize_err": "        serialize error: {err}",
        "restartcheck.srv_ver": "  Server version: running={run}  disk={disk}",
        "restartcheck.updated": "  → will update on restart",
        "restartcheck.same": "  (same)",
        "restartcheck.cli_ver": "  Client version: running={run}  disk={disk}",
        "restartcheck.note": "  (a version diff is not a risk — it means 'restart loads new code')",
        "restartcheck.title": "restart-check (dry-run)",
        "restartcheck.lbl_reexec": "Server re-exec support (POSIX·event loop)",
        "restartcheck.lbl_relaunch_win": "Server relaunch support (pty-host handover)",
        "restartcheck.lbl_sessions": "Sessions to restore exist",
        "restartcheck.lbl_serialize": "State serialization round-trip",
        "restartcheck.lbl_fd": "Pane master fds held ({n}/{total})",
        "restartcheck.lbl_client": "Client relaunch argument parsing",
        "msg.reconnecting": "pytmux: reconnecting…",
        "msg.reconnecting_auto": "pytmux: reconnecting… (auto recovery)",
        "msg.full_restart": "pytmux: full restart — server restart + client relaunch…",
        "msg.alt_scroll_on": "Wheel scrollback: handled by pytmux (1007 off)",
        "msg.alt_scroll_off": "Wheel scrollback: terminal default",
        "version.header": "pytmux version / uptime",
        "version.client": "  Client  {ver:<14}  uptime {up}",
        "version.server": "  Server  {ver:<14}  uptime {up}",
        "version.pid": "  (server pid {pid})",
        "version.build": "  (build {name})",
        "hoststatus.host": "Host: {host}",
        "hoststatus.conn": "Connection: {kind}",
        "hoststatus.conn_remote": "remote (ssh)", "hoststatus.conn_local": "local",
        "hoststatus.sock": "Socket: {sock}",
        "hoststatus.rtt": "RTT: {rtt} ms (threshold {thr} ms)",
        "hoststatus.rtt_graph": "RTT graph (last 60 min):",
        "hoststatus.rtt_axis_start": "-60m",
        "hoststatus.rtt_axis_now": "now",
        "hoststatus.rtt_stats": "peak {peak} ms · avg {avg} ms · {n} samples",
        "hoststatus.rtt_legend": "· no data (client offline / gap)",
        "hoststatus.resp": "Responsiveness: {state}",
        "hoststatus.resp_degraded": "degraded — red border",
        "hoststatus.resp_ok": "normal",
        "hoststatus.degraded_hint": "If degraded sticks, reconnect with the reconnect / resync command",
        "msg.remote_attach_usage": "usage: remote-attach <host> [via <relay-host>]",
        "msg.remote_newtab_usage": "usage: remote-new-tab <host>",
        "msg.merge_remote_not_remote": "You can only merge a remote tab while viewing a remote tab",
        "msg.merge_remote_no_peers": "No other tab from the same remote server to merge",
        "msg.vt_parser_usage": "vt-parser: specify one of pyte | native",
        "msg.vt_parser_set": "vt-parser={val} set — takes effect on restart-server",
        "msg.display_no_output": "(no output)",
        "ui.notice_close": " {message}  ⏎ close ",
    },
})

# §6 +(2026-06-20): 서버발 원격 페더레이션 notice/실패 원인. 이 메시지들은 서버
# (serverremote/serverio)가 만들지만 로케일은 per-user(클라-로컬)라 서버가 번역할 수
# 없다 — 그래서 서버는 키(rnotice.*)+포맷 인자만 실어 보내고 클라가 t() 로 자기
# 로케일로 번역한다. 실패 원인(detail)도 키(rerr.*)로 실려 클라에서 합성된다.
# 한국어 사용자에게 en 로케일에서 한국어로 새던 원격 알림("원격 탭 병합됨"·"핸드셰이크
# 실패" 등)을 ko/en 모두로 닫는다. {why}=실패 원인 detail, {target}=호스트명.
register({
    "ko": {
        "rnotice.attach_merged": "remote-attach {target}: 원격 탭 병합됨",
        "rnotice.attach_silent": "remote-attach {target}: 연결됐지만 원격이 응답 없음"
                                 " — 원격 서버 점검",
        # pytmux-453: 3초 예산을 넘겨 attach_silent(sticky·warn)로 접은 뒤 **뒤늦게**
        # 첫 status 가 와서 탭이 생긴 자리. 그 경고를 그대로 두면 「탭은 있는데
        # 무응답」으로 굳는다 — 늦었다는 사실까지 함께 말한다.
        "rnotice.attach_merged_late": "remote-attach {target}: 원격 탭 병합됨(늦게 도착)",
        "rnotice.attach_merged_nest": "remote-attach {target}: 원격 탭 병합됨(중첩 자동 승격)",
        "rnotice.attach_fail": "remote-attach {target} 실패 — {why}",
        "rnotice.attach_fail_nest": "remote-attach {target} 실패(중첩 자동 승격) — {why}",
        "rnotice.attach_blocked_nest": "remote-attach {target} 거부(중첩 자동 승격) — "
                                       "비로컬 endpoint 직결은 차단됩니다(보안)",
        "rnotice.newtab_fail": "remote-new-tab {target} 실패 — {why}",
        "rnotice.reconnected": "remote-attach {target}: 끊김 후 자동 재연결됨(시도 {i})",
        "rnotice.reconnect_giveup": "remote-attach {target}: 자동 재연결 포기({n}회) — "
                                    "{why} · :remote-attach 로 수동 재시도",
        "rnotice.restore_fail": "remote-attach {target}: 재시작 후 복원 실패 — {why}",
        "rnotice.mix_block_cmd": "원격 탭에서는 사용할 수 없는 명령입니다 — "
                                 "원격↔로컬 패널/탭은 섞을 수 없습니다(§1.7)",
        "rnotice.mix_block_move": "원격 탭으로/원격 탭을 이동할 수 없습니다 — "
                                  "원격↔로컬 패널/탭은 섞을 수 없습니다(§1.7)",
        "rnotice.search_goto_gone": "그 원격 탭으로 갈 수 없습니다 — "
                                    "링크가 끊겼거나 해제됐습니다",
        # 실패 원인(detail) — _remote_last_err 대체
        "rerr.self_attach": "자기 자신에는 attach 할 수 없습니다",
        "rerr.hello_fail": "hello 실패: {e}",
        "rerr.handshake_fail": "stdio-proxy 핸드셰이크 실패: {detail}",
        "rerr.handshake_noresp": "stdio-proxy 핸드셰이크 실패: 응답 없음",
        "rerr.handshake_perm": "stdio-proxy 핸드셰이크 실패: {detail} — 키 미설정. "
                               "패스워드 호스트는 ssh config 에 ControlMaster 설정 후 "
                               "패널에서 한 번 로그인(REMOTE_ATTACH_SCENARIO §5)",
        # pytmux-797: 목적지에 사용자가 없어 ssh 가 **로컬 로그인 이름**으로 붙었다가 거부됨 —
        # 키가 아니라 사용자가 틀렸다(ssh 거부 줄 `<user>@<host>: Permission denied` 에서 읽는다).
        "rerr.handshake_perm_user": "stdio-proxy 핸드셰이크 실패: ssh 가 사용자 {user} 로 "
                                    "{host} 에 붙었다가 거부됐습니다 — `사용자@{host}` 로 "
                                    "지정하거나 ssh config 에 `Host {host}` 와 `User` 를 두세요",
        # 다중홉(remote-attach <C> via <B>) — 실패한 **홉**이 드러나야 한다(설계 §4.5)
        "rerr.relay_hop_denied": "중계 상자 {via} 가 {host} 로의 중계를 거부했습니다"
                                 " (그 상자의 remote_allowed_hosts)",
        "rerr.relay_no_pytmux": "중계 상자 {via} 에서 pytmux 를 찾지 못했습니다: {detail}",
        "rerr.relay_inner_fail": "{via}→{host} 홉 실패: {detail}",
        "rerr.see_log": "서버 error.log 참조",
        "rerr.unknown": "원인 미상",
        "rerr.unknown_log": "원인 미상(서버 error.log)",
    },
    "en": {
        "rnotice.attach_merged": "remote-attach {target}: remote tab merged",
        "rnotice.attach_silent": "remote-attach {target}: connected but remote is "
                                 "unresponsive — check the remote server",
        "rnotice.attach_merged_late": "remote-attach {target}: remote tab merged (arrived late)",
        "rnotice.attach_merged_nest": "remote-attach {target}: remote tab merged (nested auto-promote)",
        "rnotice.attach_fail": "remote-attach {target} failed — {why}",
        "rnotice.attach_fail_nest": "remote-attach {target} failed (nested auto-promote) — {why}",
        "rnotice.attach_blocked_nest": "remote-attach {target} blocked (nested auto-promote) — "
                                       "non-local endpoint direct-connect is refused (security)",
        "rnotice.newtab_fail": "remote-new-tab {target} failed — {why}",
        "rnotice.reconnected": "remote-attach {target}: auto-reconnected after drop (attempt {i})",
        "rnotice.reconnect_giveup": "remote-attach {target}: gave up auto-reconnect ({n} tries) — "
                                    "{why} · retry manually with :remote-attach",
        "rnotice.restore_fail": "remote-attach {target}: restore after restart failed — {why}",
        "rnotice.mix_block_cmd": "Command not available on a remote tab — "
                                 "remote and local panes/tabs cannot be mixed (§1.7)",
        "rnotice.mix_block_move": "Cannot move to/from a remote tab — "
                                  "remote and local panes/tabs cannot be mixed (§1.7)",
        "rnotice.search_goto_gone": "Cannot jump to that remote tab — "
                                    "the link is gone or was detached",
        "rerr.self_attach": "cannot attach to self",
        "rerr.hello_fail": "hello failed: {e}",
        "rerr.handshake_fail": "stdio-proxy handshake failed: {detail}",
        "rerr.handshake_noresp": "stdio-proxy handshake failed: no response",
        "rerr.handshake_perm": "stdio-proxy handshake failed: {detail} — no key configured. "
                               "For password hosts, set ControlMaster in ssh config then "
                               "log in once from a pane (REMOTE_ATTACH_SCENARIO §5)",
        "rerr.handshake_perm_user": "stdio-proxy handshake failed: ssh logged in to {host} "
                                    "as {user} and was refused — use `user@{host}`, or add "
                                    "`Host {host}` with a `User` line to your ssh config",
        "rerr.relay_hop_denied": "relay host {via} refused to relay to {host}"
                                 " (its own remote_allowed_hosts)",
        "rerr.relay_no_pytmux": "pytmux not found on relay host {via}: {detail}",
        "rerr.relay_inner_fail": "{via}→{host} hop failed: {detail}",
        "rerr.see_log": "see server error.log",
        "rerr.unknown": "unknown cause",
        "rerr.unknown_log": "unknown cause (server error.log)",
    },
})

# 콘텐츠 탭 `about`(pytmux-743) — 절 이름·표 머리·줄 이름. 값(이름·주소·라이선스 이름)은 안 옮긴다.
register({
    "ko": {
        "about.sec_app": "pytmux", "about.sec_web": "웹사이트",
        "about.sec_author": "만든 사람", "about.sec_license": "라이선스",
        "about.sec_deps": "의존성 라이선스",
        "about.client": "클라이언트", "about.client_version": "클라이언트 버전",
        "about.client_uptime": "클라이언트 업타임",
        "about.server_version": "서버 버전", "about.server_uptime": "서버 업타임",
        "about.server_pid": "서버 pid", "about.server_python": "서버 파이썬",
        "about.server_os": "서버 OS",
        "about.website": "웹사이트", "about.source": "소스 저장소",
        "about.name": "이름", "about.email": "이메일",
        "about.license": "라이선스", "about.copyright": "저작권",
        "about.col_name": "이름", "about.col_version": "판",
        "about.col_license": "라이선스",
        "about.deps_server": "서버(파이썬)", "about.deps_client": "이 클라이언트",
    },
    "en": {
        "about.sec_app": "pytmux", "about.sec_web": "Website",
        "about.sec_author": "Author", "about.sec_license": "License",
        "about.sec_deps": "Dependency licenses",
        "about.client": "Client", "about.client_version": "Client version",
        "about.client_uptime": "Client uptime",
        "about.server_version": "Server version", "about.server_uptime": "Server uptime",
        "about.server_pid": "Server pid", "about.server_python": "Server Python",
        "about.server_os": "Server OS",
        "about.website": "Website", "about.source": "Source repository",
        "about.name": "Name", "about.email": "Email",
        "about.license": "License", "about.copyright": "Copyright",
        "about.col_name": "Name", "about.col_version": "Version",
        "about.col_license": "License",
        "about.deps_server": "Server (Python)", "about.deps_client": "This client",
    },
})

# 콘텐츠 탭 TUI(pytmux-745) — 서버 회신을 기다리는 동안·회신이 비었을 때의 글.
register({
    "ko": {"content.loading": "불러오는 중…",
           "content.unavailable": "내용을 불러오지 못했습니다"},
    "en": {"content.loading": "Loading…",
           "content.unavailable": "Could not load the content"},
})
