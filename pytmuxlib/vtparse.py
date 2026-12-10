"""증분 VT 토크나이저 — 라이브 feed 경로의 유일한 VT 파서(M4b: pyte 완전 은퇴).

docs/internal/VT_PARSER_TRADEOFF_2026-06-15.md §6 옵션 B("토크나이저만 자작") 에서 출발해,
2026-07-18 M4b 에서 화면 모델(nativescreen)까지 자작으로 전환하며 pyte 를 걷어냈다.
바이트를 소비해 **화면 메서드(nativescreen.NativeScreen 등)로 직접 디스패치**하는 자체
상태 기계다. dispatch 매핑(final byte → 메서드명)은 자작 인라인 테이블(vtconst.BASIC/
ESCAPE/SHARP/CSI_TABLE — 구 pyte.Stream 테이블과 바이트 동일)을 쓴다.

이 한 모듈이 model.py 의 feed-전 우회 4종을 상태기계 안에서 1급으로 흡수함을 보인다:

  ① 콜론식 SGR(`4:0`·`38:2::r:g:b`·`58:…`)  ← _sanitize_sgr
     pyte 0.8.2 CSI 파서는 콜론에서 시퀀스를 중단(streams.py else 분기 → break)해
     밑줄이 안 꺼지고 "0m" 잔해가 샌다. 여기선 `m` 종결 시 콜론 서브파라미터를
     파서가 직접 해석해 select_graphic_rendition 정수 인자로 변환한다.
  ② private 마커 SGR `CSI >…m`(XTMODKEYS)  ← _PRIVATE_SGR_RE
     pyte 는 `>` 를 무시(streams.py `SP_OR_GT: pass`)해 `CSI 4;…m`(=밑줄 ON)으로
     오인한다. 여기선 마커가 <>= 이고 종결이 `m` 이면 통째로 버린다.
  ③ kitty 키보드 `CSI >…u`/`CSI ?…u`  ← _KITTY_KBD_RE
     pyte 는 `u` 종결 private CSI 를 처리 못 해 끝의 `u` 가 글자로 샌다. 여기선
     마커가 <>=? 이고 종결이 `u` 이면 버린다.
  ④ feed 경계로 잘린 미완성 CSI  ← _CSI_PARTIAL_RE/_altcarry
     상태가 인스턴스에 남는 진짜 증분 파서라, 청크 중간에 끊겨도 다음 feed 에서
     이어 파싱한다. 정규식 꼬리 매칭/바이트 이월이 불필요하다.

추가로 alt-screen 전환(`CSI ?1049/1047/47 h|l`)은 ``alt_hook(enter: bool)`` 콜백으로
내보내, 호출부(Pane 류)가 메인/대체 Screen 객체를 스왑하게 한다(model._ALT_RE 라우팅
대체). DCS(`ESC P … ST`)는 pyte 가 본문을 출력으로 흘리는 것과 달리 **소비(드롭)**한다. 예외: ``dcs_hook`` 이 꽂혀 있으면 sixel(DCS ``q``)
본문만 그 훅의 sink 로 흘린다(pytmux-793 S4 — 화면에는 여전히 아무것도 안 찍힌다).
tmux 통과 봉투(``ESC P tmux; … ST``)는 알맹이가 그림 시퀀스(APC ``G``·DCS ``q``)일 때만 벗겨
이 파서에 다시 먹인다(``_PT_INTRO`` 주석 · pytmux-793 후속).

PoC 범위 주의: 마우스 트래킹/bracketed-paste 추적은 model 에서 feed 와 별개로 raw
데이터를 보므로 여기 대상이 아니다. **2026-06-16 이후 이 토크나이저가 라이브 feed
경로의 기본**이다(Pane.feed→_feed_native, vt_parser 기본 native — 종전 docstring 의
'배선하지 않는다'는 stale 였음, 1-7 정정). tests/test_vtparse.py 가 차분/등가를
가드하고, test_vt_parser_equivalence.py 의 골든해시가 렌더 회귀를 상시 가드한다."""
from __future__ import annotations

import codecs
import re

from . import vtconst as ctrl   # 인라인 VT 상수(구 pyte.control/streams 테이블 대체)

# 정적 dispatch 테이블(구 pyte.Stream.{basic,escape,sharp,csi} → vtconst 로 인라인).
# final byte(또는 ESC 다음 글자) → Screen 메서드명.
_BASIC = ctrl.BASIC         # C0 컨트롤(BEL/BS/HT/LF/CR/…)
_ESCAPE = ctrl.ESCAPE       # non-CSI ESC(RIS/IND/DECSC/…)
_SHARP = ctrl.SHARP         # ESC # n (DECALN)
_CSI = ctrl.CSI_TABLE       # CSI … final → 메서드명

# 표준 CSI 테이블엔 SU(`CSI Ps S`)·SD(`CSI Ps T`)가 없다(구 pyte.Screen 미구현 관례).
# 스크롤 영역(DECSTBM)을 SU/SD 로 직접 스크롤하는 앱(Claude Code·less·일부 TUI)에서 그
# 시퀀스가 조용히 드롭되면, 앱이 "스크롤됐다"고 가정하고 그린 다음 줄이 안 밀린 옛 줄에
# 겹쳐 격자가 발산한다(제보: pytmux 안 Claude 글자 겹침; tmux 는 SU/SD 구현해 정상).
# nativescreen 이 scroll_up/scroll_down 을 구현하고, set_screen 이 화면이 그 메서드를
# 가질 때만 self._csi 에 S/T 를 바인딩한다(공용 테이블은 안 건드림). final byte.
_SU_SD = {"S": "scroll_up", "T": "scroll_down"}

# ── OSC 8 하이퍼링크(pytmux-783) ────────────────────────────────────────────────
# 형식: `OSC 8 ; <params> ; <URI> ST` — params 는 `k=v` 를 `:` 로 이은 것(id= 만 정의돼
# 있다). URI 가 비면 링크 **끝**이다. 명세 = egmontkob/eb114294efbcd5adb1944c9f3cb5feda.
#
# 여기서 거르는 것은 «모양»뿐이다 — 길이 상한 · 제어 문자 · 스킴 유무. **어느 스킴을 여나**는
# 서버가 좁히지 않는다: 여는 자리가 클라이고, 허용 목록(pytmux-22 `http`/`https`)은 거기 한
# 곳(`base::spans::is_openable` · `pytmuxlib/links.is_openable`)에 산다. 서버까지 목록을
# 들면 두 벌이 되고 갈린다.
# ⚠ id= 는 싣지 않는다 — 같은 URL 이면 같은 링크로 본다. 그래서 페더레이션에서 상류마다
#   제멋대로인 id 가 섞여도 **충돌할 키가 없다**(이슈 «못 잰 것» 의 답).
OSC8_URI_MAX = 2048
_OSC8_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*:")
_OSC8_BAD = re.compile(r"[\x00-\x20\x7f-\x9f]")


def osc8_uri(param: str):
    """OSC 8 본문(`8;` 뒤) → 걸 링크 주소. 링크를 끝내거나 못 거는 값이면 ``None``.

    못 거는 값도 **글은 그대로 그려진다** — 링크만 안 붙는다."""
    _params, sep, uri = param.partition(";")
    if not sep or not uri or len(uri) > OSC8_URI_MAX:
        return None
    if _OSC8_BAD.search(uri) or not _OSC8_SCHEME.match(uri):
        return None
    return uri


# alt-screen 전환 DECSET 모드(model._ALT_RE 와 동일 집합).
_ALT_MODES = frozenset((1049, 1047, 47))

# 종결 바이트 범위: VT "final byte" 는 0x40~0x7E.
_CSI_FINAL_LO, _CSI_FINAL_HI = 0x40, 0x7E

# GROUND 상태 plain-text 런 fast-path: ESC·C1·NUL·DEL·basic 컨트롤이 아닌 글자의
# 연속을 한 번에 잡아 draw 1회로 그린다. char-by-char Python 루프 오버헤드를 없앤다.
_SPECIAL = (set(_BASIC) | {ctrl.ESC, ctrl.CSI_C1, ctrl.OSC_C1, ctrl.NUL, ctrl.DEL})
_DCS_PARAMS = re.compile(r"[0-9;]*")   # DCS 머리의 매개변수 글자(sixel 판정 — pytmux-793 S4)
_TEXT_RUN = re.compile("[^" + "".join(map(re.escape, _SPECIAL)) + "]+")
# CSI 파라미터 글자(숫자 · `;` · `:`)의 연속 구간 — `_feed_str` 가 한 번에 담는다(pytmux-888).
# ⛔ `\d` 금지 — 유니코드 숫자(`²`·아라비아 숫자)까지 맞는다(`_on_csi` 의 isdigit 함정과 같다).
_CSI_PARAM_RUN = re.compile(r"[0-9;:]+")


def _sgr_params_from_raw(raw: str) -> list[int] | None:
    """`m`(SGR) 종결 CSI 의 원시 파라미터 문자열 → select_graphic_rendition 정수
    인자 목록. 콜론 서브파라미터를 직접 해석한다(model._sanitize_sgr 와 등가 결과).
    전부 버려졌으면 None(시퀀스 자체 생략 — `CSI m` 으로 두면 reset 오작동)."""
    out: list[int] = []
    for tok in raw.split(";"):
        if ":" not in tok:
            out.append(min(int(tok or 0), 9999))   # 평범한 파라미터
            continue
        sub = tok.split(":")
        head = sub[0]
        if head == "4":
            # 밑줄 스타일: 4:0 = 끄기(=24), 그 외(곱슬/이중 등) = 켜기(=4).
            val = sub[1] if len(sub) > 1 else ""
            if val in ("0", ""):
                out.append(24)
            elif val in ("1", "2", "3", "4", "5"):
                out.append(ctrl.UL_KIND_BASE + int(val))   # 종류 보존(pytmux-784)
            else:
                out.append(4)
        elif head in ("38", "48", "58"):
            kind = sub[1] if len(sub) > 1 else ""
            nums = [p for p in sub[2:] if p != ""]
            if kind == "5" and nums:
                out += [int(head), 5, min(int(nums[0]), 9999)]
            elif kind == "2" and len(nums) >= 3:
                # 38:2:<colorspace>:r:g:b — colorspace 가 비어도 마지막 3개가 r,g,b.
                out += [int(head), 2] + [min(int(n), 9999) for n in nums[-3:]]
            # 형식 불명 → 버림(잔해 방지).
    return out or None


def _csi_int_params(raw: str) -> list[int]:
    """SGR 이 아닌 CSI 의 원시 파라미터 → 정수 인자(빈값=0 · 상한 9999).

    콜론 부파라미터(`1:2`)는 **머리값만** 쓰고 나머지를 버린다(pytmux-909) — xterm 처럼
    SGR(38/48/58·4:x) 밖에서는 부파라미터에 뜻이 없다. 종전에는 `int("1:2")` 가 ValueError 를
    내 `Pane.feed` 밖으로 나갔고, 그 feed 의 남은 바이트가 화면에 안 찍혔다(`printf '\\e[1:2H'`).
    ``raw`` 는 `[0-9;:]` 만 담기므로(`_on_csi`·`_CSI_PARAM_RUN`) 콜론만 걷으면 `int` 는 못 넘어진다.
    콜론 없는 평시 길은 종전 식 그대로다(검사 한 번 더)."""
    if ":" in raw:
        return [min(int(p.partition(":")[0] or 0), 9999) for p in raw.split(";")]
    return [min(int(p or 0), 9999) for p in raw.split(";")]


#: SGR 원시 파라미터 → 해석 결과 메모(pytmux-888). ``_sgr_params_from_raw`` 는 ``raw`` 만의
#: 순수 함수라 키는 ``raw`` 하나로 충분하다. 값은 튜플(공유해도 안 변한다) 또는 None.
#: 긴 원시 문자열은 담지 않는다(되풀이되지 않고 메모리만 먹는다). 상한을 넘으면 비운다.
_SGR_PARAMS_CACHE: dict = {}
_SGR_PARAMS_CACHE_MAX = 2048
_SGR_PARAMS_RAW_MAX = 64


def _sgr_params_cached(raw: str):
    """``_sgr_params_from_raw`` 의 메모판 — 결과를 튜플(또는 None)로 준다."""
    try:
        return _SGR_PARAMS_CACHE[raw]
    except KeyError:
        pass
    params = _sgr_params_from_raw(raw)
    if params is not None:
        params = tuple(params)
    if len(raw) <= _SGR_PARAMS_RAW_MAX:
        if len(_SGR_PARAMS_CACHE) >= _SGR_PARAMS_CACHE_MAX:
            _SGR_PARAMS_CACHE.clear()
        _SGR_PARAMS_CACHE[raw] = params
    return params


class VTTokenizer:
    """증분 VT 파서. ``feed(bytes)`` 를 여러 번 호출해도 시퀀스가 경계로 잘리지 않게
    상태를 인스턴스에 보존한다. ``screen`` 은 nativescreen.NativeScreen(또는 호환) 인스턴스.

    :param alt_hook: ``?1049/1047/47 h|l`` 감지 시 ``alt_hook(enter: bool)`` 호출.
                     None 이면 해당 전환을 무시한다(테스트 단순화).
    :param osc_hook: 타이틀/아이콘(0/1/2) **밖의** OSC 를 만나면
                     ``osc_hook(code: str, param: str)`` 호출. 셸 통합(OSC 133 시맨틱
                     프롬프트, OSC 7 cwd)을 코어 밖에서 처리하기 위한 확장점이다 —
                     여기서 해석하지 않는 이유는 그 기능이 플러그인이기 때문이다
                     (delete-to-disable). None 이면 종전대로 무시한다.
    """

    # 파서 상태
    _GROUND, _ESC, _CSI, _OSC, _STRING, _CHARSET, _SHARP = range(7)

    # OSC 본문 상한(타이틀/아이콘명). 정상 사용은 수백 B 라 자르지 않으면서, 악의적
    # 멀티 MB OSC 의 자원 폭주를 막는 캡(보안 N1/N2).
    _OSC_MAX = 4096

    # OSC 52(클립보드)만의 상한. 본문이 **선택한 글 전체를 base64 로 실어** 오므로
    # 4096 은 정상 사용을 자른다 — 3KB 쯤 되는 붙여넣기가 조용히 반토막 난다(pytmux-420
    # ①). 그렇다고 상한을 없애면 N1 이 그대로 돌아오므로, **이 코드에만** 더 큰 캡을
    # 준다. 128KiB = base64 기준 원문 약 96KB — 사람이 한 번에 고르는 글의 상한을
    # 넉넉히 덮으면서 멀티 MB 폭주는 여전히 막는다.
    # ⚠ 잘린 base64 는 **디코드가 실패하는 쓰레기**이지 반쪽 글이 아니다. 그래서 소비부
    # (`model._on_clipboard`)는 「잘렸으면 안 쓴다」로 군다 — 조용히 틀린 클립보드는
    # 못 쓰는 것보다 나쁘다.
    _OSC52_MAX = 128 * 1024

    # CSI 파라미터 원시문자열 상한. **N1(OSC)의 살아남은 형제**(보안검수 2026-07-17 F2):
    # `_OSC_MAX` 는 OSC 만 캡했고 `_raw` 엔 상한이 없어, 미종결 `ESC[` + 숫자 스트림이
    # ① `self._raw += ch` 의 O(n²) 재할당으로 CPU 를 태우고(400k자=1.15s, 10MB=수 분)
    # ② 종결자가 없어도 feed 를 넘어 본문이 영구 잔류해 메모리 DoS 가 됐다.
    # 정상 CSI 는 SGR 체인을 포함해도 수백 B 이므로 4096 이면 자르지 않는다.
    _RAW_MAX = 4096

    def __init__(self, screen, alt_hook=None, osc_hook=None, kbd_hook=None,
                 apc_hook=None, winop_hook=None, dcs_hook=None):
        self.alt_hook = alt_hook
        # sixel(pytmux-793 S4): ``dcs_hook(params) -> sink | None`` — DCS 머리가 ``[0-9;]* q``
        # (중간 글자 없음 — ``$q`` DECRQSS·``tmux;`` 통과는 아니다)일 때만 부른다. 돌려준 sink 의
        # ``feed(str)`` 가 본문 조각을 **흘러오는 대로** 받고 ST 에서 ``finish()`` 가 불린다 — 본문을
        # 여기 모으지 않는다(sixel 은 MB 단위라 상한·디코드를 sink 가 쥔다). 훅이 없거나 None 을
        # 돌려주면 종전처럼 드롭.
        self.dcs_hook = dcs_hook
        # XTWINOPS 질의(pytmux-793 S2): ``winop_hook(params)`` — 사적 마커 없는 ``CSI … t``.
        # 앱이 셀/글자 영역 픽셀 크기를 묻는다(``CSI 14 t``·``CSI 16 t``). 답은 셀 크기를 아는
        # 호출부(Pane)가 만든다. 훅이 없으면 종전처럼 무시한다(pyte 표에 ``t`` 가 없다).
        self.winop_hook = winop_hook
        # kitty 그래픽(pytmux-793 S1): ``apc_hook(body, cut)`` — APC 본문이 ``G`` 로 시작하면
        # 그 뒤를 넘긴다(``cut`` = 상한 `_APC_MAX` 에서 잘렸다). 훅이 없으면 종전처럼 드롭.
        self.apc_hook = apc_hook
        # kitty 키보드 프로토콜(pytmux-785 S1): ``kbd_hook(op, params)`` — op 는
        # "push"|"pop"|"set"|"query"|"ris" — 그리고 xterm modifyOtherKeys(pytmux-893)의
        # "modkeys"([Pp, Pv?])|"modkeys_query"([Pp]). 상태는 호출부(Pane)가 쥔다(메인/대체 화면
        # 스택이 화면 객체가 아니라 패널 소유라서). 훅이 없으면 종전처럼 통째로 버린다.
        self.kbd_hook = kbd_hook
        self.osc_hook = osc_hook
        self.use_utf8 = True
        self._dec = codecs.getincrementaldecoder("utf-8")("replace")
        self.set_screen(screen)
        self._reset_fsm()

    def set_screen(self, screen) -> None:
        """디스패치 대상 Screen 을 (재)지정하고 메서드 바인딩을 캐시한다. alt-screen
        스왑(Pane._enter_alt/_leave_alt)에서 호출 — **파서 FSM 상태는 보존**하므로
        시퀀스 사이(GROUND)에서만 호출해야 한다(alt 전환은 완결 CSI 직후라 안전).
        dispatch 캐시는 pyte create_dispatcher 와 동일 취지(매핑 재발명 없음)."""
        self.screen = screen
        self._draw = screen.draw
        self._basic = {c: getattr(screen, n) for c, n in _BASIC.items()}
        self._escape = {c: getattr(screen, n) for c, n in _ESCAPE.items()}
        self._sharp = {c: getattr(screen, n) for c, n in _SHARP.items()}
        self._csi = {c: getattr(screen, n) for c, n in _CSI.items()}
        # SU/SD 보강: 화면이 scroll_up/scroll_down 을 가질 때만 바인딩(우리 _BCEMixin
        # 화면은 가짐; 미구현 화면은 그대로 미수록 → 종전대로 무시).
        for final, name in _SU_SD.items():
            fn = getattr(screen, name, None)
            if fn is not None:
                self._csi[final] = fn

    def _reset_fsm(self) -> None:
        self.state = self._GROUND
        self._raw = ""          # CSI 파라미터 원시 문자열(숫자/;/:)
        self._priv = ""         # private/intermediate 마커(? > < = $ 등 첫 글자)
        self._osc = ""          # OSC 본문
        self._osc_esc = False   # OSC 안에서 ESC 를 만나 ST(ESC\) 대기 중
        self._osc_cut = False   # 이 OSC 본문이 상한에 걸려 잘렸다(52 판정에 쓴다)
        self._str_esc = False   # DCS/SOS/PM/APC 본문에서 ST 대기 중
        self._apc = None        # APC 본문 조각(모으는 중일 때만 list) — pytmux-793
        self._apc_size = 0
        self._apc_cut = False
        self._dcs_head = None   # DCS 머리(매개변수) 모으는 중일 때만 str — pytmux-793 S4
        self._dcs_sink = None   # DCS q 본문을 받는 sink(sixel 디코더)
        self._pt = None         # tmux 통과(`DCS tmux;`) 본문 조각(모으는 중일 때만 list)
        self._pt_size = 0
        self._pt_cut = False

    # ── 공개 API ────────────────────────────────────────────────────────────
    def feed(self, data: bytes) -> None:
        if self.use_utf8:
            text = self._dec.decode(data)
        else:
            text = "".join(map(chr, data))
        self._feed_str(text)

    # ── 내부 ────────────────────────────────────────────────────────────────
    def _feed_str(self, text: str) -> None:
        ESC = ctrl.ESC
        match_run = _TEXT_RUN.match
        length = len(text)
        i = 0
        while i < length:
            st = self.state
            if st == self._GROUND:
                # fast-path: plain-text 런을 한 번에 그린다(특수문자 전까지).
                m = match_run(text, i)
                if m is not None:
                    self._draw(m.group())
                    i = m.end()
                    if i >= length:
                        break
                ch = text[i]
                i += 1
                if ch == ESC:
                    self.state = self._ESC
                elif ch in self._basic:
                    if (ch == ctrl.SI or ch == ctrl.SO) and self.use_utf8:
                        continue   # UTF-8 모드에선 shift 무시(pyte 와 동일).
                    self._basic[ch]()
                elif ch == ctrl.CSI_C1:
                    self._enter_csi()
                elif ch == ctrl.OSC_C1:
                    self.state, self._osc, self._osc_esc = self._OSC, "", False
                    self._osc_cut = False
                # NUL/DEL 등 그 외 특수문자는 무시(pyte 와 동일).
                continue
            if st == self._OSC:
                # OSC 본문은 종결자까지 한 번에 흡수(글자단위 `self._osc += ch` 는
                # 인스턴스 속성이라 O(n²) — 멀티 MB OSC 로 서버 행/DoS, 보안 N1).
                i = self._consume_osc(text, i, length)
                continue
            if st == self._STRING:
                # DCS/SOS/PM/APC 본문 드롭도 종결자까지 한 번에 스캔(O(n)).
                i = self._consume_string(text, i, length)
                continue
            ch = text[i]
            i += 1
            if st == self._ESC:
                self._on_escape(ch)
            elif st == self._CSI:
                if "0" <= ch <= "9" or ch == ";" or ch == ":":
                    # 파라미터 글자는 연속 구간을 한 번에 담는다(pytmux-888) — 글자마다
                    # `_on_csi` 를 부르던 것과 결과가 같다: 상한(`_RAW_MAX`)도 같은 자리에서
                    # 자른다. 마커(<>=?)·중간 바이트·종결 바이트는 종전대로 `_on_csi` 가 본다.
                    m = _CSI_PARAM_RUN.match(text, i - 1)
                    i = m.end()
                    room = self._RAW_MAX - len(self._raw)
                    if room > 0:
                        run = m.group()
                        self._raw += run if len(run) <= room else run[:room]
                else:
                    self._on_csi(ch)
            elif st == self._CHARSET:
                self._on_charset(ch)
            elif st == self._SHARP:
                self._sharp.get(ch, self._noop)()
                self.state = self._GROUND

    def _noop(self, *a, **k) -> None:
        pass

    def _enter_csi(self) -> None:
        self.state, self._raw, self._priv = self._CSI, "", ""

    def _on_escape(self, ch: str) -> None:
        if ch == "[":
            self._enter_csi()
        elif ch == "]":
            self.state, self._osc, self._osc_esc = self._OSC, "", False
            self._osc_cut = False
        elif ch == "#":
            self.state = self._SHARP
        elif ch == "%":
            self.state, self._priv = self._CHARSET, "%"
        elif ch in "()":
            self.state, self._priv = self._CHARSET, ch
        elif ch in "PX^_":
            # DCS/SOS/PM/APC: 본문을 ST 까지 소비(드롭). pyte 는 본문을 출력으로
            # 흘리지만, 여기선 NEST DCS 누수 방지를 위해 삼킨다.
            self.state, self._str_esc = self._STRING, False
            # APC(`_`)만, 훅이 있을 때만 본문을 모은다(DCS/SOS/PM 은 종전대로 드롭).
            self._apc = [] if (ch == "_" and self.apc_hook is not None) else None
            self._apc_size, self._apc_cut = 0, False
            # DCS(`P`)는 dcs_hook/apc_hook 이 있을 때만 머리를 본다(sixel `q` 와 tmux 통과만).
            self._dcs_head = "" if (ch == "P" and (self.dcs_hook is not None
                                                   or self.apc_hook is not None)) else None
            self._dcs_sink = None
            self._pt = None
        else:
            if ch == "c" and self.kbd_hook is not None:
                self.kbd_hook("ris", [])   # RIS 는 키보드 모드 스택도 비운다
            self._escape.get(ch, self._noop)()
            self.state = self._GROUND

    def _on_charset(self, ch: str) -> None:
        # ESC % @ / % G : UTF-8 토글. ESC ( / ) C : G0/G1 지정(UTF-8 모드 noop).
        if self._priv == "%":
            if ch == "@":
                self.use_utf8 = False
                self._dec.reset()
            elif ch in "G8":
                self.use_utf8 = True
        # G0/G1 charset 지정은 UTF-8 모드에서 noop(pyte 와 동일).
        self.state = self._GROUND

    def _osc_append(self, s: str) -> None:
        # 본문 상한 초과분은 버린다. 타이틀/아이콘명은 현실적으로 수백 B 라 캡이 정상
        # 사용을 자르지 않으면서, 악의적 멀티 MB OSC 의 메모리/표시 자원 폭주(N1 의
        # 누적 비용·N2 의 거대 타이틀)를 막는다.
        #
        # 코드가 52(클립보드)면 캡이 다르다 — 그쪽은 본문이 **글 전체**라 4096 이 정상
        # 사용을 자른다. 코드는 본문 앞 세 글자로 안다. `self._osc` 가 비어 있고 첫
        # 조각이 통째로 오는 경우와, 두 조각으로 갈려 오는 경우(`"5"` + `"2;…"`)를 둘 다
        # 맞추려고 **이어붙인 앞 세 글자**를 본다(≤3자 슬라이스라 비용은 상수다).
        # ⛔ `(self._osc + s)[:3]` 로 쓰면 **본문 전체를 매 append 마다 복사**한다 —
        # 128KiB 를 조각으로 받는 동안 O(n²) 가 되어, 이 캡이 막으려던 바로 그 자원
        # 폭주를 캡 판정이 만든다. 이미 세 글자를 넘겼으면 앞머리는 확정이다.
        head = self._osc[:3] if len(self._osc) >= 3 else (self._osc + s)[:3]
        cap = self._OSC52_MAX if head == "52;" else self._OSC_MAX
        room = cap - len(self._osc)
        if room > 0:
            self._osc += s if len(s) <= room else s[:room]
            if len(s) > room:
                self._osc_cut = True
        elif s:
            self._osc_cut = True

    def _consume_osc(self, text: str, i: int, length: int) -> int:
        """OSC 본문을 종결자(BEL / C1 ST / ESC[\\])까지 한 번에 흡수하고 다음
        인덱스를 돌려준다. 종결자가 이 feed 에 없으면 본문을 (상한 내) 흡수하고
        ``length`` 를 반환해 다음 feed 로 상태를 이월한다(경계-안전)."""
        if self._osc_esc:
            # 직전 feed 끝이 ESC 라 ST(ESC\) 를 기다리던 상태.
            self._osc_esc = False
            ch = text[i]
            i += 1
            if ch == "\\":
                self._finish_osc()
                return i
            # ESC + 다른 글자 — 비정상이나 pyte 동작 따라 본문에 포함 후 계속.
            self._osc_append("\x1b" + ch)
            if i >= length:
                return i
        # 종결자 후보(BEL/C1 ST/ESC) 중 가장 이른 위치까지 본문을 한 번에 append.
        nxt = -1
        for term in (ctrl.BEL, ctrl.ST_C1, ctrl.ESC):
            p = text.find(term, i)
            if p != -1 and (nxt == -1 or p < nxt):
                nxt = p
        if nxt == -1:
            self._osc_append(text[i:length])
            return length
        self._osc_append(text[i:nxt])
        if text[nxt] == ctrl.ESC:
            self._osc_esc = True       # ST(ESC\) 를 다음 글자에서 확인.
        else:
            self._finish_osc()         # BEL / C1 ST 로 종결.
        return nxt + 1

    def _consume_string(self, text: str, i: int, length: int) -> int:
        """DCS/SOS/PM/APC 본문을 ST(ESC\\ / C1 ST)까지 한 번에 드롭하고 다음
        인덱스를 돌려준다. 본문은 버리므로 누적 없음(스캔만 O(n)).

        예외는 APC 하나 — ``apc_hook`` 이 있으면 본문을 **상한 `_APC_MAX` 까지** 조각 목록에
        모아 ST 에서 넘긴다(pytmux-793 · 조각 목록이라 O(n) 이고 `_osc_append` 와 같은 이유로
        이어붙이기를 피한다)."""
        if self._str_esc:
            self._str_esc = False
            ch = text[i]
            i += 1
            if ch == "\\":
                self._finish_string()
                return i
            # ESC + 다른 글자면 계속 소비.
            self._str_add("\x1b" + ch)
            if i >= length:
                return i
        pe = text.find(ctrl.ESC, i)
        ps = text.find(ctrl.ST_C1, i)
        if pe == -1 and ps == -1:
            self._str_add(text[i:length])
            return length              # 본문 전부 드롭, 다음 feed 로 이월.
        nxt = ps if pe == -1 else (pe if ps == -1 else min(pe, ps))
        self._str_add(text[i:nxt])
        if text[nxt] == ctrl.ST_C1:
            self._finish_string()
        else:
            self._str_esc = True       # ST(ESC\) 를 다음 글자에서 확인.
        return nxt + 1

    # APC 한 개 본문 상한 — kitty 는 청크를 4096 B 로 쪼개 보내라고 하지만 직접 큰 본문을
    # 보내는 앱도 있어 넉넉히 1MiB(= kittygfx.MAX_APC_BODY). 넘으면 잘렸다고 알린다.
    _APC_MAX = 1 << 20

    # DCS 머리(``P1;P2;P3``) 길이 상한 — sixel 매개변수는 몇 글자다. 넘으면 sixel 이 아니다.
    _DCS_HEAD_MAX = 32

    # ── tmux 통과(`ESC P tmux; <ESC 를 두 겹으로 쓴 본문> ESC \`) ── pytmux-793 후속
    # 그래픽 앱은 «tmux 안이다» 라고 믿으면(또는 `kitten icat --passthrough=tmux` 처럼 강제되면)
    # 그림 시퀀스를 이 봉투에 싸서 보낸다. tmux 라면 봉투를 벗겨 바깥 단말에 그대로 흘리지만
    # 우리는 그림을 **이해**하는 쪽이므로(설계 §3-2) 봉투를 벗겨 알맹이를 **이 파서에 다시 먹인다**.
    # ⛔ 알맹이는 그림 시퀀스만 받는다 — APC ``G``(kitty)와 DCS ``q``(sixel) 한 개 이상이 빈틈없이
    #    이어진 것. 글·CSI·OSC·다른 DCS 가 하나라도 섞이면 **통째로 버린다**(봉투는 바깥 단말에
    #    임의 바이트를 넣는 통로라 그것을 우리 격자에 흘릴 까닭이 없다).
    # ⛔ 중첩 통과(알맹이 안의 `DCS tmux;`)는 버린다 — 다시 벗길 깊이 상한 = 1(`_PT_ITEM` 이
    #    `tmux;` 를 안 받으므로 다시 먹인 알맹이가 봉투를 또 열 수 없다).
    # ⛔ 본문 상한 `_PT_MAX` — sixel 본문 상한(`sixelgfx.MAX_INPUT` 4Mi 글자)에 봉투 몫을 얹은 값.
    #    넘으면 반쪽 그림을 그리지 않고 통째로 버린다.
    # 알맹이의 마지막 ST 를 두 겹으로 안 쓴 앱(봉투 ST 가 알맹이 ST 를 겸한다)도 받는다.
    _PT_INTRO = "tmux;"
    _PT_MAX = (4 << 20) + 4096
    _PT_ITEM = re.compile(r"\x1b(?:_G|P[0-9;]*q)")

    def _str_add(self, s: str) -> None:
        """문자열 본문 조각 하나 — APC 면 모으고, DCS q 면 sink 로 흘리고, tmux 통과면 모으고,
        그 밖은 버린다."""
        if self._apc is not None:
            self._apc_add(s)
        elif self._dcs_sink is not None:
            if s:
                self._dcs_sink.feed(s)
        elif self._pt is not None:
            self._pt_add(s)
        elif self._dcs_head is not None:
            self._dcs_intro(s)

    def _pt_add(self, s: str) -> None:
        if self._pt_cut or not s:
            return
        if self._pt_size + len(s) > self._PT_MAX:
            self._pt_cut = True
            self._pt = []                       # 이미 모은 것도 놓는다(어차피 버린다)
            return
        self._pt.append(s)
        self._pt_size += len(s)

    def _dcs_intro(self, s: str) -> None:
        old = len(self._dcs_head)               # 앞 조각들이 모은 머리(전부 매개변수 글자)
        head = self._dcs_head + s[:self._DCS_HEAD_MAX + 1]
        intro = self._PT_INTRO
        if head[:1] == "t":
            if len(head) < len(intro) and intro.startswith(head):
                self._dcs_head = head           # 아직 `tmux;` 중(조각 경계)
                return
            self._dcs_head = None
            if head.startswith(intro):
                self._pt, self._pt_size, self._pt_cut = [], 0, False
                self._pt_add(s[len(intro) - old:])
            return
        m = _DCS_PARAMS.match(head)
        j = m.end()
        if j == len(head):                      # 아직 머리 중(조각 경계)
            self._dcs_head = head if j <= self._DCS_HEAD_MAX else None
            return
        self._dcs_head = None
        if head[j] != "q" or j > self._DCS_HEAD_MAX or self.dcs_hook is None:
            return                              # sixel 아님 — 종전대로 드롭
        params = [int(p) if p else 0 for p in head[:j].split(";")]
        sink = self.dcs_hook(params)
        if sink is None:
            return
        self._dcs_sink = sink
        rest = s[j - old + 1:]                  # `q` 다음부터가 sixel 데이터
        if rest:
            sink.feed(rest)

    def _apc_add(self, s: str) -> None:
        if self._apc is None or not s:
            return
        room = self._APC_MAX - self._apc_size
        if len(s) > room:
            s = s[:max(0, room)]
            self._apc_cut = True
        if s:
            self._apc.append(s)
            self._apc_size += len(s)

    def _finish_string(self) -> None:
        self.state = self._GROUND
        sink, self._dcs_sink, self._dcs_head = self._dcs_sink, None, None
        if sink is not None:
            sink.finish()
        pt, self._pt = self._pt, None
        if pt is not None:
            if not self._pt_cut:
                self._passthrough("".join(pt).replace("\x1b\x1b", "\x1b"))
            return
        parts, self._apc = self._apc, None
        if parts is None:
            return
        body = "".join(parts)
        if body.startswith("G"):
            self.apc_hook(body[1:], self._apc_cut)

    def _passthrough(self, inner: str) -> None:
        """tmux 통과 알맹이(ESC 를 한 겹으로 되돌린 것)를 그림 시퀀스로 잘라 이 파서에 다시
        먹인다(위 `_PT_INTRO` 주석). 하나라도 규칙 밖이면 아무것도 안 먹인다."""
        items = []
        i, n = 0, len(inner)
        while i < n:
            m = self._PT_ITEM.match(inner, i)
            if m is None:
                return
            end = inner.find("\x1b", m.end())
            if end == -1:                       # 마지막 ST 를 안 겹친 앱 — 봉투 ST 가 겸한다
                body, i = inner[m.end():], n
            elif inner.startswith("\x1b\\", end):
                body, i = inner[m.end():end], end + 2
            else:
                return                          # 본문 안에 다른 ESC — 그림 시퀀스가 아니다
            if ctrl.ST_C1 in body:
                return
            items.append(m.group() + body + "\x1b\\")
        if not items:
            return
        for item in items:              # 각 알맹이는 ST 로 끝나므로 GROUND 로 돌아온다
            self._feed_str(item)

    def _finish_osc(self) -> None:
        body = self._osc
        self.state = self._GROUND
        # 형식: "<code>;<param>". 코드 0/1 = icon name, 0/2 = title(pyte 와 동일).
        code, _, param = body.partition(";")
        if code == "52" and self._osc_cut:
            # 잘린 base64 는 **반쪽 글이 아니라 쓰레기**다 — 길이가 우연히 4의 배수면
            # 디코드까지 성공해 «다른 글»이 클립보드에 앉는다. 조용히 틀린 클립보드는
            # 못 쓰는 것보다 나쁘므로 여기서 버린다(pytmux-420 ①).
            return
        if code == "8":
            # OSC 8 하이퍼링크(pytmux-783) — 링크는 **펜**의 속성이다(SGR 처럼 다음에 찍는
            # 글자들에 붙는다). 잘린 본문은 주소가 반쪽이라 링크를 **닫는다**(이어 그리면
            # 앞 링크가 엉뚱한 글자까지 번진다).
            set_link = getattr(self.screen, "set_link", None)
            if set_link is not None:
                set_link(None if self._osc_cut else osc8_uri(param))
            return
        if code in ("0", "1"):
            self.screen.set_icon_name(param)
        if code in ("0", "2"):
            self.screen.set_title(param)
        elif code != "1" and self.osc_hook is not None:
            # 타이틀/아이콘이 아닌 OSC 는 훅으로 넘긴다(셸 통합 등). 훅이 없으면
            # 종전대로 조용히 버린다 — 모르는 OSC 로 연결을 끊지 않는다.
            self.osc_hook(code, param)

    def _on_csi(self, ch: str) -> None:
        o = ord(ch)
        if _CSI_FINAL_LO <= o <= _CSI_FINAL_HI and ch not in ("<", "=", ">", "?"):
            # 종결 바이트 도달. (마커 <>=? 는 파라미터부 시작에서만 의미 — 위 제외.)
            # ★ GROUND 복귀를 dispatch **앞**에 둔다(pytmux-34 서버 검수 #1): 핸들러가
            #   예외를 내도 FSM 이 CSI 에 갇혀 그 패널 출력이 영구히 멎지 않게.
            self.state = self._GROUND
            self._dispatch_csi(ch)
            return
        if ch in "<>=?" and not self._raw:
            # 파라미터부 맨 앞 private/secondary 마커.
            self._priv = ch
        elif ch in "$ !\"'":
            # intermediate 바이트(DECRQM 등) — private 마커로 기록(드물어 보존만).
            self._priv = self._priv or ch
        elif "0" <= ch <= "9" or ch in ";:":
            # ⛔ `ch.isdigit()` 금지 — `²`·`³` 같은 위첨자도 True 인데 `int('²')` 는
            #   ValueError 다(pytmux-34 #1 · `printf '\e[²m'` 한 줄로 패널이 멎었다).
            # 상한 초과분은 버린다(F2). 자르는 편이 안전한 저하다 — 정상 CSI 는 이
            # 한계 근처도 안 가고, 넘겼다는 건 이미 파라미터가 핸들러 arity 를 한참
            # 넘겨 어차피 _call_csi 에서 잘릴 입력이라는 뜻이다.
            if len(self._raw) < self._RAW_MAX:
                self._raw += ch
        # 그 외(제어문자 등)는 무시 — 관용적으로 흘려보낸다.

    def _dispatch_csi(self, final: str) -> None:
        priv, raw = self._priv, self._raw

        # ②③ private 마커 + m/u 종결 → 드롭(XTMODKEYS·kitty 키보드). 마커는 단일
        # 문자이므로 튜플 멤버십으로 검사한다(빈 priv "" 는 부분문자열 매칭으로 항상
        # True 가 되는 함정 — 정상 SGR 이 통째로 드롭되는 버그 방지).
        if priv in ("<", ">", "=", "?") and final == "m":
            # xterm XTMODKEYS(pytmux-893): `CSI > Pp ; Pv m` 설정 · `CSI > Pp m` 초기값으로 ·
            # `CSI ? Pp m` 질의(XTQMODKEYS). ⛔ `?` 가 종전에는 이 튜플 밖이라 **SGR 로 떨어져**
            # `CSI ? 4 m`(vim 이 시작 때 묻는다)가 밑줄을 켰다. 상태는 호출부(Pane)가 쥔다 —
            # ``kbd_hook("modkeys", [Pp, Pv?])`` · ``kbd_hook("modkeys_query", [Pp])``. 모르는 op 를
            # 받은 훅은 버린다(종전 드롭과 같다).
            hook = self.kbd_hook
            if hook is not None and priv in (">", "?"):
                try:
                    args = [min(int(p or 0), 9999) for p in raw.split(";")] if raw else []
                except ValueError:
                    return   # 콜론 등 비정상 파라미터 — 통째로 버린다
                # ⛔ 질의는 `CSI ? Pp m` **한 모양뿐**이다(pytmux-893 3회차) — 인자가 둘 이상이면
                #   스펙 밖이라 답하지 않는다(아래 kitty `?u` 와 같은 엄격함).
                if args and (priv == ">" or len(args) == 1):
                    hook("modkeys" if priv == ">" else "modkeys_query", args)
            return
        if priv in ("<", ">", "=", "?") and final == "u":
            # kitty 키보드 프로토콜(https://sw.kovidgoyal.net/kitty/keyboard-protocol/):
            # `CSI > f u` push · `CSI < n u` pop · `CSI = f ; m u` set · `CSI ? u` query.
            hook = self.kbd_hook
            if hook is not None:
                try:
                    args = [min(int(p or 0), 9999) for p in raw.split(";")] if raw else []
                except ValueError:
                    return   # 콜론 등 비정상 파라미터 — 통째로 버린다(글자로 새지 않게)
                # ⛔ 질의는 **인자 없는** `CSI ? u` 뿐이다(pytmux-893 3회차). `CSI ? N u` 는 **답의
                #   모양**이다 — 종전에는 그것도 질의로 읽어 다시 답했다. 실측(Windows · 번들 호스트):
                #   앱이 묻고 안 읽은 채 끝나 답 `ESC[?0u` 가 cmd 줄에 박히면, cmd 가 오류문
                #   «'\x1b[?0u…' is not recognized» 에 원시 ESC 를 그대로 찍고 → 우리가 그것을 질의로
                #   읽어 또 답하고 → 다음 프롬프트에 또 박혔다(오류가 날 때마다 되풀이). 답 모양은 버린다.
                if priv == "?" and args:
                    return
                hook({">": "push", "<": "pop", "=": "set", "?": "query"}[priv], args)
            return

        # ① SGR(`m`): 콜론 서브파라미터를 직접 해석.
        if final == "m" and priv not in ("<", ">", "="):
            params = _sgr_params_cached(raw)
            if params is None:
                return   # 전부 버려짐 → 시퀀스 생략(reset 오작동 방지).
            self.screen.select_graphic_rendition(*params)
            return

        # 정수 파라미터 파싱(pyte 와 동일: 빈값=0, 상한 9999). 콜론 부파라미터는 SGR 밖에서는
        # 머리값만 쓴다(pytmux-909 · `_csi_int_params`).
        params = _csi_int_params(raw) if raw else [0]

        if final == "c" and priv in (">", "="):
            # DA2(`CSI > c`)·DA3(`CSI = c`)는 **DA1 이 아니다** — 종전에는 마커가 `?` 만 실려
            # DA1 핸들러로 떨어져 `ESC[?6c` 로 오답했다. 우리는 그 둘의 정체를 말하지 않는다
            # (답 없음 = 앱의 시한 폴백). 번들 OpenConsole 은 그 둘도 넘긴다(pytmux-919 실측).
            return
        if final == "t" and not priv:
            # XTWINOPS(pytmux-793 S2) — 창 조작은 안 하고 크기 질의만 훅이 답한다.
            if self.winop_hook is not None:
                self.winop_hook(params)
            return

        # alt-screen 전환: **단독** ?1049/1047/47 h|l → alt_hook 로 라우팅(Screen 엔
        # 안 먹임). model._ALT_RE 가 단독 모드만 매칭하므로 동일하게 단독일 때만 잡고,
        # 복합 모드(`?1049;25h` 등)는 일반 set_mode 로 pyte 에 넘긴다(실무상 단독만 옴).
        if (priv == "?" and final in "hl"
                and len(params) == 1 and params[0] in _ALT_MODES):
            if self.alt_hook is not None:
                self.alt_hook(final == "h")
            return

        fn = self._csi.get(final, self._noop)
        self._call_csi(fn, params, private=(priv == "?"))

    def _call_csi(self, fn, params, *, private: bool) -> None:
        """CSI 핸들러를 호출하되 **과다 파라미터로 죽지 않는다**(보안: 신뢰불가 패널
        출력의 DoS 차단 — docs/internal/SECURITY_REVIEW.md §9 R2).

        pyte 의 Screen 핸들러는 고정 인자수라(예: `cursor_position(line, column)`)
        `ESC[38;2;H` 처럼 종결자에 비해 파라미터가 많은 악의·고장 시퀀스는 `fn(*params)`
        에서 TypeError 를 던져 Pane.feed → 서버 feed 태스크를 크래시시키고 그 버스트의
        나머지 출력을 유실시킨다(위협모델 #4). 실단말처럼 **여분 파라미터를 뒤에서
        하나씩 떼어** arity 가 맞을 때까지 재시도하고, 끝내 안 맞으면 시퀀스를 생략한다.
        정상 시퀀스는 arity 가 맞아 첫 시도에 성공하므로 거동/성능 불변(pyte 동일).

        **한 번에 자른다**(보안검수 2026-07-17 F1): 종전엔 `p.pop()` 으로 하나씩 떼며
        재시도했는데, 재시도마다 N-튜플을 다시 쌓으므로 파라미터 N개에 O(N²) 였다 —
        R2(크래시) 를 고치며 DoS 를 들여온 셈이다(실측: 128KB 한 줄 = 4.76s 루프 정지,
        입력 2배마다 4배). pop 루프의 **수렴값은 결국 `params[:arity]`** 이므로, 핸들러
        arity 를 한 번 구해 곧장 슬라이스하면 결과는 완전히 같고 비용만 O(1) 이 된다.
        `*args` 핸들러(SGR 등)는 상한이 없으므로 자르지 않는다."""
        p = list(params)
        lim = self._arity(fn)
        if lim is not None and len(p) > lim:
            p = p[:lim]
        try:
            if private:
                fn(*p, private=True)
            else:
                fn(*p)
        except TypeError:
            # arity 를 못 읽었거나(내장/C 함수) 슬라이스로도 안 맞는 핸들러 → 생략.
            # 종전 pop 루프의 "끝내 안 맞으면 시퀀스 생략"과 동일한 귀결.
            pass

    # 핸들러별 최대 위치인자 수 캐시. None = 무제한(*args) 또는 조회 실패(그대로 호출).
    _ARITY_CACHE: dict = {}

    @classmethod
    def _arity(cls, fn):
        key = getattr(fn, "__func__", fn)
        try:
            return cls._ARITY_CACHE[key]
        except (KeyError, TypeError):       # TypeError = 해시 불가 → 캐시 우회
            pass
        lim = None
        try:
            import inspect
            n = 0
            for prm in inspect.signature(fn).parameters.values():
                if prm.kind is inspect.Parameter.VAR_POSITIONAL:
                    n = None                # *args → 무제한
                    break
                if prm.kind in (inspect.Parameter.POSITIONAL_ONLY,
                                inspect.Parameter.POSITIONAL_OR_KEYWORD):
                    n += 1
            lim = n
        except (TypeError, ValueError):     # 내장/C 함수 등 시그니처 조회 불가
            lim = None
        try:
            cls._ARITY_CACHE[key] = lim
        except TypeError:
            pass
        return lim
