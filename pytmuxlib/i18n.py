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

import json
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
    global _BY_KO
    for loc, items in catalog.items():
        if loc not in _CATALOG:
            _CATALOG[loc] = {}
        _CATALOG[loc].update(items)
    _BY_KO = None                   # 원문 색인(`from_ko`)은 카탈로그의 파생이다 — 다시 짓게 한다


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
      * `text` — 이 프로세스 로케일로 지은 글([`t`] 그대로). 재료를 모르는 구버전 클라와
        ko 클라가 그대로 쓴다.
      * `spec` — `{"fmt": <한국어 원문 포맷>, "args": {이름: 값}}`. 받는 쪽은 아래 [`say`]
        (정본 클라)와 Rust `proto::i18n_say`(GUI)다.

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


# ─────────────────────────────────────────────────────────────────────────────
# 받는 쪽 — **서버가 지은 글**을 이 클라의 로케일로 다시 짓는다(pytmux-1046 후속).
#
# `phrase` 는 보내는 쪽이고 이것이 그 짝이다. Rust 클라에는 처음부터 있었다
# (`base::i18n::t`/`tf` = 원문이 곧 키 · `proto::i18n_say` = 재료가 있으면 재료로). 정본
# 클라에는 없어서, 서버가 지은 스펙 판의 글(제목·머리줄·꼬리줄·줄의 칸·본문의 구분줄)이
# 영어 정본 클라에 **한국어 그대로** 떴다 — 서버는 `set_locale` 을 안 부르므로 늘 ko 다.
#
# 규칙은 Rust 받는 쪽과 같다(두 클라가 «같게 군다»):
#   * 재료(`{"fmt": 한국어 원문 포맷, "args": {…}}`)가 있으면 그 원문 포맷을 이 로케일의
#     포맷으로 바꾼 뒤 값을 끼운다.
#   * 재료가 없으면 글 자체를 원문 키로 찾는다(자리 없는 고정 글). 못 찾으면 그대로다 —
#     자료(이름·경로)는 표에 없으니 손대지 않는 셈이고, 모르는 글은 한국어로 degrade 한다.
#   * ★ 이 클라가 ko 면 **서버가 지은 글을 한 글자도 안 건드린다**(재료로 다시 짓지도 않는다).
#     서버도 ko 로 지었으니 같은 글이고, 그래야 ko 사용자의 화면이 종전과 바이트까지 같다.
# 어느 칸이 말이고 어느 칸이 자료인지는 이 함수가 모른다 — 부르는 쪽(`clientspec`)이 안다.
# ─────────────────────────────────────────────────────────────────────────────
#: `(로케일, {한국어 원문: 그 로케일의 글})` — 처음 물을 때 짓고 `register` 가 버린다.
_BY_KO: Optional[tuple] = None


def _ko_index(loc: str) -> Dict[str, str]:
    """한국어 원문 → `loc` 의 글. 카탈로그(키 → 로케일별 글)를 원문 쪽에서 본 것이다.

    같은 원문을 가진 키가 둘이고 번역이 다르면(실측 2026-12-24: 838 원문 중 9 — `동작` =
    Behavior/Action · `탭` = Tab/Tabs … **전부 클라 로컬 글**이고 서버가 보내는 글에는 없다 ·
    `tests/test_client_spec_i18n.py` 가 그 0 을 붙잡는다) 고르는 차례를 못박는다 — import
    차례에 기대면 같은 글이 프로세스마다 달리 뜬다:
      ① **원문을 키로 직접 등록한 것**이 이긴다(`"토글": "Toggle"` — 그 등록이 곧
         «이 원문의 번역» 이라는 선언이다).
      ② 그 밖은 키 이름 차례로 첫째."""
    src, dst = _CATALOG.get(_FALLBACK, {}), _CATALOG.get(loc, {})
    out: Dict[str, str] = {}
    for key in sorted(src):
        if key in dst:
            out.setdefault(src[key], dst[key])
    for key, ko in src.items():
        if key == ko and key in dst:
            out[ko] = dst[key]
    return out


def from_ko(ko: str) -> str:
    """**한국어 원문을 키로** 이 로케일의 글을 찾는다(Rust `base::i18n::t`). 못 찾으면 원문.

    서버가 지은 고정 글이 이 길로 풀린다 — 서버는 ko 로 짓고, 그 글이 곧 카탈로그의 ko
    값이다. ⚠ **자료에 걸지 않는다**: `복사` 라는 이름의 파일이 `Copy` 로 보인다."""
    global _BY_KO
    if _locale == _FALLBACK or not ko:
        return ko
    if _BY_KO is None or _BY_KO[0] != _locale:
        _BY_KO = (_locale, _ko_index(_locale))
    return _BY_KO[1].get(ko, ko)


def say(carried, field: str, fallback: str) -> str:
    """서버 메시지의 칸 하나를 이 로케일로 읽는다(Rust `proto::i18n_say`).

    `carried` = 그 메시지의 `i18n` 칸(`{칸 이름: {"fmt", "args"}}`) · `fallback` = 서버가 이미
    지은 글. 남이 보낸 값이라 모양을 믿지 않는다 — dict 가 아니거나 `fmt` 가 비었으면 재료가
    없는 것으로 보고, 자리는 `{이름}` 만 채운다(`safe_format` 과 같은 이유 · 검수 S4)."""
    if _locale == _FALLBACK:
        return fallback
    spec = carried.get(field) if isinstance(carried, dict) else None
    fmt = spec.get("fmt") if isinstance(spec, dict) else None
    if not isinstance(fmt, str) or not fmt:
        return from_ko(fallback)
    args = spec.get("args")
    args = args if isinstance(args, dict) else {}
    return _SIMPLE_FIELD_RE.sub(
        lambda m: str(args[m.group(1)]) if m.group(1) in args else m.group(0), from_ko(fmt))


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
# 코어 시드 카탈로그(§6 ①). 키 규약: "<도메인>.<이름>" (예: lang.usage). 포맷 인자는 {name} 형식.
#
# 값 정본 = 언어 중립 명세 `pytmuxlib/spec/i18n_core.json` (pytmux-779). 종전에는 여기에
# `register({...})` 리터럴 열 덩어리(약 800줄)로 들었다 — GUI 픽스처 생성기
# (`client/scripts/gen_canon_phrases.py`·`gen_setting_labels.py`)가 파이썬을 import 하지 않고
# 같은 파일을 읽게 하려고 명세로 올렸다. 열쇠별 설계 메모(옛 소스 주석)는 그 파일의 `notes` 에 있다.
# ⛔ 코어 글을 더하거나 고칠 때는 그 JSON 을 고친다. 기능·클라 모듈은 여전히 자기 자리에서
#   `register` 하고, 그 합은 `spec/i18n_modules.json` 과 대조된다(`tests/test_spec_tables.py`).
# ─────────────────────────────────────────────────────────────────────────────
def _load_core_spec() -> Dict[str, Dict[str, str]]:
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "spec", "i18n_core.json")
    with open(path, encoding="utf-8") as fp:
        doc = json.load(fp)
    return {loc: doc[loc] for loc in LOCALES}


register(_load_core_spec())
