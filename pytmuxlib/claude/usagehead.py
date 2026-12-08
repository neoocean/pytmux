"""토큰 사용량 판의 **머리줄 한 벌**(pytmux-419 ②).

정본 토큰 팝업의 위쪽 요약은 한 줄이다 —

    5h 29% · wk 22% · Σ22641.9M 실측(캐시 읽기…+쓰기…) · 활동~15M
      ⇅ 91ddca94 85% · 이 머신 15%   미상 45%

`screens.py`(Textual)가 그것을 `_limit_summary` + `_sigma_text`(+ `_host_text` ·
`_unknown_text`)로 지었는데, GUI 로 내려가는 **화면 스펙을 짓는 것은 서버**이고 서버는
그 파일을 안 읽는다(플러그인 머리말의 무게 규칙 — 화면은 열 때 지연 import 한다).
그래서 GUI 판에는 이 줄이 **아예 없었다**(pytmux-371 ⓑ · pytmux-419 ②).

⛔ **여기가 그 산수의 한 벌이다.** 두 벌로 적으면 같은 값이 두 화면에서 다른 글로 뜬다 —
`usagetree.build` 를 뽑을 때와 **같은 이유이고 같은 처방**이다(그 모듈 머리말). 정본
화면은 이제 이 함수들을 부르고, 제 화면 상태를 인자로 넘길 뿐이다.

⚠ 이 모듈은 **Textual 을 안 문다.** 물는 순간 서버가 이것을 못 읽고 처음 자리로 돌아간다
(`tests/test_i18n.py` 의 카탈로그 게이트가 그 부류를 센다).
"""
import json
import os

from pytmuxlib import i18n

from . import usagedb, usagelog

#: 원산지가 이 머신인 적재분에 `usagedb` 가 다는 이름표(`host` 칸이 NULL 인 줄).
LOCAL_HOST = "<local>"

# 값 정본 = 언어 중립 스펙 pytmuxlib/spec/pct_levels.json (pytmux-779). GUI 픽스처
# 생성기(`client/scripts/gen_pct_levels.py`)는 이 모듈이 아니라 그 파일을 읽는다.
with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "spec", "pct_levels.json"), encoding="utf-8") as _fp:
    _PCT_SPEC = json.load(_fp)

#: 비율이 「주의」로 넘어가는 눈금(%). 정본 상태줄의 한도 배지와 **같은 임계**다.
PCT_WARN = _PCT_SPEC["warn_at"]
#: 비율이 「위험」으로 넘어가는 눈금(%).
PCT_CRIT = _PCT_SPEC["crit_at"]
#: `pct_level` 이 낼 수 있는 이름 전부 — 낮은 것부터. 소비자(클라)가 전수를 잰다.
PCT_LEVELS = tuple(_PCT_SPEC["levels"])


def pct_level(pct):
    """비율 → **의미 이름**(`ok`·`warn`·`crit`). 값이 없으면 빈 문자열.

    # 왜 색이 아니라 이름인가 (pytmux-419 ⑥)

    이 판정은 두 클라가 함께 쓴다. 정본은 rich 색 이름으로(`green`/`yellow`/`red`),
    GUI 는 제 크롬 의미색으로 칠하는데(`theme::{OK,WARN,ERROR}` — pytmux-412 ⓑ1 이
    「크롬 의미색은 팔레트에서 뗀다」로 정한 자리다), **눈금은 하나**여야 한다. 색을
    실어 보내면 서버가 UI 를 알게 되고(설계 §10 위험표) 두 클라의 임계가 갈리는
    날에도 아무도 안 운다.

    ⛔ **임계를 다른 데서 다시 적지 말 것** — `screens.py` 의 두 셀(`_lim5h_cell`·
    `_lim_week_cell`)과 `screenspec._limit_cols` 가 전부 이 함수를 부른다.
    """
    if pct is None:
        return ""
    try:
        p = float(pct)
    except (TypeError, ValueError):
        return ""
    if p >= PCT_CRIT:
        return "crit"
    if p >= PCT_WARN:
        return "warn"
    return "ok"


def limit_summary(usage):
    """머리줄 **접두** — `5h 17% · 주 14% · `. 실측이 없으면 빈 문자열.

    상세(막대·리셋·계정·창Σ)는 [한도] 판의 것이다(작은 화면 정리 2026-06-14) — 여기
    남는 것은 「지금 얼마나 찼나」 두 숫자뿐이다.
    """
    if not isinstance(usage, dict):
        return ""
    parts = []
    for key, fmt in (("session", "pscreen.lim_5h"), ("week_all", "pscreen.lim_wk")):
        d = usage.get(key)
        if isinstance(d, dict) and d.get("pct") is not None:
            parts.append(i18n.t(fmt, p=d["pct"]))
    return (" · ".join(parts) + " · ") if parts else ""


def host_text(xc_hosts, labels=None):
    """Σ 뒤에 붙는 **원산지 머신별 비중**(`⇅ 이 머신 62% · a1b2 38%`).

    동기화를 켜면 Σ 가 계정 **전역**(다른 머신 포함)으로 뛰는데, 그게 어디서 왔는지
    안 보이면 「왜 갑자기 늘었나」를 사람이 못 푼다. 머신이 하나뿐이면 볼 것이 없어
    빈 문자열이다(잡음 0). `⇅` 는 동기화된 값이라는 표식.
    """
    hosts = {h: int(v) for h, v in (xc_hosts or {}).items() if v}
    if len(hosts) < 2:
        return ""
    total = sum(hosts.values()) or 1
    parts = []
    for h, v in sorted(hosts.items(), key=lambda kv: (-kv[1], kv[0]))[:4]:
        # 이름은 한 함수가 푼다(pytmux-517) — 머신 탭·GUI 판과 같은 축약·같은 라벨.
        name = (i18n.t("pscreen.tklog_host_local") if h == LOCAL_HOST
                else usagedb.host_label(labels, h))
        parts.append("%s %d%%" % (name, round(100.0 * v / total)))
    return "  ⇅ " + " · ".join(parts)


def unknown_text(xc_cov):
    """Σ 뒤에 붙는 **미상 계정 비중**(`· 미상 12%`).

    계정 미상 행은 계정별 Σ 에 안 섞는다(사용자 결정 2026-07-25 · 설계 §10.2-4).
    분리만 하고 숨기면 「왜 계정 합이 총합보다 작나」가 미궁이 되므로 비중을 한 조각으로
    노출한다. 미상이 0(=전량 귀속)이면 빈 문자열이고, 반올림이 0% 로 떨어지는 소량은
    `<1%` 로 적어 「있는데 0」을 안 만든다.
    """
    if not isinstance(xc_cov, dict):
        return ""     # 신뢰불가 상류(원격 보기 릴레이)가 실어 보낸 잡값
    try:
        total = int(xc_cov.get("total") or 0)
        unknown = int(xc_cov.get("unknown") or 0)
    except (TypeError, ValueError):
        return ""     # 문자열·dict 등 — 판이 터지는 대신 표기를 생략한다
    if total <= 0 or unknown <= 0 or unknown > total:
        return ""
    pct = 100.0 * unknown / total
    shown = "<1" if pct < 0.5 else "%d" % round(pct)
    return "  " + i18n.t("pscreen.tklog_unknown", pct=shown)


def sigma_text(total_all, win, xc, xc_hosts, xc_cov, labels=None):
    """Σ 요약(§10-D P6).

    트랜스크립트 실측(`usage_xc` full)이 있으면 그것을 1차 Σ 로 보이고 캐시를 별도로
    적으며, 스크랩 누계는 `활동~` 보조신호로 강등한다 — 스크랩은 cache 를 못 봐 실제의
    ~0.4%만 잡아서, 그대로 Σ 로 쓰면 **두 자릿수 배율 과소표시**다. 캐시는 읽기/쓰기를
    나눠 적는다(단가·의미가 달라 합치면 cache 구조를 못 본다).
    실측이 없으면(구판 서버·빈 `usage_xc`) 종전 스크랩 `~Σ`(+표시창 n) 폴백.
    """
    life = total_all if total_all is not None else win
    xc_full = (xc or {}).get("full", 0) or 0
    if xc_full > 0:
        return (i18n.t("pscreen.tklog_xc",
                       full=usagelog._fmt_tokens(xc_full),
                       cr=usagelog._fmt_tokens((xc or {}).get("cache_read", 0)),
                       cc=usagelog._fmt_tokens((xc or {}).get("cache_create", 0)),
                       scrape=usagelog._fmt_tokens(life))
                + host_text(xc_hosts, labels) + unknown_text(xc_cov))
    sigma = "~Σ%s" % usagelog._fmt_tokens(life)   # ~ = 추정 라벨(S6 T3)
    if life != win:
        sigma += i18n.t("pscreen.tklog_disp", n=usagelog._fmt_tokens(win))
    return sigma


def summary_line(usage, total_all, win, xc, xc_hosts, xc_cov, labels=None):
    """머리줄 **한 줄 전체** — 정본이 `#tktop` 에 넣는 그 문자열과 같다."""
    return limit_summary(usage) + i18n.t(
        "pscreen.tklog_scope",
        sigma=sigma_text(total_all, win, xc, xc_hosts, xc_cov, labels))


# ── 창 Σ 줄(pytmux-618 ③) — 정본 `[한도]` 탭의 «이번 5h창 ~Σ… · 이번 주 ~Σ…» 한 줄 ──
#
# 글은 여기 산다(종전 `screens.py` — 서버가 GUI 판을 지을 때 못 읽었다).
# (글 — 창 Σ 둘 · 남은 시간 셋 · 그 둘을 미리 끼운 평탄 포맷 여섯 — 은 플러그인 `__init__.py`
#  의 카탈로그에 있다: 서버가 읽는 자리여야 한다. 평탄 포맷 열쇠 = `<창 열쇠>_<단위>`.)
_LEFT_UNITS = (("m", "pscreen.left_m"), ("hm", "pscreen.left_hm"), ("d", "pscreen.left_d"))


def left_parts(sec):
    """남은 초 → `(단위, 인자)` — 90분 미만 분 · 하루 미만 시+분 · 그 이상 일+시(정본 그대로)."""
    mins = max(0, int(sec) // 60)
    if mins < 90:
        return "m", {"m": mins}
    h, m = divmod(mins, 60)
    if h < 24:
        return "hm", {"h": h, "m": m}
    d, h = divmod(h, 24)
    return "d", {"d": d, "h": h}


def fmt_left(sec):
    """남은 시간 짧은 사람표기(정본 `TokenLogScreen._fmt_left` 의 본체)."""
    unit, kw = left_parts(sec)
    return i18n.t(dict(_LEFT_UNITS)[unit], **kw)


def window_parts(usage, records, now):
    """현재 5h/주간 **창의 추정 Σ + 리셋까지** 조각들 — `[(평탄 열쇠, 인자)]`.

    실측 리셋 표기로 창 시작(리셋−5h/−7일)을 역산해 받은 레코드를 합한다. 리셋 표기가
    없거나 지났으면(낡은 실측) 그 축은 뺀다(지어내지 않는다). 정본은 조각을 « · » 로
    한 줄에 잇고, GUI 판은 조각마다 한 줄이다(같은 정보 · 같은 차례)."""
    if not isinstance(usage, dict):
        return []
    from .claude import parse_reset_ts
    out = []
    for key, span, name in (("session", 5 * 3600, "pscreen.win_session"),
                            ("week_all", 7 * 86400, "pscreen.win_week")):
        d = usage.get(key)
        reset = d.get("reset") if isinstance(d, dict) else None
        ts = parse_reset_ts(reset) if reset else None
        if ts is None or ts <= now:
            continue
        tok = usagelog.window_sum(records or [], ts - span)
        unit, kw = left_parts(ts - now)
        out.append((f"{name}_{unit}", dict(kw, tok=usagelog._fmt_tokens(tok))))
    return out


def multi_host(xc_hosts) -> bool:
    """원산지 머신이 둘 이상인가(= 동기화로 남의 머신 몫이 들어왔나). 정본 토큰 팝업의
    `[머신]` 탭·`o` 키와 GUI 판의 머신 탭이 **같은 술어**를 본다(pytmux-617)."""
    return len([1 for v in (xc_hosts or {}).values() if v]) >= 2
