"""pytmux-799 — 상태줄 사용량을 Anthropic OAuth 사용량 API 에서 읽는다.

재는 것:
- 변환: 5h 있음/없음(`five_hour: null` = 5시간 창이 없는 요금제) · Sonnet 주간 · 리셋이 지남 ·
  이상한 값 · 아는 창이 없으면 None.
- 토큰: 파일 → 키체인 폴백 · 만료면 안 부른다 · HTTP 갈래(401·429·네트워크)가 종류로 갈린다 ·
  ⛔ 토큰이 예외 메시지에 안 실린다.
- 서버: API 가 받으면 `_usage` 가 그 값이고 **숨은 프로브를 안 띄운다** · 실패하면 물러서고
  프로브로 폴백 · 새 세션 kick 이 주기를 당긴다(flap 은 몰지 않는다).
- 호출부: 5h 창이 없는 계정의 배지가 `?%/5h` 가 아니라 주간 값을 그린다(GUI 영어 짝 포함).

⛔ 실 토큰·실 네트워크에 안 닿는다 — `opener`·`keychain`·`cfg_dir` 를 주입하고, 서버 경로는
`usageapi.query` 를 갈아 끼운다. 스위트는 `PYTMUX_CLAUDE_USAGE_API=0` 으로 돈다(tests/run.py).
"""
import importlib
import io
import json
import os
import shutil
import tempfile
import time
import urllib.error

import harness  # noqa: F401  (경로 설정)
from harness import patched, server_only, teardown

from pytmuxlib import i18n

usageapi = importlib.import_module("pytmuxlib.plugins.claude-code.usageapi")
ccsl = importlib.import_module("pytmuxlib.plugins.claude-code.ccsl")
usageprobe = importlib.import_module("pytmuxlib.plugins.claude-code.usageprobe")
statusbadges = importlib.import_module("pytmuxlib.plugins.claude-code.statusbadges")
cc_plugin = importlib.import_module("pytmuxlib.plugins.claude-code")
CC = cc_plugin.PLUGIN

NOW = 1_800_000_000.0


def _iso(epoch):
    import datetime as dt
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).isoformat()


def _raw(five=None, week=30.0, sonnet=None, week_reset=NOW + 86400):
    return {
        "five_hour": None if five is None else {"utilization": five,
                                                "resets_at": _iso(NOW + 3600)},
        "seven_day": None if week is None else {"utilization": week,
                                                "resets_at": _iso(week_reset)},
        "seven_day_sonnet": None if sonnet is None else {"utilization": sonnet,
                                                         "resets_at": _iso(NOW + 86400)},
        "seven_day_opus": None, "extra_usage": {"is_enabled": False},
    }


# ---- 변환 ----
def test_five_hour_null_means_no_session_window():
    u = usageapi.to_usage(_raw(five=None, week=29.6), NOW)
    assert "session" not in u and u["session_none"] is True
    assert u["week_all"]["pct"] == 30 and u["week_all"]["resets_at"] == NOW + 86400
    assert u["source"] == "oauth"


def test_all_windows_map_to_usage_shape():
    u = usageapi.to_usage(_raw(five=12.4, week=40, sonnet=7),
                          NOW, fmt_reset=lambda e, k: f"{k}@{int(e)}")
    assert u["session"] == {"pct": 12, "reset": f"session@{int(NOW + 3600)}",
                            "resets_at": NOW + 3600}
    assert u["week_sonnet"]["pct"] == 7
    assert "session_none" not in u


def test_past_reset_reads_as_zero_and_bad_values_are_dropped():
    u = usageapi.to_usage(_raw(five=float("nan"), week=55, week_reset=NOW - 5), NOW)
    assert u["week_all"] == {"pct": 0, "reset": None, "resets_at": None}
    assert "session" not in u                     # NaN 은 값이 아니다
    u = usageapi.to_usage(_raw(five=250, week=-3), NOW)
    assert u["session"]["pct"] == 100 and u["week_all"]["pct"] == 0
    u = usageapi.to_usage({"five_hour": {"utilization": True}, "seven_day": None}, NOW)
    assert "session" not in u                     # bool 은 숫자가 아니다


def test_unknown_shape_is_none():
    assert usageapi.to_usage({"something_else": 1}, NOW) is None
    assert usageapi.to_usage([], NOW) is None


def test_iso_with_nanoseconds_parses():
    assert usageapi._epoch("2026-12-11T17:59:59.762971+00:00") is not None
    assert usageapi._epoch("2026-12-11T17:59:59.7629711234Z") is not None
    assert usageapi._epoch("garbage") is None


# ---- 토큰 ----
def _cfg(creds=None, account=None):
    d = tempfile.mkdtemp(prefix="pytmux-uapi-")
    if creds is not None:
        with open(os.path.join(d, ".credentials.json"), "w", encoding="utf-8") as f:
            json.dump(creds, f)
    if account:
        with open(os.path.join(d, ".claude.json"), "w", encoding="utf-8") as f:
            json.dump({"oauthAccount": {"emailAddress": account}}, f)
    return d


def _creds(tok="tok-SECRET", exp=(NOW + 3600) * 1000):
    return {"claudeAiOauth": {"accessToken": tok, "expiresAt": exp}}


def test_token_from_file_then_keychain_and_expiry():
    d = _cfg(_creds())
    try:
        assert usageapi.access_token(NOW, d, keychain=lambda: None) == "tok-SECRET"
    finally:
        shutil.rmtree(d)
    d = _cfg()                                     # 파일 없음 → 키체인
    try:
        kc = lambda: usageapi._parse_creds(json.dumps(_creds("tok-KC")))  # noqa: E731
        assert usageapi.access_token(NOW, d, keychain=kc) == "tok-KC"
        try:
            usageapi.access_token(NOW, d, keychain=lambda: None)
            raise AssertionError("토큰이 없는데 지나갔다")
        except usageapi.UsageApiError as e:
            assert e.kind == "no_token"
    finally:
        shutil.rmtree(d)
    d = _cfg(_creds(exp=(NOW + 5) * 1000))         # 곧 만료 → 안 쓴다(갱신하지 않는다)
    try:
        usageapi.access_token(NOW, d, keychain=lambda: None)
        raise AssertionError("만료 직전 토큰을 썼다")
    except usageapi.UsageApiError as e:
        assert e.kind == "expired"
    finally:
        shutil.rmtree(d)


def _q(**kw):
    """스위트는 `PYTMUX_CLAUDE_USAGE_API=0` 으로 돈다 — 주입한 opener 로만 부를 때는 그 스위치를 연다."""
    with patched(usageapi, disabled=lambda: False):
        return usageapi.query(**kw)


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_query_sends_bearer_and_beta_and_reads_account():
    d = _cfg(_creds(), account="alice@example.com")
    seen = {}

    def opener(req, timeout):
        seen["auth"] = req.get_header("Authorization")
        seen["beta"] = req.get_header("Anthropic-beta")
        seen["url"] = req.full_url
        return _Resp(json.dumps(_raw(five=None, week=30)).encode())
    try:
        u = _q(now=NOW, opener=opener, cfg_dir=d, keychain=lambda: None)
    finally:
        shutil.rmtree(d)
    assert seen == {"auth": "Bearer tok-SECRET", "beta": usageapi.BETA, "url": usageapi.URL}
    assert u["week_all"]["pct"] == 30 and u["account"] == "al…@example.com"


def test_http_failures_are_classified_and_never_carry_the_token():
    d = _cfg(_creds())
    try:
        for code, kind in ((401, "auth"), (429, "rate_limited"), (500, "http")):
            def opener(req, timeout, code=code):
                raise urllib.error.HTTPError(req.full_url, code, "x", {}, io.BytesIO(b""))
            try:
                _q(now=NOW, opener=opener, cfg_dir=d, keychain=lambda: None)
                raise AssertionError("실패가 지나갔다")
            except usageapi.UsageApiError as e:
                assert e.kind == kind and "SECRET" not in str(e)

        def boom(req, timeout):
            raise urllib.error.URLError("down")
        try:
            _q(now=NOW, opener=boom, cfg_dir=d, keychain=lambda: None)
        except usageapi.UsageApiError as e:
            assert e.kind == "network"
        assert usageapi.disabled() is True     # 스위트 env — 끄는 길이 실제로 먹는다
    finally:
        shutil.rmtree(d)


# ---- 서버 ----
def _status(srv, sess):
    msg = {"windows": []}
    CC.server_status(srv, sess, sess.active_window, msg, True)
    return msg


async def test_server_uses_api_value_and_skips_the_hidden_probe():
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        pane = sess.active_window.active_pane
        api_u = usageapi.to_usage(_raw(five=None, week=30), NOW)
        calls = []

        def fake_query(**kw):
            calls.append(kw)
            return dict(api_u)
        spawned = []
        with patched(usageapi, query=fake_query, disabled=lambda: False), \
                patched(usageprobe, query_usage=lambda *a, **k: spawned.append(1)):
            u = await srv.refresh_usage(auto=True)
            assert u is srv._usage and u["source"] == "oauth"
            assert spawned == [], "API 값을 받았는데 숨은 claude 를 띄웠다"
            assert len(calls) == 1
            # 신선하면 자동 경로는 API 도 다시 안 부른다(주기 60초).
            await srv.refresh_usage(auto=True)
            assert len(calls) == 1 and spawned == []
            # 호출부: 5시간 창이 없는 계정 — 배지가 주간 값을 그린다.
            pane._claude = "idle"
            msg = _status(srv, sess)
            assert msg["tok5h_pct"] is None and msg["tok7d_pct"] == 30
            i18n.set_locale("en")
            try:
                texts = [b["text"] for b in statusbadges.badges(msg) if b["kind"] == "usage"]
            finally:
                i18n.set_locale("ko")
            assert texts == ["30%/wk used"], texts
    finally:
        await teardown(srv, task, sock)


async def test_api_failure_backs_off_and_falls_back_to_the_probe():
    srv, task, sock = await server_only()
    try:
        srv.ensure_default_session(80, 24)
        n = []

        def failing(**kw):
            n.append(1)
            raise usageapi.UsageApiError("rate_limited", "429")
        probe_u = {"session": {"pct": 5, "reset": "2pm"}}
        with patched(usageapi, query=failing, disabled=lambda: False), \
                patched(usageprobe, query_usage=lambda *a, **k: dict(probe_u)):
            u = await srv.refresh_usage(auto=True)
            assert u == probe_u and len(n) == 1, "폴백이 안 됐다"
            assert srv._usage_api_hold_until > time.monotonic() + 200
            assert srv._usage_api_due() is False
            await srv.refresh_usage(auto=True)
            assert len(n) == 1, "물러서 있는데 다시 불렀다"
            # 사용자가 직접 부른 갱신은 물러섬을 무시한다.
            await srv.refresh_usage(auto=False)
            assert len(n) == 2
    finally:
        await teardown(srv, task, sock)


async def test_new_session_kick_pulls_the_next_call_but_flaps_do_not_spam():
    srv, task, sock = await server_only()
    try:
        srv._usage_api_last = time.monotonic() - 30     # 30초 전에 불렀다
        assert srv._usage_api_due() is False
        srv._kick_usage_api()
        assert srv._usage_api_due() is True             # 새 claude → 곧장
        srv._usage_api_last = time.monotonic() - 2      # 방금 불렀다(flap)
        srv._kick_usage_api()
        assert srv._usage_api_due() is False
    finally:
        await teardown(srv, task, sock)


def test_statusline_does_not_overwrite_a_newer_api_value():
    class S:
        pass
    srv = S()
    srv._usage = {"week_all": {"pct": 30}, "source": "oauth"}
    srv._usage_ts = time.time()
    srv._cc_sl_data = {"k": {"observed_at": time.time() - 60,
                             "rate_limits": {"seven_day": {"used_percentage": 10}}}}
    assert ccsl._apply_global(srv) is False
    assert srv._usage["week_all"]["pct"] == 30


def test_week_only_badge_ko_and_unknown_kept_when_nothing():
    i18n.set_locale("ko")
    b = statusbadges.badges({"claude_active": True, "tok5h_pct": None, "tok7d_pct": 41})
    assert [x["text"] for x in b if x["kind"] == "usage"] == ["41%/주 사용"]
    b = statusbadges.badges({"claude_active": True})
    assert [x["text"] for x in b if x["kind"] == "usage"] == ["?%/5h 사용"]
