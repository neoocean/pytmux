"""Claude 사용량 한도를 **Anthropic OAuth 사용량 API** 에서 직접 읽는다(pytmux-799).

# 왜 있나

종전 경로는 셋이었다 — 숨은 `claude` 로 `/usage` 를 긁는 프로브(1회 21~54초 · 기동 20초 뒤 ·
600초 주기), 화면 `/usage`·footer 스크랩, statusline 다리(pytmux-527 · 기본 off · Windows
무동작 · 첫 응답 뒤). 그래서 claude 를 띄우고 한참 `?%/5h` 가 남았다(제보 2026-12-06).

Claude Code 의 `/usage` 화면 자체가 부르는 엔드포인트가 있다:

    GET https://api.anthropic.com/api/oauth/usage
    Authorization: Bearer <Claude Code OAuth access token>
    anthropic-beta: oauth-2025-04-20

실측(2026-12-06 · macOS): 200 · 0.43초. `five_hour`·`seven_day`·`seven_day_sonnet`·
`seven_day_opus` 가 각 `{utilization(0~100), resets_at(ISO-8601)}` 또는 `null` 이다.
★ 5시간 창이 없는 요금제는 `five_hour: null` 이다 — 그 계정은 `/usage` 에도 세션 줄이 없어
종전 경로로는 5h 값이 영영 안 왔다.

# 토큰 규율

- 읽기만 한다: `$CLAUDE_CONFIG_DIR/.credentials.json`(없으면 `~/.claude/.credentials.json`) →
  macOS 는 파일이 없으면 키체인 항목 `Claude Code-credentials`.
- ⛔ **갱신하지 않는다**(refresh token 을 쓰면 Claude Code 의 로그인이 회전돼 깨질 수 있다) ·
  ⛔ **저장·로그하지 않는다** · 만료(`expiresAt`)가 지났으면 부르지 않는다 — Claude Code 가
  돌고 있으면 그쪽이 갱신해 둔다.
- 토큰은 발급자(api.anthropic.com)에게만 간다.

끄는 길: 환경변수 `PYTMUX_CLAUDE_USAGE_API=0`.

이 모듈은 UI·서버를 모른다 — 블로킹 함수라 서버는 executor 에서 부른다.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

URL = "https://api.anthropic.com/api/oauth/usage"
BETA = "oauth-2025-04-20"
ENV_DISABLE = "PYTMUX_CLAUDE_USAGE_API"
KEYCHAIN_SERVICE = "Claude Code-credentials"
TIMEOUT = 6.0
# 만료 직전 토큰은 안 쓴다(요청 도중 만료 → 401 로 물러섬만 늘린다).
EXPIRY_SLACK_SEC = 30.0

# API 창 이름 → 서버 `_usage` 키(`/usage` 스크랩과 같은 모양 — usagedb·동기화·팝업이 그대로 읽는다).
WINDOWS = (("five_hour", "session"), ("seven_day", "week_all"),
           ("seven_day_sonnet", "week_sonnet"))


class UsageApiError(Exception):
    """부를 수 없었다. `kind` = no_token · expired · auth · rate_limited · http · network · shape."""

    def __init__(self, kind: str, detail: str = ""):
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind


def disabled() -> bool:
    return os.environ.get(ENV_DISABLE, "").strip() == "0"


def config_dir() -> str:
    d = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    return os.path.expanduser(d) if d else os.path.join(os.path.expanduser("~"), ".claude")


def _parse_creds(raw) -> "dict | None":
    try:
        obj = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
    except ValueError:
        return None
    o = obj.get("claudeAiOauth") if isinstance(obj, dict) else None
    if not isinstance(o, dict) or not isinstance(o.get("accessToken"), str) \
            or not o["accessToken"]:
        return None
    return o


def _keychain_creds() -> "dict | None":
    if sys.platform != "darwin":
        return None
    try:
        r = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-w"],
                           capture_output=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return _parse_creds(r.stdout.decode("utf-8", "replace").strip()) if r.returncode == 0 \
        else None


def read_oauth(cfg_dir: "str | None" = None, keychain=None) -> "dict | None":
    """`claudeAiOauth` dict(accessToken·expiresAt…)|None. `keychain` 은 시험 주입용."""
    path = os.path.join(cfg_dir or config_dir(), ".credentials.json")
    try:
        with open(path, encoding="utf-8") as f:
            o = _parse_creds(f.read())
        if o is not None:
            return o
    except OSError:
        pass
    return (keychain or _keychain_creds)()


def access_token(now: "float | None" = None, cfg_dir=None, keychain=None) -> str:
    """쓸 수 있는 access token. 없거나 만료면 UsageApiError."""
    o = read_oauth(cfg_dir, keychain)
    if o is None:
        raise UsageApiError("no_token")
    exp = o.get("expiresAt")
    now = time.time() if now is None else now
    if isinstance(exp, (int, float)) and not isinstance(exp, bool) and exp > 0:
        if exp / 1000.0 <= now + EXPIRY_SLACK_SEC:
            raise UsageApiError("expired")
    return o["accessToken"]


def fetch_raw(token: str, timeout: float = TIMEOUT, opener=None) -> dict:
    """엔드포인트를 한 번 부른다. 결과 JSON dict. 실패는 UsageApiError(토큰은 메시지에 안 싣는다)."""
    req = urllib.request.Request(URL, headers={
        "Authorization": "Bearer " + token, "anthropic-beta": BETA,
        "Accept": "application/json", "User-Agent": "pytmux"})
    try:
        with (opener or urllib.request.urlopen)(req, timeout=timeout) as r:
            body = r.read()
    except urllib.error.HTTPError as e:
        code = getattr(e, "code", 0)
        raise UsageApiError("auth" if code in (401, 403) else
                            "rate_limited" if code == 429 else "http", str(code)) from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise UsageApiError("network", type(e).__name__) from None
    try:
        obj = json.loads(body)
    except ValueError:
        raise UsageApiError("shape", "not json") from None
    if not isinstance(obj, dict):
        raise UsageApiError("shape", "not an object")
    return obj


def _epoch(iso) -> "float | None":
    if not isinstance(iso, str) or not iso:
        return None
    s = iso.strip().replace("Z", "+00:00")
    try:
        d = _dt.datetime.fromisoformat(s)
    except ValueError:
        # 파이썬 3.10 의 fromisoformat 은 소수점 6자리 초과를 못 읽는다 — 잘라서 다시.
        head, dot, rest = s.partition(".")
        if not dot:
            return None
        frac = "".join(ch for ch in rest if ch.isdigit())
        tz = rest[len(frac):]
        try:
            d = _dt.datetime.fromisoformat(f"{head}.{frac[:6]}{tz}")
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=_dt.timezone.utc)
    return d.timestamp()


def _pct(v) -> "int | None":
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    if v != v:                                # NaN
        return None
    return max(0, min(100, int(round(v))))


def to_usage(raw: dict, now: "float | None" = None, fmt_reset=None) -> "dict | None":
    """API 응답 → 서버 `_usage` 모양. 아는 창이 하나도 없으면 None(모양이 바뀐 것).

    - 창이 `null` 이면 그 키를 **싣지 않는다** — `five_hour: null` 은 5시간 창이 없다는 뜻이다
      (`session_none: True` 로 표시해 둔다).
    - `resets_at` 이 지났으면 0%(새 창이 아직 안 열렸다).
    `fmt_reset(epoch, kind)` 은 `/usage` 표기 문자열(DB 중복 판정이 그 문자열을 비교한다)."""
    if not isinstance(raw, dict):
        return None
    now = time.time() if now is None else now
    out: dict = {}
    seen = False
    for src, dst in WINDOWS:
        if src not in raw:
            continue
        seen = True
        w = raw.get(src)
        if not isinstance(w, dict):
            continue
        pct = _pct(w.get("utilization"))
        if pct is None:
            continue
        ra = _epoch(w.get("resets_at"))
        if ra is not None and ra <= now:
            out[dst] = {"pct": 0, "reset": None, "resets_at": None}
        else:
            out[dst] = {"pct": pct,
                        "reset": fmt_reset(ra, dst) if (fmt_reset and ra is not None) else None,
                        "resets_at": ra}
    if not seen:
        return None
    if "session" not in out:
        out["session_none"] = True
    out["source"] = "oauth"
    return out


def account_alias(cfg_dir=None) -> "tuple[str | None, str | None]":
    """로그인 계정 (별칭, 전체 이메일) — `.claude.json` 의 `oauthAccount.emailAddress`."""
    from .claude import _alias_email
    base = cfg_dir or config_dir()
    cands = [os.path.join(base, ".claude.json")]
    if not os.environ.get("CLAUDE_CONFIG_DIR"):
        cands.append(os.path.join(os.path.expanduser("~"), ".claude.json"))
    for path in cands:
        try:
            with open(path, encoding="utf-8") as f:
                obj = json.load(f)
        except (OSError, ValueError):
            continue
        acc = obj.get("oauthAccount") if isinstance(obj, dict) else None
        em = acc.get("emailAddress") if isinstance(acc, dict) else None
        if isinstance(em, str) and "@" in em:
            local, _, dom = em.strip().partition("@")
            if local and dom:
                return _alias_email(local, dom), em.strip()
    return None, None


def query(now=None, fmt_reset=None, opener=None, cfg_dir=None, keychain=None) -> dict:
    """토큰 읽기 → 호출 → 변환 → 계정. 블로킹. 실패는 UsageApiError."""
    if disabled():
        raise UsageApiError("disabled")
    tok = access_token(now, cfg_dir, keychain)
    u = to_usage(fetch_raw(tok, opener=opener), now, fmt_reset)
    if u is None:
        raise UsageApiError("shape", "no known window")
    alias, _full = account_alias(cfg_dir)
    if alias:
        u["account"] = alias
    return u
