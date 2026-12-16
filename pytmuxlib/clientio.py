"""입력 이벤트·렌더 믹스인 — client.py 에서 분리한 PytmuxApp 믹스인(§5.4 파일 분할, CODE_REVIEW 4-1).

거동 불변·위치만 분리: 메서드는 self 경유라 MRO 로 그대로 동작한다. import 헤더는
client.py 원본을 복제(over-import + noqa F401)해 이름 해석 누락을 원천 차단했다.
"""
from __future__ import annotations

import asyncio
import base64
import os
import shlex
import socket
import subprocess
import time
import traceback

# textual/rich 심볼(종전 build_client_app 안에서 지연 import 하던 것 — §5.4 de-nest).
# client.py 는 이미 모듈 최상위에서 clientwidgets/clientscreens 를 import 하고 그들이
# textual 을 끌어오므로, 이 import 를 최상위로 올려도 기동 비용은 동일하다(textual 은
# 이미 로드됨). 최상위에 둬야 PytmuxApp/믹스인이 팩토리 클로저 밖(모듈 레벨)에서도
# 이 심볼을 참조할 수 있다(CLI 경량 기동은 pytmux.py 의 _LAZY 가 client import 자체를
# 미뤄 달성 — 이 심볼 위치와 무관).
from rich.style import Style
from textual import events
from textual.app import App, ComposeResult
from textual.await_complete import AwaitComplete
from textual.binding import Binding
from textual.geometry import Offset
from textual.suggester import SuggestFromList

from . import clientclip, clientcontent, clientfeatures, clientrender, i18n, ipc, proc, version
from .cellwidth import widens as _widens
from .clientutil import (  # noqa: F401  (클로저에서 이름으로 사용)
    COMMAND_ARGHIST, COMMAND_NOARG, COMMAND_OPTIONS, COMMANDS, COMPLETIONS,
    DEFAULT_STYLE, MAC_OPT_NUMBER_ROW, norm_sep,
    SETTINGS, SETTINGS_CATS,
    REMOTE_PINK, REMOTE_PINK_DIM,
    _BOX_BITS, _BOX_REV, _JAMO, _KEY_DIAG,
    _TB_ACTIVE_STYLE, _TB_BORDER_STYLE, _TB_INACTIVE_STYLE,
    _attaches, _char_advance, _char_cells, _client_relaunch_ok, _darken_style,
    _dim_inactive_style,
    _first_int, _first_signed_int, _is_emoji, _opt_value, _restart_check_eval,
    _signed_int, _with_reverse,
    has_hangul, hangul_to_qwerty,
    _normalize_key, _shell_argv, key_to_bytes, make_style, theme_color)
from .clientscreens import (  # noqa: F401  (클로저에서 push_screen 으로 사용)
    ChooseBufferScreen, ChooseLayoutScreen, ChooseTreeScreen,
    CommandListScreen, CommandOptionsScreen, ComposePromptScreen, ConfirmScreen,
    InfoScreen, InfoTabsScreen, MenuScreen, PromptScreen,
    SettingsScreen)
from .clientwidgets import (  # noqa: F401  (PytmuxApp.compose·ghost suggester)
    MultiplexerView, SepInsensitiveSuggester, StatusBar, TabBar)
from .keymap import (_key_to_ctrl_bytes, _tmux_key_to_textual,
                     config_path_for_write, load_config, normalize_binding_key,
                     set_config_option, textual_key_to_tmux)
from .protocol import MIN_H, MIN_W, PROTO_VERSION, read_msg, write_msg

# esc 모드 `Shift+1~9`(pytmux-673) — US 배열 글자와, 수식을 명시하는 단말(CSI-u)이
# 주는 키 이름. GUI 의 같은 표는 `base::keymap::SHIFT_DIGITS` 다.
_ESC_SHIFT_DIGITS = ("!", "@", "#", "$", "%", "^", "&", "*", "(")
_ESC_SHIFT_KEYS = tuple(f"shift+{n}" for n in range(1, 10))


class _InputMixin:
    # §5.4 입력/키보드 클러스터(전역 키 디스패치·모드 핸들러·ESC 동선·display 모드) — 모듈 레벨 분리, PytmuxApp 은 MRO 로 상속
    def on_paste(self, event: events.Paste):
        # 외부 터미널의 붙여넣기(멀티라인 포함)를 활성 패널로 패스스루.
        # 내부 앱이 bracketed paste 를 켰으면 서버가 마커로 감싼다.
        # (이미지 붙여넣기는 내부 Claude Code 가 공유 OS 클립보드에서 읽음)
        if len(self.screen_stack) > 1:
            return  # 프롬프트/모달 입력은 그 스크린이 처리
        # 세션 이름 제자리 편집 중이면 붙여넣기·IME 확정분은 그 입력칸으로 간다.
        # Textual 은 **한글 IME 확정 입력을 Paste 로** 준다(개별 Key 가 아니다 —
        # 아래 _compose_track_input 주석의 그 사정) — 이 분기가 없으면 편집 중에
        # 한글을 치는 순간 글자가 패널(셸)로 샌다.
        if self.status.session_editing():
            if event.text:
                self.status.session_edit_insert(
                    "".join(c for c in event.text if c.isprintable()))
            event.stop()
            return
        if clientcontent.active_pane(self) is not None:
            event.stop()
            return          # 콘텐츠 패널엔 먹일 셸이 없다(서버도 버린다)
        if self.writer and event.text:
            self._prompt_stage_flush()      # 남은 단계 비우기가 먼저(pytmux-861 · on_key 와 같은 자리)
            # 라이브 팝업이 떠 있으면 **팝업 패널**로(키의 `send_input` 팝업 갈래와 같은 규칙 · pytmux-640).
            # 팝업이 없으면 종전 그대로 `pane` 을 안 싣는다(서버가 활성 패널에 쓴다).
            pu = self.layout.get("popup")
            # 한/영 자동 전환(pytmux-868): 붙여넣기는 낱말 버퍼를 비운다(IME 확정분 모양은 친 글).
            clientfeatures.autoswitch_paste(self, event.text)
            if pu:
                self.send_cmd("paste", text=event.text, pane=pu["id"])
            else:
                self.send_cmd("paste", text=event.text)
            # IME 한글 확정 입력은 Textual 이 Paste 이벤트로 전달한다(개별 Key 가
            # 아님) — 컴포즈 '프롬프트 인계' 시드가 비던 원인. 붙여넣기/IME 확정분도
            # 현재 프롬프트 추정에 누적한다(on_key 패스스루와 같은 _prompt_buf).
            self._compose_track_input(self.layout.get("active"),
                                      event.text.encode("utf-8", "replace"))
        event.stop()

    # ---- 이벤트 ----
    async def _send_focus(self, on: bool):
        """단말이 포커스를 얻고 잃은 것을 서버에 알린다(pytmux-421).

        서버는 이것으로 **포커스 리포트(DECSET 1004)를 켠 패널에만** `ESC[I`/`ESC[O` 를
        쓴다 — 앱은 그 신호로 깜빡임·폴링·자동 새로고침을 멈춘다. 안 보내면 앱은
        「단말이 늘 포커스」로 알고 살아, 배경 탭에서도 포그라운드처럼 계속 돈다.

        ⛔ **실패해도 조용하다.** 포커스 하나 때문에 클라가 죽거나 화면에 오류가 뜨면
        안 된다 — 창을 스치기만 해도 나는 사건이라 시끄러운 실패는 곧 도배다."""
        if not self.writer:
            return
        try:
            await write_msg(self.writer, {"t": "focus", "on": bool(on)})
        except (OSError, ConnectionError):
            pass

    async def on_app_focus(self, event):
        await self._send_focus(True)

    async def on_app_blur(self, event):
        clientfeatures.autoswitch_reset(self)      # 포커스를 잃으면 낱말 버퍼를 비운다(pytmux-868)
        await self._send_focus(False)

    async def on_resize(self, event):
        if self.writer:
            cols, rows = self._content_size()
            await write_msg(self.writer, {"t": "resize", "cols": cols, "rows": rows})
        # iOS(Blink 등)에서 소프트 키보드를 닫았다 열면 resize 가 키보드
        # 애니메이션 중간 크기로만 오고 최종 크기 이벤트가 누락될 수 있다.
        # 그 결과 마지막 행(하단 테두리)이 갱신되지 않은 채 남는다. 잠시 뒤
        # 정착된 크기로 한 번 더 통지해 새 프레임을 받아 재합성한다.
        self.set_timer(0.3, self._send_resize)

    def on_key(self, event: events.Key):
        # 진단: 어떤 가드/모드 분기보다 먼저 — 휠이 화살표로 새는지 본다
        # (mouse-debug 켜진 경우에만, 내비게이션 키만 기록).
        self._log_key(event.key)
        # 키 번호(pytmux-868): 한/영 자동 전환이 «패스스루 자리를 안 지난 키»(모드·판·바인딩이
        # 먹은 키)를 알아채는 자 — 그 사이가 비면 낱말 버퍼를 비운다(`ime/autoswitch_client`).
        self._key_seq = getattr(self, "_key_seq", 0) + 1
        # 메뉴/프롬프트 등 모달이 떠 있으면 그 스크린이 처리
        if len(self.screen_stack) > 1:
            return
        # §10-21ⓛ 세션 이름 제자리 편집: 상태줄 `#S` 를 클릭해 그 자리가 입력칸이 된
        # 동안에는 **모든 키를 여기서 먹는다**(패널로 새면 편집 중에 셸이 글자를
        # 받는다). 자리는 모달 검사 **직후**다 — 아래 ESC 디바운스보다 뒤에 두면
        # 취소(ESC)가 오토리핏 창에 씹혀 먹통이 된다. 판을 안 띄우므로 screen_stack
        # 은 그대로고, 그래서 이 분기가 없으면 키가 전부 패널로 흐른다.
        if self.status.session_editing():
            self._handle_session_edit_key(event)
            event.prevent_default()
            event.stop()
            return
        # 클립보드 붙여넣기 진행 중엔 ESC 외 키를 무시한다(요청): 외부 도구로
        # 붙여넣는 동안 친 키가 완료 후 패널로 새는 것을 막는다. ESC/Shift+ESC 는
        # 그대로 흘려 보내(빠져나갈 수단) 아래에서 평소대로 처리한다.
        if self._pasting and event.key not in ("escape", "shift+escape"):
            event.prevent_default()
            event.stop()
            return
        # ESC 오토리핏 디바운스(#32, #36): 터미널은 키 뗌(release) 이벤트를 주지
        # 않아 키를 누르고 있으면 같은 ESC 가 반복 도착해 모드가 깜빡인다. 직전 ESC
        # **도착** 후 _ESC_DEBOUNCE 초 안에 온 ESC/Shift+ESC 는 오토리핏으로 보고
        # 무시한다. _last_esc_ts 를 (무시하든 처리하든) **매번** 갱신해 창을 슬라이딩
        # 시킨다 — 빠른 연속 스트림은 직전과 늘 가까워 계속 무시된다.
        # #36: 창을 OS 오토리핏 **반복 간격**(보통 ~33ms)보다는 크고 사람이 의도적으로
        # 두 번 누르는 간격(보통 100ms+)보다는 작게(0.06s) 잡는다. 그래야 빠른 더블탭
        # (ESC 두 번 → esc 모드 진입/해제)이 살아난다. 트레이드오프: 키를 길게 누르면
        # 오토리핏 **첫 반복**(repeat-delay 250~500ms 뒤)은 이 창을 벗어나 모드가 한 번
        # 토글될 수 있다(이후 빠른 스트림은 모두 무시). 타이밍만으로는 '첫 오토리핏'과
        # '의도적 두 번째 누름'을 구분할 수 없어 받아들인 절충이다(앱에 ESC 전달은
        # 항상 Shift+ESC/`send-escape` 경로라 이 토글은 셸로 새지 않는다).
        if event.key in ("escape", "shift+escape"):
            now = time.monotonic()
            prev = self._last_esc_ts
            self._last_esc_ts = now          # 매 ESC 갱신(슬라이딩 창)
            if now - prev < self._ESC_DEBOUNCE:
                event.prevent_default()
                event.stop()
                return
        if self.mode == "prefix":
            self._handle_prefix(event)
            event.prevent_default()
            event.stop()
            return
        if self.mode == "scroll":
            self._handle_scroll_key(event)
            event.prevent_default()
            event.stop()
            return
        if self.mode == "display":
            self._handle_display_key(event)
            event.prevent_default()
            event.stop()
            return
        if self.mode == "esc":
            self._handle_esc_mode(event)
            event.prevent_default()
            event.stop()
            return
        if self.mode not in ("normal", "prefix", "scroll", "display", "esc"):
            # 코어가 모르는 모드 = **플러그인이 세운 것**이고, 그 모드의 키는 전부
            # 그 플러그인 것이다(blocks 의 `block` 모드 — pytmux-469).
            #
            # ⛔ 아무도 안 받으면 **여기서 모드를 푼다.** 코어가 모르는 모드가 남아
            #    있으면 클라가 키를 하나도 안 먹는 상태로 갇힌다. 키는 그래도 안
            #    흘린다(그 한 번은 삼킨다): 삼키지 않으면 사용자가 못 본 모드의 마지막
            #    키가 셸에 찍힌다.
            if not clientfeatures.mode_key(self, event):
                self.mode = "normal"
                self.status.refresh()
            event.prevent_default()
            event.stop()
            return
        # normal
        # Claude 프롬프트 직접 선택(pytmux-853): 선택이 서 있는데 선택 문법 밖의 키가 오면 **먼저**
        # 선택을 지우고 그 키는 아래 평소 길로 간다(Esc → esc 모드 · F12 → 프롬프트 · 글자 → 패널).
        clientfeatures.prompt_sel_release(self, event)
        # ESC: 활성 패널에 시계/달력 오버레이가 떠 있으면 그것부터 닫는다(요청 —
        # Shift+ESC 뿐 아니라 단순 ESC 로도 닫힘). 오버레이가 없을 때만 명령(esc)
        # 모드로 진입한다(키를 명령으로 받음; 셸로는 전달하지 않음).
        if event.key == "escape":
            if self._close_active_overlay():
                event.prevent_default()
                event.stop()
                return
            self.mode = "esc"
            self.status.cmd_mode = True
            self.status.refresh()
            event.prevent_default()
            event.stop()
            return
        # ` (backtick): ESC 와 더불어 esc(명령) 모드 진입(요청 2026-06-12). ESC 는
        # 누른 직후 빠른 숫자가 \x1b+숫자=Alt+숫자로 병합되는 터미널 타이밍 이슈가
        # 있는데, ` 진입키는 그 영향을 안 받는 대체 경로다. 패널에 **리터럴 `** 를
        # 넣으려면 esc 모드에서 ` 를 한 번 더(double-tap) — tmux prefix 관례와 동일.
        if event.key == "grave_accent" or event.character == "`":
            if self._close_active_overlay():
                event.prevent_default()
                event.stop()
                return
            self.mode = "esc"
            self.status.cmd_mode = True
            self.status.refresh()
            event.prevent_default()
            event.stop()
            return
        # ESC 모드 진입은 위에서 즉시(동기) 이뤄지지만, 'ESC' 한 키를 누른 직후
        # 아주 빨리 숫자를 누르면 터미널이 둘을 한 escape 시퀀스(\x1b<digit>)로
        # 합쳐 **Alt+숫자**로 보내, ESC 가 단독 키로 안 와 모드 진입이 누락되고
        # 숫자가 셸로 새던 문제(요청). Alt+숫자를 ESC 모드의 숫자키와 동일하게
        # 그 번호(1-based) 탭으로 전환해 'esc 다음 숫자' 가 빠르게도 동작하게 한다.
        # 같은 손동작이 **글자**로 오는 경우도 여기서 함께 받는다: macOS 기본 설정
        # (Option = 메타 아님)에서는 ESC 병합이 `alt+숫자` 가 아니라 그 키의 레이아웃
        # 글자(⌥1=¡, ⌥2=™ … ⌥-=–, ⌥==≠)로 도착해, 탭이 안 바뀌고 패널에 엉뚱한 글자가
        # 찍혔다(제보 2026-07-28). MAC_OPT_NUMBER_ROW 로 물리 키를 되돌려 아래 탭 전환에
        # 태우고, 탭 번호가 없는 -/= 자리는 **패널로 흘리지 않고 삼킨다**(요청: 이 글자들은
        # 절대 타이핑되지 않아야 한다). 진짜로 입력해야 하면 `:` 프롬프트·작성창에서.
        _opt_key = MAC_OPT_NUMBER_ROW.get(event.character or "")
        _alt_digit = (len(event.key) == 5 and event.key.startswith("alt+")
                      and event.key[4].isdigit())
        if _alt_digit or _opt_key:
            n = event.key[4] if _alt_digit else _opt_key
            # 표시 번호(시각 순서) → 탭 index 역매핑 — 고정/원격 탭이 재배치돼도
            # 사용자가 보는 번호로 정확히 이동한다(07-14).
            t = (self.tabbar.tab_for_number(int(n)) if n.isdigit()
                 else None)
            if t is not None:
                self.send_cmd("select_window", index=t["index"], wid=t.get("wid"))
            else:
                self.tabbar.blink_active()   # 없는 번호 → 활성 탭 깜빡임 안내
            event.prevent_default()
            event.stop()
            return
        # F10: 전체 메뉴(컨텍스트 메뉴 최상위) 직진 진입 — GUI/TUI 의 "메뉴바 활성"
        # 관례(F10_MENU_SCENARIO.md). 종전엔 prefix Enter·우클릭만이 진입로였다.
        # F12(명령 프롬프트)와 같은 normal-mode 단일키 진입이며, 메뉴가 떠 있을 땐
        # MenuScreen.on_key 가 F10 을 Esc 처럼 받아 닫는다(메뉴바 토글).
        if event.key == "f10":
            self.open_menu()
            event.prevent_default()
            event.stop()
            return
        # F12: 바로 명령 프롬프트 진입(ESC 모드가 아닐 때).
        # 중첩 prefix 가로채기 토글은 prefix F12 로 이동.
        if event.key == "f12":
            self.open_prompt("command", "")
            event.prevent_default()
            event.stop()
            return
        if self.prefix_enabled and _normalize_key(event.key) == self.prefix_key:
            self.mode = "prefix"
            # pytmux-467(449 ⑷): 다음 키를 기다리는 중임을 상태줄이 낸다(esc 모드의
            # cmd_mode 배지와 같은 자리·같은 방식). 안 내면 「눌렀나 안 눌렀나」를
            # 사람이 화면 어디서도 못 본다 — GUI 는 이미 `[prefix]` 칩으로 냈다.
            self.status.prefix_mode = True
            self.status.refresh()
            event.prevent_default()
            event.stop()
            return
        # Ctrl+V(윈도우) / Command+V(맥): OS 클립보드를 활성 패널에 붙여넣기.
        # (맥 터미널은 보통 Cmd+V 를 가로채 on_paste 로 넘기지만, Cmd/Win 메타
        #  키가 super+v 로 직접 들어오는 환경을 위해 함께 처리한다.)
        if event.key in ("ctrl+v", "super+v"):
            self.paste_os_clipboard()
            event.prevent_default()
            event.stop()
            return
        # Shift+ESC: 활성 패널에 시계/달력 오버레이가 떠 있으면 그것부터 닫는다
        # (오버레이 [x] 버튼 폐지). 오버레이가 없으면 기존처럼 ESC 를 패널로 전달.
        if event.key == "shift+escape" and self._close_active_overlay():
            event.prevent_default()
            event.stop()
            return
        # 활성 패널이 콘텐츠 탭이면(pytmux-745) 키는 문서 스크롤·닫기이고, 표에 없는 키는
        # **삼킨다** — esc·프리픽스·F키·탭 전환은 위에서 이미 평소 길로 갔다.
        if clientcontent.handle_key(self, event):
            event.prevent_default()
            event.stop()
            return
        # 활성 패널에 오버레이(달력 등)가 떠 있으면 네비게이션 키를 그 기능이
        # 가로챈다(예: 달력 ←/→ 이전·다음 달). 소비되면 그 키는 패널로 보내지 않는다.
        # 안 먹으면 False → 아래 일반 입력 경로로 흐른다.
        if clientfeatures.overlay_key(self, event):
            event.prevent_default()
            event.stop()
            return
        # 사용자 root 바인딩(`bind -n`, §2.5): 내장 크롬 키·오버레이 키 다음,
        # 패널 패스스루 직전에 가로챈다. 토큰 매칭은 prefix 테이블과 동일
        # (IME 자모 → QWERTY 정규화, 글자는 character·그 외는 key).
        if self.root_bindings:
            rk = _normalize_key(event.key)
            rch = event.character
            rnch = _JAMO.get(rch, rch) if rch else rch
            token = (rnch if (rnch and rnch.isprintable()
                              and not rk.startswith("ctrl+")) else rk)
            rcmd = self.root_bindings.get(token)
            if rcmd:
                self._run_command(rcmd)
                event.prevent_default()
                event.stop()
                return
        # 패널로 보낼 확정 입력을 기능이 관찰하게 한다(IME 배지가 한/영 상태 추정).
        # send_input 보다 먼저 호출해 패널 부재/전송 실패와 무관하게 상태가 갱신되게 한다.
        clientfeatures.key(self, event)
        # Claude 프롬프트 편집 키 번역(pytmux-851): Claude 패널이 프롬프트 입력 상태일 때만 키
        # **이름**을 Claude 가 문서로 약속한 키로 바꿔 같은 인코더에 태운다(kitty 패널은 그 키의 CSI u).
        # 그 밖에는 None → 종전 바이트 그대로. 표 = `spec/claude_edit_keys.json`.
        edit_to = clientfeatures.claude_edit_key(self, event)
        src = events.Key(edit_to, None) if edit_to else event
        data = key_to_bytes(src, self._input_target_kbd(), self._input_target_mok())
        # 작성창 적용의 단계 비우기가 아직 남았으면(pytmux-861) 이 키보다 **먼저** 다 보낸다 — 뒤에 보내면
        # 남은 비우기가 사용자의 키까지 지운다.
        self._prompt_stage_flush()
        # Claude 프롬프트 직접 선택(pytmux-853): Shift+이동키·전체 선택·(선택이 있을 때) Ctrl+C 는
        # 서버 엔진의 걸음으로 간다. 거절되면 서버가 위 `data`(종전 바이트)를 그대로 패널에 쓴다.
        if clientfeatures.prompt_sel_key(self, event, data):
            event.prevent_default()
            event.stop()
            return
        if data:
            # 한/영 자동 전환(pytmux-868): 켜져 있으면 낱말 버퍼에 먹이고 그쪽이 보낸다(스페이스는
            # `ime-fix` 로 나갈 수 있다). 꺼져 있으면 False — 종전 그대로 보낸다(I5).
            if not clientfeatures.autoswitch_key(self, src, data):
                self.send_input(data)
            # 컴포즈 '프롬프트 인계' 시드용: 활성 패널에 보낸 입력을 패널별로 누적해
            # 현재 프롬프트 텍스트를 추정한다(open_compose 가 시드+비우기에 사용).
            self._compose_track_input(self.layout.get("active"), data)
        event.prevent_default()
        event.stop()

    def _handle_prefix(self, event: events.Key):
        # Windows 콘솔의 Shift/Ctrl/Alt 단독 키다운 아티팩트(character "\x00" →
        # ctrl+@; _handle_esc_mode 주석 참고)는 prefix 를 소비하면 안 된다 — 안 그러면
        # `prefix %`(분할)·`prefix "` 등 **Shift 조합 바인딩**이 수정자 이벤트에서
        # 모드가 normal 로 풀려 셸로 새던 문제. 무시하고 prefix 대기 상태를 유지한다.
        if event.character == "\x00":
            return
        self.mode = "normal"
        self._clear_prefix_badge()
        # IME(한글 자모)가 켜져 있어도 동작하도록 키를 QWERTY 로 정규화
        k = _normalize_key(event.key)
        ch = event.character
        nch = _JAMO.get(ch, ch) if ch else ch  # 자모 → 영문
        # prefix 를 한 번 더 누르면 prefix 키 자체를 셸로 전송
        if k == self.prefix_key:
            self.send_input(self.prefix_bytes)
            return
        # 사용자 정의 바인딩 우선 (config 의 bind)
        token = nch if (nch and nch.isprintable() and not k.startswith("ctrl+")) else k
        if token in self.bindings:
            self._run_command(self.bindings[token])
            return
        if k == "f12":   # prefix F12: 중첩 prefix 가로채기 토글
            self.prefix_enabled = not self.prefix_enabled
            self.status.prefix_off = not self.prefix_enabled
            self.status.refresh()
            self.display_message("outer prefix " +
                                 ("ON" if self.prefix_enabled else "OFF (중첩)"))
            return
        if k == "percent_sign" or ch == "%":
            self.send_cmd("split", orient="lr")
        elif k == "quotation_mark" or ch == '"':
            self.send_cmd("split", orient="tb")
        elif k == "x":
            self.open_prompt("confirm", "kill-pane? (y/N)",
                             action=lambda: self.send_cmd("kill_pane"))
        elif k == "z":
            self.send_cmd("zoom")
        elif k == "o":
            self.send_cmd("cycle_pane")
        elif k == "semicolon" or ch == ";":
            self.send_cmd("last_pane")
        elif k == "q":
            self._enter_display()
        elif k == "space":
            self.send_cmd("cycle_layout")
        elif k == "ctrl+o":
            self.send_cmd("rotate", forward=True)
        elif ch == "{":
            self.send_cmd("swap_pane", forward=False)
        elif ch == "}":
            self.send_cmd("swap_pane", forward=True)
        elif ch == "!":
            self.send_cmd("break_pane")
        elif k in ("left", "right", "up", "down"):
            self.send_cmd("select_pane", dir=k)
        elif k in ("H", "J", "K", "L"):
            self.send_cmd("resize_dir",
                          dir={"H": "left", "L": "right",
                               "K": "up", "J": "down"}[k], cells=3)
        elif k == "c":
            self.send_cmd("new_window")
        elif k == "comma" or ch == ",":
            cur = self._active_window_name()
            self.open_prompt("rename_window", cur or "rename-tab",
                             suggest=cur)   # ghost(타이핑=덮어쓰기)
        elif k == "ampersand" or ch == "&":
            self.confirm_kill_tab()
        elif k == "P":
            # prefix P(§12 ③): 활성 탭 고정(핀) 토글. 소문자 p 는 직전 탭 이동에
            # 선점됐고 ESC 모드의 p 도 분할이라 대문자 P 로 둔다(원격 탭 거부 가드
            # 포함 — clientcmd pin-toggle 경유).
            self._run_command("pin-toggle")
        elif k == "T":
            cur = self._active_pane_title()
            self.open_prompt("rename_pane", cur or "set pane title",
                             suggest=cur)   # 현재 패널 제목=ghost
        elif k == "t":
            self.toggle_clock(self.layout.get("active"))
        elif k == "r":
            # prefix r: 화면 전체 강제 재그리기(§2.12) — 깨진/잔상 화면 회복.
            self._run_command("redraw")
        elif k == "colon" or ch == ":":
            self.open_prompt("command", "")
        elif k == "n":
            self.send_cmd("next_window")
        elif k == "p":
            self.send_cmd("prev_window")
        elif k == "l":
            self.send_cmd("last_window")
        elif k == "w":
            self.request_tree()
        elif k == "period" or ch == ".":
            self.open_prompt("move_window", "move-tab to index")
        elif k.isdigit():
            # prefix+숫자: 표시 번호(시각 순서)를 탭 index 로 역매핑 — esc+숫자·alt+숫자
            # 와 동일 규약(고정/원격 탭이 오른쪽으로 재배치돼도 사용자가 보는 번호와
            # 일치, 없는 번호는 무시). 종전엔 int(k)-1 로 정규화 전 위치를 바로 써
            # 고정/원격 탭이 섞이면 esc+숫자와 다른 탭으로 갔다(검수 L-4).
            t = self.tabbar.tab_for_number(int(k))
            if t is not None:
                self.send_cmd("select_window", index=t["index"], wid=t.get("wid"))
        elif k == "d":
            self.exit(message="detached")
        elif k == "left_square_bracket" or ch == "[":
            self.mode = "scroll"
            self.status.refresh()   # 모드가 바뀌었으니 상태줄을 즉시 다시 그린다
        elif k == "right_square_bracket" or ch == "]":
            self.send_cmd("paste_buffer", index=0)
        elif k == "equals_sign" or ch == "=":
            self.choose_buffer()
        elif k == "enter":
            self.open_menu()
        # 그 외 키는 무시

    # ---- display-panes (prefix q) ----
    def _enter_display(self):
        self.mode = "display"
        self._composite()
        # 자동 종료 타이머는 한 개만 산다(검수 pytmux-34 #13) — 종전에는 앞 표시의 1.5초
        # 타이머가 살아 있어, 1초 안에 다시 연 두 번째 오버레이를 0.5초 만에 닫았다.
        self._stop_display_timer()
        self._display_timer = self.set_timer(1.5, self._auto_exit_display)

    def _stop_display_timer(self):
        t = getattr(self, "_display_timer", None)
        self._display_timer = None
        if t is not None:
            t.stop()

    def _auto_exit_display(self):
        self._display_timer = None
        if self.mode == "display":
            self._exit_display()

    def _exit_display(self):
        self._stop_display_timer()
        self.mode = "normal"
        self._composite()

    def _handle_display_key(self, event: events.Key):
        panes = self.layout.get("panes", [])
        k = event.key
        if k.isdigit() and int(k) < len(panes):
            self.send_cmd("select_pane_id", id=panes[int(k)]["id"])
        self._exit_display()

    def _input_target_kbd(self) -> int:
        """`send_input` 이 보낼 패널(팝업이 있으면 팝업, 아니면 활성 패널)의 kitty 키보드
        플래그(layout `kbd` · pytmux-785). 칸이 없으면(옛 서버·앱이 안 켬) 0 = 레거시 바이트.
        ⚠ 정본 클라는 **호스트 단말이 주는 만큼**만 가른다 — 레거시 단말에서 Shift+Enter 는
        이미 Enter 로 도착하므로 여기서 되살릴 재료가 없다(허용 갈림 ⓐ)."""
        return self._input_target_int("kbd") | self._input_target_int("kbd_ext")

    def _input_target_mok(self) -> int:
        """같은 패널의 xterm modifyOtherKeys 레벨(layout `mok` · pytmux-893). 칸이 없으면 0."""
        return self._input_target_int("mok")

    def _input_target_int(self, key: str) -> int:
        pu = self.layout.get("popup")
        if pu:
            v = pu.get(key, 0)
        else:
            aid = self.layout.get("active")
            p = next((q for q in self.layout.get("panes", ()) if q.get("id") == aid), None)
            v = p.get(key, 0) if p else 0
        return v if isinstance(v, int) and not isinstance(v, bool) else 0

    def _pane_id_by_index(self, idx):
        """display-panes 오버레이의 0-based 패널 번호(문자열/None)를 현재
        레이아웃의 패널 id 로 변환한다. None·비숫자·범위밖이면 None.
        swap-pane -s/-t 가 사용자에게 보이는 그 번호로 패널을 지정하게 한다
        (_handle_display_key 의 숫자→id 매핑과 같은 0-based 규칙)."""
        if idx is None or not idx.isdigit():
            return None
        panes = self.layout.get("panes", [])
        i = int(idx)
        return panes[i]["id"] if 0 <= i < len(panes) else None

    def _tab_target_index(self, args):
        """select/move/swap-tab 의 대상 탭을 0-based 인덱스로 해석한다.

        `-t N` 또는 첫 정수 토큰. **양수는 1-based**(1=첫 탭), **음수는 끝에서**
        (-1=마지막, -2=뒤에서 둘째). 인덱스가 아예 없으면 조용히 None(무동작).
        인덱스는 주어졌으나 범위 밖(0·-99·탭수 초과)이면 상태줄에 알리고 None —
        과거엔 음수·범위밖을 모두 조용히 무시해 `move-tab -2` 등이 먹통이었다
        (§2.8 인덱스 명령 음수/침묵 실패)."""
        raw = _signed_int(_opt_value(args, "-t"))
        val = raw if raw is not None else _first_signed_int(args)
        if val is None:
            return None                       # 인덱스 미지정 → 무동작(기존)
        n = len(self.tabbar.tabs)
        i = (val - 1) if val > 0 else (n + val if val < 0 else -1)
        if 0 <= i < n:
            return i
        self.display_message(i18n.t(
            "msg.bad_tab_index", default="탭 번호 범위 초과: {v}", v=val))
        return None

    # ---- 세션 이름 제자리 편집(§10-21ⓛ) ----
    def begin_session_rename(self):
        """상태줄 `#S` 클릭 → 그 자리를 입력칸으로 연다(판을 안 띄운다).

        `#S` 가 status-left/right 에 없으면 클릭할 자리 자체가 없어 아무 일도 일어나지
        않는다(기본 status-left 는 `" "` 라 그것이 기본 상태다). 다른 모드(prefix·
        scroll·display·esc)에 있었다면 normal 로 되돌린다 — 그 모드들의 키 해석이
        편집을 가로채지는 않지만(위 on_key 분기가 앞선다), 편집을 끝낸 뒤 사용자가
        엉뚱한 모드에 남아 있으면 안 된다."""
        if not self.status.begin_session_edit():
            return False
        if self.mode == "esc":
            self._exit_esc()
        else:
            self.mode = "normal"
            self._clear_prefix_badge()
        self.status.refresh()
        return True

    def _handle_session_edit_key(self, event: events.Key):
        """제자리 편집의 키 처리 — 글자/Backspace/Delete/←→/Home/End 로 고치고
        Enter 커밋 · Esc 취소. 그 밖의 키는 **삼킨다**(패널 유출 금지).

        커밋은 `rename_session`(서버에 이미 있다 · disposition FULL)이라 새 명령이
        필요 없다. 이름이 비었거나 그대로면 보내지 않는다(서버도 같은 판정을 하지만,
        의미 없는 왕복을 만들지 않는다)."""
        sb = self.status
        k = event.key
        if k in ("escape", "shift+escape"):
            sb.end_session_edit()
            return
        if k == "enter":
            name = (sb.end_session_edit() or "").strip()
            if name and name != sb.session:
                self.send_cmd("rename_session", name=name)
            return
        if k == "backspace":
            sb.session_edit_erase()
            return
        if k == "delete":
            sb.session_edit_erase(forward=True)
            return
        if k in ("left", "right", "home", "end"):
            sb.session_edit_move(k)
            return
        ch = event.character
        # 제어문자(탭·개행 등)는 이름에 넣지 않는다 — isprintable 이 걸러 준다.
        if ch and ch.isprintable():
            sb.session_edit_insert(ch)

    def _clear_prefix_badge(self):
        """prefix 대기 표식을 내린다(pytmux-467).

        prefix 모드를 나가는 자리가 둘이라(다음 키를 받은 `_handle_prefix` · 세션 이름
        편집이 모드를 걷는 자리) 한 줄을 두 곳에 적는 대신 여기 한 자리를 둔다 —
        **표식이 안 내려가면 평상시 입력에도 계속 떠 있는다.**"""
        if self.status.prefix_mode:
            self.status.prefix_mode = False
            self.status.refresh()

    # ---- ESC(명령) 모드 ----
    def _exit_esc(self):
        self.mode = "normal"
        self.status.cmd_mode = False
        if self.tabbar.bar_focus:
            self.tabbar.bar_focus = False
            self.tabbar.refresh()
        if self._close_focus:              # 닫기 [x] 포커스 해제
            self._close_focus = False
            self._composite()
        if self._status_focus is not None:   # 상태바 버튼 포커스 해제(요청)
            self._status_focus = None
            self.status.focus_btn = None
        self.status.refresh()

    def _focus_tabbar(self):
        self._close_focus = False
        self.tabbar.sel = self._active_tab_index()
        self.tabbar.bar_focus = True
        self._composite()
        self.tabbar.refresh()

    def _handle_close_focus(self, event: events.Key):
        """ESC 모드 닫기 [x] 버튼 포커스 동선(#31 — 최상단 패널에서 ↑ 로 진입).
        Enter=탭 닫기, ↑=탭바, ↓/←=패널 복귀, Esc=모드 종료. (프롬프트 헤더
        포커스 동선(#5)은 헤더와 함께 2026-06-13 제거 — [x] 동선만 남음.)"""
        k = event.key
        if k == "enter":
            self._close_focus = False
            self.confirm_kill_tab()
        elif k == "up":
            self._focus_tabbar()
        elif k in ("down", "left"):
            self._close_focus = False    # 패널로 복귀
            self._composite()
        elif k == "escape":
            self._close_focus = False
            self._composite()
            self._exit_esc()

    def _handle_esc_mode(self, event: events.Key):
        """ESC 명령 모드: 방향키=패널 이동, 위로 더 가면 상단 탭바 포커스.
        탭바 포커스에서는 ←→ 탭 선택, Enter 전환, +/x 추가/삭제, ↓/Esc 복귀."""
        k = event.key
        ch = event.character
        # Windows 콘솔(ConPTY)은 Shift/Ctrl/Alt **단독** 키다운에도 KEY_EVENT 를 주고
        # 그 UnicodeChar 가 0(\x00)이라, Textual 의 XTerm 파서가 이를 ctrl+@(character
        # "\x00") 키 이벤트로 만든다. `:`·`?` 처럼 **Shift 가 필요한** esc 모드 명령을
        # 누르면 이 수정자 단독 아티팩트가 진짜 글자보다 **먼저** 도착해, 아래 catch-all
        # `else: self._exit_esc()` 를 때려 esc 모드가 글자를 받기도 전에 풀려버렸다
        # (증상: ESC 후 :/? 가 무반응으로 esc 모드만 해제). 의미 없는 수정자 단독
        # 이벤트는 esc 모드에서 명령이 될 수 없으니 그냥 무시해 모드를 유지한다.
        # (셸로 NUL 을 보내는 Ctrl+Space 등은 normal 모드 패스스루에서만 살아있다.)
        if ch == "\x00":
            return
        # IME(두벌식)가 켜져 있어도 ESC 모드 단축키가 동작하도록 입력 문자를 물리
        # QWERTY 키로 되돌린다 — 'n'(새 탭) 키가 'ㅜ' 로, 'p'(분할)가 'ㅔ' 로,
        # 'h'/'a'/'x'/'d' 등도 자모로 들어온다. 한 글자 자모만 정규화하고 비-한글·
        # 방향키/Enter/Esc(IME 무관)는 그대로 둔다 — 모든 단축키가 IME 무관하게 동작.
        if ch and len(ch) == 1 and has_hangul(ch):
            ch = hangul_to_qwerty(ch)
        # 맥 Option(⌥)+숫자열이 레이아웃 글자(¡™£…)로 오는 터미널 대응 — normal 모드와
        # 동일하게 물리 키로 되돌려, 이미 esc 모드에 들어와 있어도 숫자 전환이 먹게 한다.
        ch = MAC_OPT_NUMBER_ROW.get(ch, ch) if ch else ch
        # ` (double-tap): ` 로 esc 모드에 들어온 뒤 ` 를 한 번 더 → 패널에 리터럴
        # backtick 을 전달하고 모드 종료(요청 2026-06-12). esc 모드 어디서든(탭바·헤더
        # 포커스 포함) 일관되게 동작하도록 하위 포커스 동선보다 먼저 처리한다.
        if event.key == "grave_accent" or ch == "`":
            self.send_input(b"`")
            self._exit_esc()
            return
        tb = self.tabbar
        if self._close_focus:                 # 닫기 [x] 포커스 동선(#31)
            self._handle_close_focus(event)
            return
        if self._status_focus is not None:    # 하단 상태바 버튼 포커스 동선(요청)
            self._handle_status_focus(event)
            return
        # Shift+ESC: esc 모드에서도 활성 패널에 ESC(\x1b)를 전달한다(#22 — 예전엔
        # esc 모드에서 shift+escape 가 그 외 키와 함께 모드만 종료하고 ESC 를 안
        # 보냈다). 오버레이가 떠 있으면 그것부터 닫고, 아니면 ESC 전달 후 모드 종료.
        if event.key == "shift+escape":
            if not self._close_active_overlay():
                self.send_input(b"\x1b")
            self._exit_esc()
            return
        # 숫자키: 그 번호의 탭으로 즉시 전환(ESC 모드 어디서든). ★ pytmux-673 —
        # `1~9` 는 **비고정** 탭, `Shift+1~9`(US 배열 `!@#$%^&*(` · CSI-u 는 `shift+N`)
        # 는 **고정** 탭을 각자 왼쪽부터 센다(오른쪽 고정 구역도 1 부터). GUI 는 같은
        # 규칙을 `base::keymap::esc_group_number` 로 쥔다.
        grp = None
        if ch and ch.isdigit():
            grp = (int(ch), False)
        # ⚠ 리터럴 튜플로 적지 않는다 — 표면 생성기(gen_client_surface_fixture)가 그 꼴을
        #   «그 키의 분기»로 읽는데, 이 분기의 종료/유지는 아래 안쪽 if 가 정해 «유지»로
        #   잘못 기록된다. 숫자 분기(`isdigit`)와 같이 규칙으로 둔다.
        elif ch and ch in _ESC_SHIFT_DIGITS:
            grp = (_ESC_SHIFT_DIGITS.index(ch) + 1, True)
        elif event.key in _ESC_SHIFT_KEYS:
            grp = (_ESC_SHIFT_KEYS.index(event.key) + 1, True)
        if grp is not None:
            t = tb.tab_for_group_number(*grp)
            if t is not None:
                self.send_cmd("select_window", index=t["index"], wid=t.get("wid"))
                self._exit_esc()
            else:
                # 없는 번호 → 전환 불가. 현재 활성 탭을 깜빡여 안내하고 esc 모드는
                # 유지(다른 번호로 재시도 가능)(요청).
                tb.blink_active()
            return
        # n = 새 탭, p = 새 패널(상하 분할, 새 패널은 아래). ESC 모드 어디서든
        # 동작하고 액션 후 모드를 빠져 새 탭/패널에서 바로 입력하게 한다. 분할
        # 경계는 마우스로 끌어 바로 재배치할 수 있다(요청).
        if ch == "n":
            self.send_cmd("new_window")
            self._exit_esc()
            return
        if ch == "c":
            # esc c: **지금 디렉토리에서 Claude Code CLI 가 도는 새 탭**(pytmux-137).
            # 빈 셸 탭을 연 뒤 손으로 `claude` 를 치는 두 동작을 한 키로 줄인다.
            #
            # path 를 박아 보내는 이유: `send_cmd` 는 안 적으면 `default-path` 를
            # 싣는데, 그 값이 `home` 이나 절대경로면 **요구("지금 워킹디렉토리")가
            # 조용히 안 지켜진다**. 이 키의 값은 「이 디렉토리에서 바로 붙는다」에
            # 있으므로 여기서만 설정을 무시한다(`esc n` 은 그대로 설정을 따른다).
            #
            # 실행할 것은 `claude-command` 설정이 정한다 — 경로·플래그가 사람마다
            # 다르다. 비워 두면 서버가 그냥 셸 탭을 연다.
            self.send_cmd("new_window", path="current",
                          cmd=getattr(self, "claude_command", "claude"))
            self._exit_esc()
            return
        if ch == "p":
            self.send_cmd("split", orient="tb")
            self._exit_esc()
            return
        if ch == "P":
            # esc P(§12 ③): 활성 탭 고정(핀) 토글 후 모드 종료. 소문자 p 는 분할에
            # 선점됐으므로 대문자 P(원격 탭 거부 가드 포함 — pin-toggle 경유).
            self._run_command("pin-toggle")
            self._exit_esc()
            return
        if ch == "e":
            # esc e: 활성 패널에 ESC(\x1b) 전달 후 모드 종료 — Shift+ESC 로 ESC 를 못
            # 보내는 터미널(WT 등 Shift 수정자 누락)에서 빠르게 ESC 를 보내는 동선
            # (사용자 요청 2026-06-18). Shift+ESC·send-escape 와 같은 ESC-전달 통로의
            # 키보드 단축(2단: ESC→e). 패널 ESC 는 의도된 통로(Shift+ESC/send-escape/
            # 이제 esc e)에서만 — 단독 ESC 두 번은 여전히 전달 없음(56632 불변).
            self.send_input(b"\x1b")
            self._exit_esc()
            return
        if ch == "b":
            # esc b: 블록(명령 + 그 출력) 하나를 골라 복사하는 모드(pytmux-469 · 449 ⑴).
            # GUI 의 같은 키와 **같은 자리**다(`base::BINDINGS` 의 `b`).
            #
            # ⛔ 이 키가 여는 것은 **플러그인 소유 표면**이다(`blocks`). 그
            #    디렉토리가 없으면 `_run_command` 가 모르는 이름을 조용히 무시하므로
            #    키는 무동작이 되고 모드만 빠진다 — esc ctrl+↑/↓(jump_prompt)가 이미
            #    선 자리와 같은 규약이다(delete-to-disable).
            #
            # ⚠ **여기서 `self.mode` 를 세우지 않는다.** 들어갈지 말지는 그 패널에
            #    블록이 있느냐가 정하고, 그건 플러그인만 안다 — 여기서 모드를 박으면
            #    빈 패널에서 배지만 켜진 채 키가 통째로 죽는다. 네이티브 클라의
            #    `ModeState` 도 같은 이유로 이 키에서 모드를 안 바꾼다(모드 전이 게이트가
            #    그 둘을 맞대 본다).
            self._exit_esc()
            self._run_command("select-blocks")
            return
        if ch == "f":
            # esc f: 열린 **모든 탭·패널**을 가로지르는 검색(pytmux-27 ①). 스크롤
            # 모드의 `/`(이 패널 안에서 다음 히트로)와는 다른 일이라 키도 다르다.
            # ⛔ 제보가 말한 Ctrl+F 는 **정본에서 못 쓴다** — 패널 안 앱이 쓰는 키라
            # 가로채면 그 앱의 검색이 죽는다(GUI 는 독립 앱이라 가로챌 수 있어 두
            # 클라에서 키가 갈릴 수 있다. 그 갈림은 패리티 표가 들고 있다 —
            # client/crates/proto/tests/parity.rs 의 `e_f`).
            self._exit_esc()
            self.search_all()
            return
        if k in ("ctrl+up", "ctrl+down"):
            # esc ctrl+↑/↓: 활성 Claude 패널에서 **이전/다음에 입력한 프롬프트**
            # 위치로 점프한다(사용자 요청 2026-07-15). 긴 대화에서 "그때 뭘 시켰지"를
            # 되짚는 동선 — 스크롤 모드의 자유 스크롤(↑↓/PgUp)·검색(/)과 달리 턴
            # 경계로만 뛴다. 점프하면 뷰가 라이브 하단을 벗어나므로 **스크롤 모드로
            # 들어간다** — 거기서 ctrl+↑/↓ 연타로 계속 오가고, ↑↓/PgUp 로 주변을
            # 읽고, Esc/q/Enter 로 라이브(하단)에 복귀한다(기존 스크롤 모드 규약 그대로).
            # jump_prompt 는 claude-code 플러그인 소유 액션이라 플러그인이 없으면
            # 서버가 무시한다(delete-to-disable — 키는 무동작이 되고 모드만 바뀐다).
            # _exit_esc 로 esc 모드 표시(상태바 cmd_mode·탭바 포커스)를 먼저 정리한
            # 뒤 스크롤 모드로 — mode 만 덮으면 상태바에 esc 표시가 남는다.
            # ★ 스크롤백이 **아예 없는** 패널이면 뛸 곳이 없다(pytmux-544) — Claude Code 의
            #   fullscreen 렌더러(대체 화면)가 그렇다: 서버는 그 패널의 `top`·`scr` 를 0 으로
            #   보낸다. 종전에는 그래도 스크롤 모드로 들어가 키가 pytmux 에 갇혔고(Esc 로
            #   나와야 했다) 아무 일도 안 일어났다. 들어가지 않고 그 까닭을 말한다.
            #   판정은 레이아웃이 아니라 **화면 프레임마다 오는 값**으로 한다 — 대체 화면은
            #   레이아웃 변경 없이 들고 나므로 레이아웃 칸은 낡는다.
            aid = self.layout.get("active")
            if not (self.pane_top or {}).get(aid) and not (self.pane_scroll or {}).get(aid):
                self._exit_esc()
                self.display_message(i18n.t("jump.no_scrollback"), severity="warn")
                return
            self._exit_esc()
            self.mode = "scroll"
            self.send_cmd("jump_prompt",
                          direction="up" if k == "ctrl+up" else "down")
            return
        if k == "tab":
            # esc Tab: 탭 스위처(Alt+Tab 동선 — 사용자 요청 2026-07-15). 목록에서
            # Tab=다음·Shift+Tab=이전으로 **선택만** 하다 Enter 로 전환, Esc 로 취소.
            # 왜 esc 모드 키인가: normal 모드의 shift+tab 은 패널로 \x1b[Z(backtab)를
            # 보내야 한다 — Claude 권한 모드 순환(`shift+tab to cycle`)이 그 키를 쓰고
            # 서버 자동재개도 같은 바이트를 주입한다. 전역으로 가로채면 그게 깨지므로
            # 충돌 없는 esc 모드에 뒀다(사용자 선택 2026-07-15). esc 모드는 키를 전량
            # 가로채므로 터미널이 Tab 수정자 조합을 못 보내도(대부분 그렇다) 동작한다.
            self._exit_esc()
            self.open_tab_switcher()
            return
        if k in ("insert", "shift+delete"):
            # esc Insert: 블록 선택(Shift+방향키/Home/End)이 되는 멀티라인 작성창을
            # 연다(옵트인, 필요할 때 매번). 자식 프롬프트 입력기가 범위 선택 편집을
            # 지원하지 않을 때, pytmux 자체 편집기에서 작성→완료 시 활성 패널에
            # bracketed paste 로 투입(권고안 B). 모드는 빠지고 모달이 포커스를 잡는다.
            # Shift+Delete: Insert 키가 없는 맥 키보드용 동형 별칭(요청 2026-07-13) —
            # 윈도우의 esc→Insert 를 맥에선 esc→Shift+Delete 로 같게. (모든 플랫폼에서
            # 별칭으로 받되 esc 모드 shift+delete 는 달리 쓰이지 않아 무해하다.)
            self._exit_esc()
            self.open_compose()
            return
        if tb.bar_focus:
            tabs = tb.tabs
            idxs = [t["index"] for t in tabs]
            if k == "shift+left" and tb.sel in idxs:   # 선택 탭 왼쪽으로 이동
                pos = idxs.index(tb.sel)
                if pos > 0:
                    self.send_cmd("move_tab", index=pos, to=pos - 1)
                    tb.sel = pos - 1
                    tb.refresh()
            elif k == "shift+right" and tb.sel in idxs:  # 오른쪽으로 이동
                pos = idxs.index(tb.sel)
                if pos < len(idxs) - 1:
                    self.send_cmd("move_tab", index=pos, to=pos + 1)
                    tb.sel = pos + 1
                    tb.refresh()
            elif k in ("left", "up", "right") and idxs:
                # 탭들 + 맨 오른쪽 [+] 버튼을 한 줄로 순환(#26).
                positions = idxs + ["+"]
                cur = (positions.index(tb.sel) if tb.sel in positions else 0)
                step = -1 if k in ("left", "up") else 1
                tb.sel = positions[(cur + step) % len(positions)]
                tb.refresh()
            elif k == "enter":
                # [+] 선택이면 새 탭, 아니면 그 탭으로 전환. 둘 다 ESC 모드 종료.
                if tb.sel == "+":
                    self.send_cmd("new_window")
                else:
                    self.send_cmd("select_window", index=tb.sel)
                self._exit_esc()   # bar_focus 해제·refresh 포함(#3)
            elif ch in ("+", "a"):
                self.send_cmd("new_window")
            elif (ch in ("x", "d") or k == "delete") and tb.sel in idxs:
                self.confirm_kill_tab()
            elif k in ("down", "escape"):
                tb.bar_focus = False
                tb.refresh()
                if k == "escape":
                    self._exit_esc()
            return
        if k == "up" and not self._pane_above():
            # 최상단 패널에서 ↑: 우상단 닫기 [x] 포커스로(#31 — 거기서 다시 ↑ 면
            # 탭바). [x] 는 항상 그려진다.
            self._close_focus = True
            self._composite()
        elif k == "down" and not self._pane_below() \
                and self._enter_status_focus():
            # 최하단 패널에서 ↓ → 하단 상태바 버튼 포커스(요청). 버튼이 없으면
            # _enter_status_focus 가 False 라 아래 일반 select_pane 으로 떨어진다.
            pass
        elif k in ("left", "right", "up", "down"):
            # 전환된 새 활성 패널을 깜빡여 선택을 가시화(서버가 layout 으로
            # active 를 바꿔 보내면 _dispatch 가 _flash_pane 을 띄운다).
            self._flash_pending = True
            self.send_cmd("select_pane", dir=k)  # 모드 유지(연속 이동)
        elif ch == ":" or k == "colon":
            self._exit_esc()
            self.open_prompt("command", "")
        elif ch == "?":                       # ':' 대신 '?' → 바로 help 팝업
            self._exit_esc()
            self._run_command("help")
        elif k == "escape":
            # ESC 모드에서 ESC 를 한 번 더 → **모드만 빠진다(패널로 ESC 전달 없음)**.
            # 패널(앱)에 실제 ESC(\x1b)를 보내는 통로는 **항상 Shift+ESC 일 때만**
            # 이어야 한다(사용자 요청). 즉 esc 모드 진입/종료에 쓴 ESC 가 앱으로
            # 새지 않게 한다. 앱에 ESC 가 필요하면 Shift+ESC(패스스루) 또는
            # `send-escape` 명령/전용 바인딩을 쓴다(아래 enter/i/그 외 키와 동일하게
            # 전달 없이 종료).
            self._exit_esc()
        else:
            # enter/i/그 외 → 명령 모드 종료(셸 입력 복귀, ESC 전달 없음)
            self._exit_esc()

    def _handle_scroll_key(self, event: events.Key):
        aid = self.layout.get("active")
        # Windows 콘솔의 Shift/Ctrl/Alt 단독 키다운 아티팩트(character "\x00" → ctrl+@;
        # _handle_esc_mode 주석 참고)는 무시한다. 현재 이 핸들러엔 모드를 빠지는
        # catch-all else 가 없어 아티팩트가 무해한 no-op 이지만, copy/scroll 모드의
        # Shift 키(`G`=맨끝·`N`=역방향 검색·`/`=검색)마다 선행하므로 — 향후 분기가
        # 실수로 ctrl+@/\x00 를 잡지 않도록, 그리고 esc/prefix 와 동작을 일관되게
        # 하려고 명시적으로 가드한다.
        if event.character == "\x00":
            return
        k = _normalize_key(event.key)  # IME 무관 (j/k/g/G/n/N/q 등)
        ch = event.character
        half = max(1, self.layout.get("rows", 24) // 2)
        vi = self.mode_keys == "vi"
        emacs = self.mode_keys == "emacs"
        if k in ("ctrl+up", "ctrl+down"):
            # 프롬프트 점프(esc ctrl+↑/↓의 연속) — 스크롤 모드 안에서도 같은 키로
            # 턴 경계를 계속 오간다. vi/emacs 의 k/j·ctrl+p/n 보다 먼저 본다
            # (emacs 모드의 ctrl+p/n 과 겹치지 않는 별개 키).
            self.send_cmd("jump_prompt",
                          direction="up" if k == "ctrl+up" else "down")
        elif k == "b":
            clientfeatures.mode_key(self, events.Key(k, ch))
        elif k == "up" or (vi and k == "k") or (emacs and k == "ctrl+p"):
            self.send_scroll(aid, delta=1)
        elif k == "down" or (vi and k == "j") or (emacs and k == "ctrl+n"):
            self.send_scroll(aid, delta=-1)
        elif k == "pageup" or (vi and k == "ctrl+u") or (emacs and k == "alt+v"):
            self.send_scroll(aid, delta=half)
        elif k == "pagedown" or (vi and k == "ctrl+d") or (emacs and k == "ctrl+v"):
            self.send_scroll(aid, delta=-half)
        elif k == "g":
            self.send_scroll(aid, top=True)
        elif k in ("G", "end"):
            self.send_scroll(aid, bottom=True)
        elif ch == "/" or k == "slash":
            self.open_prompt("search", i18n.t("search.prompt_up"))
            return  # 프롬프트 모드로 전환
        elif k == "n":
            self.send_cmd("search", direction="up")
        elif k == "N":
            self.send_cmd("search", direction="down")
        elif k in ("q", "escape", "enter"):
            self.send_scroll(aid, bottom=True)
            self.mode = "normal"
            self.status.refresh()   # 모드가 바뀌었으니 상태줄을 다시 그린다


class _RenderMixin:
    # §5.4 렌더/합성 클러스터(_composite 화면 합성·합성 디바운스·팝업 dim 오버라이드·탭닫기 존) — 모듈 레벨 분리, PytmuxApp 은 MRO 로 상속. push_screen/pop_screen 의 super() 는 MRO 상 App 으로 해석(마지막 믹스인)
    def _request_composite(self):
        """B9: 합성 코얼레싱 — 한 read 버스트(서버가 B4 로 배치 송신한 여러 screen/
        delta)에서 메시지마다 합성하지 않고, 루프 틱당 _composite 를 1회만 돈다.
        이미 예약돼 있으면 no-op. 버퍼된 메시지들은 reader 가 양보 없이 연속 처리
        하므로 call_soon 콜백이 버스트 끝에 한 번 실행된다(시각 결과 동일·1프레임)."""
        if self._composite_pending:
            return
        self._composite_pending = True
        try:
            asyncio.get_running_loop().call_soon(self._do_pending_composite)
        except RuntimeError:        # 러닝 루프 밖(직접 호출/테스트) — 즉시 합성
            self._composite_pending = False
            self._composite()

    def _do_pending_composite(self):
        self._composite_pending = False
        # 마지막 방어선(검수 pytmux-34 #3): 이 콜백은 `call_soon` 이라 디스패치 가드
        # (`_dispatch_guarded`) 밖이다. 프레임 검증을 빠져나간 값 하나가 여기서 예외를
        # 내면 루프가 그 예외를 삼키고 **다음 프레임도 같은 값으로 또 터져** 화면이
        # 영영 멈춘다. 세고 로그만 남긴다(직접 `_composite()` 를 부르는 길은 그대로 둔다).
        try:
            self._composite()
        except Exception:
            self._composite_errors = getattr(self, "_composite_errors", 0) + 1
            self.log(f"composite failed (#{self._composite_errors}): "
                     f"{traceback.format_exc()}")

    # 셀 그리드 합성 헬퍼는 앱 비의존이라 clientrender.py 로 분리(#12). 호출은
    # clientrender.put_cell(...) 로 직접 한다(과거 self._put_cell). 시계/달력
    # 오버레이 그리기는 clock·calendar 플러그인의 client_overlay 훅으로 옮겼고,
    # 그리기 자유함수(draw_clock_overlay/draw_calendar_overlay)도 각 플러그인의
    # render.py(overlays/clock·calendar)로 옮겨 디렉토리째 지우면 함께 사라진다.
    def _composite(self):
        W = self.layout.get("cols", self.size.width)
        H = self.layout.get("rows", max(1, self.size.height - 1))
        # 레터박싱(§1.7-a): 세션 공유 크기(_session_size=min)가 내 뷰보다 작으면 —
        # 더 작은 코-클라가 미러링 최소크기로 핀했다 — 레이아웃 격자가 내 콘텐츠
        # 영역보다 짧/좁아 아래·오른쪽에 빈 띠가 남아 "렌더 깨짐"처럼 보인다(사용자
        # 보고). 격자를 내 콘텐츠 영역 전체로 넓히고 남는 L자 여백을 아래에서 무광
        # (matte) 배경으로 채워 **의도된 레터박스**로 보이게 한다.
        # 원격 탭뿐 아니라 **로컬 세션의 멀티클라 핀(또는 죽은 코-클라가 작은 크기로
        # 핀한 경우)** 에도 발동한다 — 예전엔 _viewing_remote() 일 때만 칠해, 로컬
        # 탭에서 작은(혹은 死) 코-클라가 핀하면 하단이 무광이 아니라 **생 검정**으로
        # 남아 "공간이 생겨 안 사라진다"는 보고가 났다(서버측 死-클라 회수 _liveness_loop
        # 와 짝 — 회수되면 핀이 풀려 이 띠도 사라진다). 단일 클라 정상 경로는
        # vw/vh == W/H 라 발동 안 함 → ptyshot 골든·로컬 단일 경로 불변. lb_w/lb_h =
        # 라이브 영역의 우/하 경계(이 좌표 이상이 여백 띠), 0 이면 레터박스 없음.
        lb_w = lb_h = 0
        vw, vh = self._content_size()
        if vw > W or vh > H:
            lb_w, lb_h = W, H
            W, H = max(W, vw), max(H, vh)
        cells = [[(" ", DEFAULT_STYLE) for _ in range(W)] for _ in range(H)]
        active = self.layout.get("active")
        # 비활성 패널 dim(§2.9): 패널이 둘 이상일 때만 — 단일 패널은 구분할 대상이 없다.
        _dim_on = self.inactive_dim and len(self.layout.get("panes", [])) > 1
        _dim_ratio = self.inactive_dim_ratio
        # 활성 패널 커서 셀의 전역 좌표(gx,gy) — 아래 반전커서 그리는 곳에서 채운다.
        # 매 합성마다 None 으로 초기화해 stale 좌표가 남지 않게 한다(IME preedit 동기화용).
        self._active_cursor_xy = None
        # 활성 패널의 오른쪽 경계 x(exclusive) — IME 배지를 화면 끝이 아니라 활성
        # 패널 우측 끝(테두리 위)에 그리려는 client_render 훅이 읽는다(2026-06-16).
        # 테두리 박스가 있으면 그 오른쪽 테두리 칸(bx+bw-1)에 덮도록 bx+bw, 없으면
        # 콘텐츠 끝 x+w. 매 합성마다 None 으로 초기화(stale 방지).
        self._active_pane_right = None
        # 활성 패널 콘텐츠 박스 (x, y, w, h) — 커서가 숨겨졌을 때(예: Claude '생각 중'
        # DECTCEM off) IME 배지가 화면 맨 위가 아니라 활성 패널 안(하단 프롬프트 영역)
        # 으로 떨어지게, client_render 훅이 폴백 앵커로 읽는다(요청 2026-06-21).
        self._active_pane_box = None
        # Claude footer 클릭존(§10 item 2/3) 재계산은 claude-code 플러그인의
        # client_render 훅(아래)이 매 합성마다 비우고 다시 채운다.
        clientcontent.sync_panes(self, self.layout.get("panes", []))
        # 호스트 kitty 그래픽 통과(pytmux-892 · `clientgfx`): 호스트가 그림을 모르면 None 이라
        # 아래 세 자리(패널 · 팝업 · 마무리 걸러내기)가 전부 건너뛴다 — 지금과 같은 격자다.
        _gfx = getattr(self, "host_gfx", None)
        if _gfx is not None and not _gfx.active(self):
            _gfx = None
        if _gfx is not None:
            _gfx.begin_frame()
        for p in self.layout.get("panes", []):
            if p["id"] == active:
                _abox = p.get("box")
                self._active_pane_right = (_abox[0] + _abox[2]) if _abox \
                    else (p["x"] + p["w"])
                self._active_pane_box = (p["x"], p["y"], p["w"], p["h"])
            # 콘텐츠 패널(pytmux-745): 서버가 부은 폴백 셀은 안 그리고 문서를 그린다.
            # 이 클라가 모르는 kind 는 폴백 셀을 보통 패널처럼 그린다(아래).
            if clientcontent.known(p.get("content")):
                clientcontent.paint(self, cells, p, W, H)
                continue
            content = self.pane_content.get(p["id"])
            if not content:
                continue
            rows, cursor = content
            # 비활성 패널이면 이 패널 셀 스타일을 한 톤 옅게(§2.9). 활성 패널은 원색.
            p_dim = _dim_on and p["id"] != active
            for ry, row in enumerate(rows):
                if ry >= p["h"]:
                    break
                gy = p["y"] + ry
                if not (0 <= gy < H):
                    continue
                cx = p["x"]
                for text, style_d in row:
                    st = make_style(style_d)
                    if p_dim:
                        st = _dim_inactive_style(st, _dim_ratio)
                    for chh in text:
                        if cx - p["x"] >= p["w"]:
                            break
                        # ★ **폭 0 글자는 칸을 안 먹는다**(pytmux-389). 변이 선택자
                        #   (U+FE0E·U+FE0F)·ZWJ·결합 표시는 앞 글자에 얹히는 것이라
                        #   자기 칸이 없다 — 한 칸을 주면 그 글자가 든 **줄 전체가 한
                        #   칸씩 오른쪽으로 밀린다**(러스트 클라에서 프레임으로 실측:
                        #   `|⚠ |` 의 닫는 `|` 가 4번째 칸).
                        #
                        #   ★ **이제 앞 칸에 얹는다**(pytmux-407 — 389 의 나머지 절반).
                        #   종전에는 버렸고, 그 대가로 `⚠`+U+FE0F 가 셰이퍼에 홀로 가
                        #   **흑백**으로 그려졌다. 얹으면 셀의 글이 두 글자가 되는데,
                        #   그것을 받는 폭 함수는 `cellwidth.cluster_cells` 로 옮겼다
                        #   (`char_cells` 는 러스트와 값이 같아야 하는 계약이라 못 건드린다).
                        #   ⛔ 얹을 앞 칸이 없으면(줄 첫 글자) 버린다 — 놓을 자리가 없다.
                        wch = _char_advance(chh)
                        # ★ **얹히는 글자는 칸을 안 쓴다**(pytmux-407 ⓐ) — 폭 0 이거나
                        #   앞 칸의 **문자소 군집에 이어지는** 것(둘째 이모지·둘째 지역
                        #   지시자·피부톤 수정자). 판정은 `cellwidth.attaches` 한 벌이고
                        #   서버 격자가 같은 규칙으로 셀을 짓는다 — 여기서 다르게 세면
                        #   그 줄이 통째로 어긋난다.
                        at = cx - 1
                        # 넓은 글자의 **본체**에 얹는다(연속 칸이 아니라) — 연속 칸에
                        # 얹으면 렌더가 그 칸을 건너뛰어 사라진다.
                        if 0 <= gy < H and 0 <= at < W and \
                                cells[gy][at][0] == "" and at > 0:
                            at -= 1
                        prev = cells[gy][at][0] if (0 <= gy < H and 0 <= at < W) else ""
                        if prev and _attaches(prev, chh):
                            # ★ VS16 이 1칸 그림 글자를 **2칸으로 넓히면** 뒤 칸을 연속
                            #   칸으로 바꾸고 한 칸 더 민다(pytmux-556 · 서버 격자와 같은
                            #   규칙). 넓힐 자리가 없으면 버린다 — 1칸 셀에 2칸 글을 두면
                            #   바깥 단말이 그 줄을 넘쳐 그린다(pytmux-555).
                            if _widens(prev, chh):
                                if at + 1 == cx and cx < W and cx - p["x"] < p["w"]:
                                    pst = cells[gy][at][1]
                                    cells[gy][at] = (prev + chh, pst)
                                    cells[gy][cx] = ("", pst)
                                    cx += 1
                                continue
                            cells[gy][at] = (prev + chh, cells[gy][at][1])
                            continue
                        if wch == 0:
                            continue   # 얹을 자리가 없는 폭 0 — 버린다(놓을 칸이 없다)
                        # §2.10: 비활성(딤) 패널의 **컬러 이모지**는 터미널이 셀
                        # 전경색을 무시하고 자체 색 글리프로 그려 안 어두워진다 →
                        # dim 패널에 한해 **폭 보존 중간점(·)**으로 치환해 함께 어둡게
                        # 한다(활성화되면 재합성이 원본에서 다시 그려 자동 원복 —
                        # 별도 저장 불필요, 모달 배경 딤의 #25 치환과 같은 방식). 폭2
                        # 이모지는 두 칸 모두 ·· 로 채워 폭을 보존한다.
                        if p_dim and chh and _is_emoji(chh):
                            for k in range(wch):
                                if 0 <= cx + k < W and (cx + k - p["x"]) < p["w"]:
                                    cells[gy][cx + k] = ("·", st)
                            cx += wch
                            continue
                        if 0 <= cx < W:
                            cells[gy][cx] = (chh, st)
                        # 와이드 문자: 다음 칸은 연속 셀(렌더 시 건너뜀)
                        if wch == 2 and 0 <= cx + 1 < W and \
                                (cx + 1 - p["x"]) < p["w"]:
                            cells[gy][cx + 1] = ("", st)
                        cx += wch
            # 그림 칸(pytmux-892) — 패널 글 위, 테두리·오버레이·팝업 아래. 패널 사각형으로 자른다.
            if _gfx is not None:
                _gfx.paint_pane(cells, p["id"], (p["x"], p["y"], p["w"], p["h"]),
                                self.pane_top.get(p["id"]) or 0, W, H)
            # 활성 패널 커서
            if cursor and p["id"] == active:
                ccx, ccy = cursor
                gx, gy = p["x"] + ccx, p["y"] + ccy
                if 0 <= gx < W and 0 <= gy < H:
                    ch, st = cells[gy][gx]
                    cells[gy][gx] = (ch, _with_reverse(st))   # C3: 캐시된 반전
                    # 하드웨어(터미널) 커서를 둘 좌표 — set_frame 직전에 적용한다.
                    # 와이드 글자 위면 ccx 가 이미 시작 칸이므로 gx 가 맞다.
                    self._active_cursor_xy = (gx, gy)
        # 패널 테두리 박스: 비활성=회색, 활성=파란색. 경계 셀은 인접 패널이
        # 공유하므로, 비활성 박스를 먼저 그리고 활성 박스를 마지막에 덮어
        # 활성 패널의 경계 전체가 파란색이 되도록 한다.
        # P4: 이 Style 들은 (테마, 원격뷰, degraded) 시그니처에만 의존하고 프레임
        # 내내 불변이므로, 시그니처가 바뀔 때만 재생성해 self 에 캐시한다(예전엔
        # 매 _composite 마다 ~5개 Style 신규 할당). 우선순위 degraded>원격>기본.
        # §1.7-a 원격 탭(remote-attach 병합 탭)을 보면 분홍, §10 degraded 면 error(빨강).
        _box_sig = (getattr(self.app, "theme", ""),
                    self._viewing_remote(), self._net_degraded)
        if getattr(self, "_box_style_sig", None) != _box_sig:
            if self._net_degraded:
                err = theme_color(self, "error")
                ib = Style(color=err)
                ab = Style(color=err, bold=True)
            elif self._viewing_remote():
                ib = Style(color=REMOTE_PINK_DIM)
                ab = Style(color=REMOTE_PINK, bold=True)
            else:
                ib = Style(color="grey42")
                ab = Style(color=theme_color(self, "primary"), bold=True)
            # 패널 선택 깜빡임(ESC 모드 방향키): warning 색 테두리로 active 와 교차 점멸.
            fb = Style(color=theme_color(self, "warning"), bold=True)
            self._box_styles = (ib, ab, fb)
            self._box_style_sig = _box_sig
        inactive_box, active_box, flash_box = self._box_styles
        show_title = self.layout.get("border_status")
        # 박스 문자 ↔ 변 비트(U=8,D=4,L=2,R=1): 겹치는 경계를 합쳐 ┬┴├┤┼ 로 연결.
        # C3: 상수 dict 를 매 _composite 마다 새로 만들지 않고 모듈 상수를 재사용.
        bbits = _BOX_BITS
        brev = _BOX_REV

        def _draw_box(p):
            box = p.get("box")
            if not box:
                return
            bx, by, bw, bh = box
            if self._pane_flash_on and p["id"] == self._pane_flash_id:
                st = flash_box
            elif self._cmd_target_pane is not None \
                    and p["id"] == self._cmd_target_pane:
                st = flash_box   # 명령 대상 패널 — 밝게(요청)
            elif p["id"] == active:
                st = active_box
            else:
                st = inactive_box
            x2, y2 = bx + bw - 1, by + bh - 1

            def put(gx, gy, chc):
                if not (0 <= gx < W and 0 <= gy < H):
                    return
                cur = cells[gy][gx][0]
                if cur in bbits and chc in bbits:   # 경계끼리 만나면 변을 합침
                    chc = brev[bbits[cur] | bbits[chc]]
                cells[gy][gx] = (chc, st)

            for gx in range(bx + 1, x2):      # 모서리 제외(상/하)
                put(gx, by, "─")
                put(gx, y2, "─")
            for gy in range(by + 1, y2):      # 모서리 제외(좌/우)
                put(bx, gy, "│")
                put(x2, gy, "│")
            put(bx, by, "┌")                  # 모서리는 인접 박스와만 병합
            put(x2, by, "┐")
            put(bx, y2, "└")
            put(x2, y2, "┘")

        def _draw_title(p):
            """패널 이름을 위쪽 테두리 중앙에 표기(리네임됐거나 border-status).

            테두리를 모두 그린 뒤 별도 패스로 호출해, 인접 패널의 경계선이
            이름을 덮어쓰지 않게 한다. 색은 박스 색(활성=파랑/비활성=회색)."""
            box = p.get("box")
            if not box:
                return
            bx, by, bw, _bh = box
            title = (p.get("title") or "").strip()
            renamed = title and title != "shell"
            if not ((show_title or renamed) and title and bw >= 4):
                return
            st = active_box if p["id"] == active else inactive_box
            label = f" {title} "[: bw - 2]
            start = bx + max(1, (bw - len(label)) // 2)  # 중앙 정렬
            for i, chc in enumerate(label):
                gx = start + i
                if bx < gx < bx + bw - 1 and 0 <= by < H:  # 모서리 침범 방지
                    cells[by][gx] = (chc, st)

        boxes = self.layout.get("panes", [])
        for p in boxes:               # 1) 비활성 테두리 → 2) 활성 테두리(위에)
            if p["id"] != active:
                _draw_box(p)
        for p in boxes:
            if p["id"] == active:
                _draw_box(p)
        for p in boxes:               # 3) 이름은 테두리 위에(활성 이름 최상위)
            if p["id"] != active:
                _draw_title(p)
        for p in boxes:
            if p["id"] == active:
                _draw_title(p)
        # 활성 탭을 아래 콘텐츠와 연결(노트북 탭 모양, #23): 상단 탭바가 보이면
        # 콘텐츠 최상단 테두리(row 0)의 활성 탭 x 범위를 탭의 파란색으로 이어
        # 그린다. **셀 전체 배경(공백+bg)** 으로 칠하면 본문 상단 테두리(─, 셀
        # 중앙선) 자리를 셀 높이 전체로 덮어 아웃라인을 침범한다(제보).
        # 위 절반 블록 ▀(fg=primary, bg=터미널 기본)로 그려 **윗절반(탭 쪽)만**
        # 파랗게 채우고 셀 중앙(=─ 테두리 높이)에서 정확히 멈춘다 → 아웃라인
        # 침범 없이 탭→아웃라인까지만 연결된다. (일부 모바일 폰트가 ▀ 를 칸
        # 사이 벌어지게 그릴 수 있으나 데스크탑 정확도를 우선 — 사용자 요청.)
        if self._tabbar_visible() and H > 0:
            xr = self.tabbar.active_tab_xrange()
            if xr:
                tx0, tx1 = xr
                # §1.7-a: 원격 탭이 활성이면 연결부도 탭과 같은 분홍.
                conn_color = (REMOTE_PINK if self._viewing_remote()
                              else theme_color(self, "primary"))
                conn = Style(color=conn_color, bgcolor=None)
                for xx in range(max(0, tx0), min(tx1, W)):
                    cells[0][xx] = ("▀", conn)
        # 패널 제목 경계선(pane-border-status)
        for tb in self.layout.get("titlebars", []):
            is_active = tb.get("active")
            st = _TB_ACTIVE_STYLE if is_active else _TB_INACTIVE_STYLE  # C3
            label = f" {tb['title']} "
            gy = tb["y"]
            if not (0 <= gy < H):
                continue
            for i in range(tb["w"]):
                gx = tb["x"] + i
                chh = label[i] if i < len(label) else "─"
                s = st if i < len(label) else _TB_BORDER_STYLE   # C3
                if 0 <= gx < W:
                    cells[gy][gx] = (chh, s)
        # copy-mode 선택 영역 하이라이트(추출과 동일하게 시작 패널 가로 범위로
        # 중간 줄을 한정 — 분할 경계 넘어 강조/복사되던 오염 방지, §2.4)
        # 선택은 **절대 스크롤백 좌표**가 정본이라(스크롤을 넘겨도 같은 텍스트를
        # 가리키게) 매 프레임 화면 좌표로 다시 환산한다 — 패널이 스크롤되면 top 이
        # 바뀌어 같은 앵커가 다른 화면 행이 된다. 절대 좌표가 없으면(구 서버) no-op.
        self.view.sync_selection()
        sel = self.view._sel
        if sel:
            sx0, sy0, sx1, sy1 = sel
            if (sy0, sx0) > (sy1, sx1):
                sx0, sy0, sx1, sy1 = sx1, sy1, sx0, sy0
            srect = self.view._sel_rect
            if srect:
                left, right = srect[0], srect[0] + srect[2] - 1
            else:
                left, right = 0, W - 1
            for yy in range(max(0, sy0), min(H, sy1 + 1)):
                a = sx0 if yy == sy0 else left
                b = sx1 if yy == sy1 else right
                for xx in range(max(0, a), min(W, b + 1)):
                    c, sstl = cells[yy][xx]
                    cells[yy][xx] = (c, _with_reverse(sstl))   # C3: 캐시된 반전
        # Claude 프롬프트 직접 선택 하이라이트(pytmux-853) — 서버가 layout `psel` 로 방송한 셀 구간.
        clientfeatures.prompt_sel_paint(self, cells, W, H)
        # display-panes 오버레이: 각 패널 중앙에 번호 표시
        if self.mode == "display":
            for i, p in enumerate(self.layout.get("panes", [])):
                label = str(i)
                cx0 = p["x"] + max(0, (p["w"] - len(label)) // 2)
                cy0 = p["y"] + p["h"] // 2
                st = Style(color="black", bold=True,
                           bgcolor="green" if p["id"] == active else "yellow")
                for j, chh in enumerate(label):
                    clientrender.put_cell(cells, cx0 + j, cy0, chh, st, W, H)
        # 콘텐츠-레이어 장식(Claude footer 클릭존 스캔·프롬프트 히스토리·IME 배지·
        # 블록 띠)은 기능이 그린다(`clientfeatures.render`).
        clientfeatures.render(self, cells, W, H)
        # 현재 탭 닫기 [x]: 활성 패널 상단 테두리 행 우측(2026-06-13 한 칸 위로)
        self._draw_tab_close(cells, W, H)
        # 패널 오버레이(시계/달력/한도 화면, 패널 전체 덮기·뒤 화면 dim).
        clientfeatures.overlay(self, cells, W, H, active)
        # 경계선(divider) 호버/드래그 강조: 그 칸의 글자는 두고 배경만 살짝
        # 입혀 리사이즈 가능함을 알린다(#27).
        hov = self.view._hover_divider
        if hov is None and self.view._dragging:
            d = self.view._dragging
            hov = (d["x"], d["y"], d["w"], d["h"])
        if hov:
            hx, hy, hw, hh = hov
            tint = Style(bgcolor=theme_color(self, "primary"))
            for yy in range(hy, min(hy + hh, H)):
                for xx in range(hx, min(hx + hw, W)):
                    if 0 <= yy < H and 0 <= xx < W:
                        c, st = cells[yy][xx]
                        cells[yy][xx] = (c, st + tint)
        # Claude footer(권한모드/원격제어) 클릭존 강조: ESC 모드에서 "auto mode
        # on"(perm) 키보드 포커스 시에만 그 줄 배경을 한 톤 입힌다(글자색 유지).
        # **마우스 호버로는 배경을 바꾸지 않는다**(요청 — 호버 강조 폐지). 클릭존은
        # 위에서 막 재계산됐으므로 대상이 아직 유효할 때만 칠한다(떨림 없음).
        _perm_zone = self._perm_zone
        _remote_zone = self._remote_zone
        _fh = None
        if self._status_focus == "perm":
            _act = self.layout.get("active")
            if _act is not None and _act in _perm_zone:
                _fh = (_act, "perm")
        if _fh is not None:
            _fpid, _fkind = _fh
            _fzone = (_perm_zone if _fkind == "perm"
                      else _remote_zone).get(_fpid)
            if _fzone:
                zx0, zx1, zy = _fzone
                ftint = Style(bgcolor=theme_color(self, "secondary"))
                if 0 <= zy < H:
                    for xx in range(max(0, zx0), min(zx1, W)):
                        c, st = cells[zy][xx]
                        cells[zy][xx] = (c, st + ftint)
        # 컨텍스트 메뉴가 열려 있으면 대상 패널 외 나머지를 흐리게(#18) — 중앙
        # 모달이라 위치로 패널을 가리킬 수 없어 배경 dim 으로 대상을 구분한다.
        if self._menu_open and self._menu_pane is not None:
            for p in self.layout.get("panes", []):
                if p["id"] == self._menu_pane:
                    continue
                for yy in range(p["y"], min(p["y"] + p["h"], H)):
                    for xx in range(p["x"], min(p["x"] + p["w"], W)):
                        c, st = cells[yy][xx]
                        cells[yy][xx] = (c, _darken_style(st))
        # 패널 pick-up(헤더 드래그) 중: 들고 있는 소스 패널은 흐리게(dim), 놓을
        # 대상 패널은 배경 강조(놓으면 두 패널이 자리를 맞바꾼다). 탭바 위로 끌면
        # _pickup_over 가 None 이라 소스만 dim — "들고 있음"을 표시(탭/[+] 드롭 후보).
        if self.view._pickup is not None:
            stint = Style(bgcolor=theme_color(self, "warning"))
            for p in self.layout.get("panes", []):
                if p["id"] == self.view._pickup:
                    darken = True       # 들고 있는 소스 패널: 실색 블렌드로 흐리게
                elif p["id"] == self.view._pickup_over:
                    darken = False      # 놓을 대상 패널: 배경 강조(warning)
                else:
                    continue
                for yy in range(p["y"], min(p["y"] + p["h"], H)):
                    for xx in range(p["x"], min(p["x"] + p["w"], W)):
                        if 0 <= yy < H and 0 <= xx < W:
                            c, st = cells[yy][xx]
                            cells[yy][xx] = (c, _darken_style(st) if darken
                                             else st + stint)
        # 탭→패널 드래그 미리보기(#19): 드롭 대상 패널에서 새 패널이 들어갈 절반
        # (lr→오른쪽, tb→아래쪽)을 강조색으로 칠해 분할 결과를 미리 보여준다.
        if self._drag_split is not None:
            pane_id, orient = self._drag_split
            tp = next((p for p in self.layout.get("panes", [])
                       if p["id"] == pane_id), None)
            if tp:
                px, py, pw, ph = tp["x"], tp["y"], tp["w"], tp["h"]
                if orient == "lr":
                    hx0, hy0, hx1, hy1 = px + pw // 2, py, px + pw, py + ph
                else:
                    hx0, hy0, hx1, hy1 = px, py + ph // 2, px + pw, py + ph
                hl = Style(bgcolor=theme_color(self, "accent"))
                for yy in range(max(0, hy0), min(hy1, H)):
                    for xx in range(max(0, hx0), min(hx1, W)):
                        c, st = cells[yy][xx]
                        cells[yy][xx] = (c, st + hl)
        # 레터박스 여백 띠를 무광(matte) 배경으로 채운다(원격 뷰가 내 화면보다
        # 클 때만 lb_* 설정됨). 라이브 영역(0..lb_w × 0..lb_h)의 패널·테두리·내용은
        # 그대로 두고 그 바깥 L자(하단 띠 + 우측 띠)만 칠해, 비는 칸이 터미널 기본
        # 배경으로 남아 "깨진 렌더"처럼 보이던 것을 의도된 레터박스로 바꾼다. 테마
        # panel 색(textual-dark #242F38)이라 기본 배경과 한 톤 구분된다. 팝업 dim
        # 직전에 칠해, 모달이 뜨면 여백 띠도 함께 어두워진다(배경 일관).
        if lb_w or lb_h:
            matte = Style(bgcolor=theme_color(self, "panel"))
            for yy in range(H):
                row = cells[yy]
                x_from = 0 if yy >= lb_h else lb_w   # 하단 띠=전폭, 그 위=우측 띠만
                for xx in range(x_from, W):
                    row[xx] = (" ", matte)
        # 라이브 PTY display-popup(#10-1): 트리 밖 떠 있는 PTY 패널 1개를 테두리 박스와
        # 함께 **최상위 콘텐츠**로 그린다(트리·Claude 장식·tint 위). geometry 는 서버
        # _popup_layout(x/y/w/h + 내용 rect cx/cy/cw/ch/title), 셀은 pane_content
        # (서버가 트리 밖 팝업 패널도 별도 스트리밍). 팝업은 항상 포커스라 커서를
        # 반전으로 그리고 하드웨어 커서도 팝업으로 옮긴다(아래 IME 동기화가 사용).
        # Textual 모달(screen_stack>1)이 위에 뜨면 이 아래 backdrop-dim 이 팝업까지
        # 함께 어둡게 해 레이어가 정합.
        pu_layout = self.layout.get("popup")
        if pu_layout:
            px, py = pu_layout["x"], pu_layout["y"]
            pw, ph = pu_layout["w"], pu_layout["h"]
            pcx, pcy = pu_layout["cx"], pu_layout["cy"]
            pcw, pch = pu_layout["cw"], pu_layout["ch"]
            box_st = Style(color=theme_color(self, "primary"), bold=True)
            # ① 박스 내부를 불투명 공백으로 덮어 뒤 화면을 가린다. 범위는 **먼저 화면
            #    안으로 자른다** — 기하는 `_sane_layout` 이 상한을 걸지만, 화면 밖 칸을
            #    하나씩 `continue` 로 건너는 루프는 그 상한만큼 헛돈다(검수 pytmux-34 #2).
            for gy in range(max(0, py), min(py + ph, H)):
                for gx in range(max(0, px), min(px + pw, W)):
                    cells[gy][gx] = (" ", DEFAULT_STYLE)
            # ② 테두리 박스.
            x2, y2 = px + pw - 1, py + ph - 1
            for gx in range(max(px + 1, 0), min(x2, W)):
                clientrender.put_cell(cells, gx, py, "─", box_st, W, H)
                clientrender.put_cell(cells, gx, y2, "─", box_st, W, H)
            for gy in range(max(py + 1, 0), min(y2, H)):
                clientrender.put_cell(cells, px, gy, "│", box_st, W, H)
                clientrender.put_cell(cells, x2, gy, "│", box_st, W, H)
            clientrender.put_cell(cells, px, py, "┌", box_st, W, H)
            clientrender.put_cell(cells, x2, py, "┐", box_st, W, H)
            clientrender.put_cell(cells, px, y2, "└", box_st, W, H)
            clientrender.put_cell(cells, x2, y2, "┘", box_st, W, H)
            # ③ 제목(상단 테두리 중앙, 모서리 침범 방지).
            ptitle = (pu_layout.get("title") or "").strip()
            if ptitle and pw >= 4:
                label = f" {ptitle} "[: pw - 2]
                start = px + max(1, (pw - len(label)) // 2)
                for i, chc in enumerate(label):
                    gx = start + i
                    if px < gx < x2 and 0 <= py < H:
                        cells[py][gx] = (chc, box_st)
            # ④ 내용(팝업 PTY 셀)을 (cx,cy)에 blit — 일반 패널 blit 과 동일 규칙
            #    (와이드 문자 연속셀 "" 보존, 내용 rect cw/ch 로 클립).
            content = self.pane_content.get(pu_layout["id"])
            if content:
                rows, cursor = content
                for ry, row in enumerate(rows):
                    if ry >= pch:
                        break
                    gy = pcy + ry
                    if not (0 <= gy < H):
                        continue
                    gx = pcx
                    for text, style_d in row:
                        s = make_style(style_d)
                        for chh in text:
                            if gx - pcx >= pcw:
                                break
                            # 폭 0 은 칸을 안 먹고 **앞 칸의 글자에 얹힌다**
                            # (pytmux-407 · 위 본문 루프와 같은 규칙 — 까닭도 거기 있다).
                            wch = _char_advance(chh)
                            # 얹히는 글자는 칸을 안 쓴다(pytmux-407 ⓐ · 위 본문 루프와
                            # 같은 규칙 — 까닭도 거기 있다).
                            at = gx - 1
                            if 0 <= gy < H and 0 <= at < W and \
                                    cells[gy][at][0] == "" and at > 0:
                                at -= 1
                            prev = cells[gy][at][0] \
                                if (0 <= gy < H and 0 <= at < W) else ""
                            if prev and _attaches(prev, chh):
                                # VS16 넓힘(pytmux-556) — 위 본문 루프와 같은 규칙.
                                if _widens(prev, chh):
                                    if at + 1 == gx and gx < W and gx - pcx < pcw:
                                        pst = cells[gy][at][1]
                                        cells[gy][at] = (prev + chh, pst)
                                        cells[gy][gx] = ("", pst)
                                        gx += 1
                                    continue
                                cells[gy][at] = (prev + chh, cells[gy][at][1])
                                continue
                            if wch == 0:
                                continue
                            if 0 <= gx < W:
                                cells[gy][gx] = (chh, s)
                            if wch == 2 and 0 <= gx + 1 < W and \
                                    (gx + 1 - pcx) < pcw:
                                cells[gy][gx + 1] = ("", s)
                            gx += wch
                # 그림 칸(pytmux-892) — 팝업 PTY 의 그림은 팝업 내용 사각형으로 자른다.
                if _gfx is not None:
                    _gfx.paint_pane(cells, pu_layout["id"], (pcx, pcy, pcw, pch),
                                    self.pane_top.get(pu_layout["id"]) or 0, W, H)
                # ⑤ 커서(팝업은 항상 포커스): 반전 + 하드웨어 커서 이동.
                if cursor:
                    ccx, ccy = cursor
                    gx, gy = pcx + ccx, pcy + ccy
                    if 0 <= gx < W and 0 <= gy < H:
                        chh, s = cells[gy][gx]
                        cells[gy][gx] = (chh, _with_reverse(s))
                        self._active_cursor_xy = (gx, gy)
        # 팝업(모달)이 떠 있으면 뒤 본문을 어둡게 칠하고, 스타일을 무시하고 컬러로
        # 그려지는 이모지는 placeholder(·)로 치환한다(#25). 팝업을 닫으면 다음
        # _composite 가 원본에서 다시 그려 자연히 복원된다(별도 저장 불필요).
        # 단, 최상위 모달이 `_no_backdrop_dim`(예: 컴포즈 작성창)이면 뒤 패널을
        # 어둡게 하지 않는다 — 사용자가 이전 출력을 보면서 입력해야 하기 때문.
        _top = self.screen_stack[-1] if len(self.screen_stack) > 1 else None
        if _top is not None and not getattr(_top, "_no_backdrop_dim", False):
            for yy in range(H):
                if yy in self._undim_rows:   # 클릭 원천 줄은 밝게 유지(#29)
                    continue
                row = cells[yy]
                for xx in range(W):
                    ch, st = row[xx]
                    if ch and _is_emoji(ch):
                        ch = "·"
                    row[xx] = (ch, _darken_style(st))
        # IME preedit 동기화(docs/internal/IME_PREEDIT_CURSOR_SCENARIO.md): 하드웨어(터미널)
        # 커서를 활성 패널 커서 셀로 옮긴다. 호스트 터미널은 IME 조합 문자열
        # (preedit)을 하드웨어 커서 자리에 덧그리므로, 안 옮기면 stale 커서 자리
        # (흔히 패널 테두리 행)에 조합 글자가 박제돼 잔상으로 보인다. Textual 의
        # Input/TextArea 가 app.cursor_position = cursor_screen_offset 로 하는 것과
        # 동일 패턴 — Textual 은 매 프레임 끝에 move_to(cursor_position) 를 출력한다
        # (textual.app._display). 모달(Input/TextArea)이 떠 있으면(screen_stack>1)
        # 그 위젯이 cursor_position 을 소유하므로 덮어쓰지 않는다(경합 방지).
        if len(self.screen_stack) == 1 and self._active_cursor_xy is not None:
            # 커서 칸은 패널 뷰 기준이다. 위에 탭바가 있으면 그 높이를 더한다(pytmux-734).
            self.cursor_position = (self.view.region.offset
                                    + Offset(*self._active_cursor_xy))
        # pytmux-734: Windows+ssh(ConPTY) 는 숨긴 커서의 이동을 버린다 — 커서 자리가 있을
        # 때(패널 커서가 보이거나 모달 입력창이 떠 있을 때)는 하드웨어 커서를 보이게 둔다.
        if getattr(self, "_alt_passthru", False):
            self._sync_hw_cursor(len(self.screen_stack) > 1
                                 or self._active_cursor_xy is not None)
        # 그림 칸 마무리(pytmux-892): 뒤 층이 스타일을 바꾼 플레이스홀더(딤·반전·어둡게 — 전경색 =
        # 그림 id 가 바뀌었다)와 우리가 안 놓은 플레이스홀더를 공백으로. 그대로 내면 호스트가 엉뚱한
        # 그림 id 로 읽는다.
        if _gfx is not None:
            _gfx.finish_frame(cells)
        self.view.set_frame(cells)

    def push_screen(self, *args, **kwargs):
        # 팝업이 열리면 곧장 뒤 본문을 어둡게(#25). §10-A #4: 예전엔 call_after_refresh
        # 로만 재합성을 예약해, idle 상태에선 dim 이 다음 refresh(최악엔 1초 clock
        # tick)까지 늦게 적용돼 "팝업 디밍이 ~1초 걸린다"는 보고가 있었다. 이제
        # **같은 턴에 _composite() 를 즉시 호출**해 dim 을 바로 적용하고(set_frame 이
        # view.refresh() 호출 → 다음 프레임에 표시), 마운트 후 레이아웃 안정화를 위해
        # call_after_refresh 도 한 번 더 둔다(둘 다 캐시된 _darken_style 로 경량).
        r = super().push_screen(*args, **kwargs)
        clientfeatures.autoswitch_reset(self)      # 판이 열리면 낱말 버퍼를 비운다(pytmux-868)
        if getattr(self, "view", None) is not None:
            self._composite()
            self.call_after_refresh(self._composite)
            # 상태표시줄·탭바는 _composite 그리드 밖의 별도 위젯이라 backdrop 딤 중 자기
            # 이모지(⚠·탭명)를 placeholder 로 바꾼다(#25). 모달이 떠도 캐시 strip 을
            # 재사용하지 않게 명시 refresh — 안 하면 이모지가 딤 안 된 채 남는다.
            for _w in (getattr(self, "status", None), getattr(self, "tabbar", None)):
                if _w is not None:
                    _w.refresh()
        return r

    def pop_screen(self, *args, **kwargs):
        # 팝업을 닫으면 어둡게/치환을 풀고 원본으로 재합성(#25) — 즉시 + 마운트 후.
        # stale/중복 dismiss 가드: 기본 화면만 남았는데 또 pop 하면 Textual 이
        # ScreenStackError 로 클라 전체를 크래시시킨다. 예: 팝업(InfoScreen/Plugin/
        # 토큰)이 이미 닫힌 뒤에도 큐에 남아 있던 백드롭/우클릭 Click 이 그 화면의
        # on_click 을 늦게 발화 → dismiss(None) → pop. 모달 팝업이 공유하는 단일
        # 길목이라 여기서 한 번만 no-op 으로 막는다(restart-check 우클릭 크래시 재현).
        # ★반환값은 None 이 아니라 빈 AwaitComplete: Screen.dismiss 가 pop_screen()
        # 반환값에 set_pre_await_callback 을 곧장 호출하므로 None 을 주면 그 자리에서
        # AttributeError 로 다시 크래시한다(즉, 막으려던 stale-dismiss 경로). 빈
        # AwaitComplete 는 즉시 완료되는 awaitable 이라 안전한 no-op 이다.
        if len(self.screen_stack) <= 1:
            return AwaitComplete()
        r = super().pop_screen(*args, **kwargs)
        if getattr(self, "view", None) is not None:
            self._composite()
            self.call_after_refresh(self._composite)
            # 팝업이 닫히면 상태표시줄·탭바도 원본 이모지로 되돌리도록 재렌더(#25, push 대칭).
            for _w in (getattr(self, "status", None), getattr(self, "tabbar", None)):
                if _w is not None:
                    _w.refresh()
        return r

    def _draw_tab_close(self, cells, W, H):
        """현재 탭(윈도우) 닫기 [x] 버튼을 **활성 패널의 상단 테두리 행** 우측
        (모서리 바로 안쪽)에 그린다(2026-06-13 요청 — 콘텐츠 첫 행에서 한 칸 위로:
        콘텐츠를 안 가리고 IME 배지([한]/[EN], 첫 행 우상단)와도 안 겹친다).
        테두리가 없으면(단일 패널 single-border off 등) 종전대로 콘텐츠 첫 행.
        활성 패널의 실제 box/x/y/w/h 를 써서 분할(split) 상태에서도 그 패널에
        붙는다. 클릭 우선순위: on_mouse_down 이 [x] 존을 헤더 드래그(pick-up)보다
        먼저 검사하므로 테두리 행에 있어도 클릭이 드래그로 새지 않는다."""
        self._tab_close_zone = None
        active = self.layout.get("active")
        ap = next((p for p in self.layout.get("panes", [])
                   if p["id"] == active), None)
        if ap is None:
            return
        px, py, pw, ph = ap["x"], ap["y"], ap["w"], ap["h"]
        if pw < 4 or ph < 1:
            return
        # ESC 모드에서 닫기 [x] 가 포커스되면 강조색(accent)으로(#31 방향키 동선).
        if self._close_focus:
            st = Style(color="black", bgcolor=theme_color(self, "accent"),
                       bold=True)
        else:
            st = Style(color="white", bgcolor=theme_color(self, "error"),
                       bold=True)
        bbox = ap.get("box")    # 테두리 박스(있으면 상단 테두리 행이 한 칸 위)
        by = bbox[1] if bbox else (py - 1 if py >= 1 else py)
        bx0 = px + pw - 3       # 콘텐츠 우측 끝 3칸("[x]") — 우측 테두리 안쪽
        if not (0 <= by < H):
            return
        for j, chh in enumerate("[x]"):
            gx = bx0 + j
            if 0 <= gx < W:
                cells[by][gx] = (chh, st)
        self._tab_close_zone = (bx0, bx0 + 3, by)

    # ---- 송신 헬퍼 ----
