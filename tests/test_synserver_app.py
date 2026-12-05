"""동기화 서버 P1 — HTTP 앱(라우팅·인가·요청 서명·멱등) 테스트.

설계 §5.5. 라우팅 코어(`SyncApp.handle`)를 소켓 없이 직접 호출하므로 느린 러너에서도
플레이크가 없다. 시각은 전부 주입한다(`app._now`) — 실제 시계에 의존하지 않는다.

되돌리면 실패해야 하는 오라클:
  · vault_id 를 요청 파라미터로 받게 하면 → test_cannot_read_other_vault 실패
  · 서명 검증/ts 창/nonce 소모를 빼면 → test_signature_* 계열 실패
  · put_events 를 INSERT OR REPLACE 로 바꾸면 → test_events_idempotent_first_wins 실패
  · 레코드 형식 검사를 빼면 → test_rejects_malformed_records 실패
"""
import json
import os
import sys

import harness  # noqa: F401

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
from synserver import app as sapp        # noqa: E402
from synserver import db as sdb          # noqa: E402
from synserver import webauthnlib as wa  # noqa: E402

from test_synserver_webauthn import FakeAuthenticator, RP_ID, ORIGIN  # noqa: E402


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def _app(**kw):
    """테스트용 앱. 기본은 **등록 개방**(대부분의 테스트가 vault 2개를 만든다) —
    닫힌 기본값 자체는 S-1 테스트가 따로 검증한다."""
    conn = sdb.connect(":memory:")
    clock = Clock()
    kw.setdefault("open_registration", True)
    app = sapp.SyncApp(conn, RP_ID, ORIGIN, now=clock, **kw)
    return app, clock


def _j(resp):
    status, _, body = resp
    return status, (json.loads(body) if body else {})


def _enroll(app, auth=None):
    """패스키 등록 한 바퀴 → (세션 쿠키 헤더, vault_id)."""
    auth = auth or FakeAuthenticator()
    st, opts = _j(app.handle("POST", "/v1/enroll/options"))
    assert st == 200
    ch = wa.b64u_decode(opts["challenge"])
    att, cd = auth.register(ch)
    status, headers, body = app.handle("POST", "/v1/enroll/verify", body=json.dumps({
        "challenge": opts["challenge"],
        "attestationObject": wa.b64u_encode(att),
        "clientDataJSON": wa.b64u_encode(cd)}).encode())
    assert status == 200, body
    sid = headers["Set-Cookie"].split(";")[0].split("=", 1)[1]
    vault = sdb.session_vault(app.conn, sid, app._now())
    return {"Cookie": sapp.COOKIE + "=" + sid}, vault, auth


def _device(app, cookie):
    """페어링 코드로 기기 등록 → (device_id, Ed25519 개인키)."""
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric import ed25519
    st, pr = _j(app.handle("POST", "/v1/pairing", headers=cookie))
    assert st == 200
    sk = ed25519.Ed25519PrivateKey.generate()
    pub = sk.public_key().public_bytes(ser.Encoding.Raw, ser.PublicFormat.Raw)
    st, out = _j(app.handle("POST", "/v1/devices", body=json.dumps({
        "pairing_code": pr["code"], "pubkey": wa.b64u_encode(pub),
        "label": "mac"}).encode()))
    assert st == 200, out
    return out["device_id"], sk


def _signed(app, clock, did, sk, method, path, body=b"", query="", *,
            ts=None, nonce=None):
    ts = str(clock.t if ts is None else ts)
    nonce = nonce or os.urandom(16).hex()
    sig = sapp.sign_request(sk, method, path, ts, nonce, body, query)
    return {"X-Sync-Device": did, "X-Sync-Ts": ts, "X-Sync-Nonce": nonce,
            "X-Sync-Sig": sig}


def _rec(rkey, acct="a1" * 8, ct=b"opaque-bytes", kind="xc"):
    return json.dumps({"kind": kind, "rkey": rkey, "acct_id": acct,
                       "ct": wa.b64u_encode(ct),
                       "nonce": wa.b64u_encode(b"\x00" * 12)})


# ── 기본 ───────────────────────────────────────────────────────────────────

async def test_health_leaks_nothing():
    app, _ = _app()
    st, out = _j(app.handle("GET", "/v1/health"))
    assert st == 200 and out == {"ok": True}       # 버전·호스트명 없음


async def test_unknown_route_404():
    app, _ = _app()
    assert _j(app.handle("GET", "/v1/secret"))[0] == 404


# ── 등록 → 기기 → 이벤트 왕복 ──────────────────────────────────────────────

async def test_enroll_pair_device_and_roundtrip():
    app, clock = _app()
    cookie, vault, _ = _enroll(app)
    did, sk = _device(app, cookie)
    body = (_rec("aa" * 8) + "\n" + _rec("bb" * 8)).encode()
    h = _signed(app, clock, did, sk, "POST", "/v1/events", body)
    st, out = _j(app.handle("POST", "/v1/events", headers=h, body=body))
    assert st == 200 and out["accepted"] == 2 and out["ignored"] == 0
    assert out["seq_max"] == 2
    h = _signed(app, clock, did, sk, "GET", "/v1/events", b"", "since=0")
    status, hdrs, raw = app.handle("GET", "/v1/events", "since=0", h, b"")
    assert status == 200 and hdrs["Content-Type"] == "application/x-ndjson"
    rows = [json.loads(x) for x in raw.decode().splitlines()]
    assert [r["seq"] for r in rows] == [1, 2]
    assert wa.b64u_decode(rows[0]["ct"]) == b"opaque-bytes"
    # 커서 재개: 이미 받은 것은 다시 오지 않는다(중복 0·누락 0).
    h = _signed(app, clock, did, sk, "GET", "/v1/events", b"", "since=2")
    _, _, raw = app.handle("GET", "/v1/events", "since=2", h, b"")
    assert raw.decode().strip() == ""


async def test_events_idempotent_first_wins():
    app, clock = _app()
    cookie, _, _ = _enroll(app)
    did, sk = _device(app, cookie)
    b1 = _rec("cc" * 8, ct=b"first").encode()
    h = _signed(app, clock, did, sk, "POST", "/v1/events", b1)
    assert _j(app.handle("POST", "/v1/events", headers=h, body=b1))[1]["accepted"] == 1
    b2 = _rec("cc" * 8, ct=b"second-overwrite").encode()
    h = _signed(app, clock, did, sk, "POST", "/v1/events", b2)
    st, out = _j(app.handle("POST", "/v1/events", headers=h, body=b2))
    assert st == 200 and out["accepted"] == 0 and out["ignored"] == 1
    # 먼저 온 것이 이긴다 — 나중 요청이 과거를 고쳐 쓸 수 없다.
    h = _signed(app, clock, did, sk, "GET", "/v1/events", b"", "since=0")
    _, _, raw = app.handle("GET", "/v1/events", "since=0", h, b"")
    rows = [json.loads(x) for x in raw.decode().splitlines()]
    assert wa.b64u_decode(rows[0]["ct"]) == b"first"


# ── 인가(IDOR) ─────────────────────────────────────────────────────────────

async def test_cannot_read_other_vault():
    """vault A 의 기기로는 vault B 의 것을 **한 줄도** 못 본다. vault 는 서명에서
    유도되므로 요청에 끼워 넣을 자리조차 없다."""
    app, clock = _app()
    ca, va, _ = _enroll(app)
    da, ka = _device(app, ca)
    cb, vb, _ = _enroll(app, FakeAuthenticator())
    db_, kb = _device(app, cb)
    assert va != vb
    body = _rec("dd" * 8, ct=b"vault-B-secret").encode()
    h = _signed(app, clock, db_, kb, "POST", "/v1/events", body)
    assert _j(app.handle("POST", "/v1/events", headers=h, body=body))[0] == 200
    h = _signed(app, clock, da, ka, "GET", "/v1/events", b"", "since=0")
    _, _, raw = app.handle("GET", "/v1/events", "since=0", h, b"")
    assert raw.decode().strip() == ""
    # 쿼리로 남의 vault 를 지목해도(그런 파라미터는 없다) 결과가 달라지지 않는다.
    q = "since=0&vault_id=" + vb
    h = _signed(app, clock, da, ka, "GET", "/v1/events", b"", q)
    _, _, raw = app.handle("GET", "/v1/events", q, h, b"")
    assert raw.decode().strip() == ""


async def test_session_endpoints_need_session():
    app, _ = _app()
    for method, path in (("POST", "/v1/pairing"), ("GET", "/v1/devices"),
                         ("POST", "/v1/purge")):
        st, out = _j(app.handle(method, path))
        assert st == 401 and out == {"error": "unauthorized"}   # 형태 동일


# ── 요청 서명 ──────────────────────────────────────────────────────────────

async def test_signature_required_and_tamper_detected():
    app, clock = _app()
    cookie, _, _ = _enroll(app)
    did, sk = _device(app, cookie)
    body = _rec("ee" * 8).encode()
    assert _j(app.handle("POST", "/v1/events", body=body))[0] == 401  # 헤더 없음
    h = _signed(app, clock, did, sk, "POST", "/v1/events", body)
    tampered = _rec("ff" * 8).encode()                # 서명은 옛 바디 것
    assert _j(app.handle("POST", "/v1/events", headers=h, body=tampered))[0] == 401
    # 쿼리 변조(since 바꿔치기)도 서명이 잡는다.
    h = _signed(app, clock, did, sk, "GET", "/v1/events", b"", "since=0")
    assert _j(app.handle("GET", "/v1/events", "since=99", h, b""))[0] == 401


async def test_signature_ts_window_and_nonce_replay():
    app, clock = _app()
    cookie, _, _ = _enroll(app)
    did, sk = _device(app, cookie)
    body = _rec("ab" * 8).encode()
    old = _signed(app, clock, did, sk, "POST", "/v1/events", body,
                  ts=clock.t - 3600)
    assert _j(app.handle("POST", "/v1/events", headers=old, body=body))[0] == 401
    future = _signed(app, clock, did, sk, "POST", "/v1/events", body,
                     ts=clock.t + 3600)
    assert _j(app.handle("POST", "/v1/events", headers=future, body=body))[0] == 401
    good = _signed(app, clock, did, sk, "POST", "/v1/events", body)
    assert _j(app.handle("POST", "/v1/events", headers=good, body=body))[0] == 200
    # 같은 서명을 그대로 재생 → nonce 재사용으로 거부.
    assert _j(app.handle("POST", "/v1/events", headers=good, body=body))[0] == 401
    assert app.stats.get("nonce_replay") == 1


async def test_revoked_device_is_denied():
    app, clock = _app()
    cookie, _, _ = _enroll(app)
    did, sk = _device(app, cookie)
    body = _rec("ba" * 8).encode()
    h = _signed(app, clock, did, sk, "POST", "/v1/events", body)
    assert _j(app.handle("POST", "/v1/events", headers=h, body=body))[0] == 200
    assert _j(app.handle("DELETE", "/v1/devices/" + did, headers=cookie))[0] == 200
    body2 = _rec("bc" * 8).encode()
    h = _signed(app, clock, did, sk, "POST", "/v1/events", body2)
    assert _j(app.handle("POST", "/v1/events", headers=h, body=body2))[0] == 401


async def test_cannot_revoke_other_vault_device():
    app, _ = _app()
    ca, _, _ = _enroll(app)
    da, _ = _device(app, ca)
    cb, _, _ = _enroll(app, FakeAuthenticator())
    st, out = _j(app.handle("DELETE", "/v1/devices/" + da, headers=cb))
    assert st == 404 and out["ok"] is False
    assert sdb.get_device(app.conn, da) is not None      # 살아 있다


async def test_devices_list_carries_last_sync_for_ui():
    """기기 목록 화면이 '마지막 동기화'를 보여 주는 근거는 `last_seen` 하나뿐이다 —
    등록 직후엔 비어 있고 올리기(내려받기도 동형)로 갱신된다. 화면 요구가 API 계약을
    앞지르지 않게 여기서 못박는다."""
    app, clock = _app()
    cookie, _, _ = _enroll(app)
    did, sk = _device(app, cookie)
    st, out = _j(app.handle("GET", "/v1/devices", headers=cookie))
    assert st == 200 and len(out["devices"]) == 1
    assert out["devices"][0]["last_seen"] is None, out["devices"][0]
    body = _rec("cd" * 8).encode()
    h = _signed(app, clock, did, sk, "POST", "/v1/events", body)
    assert _j(app.handle("POST", "/v1/events", headers=h, body=body))[0] == 200
    seen = _j(app.handle("GET", "/v1/devices", headers=cookie))[1]["devices"][0]
    assert seen["last_seen"] == clock.t, seen
    # 화면 쪽 계약: 시각 칸과 오른쪽 정렬 폐기 칸.
    root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "tools", "synserver", "static")
    with open(os.path.join(root, "enroll.js"), encoding="utf-8") as f:
        js = f.read()
    assert "d.last_seen" in js and "tr.append(name, when, act)" in js
    with open(os.path.join(root, "enroll.css"), encoding="utf-8") as f:
        assert "#devices td.act { text-align: right; }" in f.read()


# ── 페어링·챌린지 1회성 ────────────────────────────────────────────────────

async def test_pairing_code_is_single_use_and_expires():
    from pytmuxlib import syncrypto
    if not syncrypto.available():
        from run import skip
        skip("cryptography 미설치 — WebAuthn 서명 경로 미검증(soft dep)")
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric import ed25519
    app, clock = _app()
    cookie, _, _ = _enroll(app)
    st, pr = _j(app.handle("POST", "/v1/pairing", headers=cookie))
    sk = ed25519.Ed25519PrivateKey.generate()
    pub = wa.b64u_encode(sk.public_key().public_bytes(
        ser.Encoding.Raw, ser.PublicFormat.Raw))
    payload = json.dumps({"pairing_code": pr["code"], "pubkey": pub}).encode()
    assert _j(app.handle("POST", "/v1/devices", body=payload))[0] == 200
    assert _j(app.handle("POST", "/v1/devices", body=payload))[0] == 401   # 1회용
    # 만료
    st, pr2 = _j(app.handle("POST", "/v1/pairing", headers=cookie))
    clock.t += 601
    payload2 = json.dumps({"pairing_code": pr2["code"], "pubkey": pub}).encode()
    assert _j(app.handle("POST", "/v1/devices", body=payload2))[0] == 401


async def test_challenge_is_single_use():
    app, _ = _app()
    auth = FakeAuthenticator()
    st, opts = _j(app.handle("POST", "/v1/enroll/options"))
    att, cd = auth.register(wa.b64u_decode(opts["challenge"]))
    payload = json.dumps({"challenge": opts["challenge"],
                          "attestationObject": wa.b64u_encode(att),
                          "clientDataJSON": wa.b64u_encode(cd)}).encode()
    assert _j(app.handle("POST", "/v1/enroll/verify", body=payload))[0] == 200
    assert _j(app.handle("POST", "/v1/enroll/verify", body=payload))[0] == 401


async def test_login_with_passkey_gives_same_vault():
    app, clock = _app()
    cookie, vault, auth = _enroll(app)
    st, opts = _j(app.handle("POST", "/v1/auth/options"))
    ch = wa.b64u_decode(opts["challenge"])
    ad, cd, sig = auth.sign(ch)
    status, headers, body = app.handle("POST", "/v1/auth/verify", body=json.dumps({
        "challenge": opts["challenge"],
        "credentialId": wa.b64u_encode(auth.cred_id),
        "authenticatorData": wa.b64u_encode(ad),
        "clientDataJSON": wa.b64u_encode(cd),
        "signature": wa.b64u_encode(sig)}).encode())
    assert status == 200, body
    sid = headers["Set-Cookie"].split(";")[0].split("=", 1)[1]
    assert sdb.session_vault(app.conn, sid, clock.t) == vault


# ── 신뢰불가 입력 ──────────────────────────────────────────────────────────

async def test_rejects_malformed_records():
    app, clock = _app()
    cookie, _, _ = _enroll(app)
    did, sk = _device(app, cookie)
    bad = "\n".join([
        json.dumps({"kind": "evil", "rkey": "aa", "ct": "x", "nonce": "y"}),
        json.dumps({"kind": "xc", "rkey": "not-hex!!", "ct": "x", "nonce": "y"}),
        json.dumps({"kind": "xc", "rkey": "aa" * 8}),              # ct 없음
        json.dumps({"kind": "xc", "rkey": "aa" * 8, "ct": "AAAA",
                    "nonce": wa.b64u_encode(b"short")}),           # nonce 길이
        "not json at all",
        _rec("11" * 8),                                            # 유일한 정상
    ]).encode()
    h = _signed(app, clock, did, sk, "POST", "/v1/events", bad)
    st, out = _j(app.handle("POST", "/v1/events", headers=h, body=bad))
    assert st == 200 and out["accepted"] == 1 and out["rejected"] == 5
    assert sdb.max_seq(app.conn, sdb.session_vault(
        app.conn, cookie["Cookie"].split("=", 1)[1], clock.t)) == 1


async def test_quota_exceeded_is_reported():
    app, clock = _app()
    cookie, vault, _ = _enroll(app)
    did, sk = _device(app, cookie)
    app.conn.execute("UPDATE vault SET quota_rows=1 WHERE vault_id=?", (vault,))
    app.conn.commit()
    body = (_rec("21" * 8) + "\n" + _rec("22" * 8)).encode()
    h = _signed(app, clock, did, sk, "POST", "/v1/events", body)
    st, out = _j(app.handle("POST", "/v1/events", headers=h, body=body))
    assert st == 507 and out["error"] == "quota"
    assert app.stats.get("quota") == 1


async def test_oversized_body_rejected():
    app, _ = _app()
    st, out = _j(app.handle("POST", "/v1/events", body=b"x" * (sapp.MAX_BODY + 1)))
    assert st == 413


# ── 서버는 평문을 갖지 않는다(§5.7) ────────────────────────────────────────

async def test_server_db_holds_no_plaintext():
    """클라이언트가 syncrypto 로 봉인해 올리면, **서버 DB 어디에도** 계정 이메일·
    모델명·토큰 수치의 평문이 남지 않는다. 암호화를 끄는 쪽으로 되돌리면 실패한다."""
    from pytmuxlib import syncrypto
    if not syncrypto.available():
        from run import skip
        skip("cryptography 미설치 — 봉인 경로 미검증")
    app, clock = _app()
    cookie, vault, _ = _enroll(app)
    did, sk = _device(app, cookie)
    k_id, k_enc = syncrypto.derive_keys(b"\x11" * 32)
    acct = syncrypto.acct_id(k_id, "someone@example.com")
    rk = syncrypto.rkey(k_id, "xc", "msg_secret_id:req_1")
    payload = json.dumps({"model": "opus-4.8", "input": 12345,
                          "account_hint": "someone@example.com"}).encode()
    nonce, ct = syncrypto.seal(k_enc, syncrypto.aad(vault, "xc", rk, acct), payload)
    line = json.dumps({"kind": "xc", "rkey": rk, "acct_id": acct,
                       "ct": wa.b64u_encode(ct),
                       "nonce": wa.b64u_encode(nonce)}).encode()
    h = _signed(app, clock, did, sk, "POST", "/v1/events", line)
    assert _j(app.handle("POST", "/v1/events", headers=h, body=line))[1]["accepted"] == 1
    blob = b"".join(bytes(r[0]) if isinstance(r[0], (bytes, bytearray))
                    else str(r[0]).encode()
                    for r in app.conn.execute(
                        "SELECT ct FROM event UNION ALL SELECT acct_id FROM event"
                        " UNION ALL SELECT rkey FROM event"))
    for marker in (b"someone@example.com", b"opus-4.8", b"12345",
                   b"msg_secret_id"):
        assert marker not in blob, marker


# ── 등록 페이지(정적) ──────────────────────────────────────────────────────

async def test_static_page_served_with_strict_csp():
    app, _ = _app()
    status, hdrs, body = app.handle("GET", "/")
    assert status == 200 and hdrs["Content-Type"].startswith("text/html")
    csp = hdrs["Content-Security-Policy"]
    assert "default-src 'none'" in csp
    # 계측(Matomo)을 붙이면서도 **인라인은 끝까지 막는다** — `'unsafe-inline'` 이
    # 들어오면 패스키·1회용 코드 페이지에서 XSS 한 방의 대가가 달라진다.
    assert "'unsafe-inline'" not in csp
    assert "script-src 'self' https://matomo.woojinkim.org" in csp
    assert b"pytmux" in body
    for name in ("enroll.js", "enroll.css", "analytics.js"):
        st, h, b = app.handle("GET", "/static/" + name)
        assert st == 200 and b
    # 화이트리스트 밖·경로 조작은 404(파일이 실제로 있어도 나가지 않는다).
    for bad in ("../db.py", "../../CLAUDE.md", "app.py", "secret.txt"):
        assert app.handle("GET", "/static/" + bad)[0] == 404


async def test_analytics_paths_carry_no_values():
    """계측 경로에 **값이 실리지 않는지** 소스로 못박는다.

    런타임 방어(analytics.js 의 SAFE 정규식)는 이미 있지만, 그것만 믿으면 새 흐름을
    붙이는 사람이 `track("/app/pair/" + code)` 를 쓰고도 조용히 `/app/_rejected` 로
    떨어지는 것을 모른다 — 여기서 **커밋 전에** 잡는다. 리터럴 구간은 소문자·숫자·
    `-`·`/` 뿐이어야 하고(코드는 대문자 HEX 라 형태상 통과 불가), 페어링/복구 코드
    변수를 그 자리에 쓰는 것도 금지다."""
    import re
    root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "tools", "synserver", "static")
    with open(os.path.join(root, "enroll.js"), encoding="utf-8") as f:
        src = f.read()
    lits = re.findall(r'track\(\s*"([^"]*)"', src)
    assert lits, "track() 호출이 하나도 없다 — 계측이 통째로 사라졌는가?"
    for p in lits:
        # 뒤에 슬러그가 이어 붙는 접두(`"/app/" + what`)도 있으므로 빈 꼬리를 허용한다.
        assert re.fullmatch(r"/app/([a-z0-9][a-z0-9/-]*)?", p), p
    # 값이 붙는 자리(문자열 밖의 **식별자**)에 코드·라벨·ID 를 잇지 않았는지.
    # 문자열은 위에서 이미 검증했으므로 지우고 본다(`"recovery-code"` 오탐 방지).
    # 실제로 값이 나가는 통로는 **문자열 이어붙이기**뿐이다(삼항 조건으로 쓰는
    # `VAULT_KEY ? … : …` 는 불리언이라 값이 아니다) — `+` 피연산자만 본다.
    banned = ("code", "label", "device_id", "credentialId", "VAULT_KEY",
              "name", "text", "msg")
    for expr in re.findall(r'track\([^;]*?\)', src, re.S):
        bare = re.sub(r'"[^"]*"', '""', expr)
        operands = (re.findall(r'\+\s*([A-Za-z_$][\w$]*)', bare)
                    + re.findall(r'([A-Za-z_$][\w$]*)\s*\+', bare))
        for tok in operands:
            assert tok not in banned, (tok, expr)
    with open(os.path.join(root, "analytics.js"), encoding="utf-8") as f:
        an = f.read()
    assert "setSiteId" in an and "matomo.woojinkim.org" in an
    assert "/app/_rejected" in an, "경로 화이트리스트 폴백이 사라졌다"


# ── 스레드(실제 HTTP 서버는 요청마다 스레드다) ─────────────────────────────

async def test_handles_requests_from_other_threads():
    """`ThreadingHTTPServer` 는 요청마다 새 스레드를 만든다. 메인 스레드에서 연
    sqlite 연결을 그대로 쓰면 **DB 를 건드리는 모든 엔드포인트가 500** 이 된다
    (실측: 브라우저 로그인이 'internal'). handle() 을 다른 스레드에서 불러 못박는다.

    되돌리면(check_same_thread 기본값) 이 테스트가 실패한다."""
    from pytmuxlib import syncrypto
    if not syncrypto.available():
        from run import skip
        skip("cryptography 미설치 — WebAuthn 서명 경로 미검증(soft dep)")
    import queue
    import threading

    app, clock = _app()
    out = queue.Queue()

    def worker(fn):
        try:
            out.put(("ok", fn()))
        except Exception as e:            # noqa: BLE001
            out.put(("err", repr(e)))

    # ① 등록 한 바퀴를 통째로 다른 스레드에서
    t = threading.Thread(target=worker, args=(lambda: _enroll(app),))
    t.start()
    t.join(20)
    kind, val = out.get_nowait()
    assert kind == "ok", val
    cookie, vault, auth = val

    # ② 기기 등록·이벤트 업로드도 또 다른 스레드에서(각각 새 스레드)
    t = threading.Thread(target=worker, args=(lambda: _device(app, cookie),))
    t.start(); t.join(20)
    kind, val = out.get_nowait()
    assert kind == "ok", val
    did, sk = val

    body = _rec("f1" * 8).encode()
    h = _signed(app, clock, did, sk, "POST", "/v1/events", body)
    t = threading.Thread(target=worker, args=(
        lambda: _j(app.handle("POST", "/v1/events", headers=h, body=body)),))
    t.start(); t.join(20)
    kind, val = out.get_nowait()
    assert kind == "ok", val
    assert val[0] == 200 and val[1]["accepted"] == 1


async def test_concurrent_requests_do_not_corrupt_state():
    """여러 스레드가 동시에 두드려도 멱등·카운트가 어긋나지 않는다(락 직렬화)."""
    import threading

    app, clock = _app()
    cookie, _vault, _ = _enroll(app)
    did, sk = _device(app, cookie)
    results = []
    lock = threading.Lock()

    def push(i):
        body = _rec("%02x" % i * 8).encode()
        h = _signed(app, clock, did, sk, "POST", "/v1/events", body)
        st, out = _j(app.handle("POST", "/v1/events", headers=h, body=body))
        with lock:
            results.append((st, out.get("accepted")))

    ts = [threading.Thread(target=push, args=(i,)) for i in range(1, 9)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(20)
    assert len(results) == 8 and all(r == (200, 1) for r in results), results
    assert sdb.max_seq(app.conn, sdb.session_vault(
        app.conn, cookie["Cookie"].split("=", 1)[1], clock.t)) == 8


# ── 검수 처방 회귀(SYNSERVER_REVIEW_2026-07-23) ─────────────────────────────

async def test_second_vault_blocked_by_default():
    """S-1: 공개 종단에서 아무나 vault 를 만들 수 있으면 그 자체가 자원 고갈이다
    (검수 실측: 인증 없이 50/50 생성). 기본은 **첫 등록만** 열린다."""
    app, _ = _app(open_registration=False)
    _enroll(app)                                  # 최초 1회는 허용
    auth = FakeAuthenticator()
    st, opts = _j(app.handle("POST", "/v1/enroll/options"))
    att, cd = auth.register(wa.b64u_decode(opts["challenge"]))
    st, out = _j(app.handle("POST", "/v1/enroll/verify", body=json.dumps({
        "challenge": opts["challenge"],
        "attestationObject": wa.b64u_encode(att),
        "clientDataJSON": wa.b64u_encode(cd)}).encode()))
    assert st == 401 and out == {"error": "unauthorized"}
    assert sdb.vault_count(app.conn) == 1
    assert app.stats.get("registration_closed") == 1


async def test_bootstrap_token_gate():
    """S-1: 여러 vault 가 필요하면 부트스트랩 토큰으로만 연다(정확히 일치해야)."""
    conn = sdb.connect(":memory:")
    app = sapp.SyncApp(conn, RP_ID, ORIGIN, now=Clock(), bootstrap_token="s3cr3t")

    def try_enroll(hdrs):
        auth = FakeAuthenticator()
        _st, opts = _j(app.handle("POST", "/v1/enroll/options", headers=hdrs))
        att, cd = auth.register(wa.b64u_decode(opts["challenge"]))
        return _j(app.handle("POST", "/v1/enroll/verify", headers=hdrs,
                             body=json.dumps({
                                 "challenge": opts["challenge"],
                                 "attestationObject": wa.b64u_encode(att),
                                 "clientDataJSON": wa.b64u_encode(cd)}).encode()))[0]

    assert try_enroll({}) == 401                       # 토큰 없음
    assert try_enroll({"X-Sync-Bootstrap": "wrong"}) == 401
    assert try_enroll({"X-Sync-Bootstrap": "s3cr3t"}) == 200
    assert try_enroll({"X-Sync-Bootstrap": "s3cr3t"}) == 200   # 여러 개 허용


async def test_unauth_rate_limit():
    """S-1: 미인증 경로는 전역 상한이 있다(터널 뒤라 IP 를 못 믿는다)."""
    app, _ = _app()
    codes = [app.handle("POST", "/v1/auth/options")[0]
             for _ in range(sapp.UNAUTH_BURST + 5)]
    assert codes[0] == 200 and codes[-1] == 429
    assert app.stats.get("unauth_rate")
    # 인증된 경로는 이 상한과 무관하다(같은 창 안에서도 동작).
    assert app.handle("GET", "/v1/health")[0] == 200


async def test_wrong_pairing_guess_does_not_kill_others():
    """S-2: 오답 5회가 **남의 유효 코드**를 지우던 것(실측 3개→0개)."""
    app, _ = _app()
    cookie, _v, _a = _enroll(app)
    codes = [_j(app.handle("POST", "/v1/pairing", headers=cookie))[1]["code"]
             for _ in range(3)]
    for i in range(5):
        app.handle("POST", "/v1/devices", body=json.dumps({
            "pairing_code": "ZZZZ-ZZZZ-%02X" % i,
            "pubkey": wa.b64u_encode(b"\x00" * 32)}).encode())
    assert app.conn.execute("SELECT COUNT(*) FROM pairing").fetchone()[0] == 3
    # 살아남은 코드는 여전히 쓸 수 있다.
    st, out = _j(app.handle("POST", "/v1/devices", body=json.dumps({
        "pairing_code": codes[0], "pubkey": wa.b64u_encode(b"\x01" * 32)}).encode()))
    assert st == 200 and out["device_id"]


async def test_challenge_store_is_bounded():
    """S-3: 미인증 호출만으로 챌린지가 무한히 쌓이던 것(실측 2,000개 상주)."""
    app, _ = _app()
    for _ in range(sapp.MAX_CHALLENGES + 200):
        app._unauth = [0.0, 0]                    # rate limit 은 이 테스트 대상 아님
        app.handle("POST", "/v1/auth/options")
    assert len(app._chal) <= sapp.MAX_CHALLENGES


async def test_quota_rejects_atomically():
    """S-4: 쿼터 초과가 **부분 삽입 + 회계 드리프트 + 열린 트랜잭션**을 남기던 것
    (실측 3행 저장·rows_used=0·in_transaction=True → 쿼터가 영영 안 걸림)."""
    app, clock = _app()
    cookie, vault, _ = _enroll(app)
    did, sk = _device(app, cookie)
    app.conn.execute("UPDATE vault SET quota_rows=3 WHERE vault_id=?", (vault,))
    app.conn.commit()
    body = ("\n".join(_rec("%02x" % i * 8) for i in range(1, 8))).encode()
    h = _signed(app, clock, did, sk, "POST", "/v1/events", body)
    st, out = _j(app.handle("POST", "/v1/events", headers=h, body=body))
    assert st == 507
    assert app.conn.execute("SELECT COUNT(*) FROM event").fetchone()[0] == 0
    assert app.conn.in_transaction is False
    # 쿼터 안쪽 배치는 정상 처리되고 회계도 맞는다.
    body = ("\n".join(_rec("a%01x" % i * 8) for i in range(1, 3))).encode()
    h = _signed(app, clock, did, sk, "POST", "/v1/events", body)
    assert _j(app.handle("POST", "/v1/events", headers=h, body=body))[1]["accepted"] == 2
    row = app.conn.execute("SELECT rows_used, bytes_used FROM vault").fetchone()
    assert row["rows_used"] == 2 and row["bytes_used"] > 0


async def test_byte_quota_enforced():
    """S-8: 행 수만 세면 64KB 레코드로 이론상 0.33TB 까지 쌓인다."""
    app, clock = _app()
    cookie, vault, _ = _enroll(app)
    did, sk = _device(app, cookie)
    app.conn.execute("UPDATE vault SET quota_bytes=100 WHERE vault_id=?", (vault,))
    app.conn.commit()
    body = _rec("b1" * 8, ct=b"x" * 200).encode()
    h = _signed(app, clock, did, sk, "POST", "/v1/events", body)
    st, out = _j(app.handle("POST", "/v1/events", headers=h, body=body))
    assert st == 507 and out["error"] == "quota"
    assert app.conn.execute("SELECT COUNT(*) FROM event").fetchone()[0] == 0


async def test_expired_state_is_purged():
    """S-5: purge_expired 가 아무 데서도 안 불려 nonce/세션/코드가 영구 누적되던 것."""
    app, clock = _app()
    cookie, _v, _a = _enroll(app)
    did, sk = _device(app, cookie)
    body = _rec("c1" * 8).encode()
    h = _signed(app, clock, did, sk, "POST", "/v1/events", body)
    app.handle("POST", "/v1/events", headers=h, body=body)
    app.handle("POST", "/v1/pairing", headers=cookie)
    assert app.conn.execute("SELECT COUNT(*) FROM nonce_seen").fetchone()[0] == 1
    clock.t += 3600                                   # nonce·페어링이 만료될 만큼
    app.handle("GET", "/v1/health")                   # 아무 요청이나 하나
    assert app.conn.execute("SELECT COUNT(*) FROM nonce_seen").fetchone()[0] == 0
    assert app.conn.execute("SELECT COUNT(*) FROM pairing").fetchone()[0] == 0
    # 세션은 수명이 길다(명시적 로그아웃 전까지 유지 — 새로고침으로 안 끊긴다).
    # 그것도 **결국은** 정리된다는 것이 이 회귀의 요지다.
    assert app.conn.execute("SELECT COUNT(*) FROM session").fetchone()[0] == 1
    clock.t += sapp.SESSION_TTL + 10
    app.handle("GET", "/v1/health")
    assert app.conn.execute("SELECT COUNT(*) FROM session").fetchone()[0] == 0


async def test_pull_respects_byte_budget():
    """S-6: 다운로드 응답을 통째로 메모리에 조립하던 것(최대 ~328MB).
    예산에서 잘리면 커서로 이어받는다 — 누락이 아니다."""
    app, clock = _app()
    cookie, _v, _a = _enroll(app)
    did, sk = _device(app, cookie)
    big = b"y" * 60000
    for i in range(1, 6):
        body = _rec("d%01x" % i * 8, ct=big).encode()
        h = _signed(app, clock, did, sk, "POST", "/v1/events", body)
        assert _j(app.handle("POST", "/v1/events", headers=h, body=body))[0] == 200
    old_budget = sapp.PULL_BYTE_BUDGET
    sapp.PULL_BYTE_BUDGET = 200000                    # 2건 남짓만 들어가게
    try:
        h = _signed(app, clock, did, sk, "GET", "/v1/events", b"", "since=0")
        _st, _hd, raw = app.handle("GET", "/v1/events", "since=0", h, b"")
        lines = raw.decode().splitlines()
        assert 0 < len(lines) < 5 and len(raw) < 400000
        last = json.loads(lines[-1])["seq"]
        q = "since=%d" % last
        h = _signed(app, clock, did, sk, "GET", "/v1/events", b"", q)
        _st, _hd, raw2 = app.handle("GET", "/v1/events", q, h, b"")
        assert raw2.decode().strip(), "이어받기가 비었다(잘림이 곧 누락이 됐다)"
    finally:
        sapp.PULL_BYTE_BUDGET = old_budget


async def test_device_limit_per_vault():
    """S-7: 세션 하나로 기기를 무한 등록할 수 있던 것(실측 30개)."""
    app, _ = _app()
    cookie, _v, _a = _enroll(app)
    for _ in range(sdb.MAX_DEVICES):
        app._unauth = [0.0, 0]      # 미인증 상한은 이 테스트의 대상이 아니다(S-1 별도)
        _device(app, cookie)
    app._unauth = [0.0, 0]
    st, pr = _j(app.handle("POST", "/v1/pairing", headers=cookie))
    st, out = _j(app.handle("POST", "/v1/devices", body=json.dumps({
        "pairing_code": pr["code"], "pubkey": wa.b64u_encode(b"\x02" * 32)}).encode()))
    assert st == 409 and out["error"] == "limit"


async def test_logout_drops_session():
    """Q-2: 로그아웃이 없으면 훔친 쿠키가 TTL 동안 유효하다."""
    app, _ = _app()
    cookie, _v, _a = _enroll(app)
    assert _j(app.handle("POST", "/v1/pairing", headers=cookie))[0] == 200
    st, hdrs, _b = app.handle("POST", "/v1/logout", headers=cookie)
    assert st == 200 and "Max-Age=0" in hdrs["Set-Cookie"]
    assert _j(app.handle("POST", "/v1/pairing", headers=cookie))[0] == 401


async def test_session_cookie_uses_host_prefix():
    """Q-3: `__Host-` 접두는 Path=/·Secure·도메인 미지정을 브라우저가 강제한다."""
    app, _ = _app()
    _c, _v, _a = _enroll(app)
    st, hdrs, _b = app.handle("POST", "/v1/auth/options")
    st, opts = _j((st, hdrs, _b))
    assert sapp.COOKIE.startswith("__Host-")


async def test_existing_db_gets_new_columns():
    """`CREATE TABLE IF NOT EXISTS` 는 **기존 테이블을 바꾸지 않는다** — 배포된 서버의
    DB 에 바이트 쿼터 컬럼이 안 생겨 업로드가 500 이 됐다(실기동에서 물림).
    구 스키마 DB 를 열어 컬럼이 채워지고 기존 데이터가 보존되는지 못박는다."""
    import os
    import sqlite3
    import tempfile
    d = tempfile.mkdtemp(prefix="synserver-mig-")
    path = os.path.join(d, "old.db")
    old = sqlite3.connect(path)
    old.executescript(
        "CREATE TABLE vault (vault_id TEXT PRIMARY KEY, created REAL,"
        " quota_rows INTEGER NOT NULL DEFAULT 100, rows_used INTEGER NOT NULL"
        " DEFAULT 7);"
        "INSERT INTO vault (vault_id, created) VALUES ('v1', 1.0);")
    old.commit()
    old.close()

    conn = sdb.connect(path)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(vault)")}
    assert {"quota_bytes", "bytes_used"} <= cols
    row = conn.execute("SELECT * FROM vault").fetchone()
    assert row["vault_id"] == "v1" and row["rows_used"] == 7      # 기존 값 보존
    assert row["quota_bytes"] == sdb.DEFAULT_QUOTA_BYTES and row["bytes_used"] == 0
    assert sdb._migrate(conn) == 0                                 # 멱등
    # 업로드 경로가 실제로 살아 있는지(컬럼 참조 쿼리)까지 확인한다.
    sdb.put_events(conn, "v1", [{"kind": "lim", "rkey": "ab" * 8,
                                 "acct_id": None, "ct": b"x", "nonce": b"n" * 12}],
                   now=1.0)
    assert conn.execute("SELECT bytes_used FROM vault").fetchone()[0] > 0
    conn.close()


# ── 세션 유지(제보: 새로고침하면 로그아웃처럼 보임) ─────────────────────────

async def test_session_survives_reload_until_logout():
    """새로고침은 로그인을 끊지 않는다. 페이지가 `/v1/session` 으로 상태를 되찾고,
    끊는 것은 **명시적 로그아웃**뿐이다."""
    app, clock = _app()
    st, out = _j(app.handle("GET", "/v1/session"))
    # vault_exists 는 화면이 고아 패스키를 만들지 않게 하는 신호다(로그아웃 상태의
    # '새 패스키 만들기' 를 사전 차단).
    assert st == 200 and out == {"authenticated": False, "vault_exists": False}
    cookie, vault, _a = _enroll(app)
    st, out = _j(app.handle("GET", "/v1/session", headers=cookie))
    assert st == 200 and out["authenticated"] is True and out["has_key"] is False
    # "새로고침" = 같은 쿠키로 다시 물어보기. 한참 뒤에도 유효하다(슬라이딩).
    clock.t += 3600
    assert _j(app.handle("GET", "/v1/session", headers=cookie))[1]["authenticated"]
    clock.t += 6 * 24 * 3600
    assert _j(app.handle("GET", "/v1/session", headers=cookie))[1]["authenticated"]
    # 명시적 로그아웃만 끊는다.
    assert _j(app.handle("POST", "/v1/logout", headers=cookie))[0] == 200
    assert _j(app.handle("GET", "/v1/session", headers=cookie))[1] == {
        "authenticated": False, "vault_exists": True}


async def test_session_expires_when_idle():
    """무한정 살아 있지는 않는다 — 활동이 없으면 TTL 이 지나 끊긴다."""
    app, clock = _app()
    cookie, _v, _a = _enroll(app)
    clock.t += sapp.SESSION_TTL + 10
    assert _j(app.handle("GET", "/v1/session", headers=cookie))[1] == {
        "authenticated": False, "vault_exists": True}


async def test_session_state_does_not_leak_vault_id():
    """상태 응답에 vault_id 를 싣지 않는다(필요 없고 노출면만 는다)."""
    app, _ = _app()
    cookie, vault, _a = _enroll(app)
    _st, out = _j(app.handle("GET", "/v1/session", headers=cookie))
    assert vault not in json.dumps(out)


async def test_recovery_link_is_single_use_and_keeps_vault():
    """패스키를 전부 잃으면 로그인도 새 등록도 막힌다(S-1 잠금이 정상 작동한 결과).
    서버를 직접 운영하는 사람만 쓰는 **일회용 복구 링크**로 기존 vault 세션을 연다.

    핵심: 새 vault 를 만들지 **않는다** — 기존 vault 여야 등록된 기기·감싼 키가 산다."""
    app, clock = _app()
    cookie, vault, _a = _enroll(app)
    app.handle("POST", "/v1/logout", headers=cookie)

    def link(t):
        return app.handle("POST", "/v1/recover-link",
                          body=json.dumps({"t": t}).encode())

    assert _j(link("nope"))[0] == 401                                # 토큰 없음
    app.recovery_token = "one-time-secret"
    assert _j(link("wrong"))[0] == 401
    assert _j(link(["one-time-secret"]))[0] == 401                   # 비문자열
    status, hdrs, _b = link("one-time-secret")
    assert status == 200
    sid = hdrs["Set-Cookie"].split(";")[0].split("=", 1)[1]
    assert sdb.session_vault(app.conn, sid, clock.t) == vault        # 같은 vault
    assert sdb.vault_count(app.conn) == 1                            # 새로 안 만듦
    # 토큰은 소모됐다 — 링크가 로그에 남아도 재사용되지 않는다.
    assert _j(link("one-time-secret"))[0] == 401


async def test_recovery_link_get_has_no_side_effect():
    """pytmux-34 #2: GET 은 확인 페이지만 준다. 링크 미리보기 봇이 먼저 열어도 토큰이
    살아 있고 세션 쿠키가 나가지 않는다 — 소모는 POST(`/v1/recover-link`)로만."""
    app, clock = _app()
    _enroll(app)
    app.recovery_token = "one-time-secret"
    status, hdrs, body = app.handle("GET", "/v1/recover", "t=one-time-secret")
    assert status == 200 and "Set-Cookie" not in hdrs, hdrs
    assert b"recover.js" in body and b"one-time-secret" not in body
    assert app.recovery_token == "one-time-secret"                   # 안 소모됨
    st, hdrs, _b = app.handle("GET", "/static/recover.js")
    assert st == 200 and b"/v1/recover-link" in _b
    # POST 경로는 미인증 전역 상한 대상이다(무차별 대입 상한).
    assert ("POST", "/v1/recover-link") in app._UNAUTH_ROUTES
    codes = [app.handle("POST", "/v1/recover-link",
                        body=b'{"t":"x"}')[0] for _ in range(sapp.UNAUTH_BURST + 2)]
    assert codes[-1] == 429


async def test_recovery_token_minimum_length():
    """pytmux-34 #2: 토큰 하나로 vault 세션이 나오므로 짧은 토큰은 기동에서 거부한다."""
    assert sapp.check_recovery_token("") == ""
    tok = "x" * sapp.MIN_RECOVERY_TOKEN
    assert sapp.check_recovery_token(tok) == tok
    try:
        sapp.check_recovery_token("short")
    except ValueError:
        pass
    else:
        raise AssertionError("짧은 복구 토큰을 받아들였다")
    import inspect
    assert "check_recovery_token(" in inspect.getsource(sapp.main)   # 호출부


async def test_enroll_failure_leaves_no_orphan_vault():
    """pytmux-34 #12: vault 를 먼저 만들고 실패하면 고아 vault 가 남아 기본 모드에서
    첫 등록이 영구히 잠겼다. 라벨이 비문자열이면 400 이고 vault 0 개, 정상 재시도는 성공."""
    app, _ = _app(open_registration=False)

    def enroll(label):
        auth = FakeAuthenticator()
        _st, opts = _j(app.handle("POST", "/v1/enroll/options"))
        att, cd = auth.register(wa.b64u_decode(opts["challenge"]))
        return _j(app.handle("POST", "/v1/enroll/verify", body=json.dumps({
            "challenge": opts["challenge"], "label": label,
            "attestationObject": wa.b64u_encode(att),
            "clientDataJSON": wa.b64u_encode(cd)}).encode()))[0]

    assert enroll({"x": 1}) == 400
    assert sdb.vault_count(app.conn) == 0
    # add_passkey 가 예기치 않게 실패해도 방금 만든 vault 는 되돌린다.
    orig = sdb.add_passkey

    def boom(*a, **k):
        raise RuntimeError("disk")
    sdb.add_passkey = boom
    try:
        assert enroll("ok") == 500
    finally:
        sdb.add_passkey = orig
    assert sdb.vault_count(app.conn) == 0
    assert enroll("ok") == 200 and sdb.vault_count(app.conn) == 1


async def test_registration_rejects_unusable_cose_key():
    """pytmux-34 #12: 등록 때 COSE 키를 파싱하지 않으면 쓸 수 없는 키로 첫 vault 를
    차지할 수 있었다."""
    from pytmuxlib import syncrypto
    if not syncrypto.available():
        from run import skip
        skip("cryptography 미설치 — COSE 키 파싱 미검증(soft dep · pytmux-773)")
    import inspect
    src = inspect.getsource(wa.verify_registration)
    assert "_public_key(" in src
    try:
        wa._public_key({1: 2, 3: wa.ALG_ES256, -1: 1, -2: b"\x00" * 31, -3: b"\x00" * 32})
    except wa.WebAuthnError:
        pass
    else:
        raise AssertionError("잘린 EC 좌표를 받아들였다")


async def test_quota_ignores_duplicates():
    """pytmux-34 #13: 쿼터 선판정이 중복 행까지 신규로 세어, 쿼터에 닿은 vault 의 resync
    (전부 중복)가 507 로 영구 정지했다. 이제 신규분만 센다."""
    app, clock = _app()
    cookie, vault, _ = _enroll(app)
    did, sk = _device(app, cookie)
    body = ("\n".join(_rec("e%01x" % i * 8) for i in range(1, 4))).encode()
    h = _signed(app, clock, did, sk, "POST", "/v1/events", body)
    assert _j(app.handle("POST", "/v1/events", headers=h, body=body))[1]["accepted"] == 3
    app.conn.execute("UPDATE vault SET quota_rows=3 WHERE vault_id=?", (vault,))
    app.conn.commit()
    h = _signed(app, clock, did, sk, "POST", "/v1/events", body)      # 같은 배치 재전송
    st, out = _j(app.handle("POST", "/v1/events", headers=h, body=body))
    assert st == 200 and out["accepted"] == 0 and out["ignored"] == 3, out
    # 신규가 한 행이라도 넘치면 여전히 전부 거부(전무)다.
    body2 = body + b"\n" + _rec("f1" * 8).encode()
    h = _signed(app, clock, did, sk, "POST", "/v1/events", body2)
    assert _j(app.handle("POST", "/v1/events", headers=h, body=body2))[0] == 507
    assert app.conn.execute("SELECT COUNT(*) FROM event").fetchone()[0] == 3
    assert app.conn.in_transaction is False


async def test_device_rate_counts_only_verified_requests():
    """pytmux-34 #16: 기기 상한을 서명 검증 전에 깎아, device_id 를 아는 제3자가 나쁜
    서명으로 그 기기의 정상 동기화를 막을 수 있었다."""
    from pytmuxlib import syncrypto
    if not syncrypto.available():
        from run import skip
        skip("cryptography 미설치 — 기기 서명 경로 미검증(soft dep · pytmux-773)")
    from cryptography.hazmat.primitives.asymmetric import ed25519
    app, clock = _app()
    cookie, _v, _a = _enroll(app)
    did, sk = _device(app, cookie)
    evil = ed25519.Ed25519PrivateKey.generate()
    for _ in range(sapp.RATE_BURST + 1):
        h = _signed(app, clock, did, evil, "GET", "/v1/events", b"", "since=0")
        assert app.handle("GET", "/v1/events", "since=0", h, b"")[0] == 401
    h = _signed(app, clock, did, sk, "GET", "/v1/events", b"", "since=0")
    assert app.handle("GET", "/v1/events", "since=0", h, b"")[0] == 200


class _InfiniteBody:
    """무한 본문. read(-1) 은 EOF 까지 = 영원히 — 호출되면 즉시 실패로 드러낸다."""
    def __init__(self):
        self.reads = []

    def read(self, n=-1):
        self.reads.append(n)
        if n is None or n < 0:
            raise AssertionError("rfile.read(%r) — EOF 까지 읽으려 했다" % (n,))
        return b"x" * n


def _raw_handler(app, headers):
    import io
    from email.message import Message
    H = sapp.make_handler(app)
    h = H.__new__(H)
    msg = Message()
    for k, v in headers.items():
        msg[k] = v
    h.headers = msg
    h.rfile = _InfiniteBody()
    h.wfile = io.BytesIO()
    h.path = "/v1/events"
    h.command = "POST"
    h.request_version = "HTTP/1.1"
    h.requestline = "POST /v1/events HTTP/1.1"
    h.client_address = ("127.0.0.1", 0)
    h.close_connection = False
    return h


async def test_http_layer_bounds_body_and_sets_timeout():
    """pytmux-34 #3: `Content-Length: -1` 이 rfile.read(-1)(EOF 까지)로 메모리 상한을
    뚫었고, 소켓 타임아웃이 없어 본문을 안 보내는 연결이 스레드를 무기한 붙들었다."""
    app, _ = _app()
    H = sapp.make_handler(app)
    assert H.timeout and H.timeout <= 60
    for cl, want in (("-1", 400), ("abc", 400), (str(sapp.MAX_BODY + 1), 413)):
        h = _raw_handler(app, {"Content-Length": cl})
        h._run("POST")
        assert h._status == want, (cl, h._status)
        assert h.rfile.reads == [], h.rfile.reads        # 본문을 읽지 않았다
        assert h.close_connection is True
    h = _raw_handler(app, {"Content-Length": "5"})
    h._run("POST")
    assert h.rfile.reads == [5]


async def test_recovery_code_unlocks_without_admin():
    """패스키를 잃으면 **사용자 스스로** 돌아올 길이 있어야 한다(제보: 로컬에서 패스키를
    지우자 로그인도 등록도 막혀 관리자 개입이 필요했다).

    복구 코드는 세션만 준다 — vault 키는 패스키·암호구절이 쥐고 있어 이 코드로는
    기록을 읽지 못한다. 그래서 코드가 새도 데이터는 안전하다."""
    app, clock = _app(open_registration=False)
    auth = FakeAuthenticator()
    st, opts = _j(app.handle("POST", "/v1/enroll/options"))
    att, cd = auth.register(wa.b64u_decode(opts["challenge"]))
    st, out = _j(app.handle("POST", "/v1/enroll/verify", body=json.dumps({
        "challenge": opts["challenge"],
        "attestationObject": wa.b64u_encode(att),
        "clientDataJSON": wa.b64u_encode(cd)}).encode()))
    assert st == 200 and out.get("recovery_code"), out      # 생성 시 1회 발급
    code = out["recovery_code"]
    vault = sdb.vault_count(app.conn)
    assert vault == 1

    # 패스키를 잃은 상황: 로그인 불가 + 새 등록도 잠김(S-1) → 복구 코드로 연다.
    st, out = _j(app.handle("POST", "/v1/recover",
                            body=json.dumps({"code": code}).encode()))
    assert st == 200 and out["recovery_code"] != code       # 1회용 → 새 코드 발급
    new_code = out["recovery_code"]

    # 같은 코드는 재사용되지 않는다(로그·화면에 남아도 안전).
    assert _j(app.handle("POST", "/v1/recover",
                         body=json.dumps({"code": code}).encode()))[0] == 401
    # 새 코드로는 열린다.
    assert _j(app.handle("POST", "/v1/recover",
                         body=json.dumps({"code": new_code}).encode()))[0] == 200
    # 오답은 거부되고 vault 는 그대로다(새로 만들지 않는다).
    assert _j(app.handle("POST", "/v1/recover",
                         body=json.dumps({"code": "AAAA-BBBB"}).encode()))[0] == 401
    assert sdb.vault_count(app.conn) == 1


async def test_recovery_session_can_add_passkey():
    """복구 후 **그 자리에서** 새 패스키를 붙일 수 있어야 잠김이 실제로 풀린다."""
    app, clock = _app(open_registration=False)
    auth = FakeAuthenticator()
    st, opts = _j(app.handle("POST", "/v1/enroll/options"))
    att, cd = auth.register(wa.b64u_decode(opts["challenge"]))
    st, out = _j(app.handle("POST", "/v1/enroll/verify", body=json.dumps({
        "challenge": opts["challenge"],
        "attestationObject": wa.b64u_encode(att),
        "clientDataJSON": wa.b64u_encode(cd)}).encode()))
    code = out["recovery_code"]

    status, hdrs, _b = app.handle("POST", "/v1/recover",
                                  body=json.dumps({"code": code}).encode())
    cookie = {"Cookie": hdrs["Set-Cookie"].split(";")[0]}
    fresh = FakeAuthenticator()
    st, opts = _j(app.handle("POST", "/v1/enroll/options", headers=cookie))
    att, cd = fresh.register(wa.b64u_decode(opts["challenge"]))
    st, out = _j(app.handle("POST", "/v1/enroll/verify", headers=cookie,
                            body=json.dumps({
                                "challenge": opts["challenge"],
                                "attestationObject": wa.b64u_encode(att),
                                "clientDataJSON": wa.b64u_encode(cd)}).encode()))
    assert st == 200, out
    assert sdb.vault_count(app.conn) == 1          # 같은 vault 에 붙었다
    assert len(sdb.list_passkeys(app.conn, sdb.session_vault(
        app.conn, cookie["Cookie"].split("=", 1)[1], clock.t))) == 2


async def test_reenroll_same_machine_replaces_device():
    """같은 머신을 다시 등록하면 **옛 등록을 대체**한다(제보: 재시도할 때마다 유령
    기기가 쌓였다). 다른 머신은 그대로 남아야 한다."""
    app, clock = _app()
    cookie, vault, _a = _enroll(app)

    def enroll_machine(host_id, label):
        from cryptography.hazmat.primitives import serialization as ser
        from cryptography.hazmat.primitives.asymmetric import ed25519
        app._unauth = [0.0, 0]
        _st, pr = _j(app.handle("POST", "/v1/pairing", headers=cookie))
        sk = ed25519.Ed25519PrivateKey.generate()
        pub = sk.public_key().public_bytes(ser.Encoding.Raw, ser.PublicFormat.Raw)
        st, out = _j(app.handle("POST", "/v1/devices", body=json.dumps({
            "pairing_code": pr["code"], "pubkey": wa.b64u_encode(pub),
            "label": label, "host_id": host_id}).encode()))
        assert st == 200, out
        return out["device_id"]

    a1 = enroll_machine("aaaa1111", "mac")
    b1 = enroll_machine("bbbb2222", "surface")
    assert len(sdb.list_devices(app.conn, vault)) == 2

    a2 = enroll_machine("aaaa1111", "mac")        # 같은 머신 재등록
    live = sdb.list_devices(app.conn, vault)
    # 목록에 **잔해가 남지 않는다** — 폐기는 삭제다(제보: '폐기됨' 이 쌓여 읽기 어려움).
    assert {d["device_id"] for d in live} == {a2, b1}, live
    assert sdb.get_device(app.conn, a1) is None   # 옛 등록은 사라짐(요청도 401)

    # host_id 가 없으면(구 클라이언트) 종전대로 각각 남는다 — 판단 근거가 없으므로.
    app._unauth = [0.0, 0]
    _st, pr = _j(app.handle("POST", "/v1/pairing", headers=cookie))
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric import ed25519
    sk = ed25519.Ed25519PrivateKey.generate()
    pub = sk.public_key().public_bytes(ser.Encoding.Raw, ser.PublicFormat.Raw)
    st, _o = _j(app.handle("POST", "/v1/devices", body=json.dumps({
        "pairing_code": pr["code"], "pubkey": wa.b64u_encode(pub)}).encode()))
    assert st == 200
    assert len(sdb.list_devices(app.conn, vault)) == 3


async def test_revoked_device_disappears_from_list():
    """폐기하면 목록에서 **사라진다**(제보: '폐기됨' 항목이 쌓여 무엇이 살아 있는지
    읽기 어려웠다). 인증은 device_id 조회라 지운 기기의 요청은 그대로 401 이다."""
    app, clock = _app()
    cookie, vault, _a = _enroll(app)
    did, sk = _device(app, cookie)
    assert [d["device_id"] for d in sdb.list_devices(app.conn, vault)] == [did]

    assert _j(app.handle("DELETE", "/v1/devices/" + did, headers=cookie))[0] == 200
    assert sdb.list_devices(app.conn, vault) == []
    st, out = _j(app.handle("GET", "/v1/devices", headers=cookie))
    assert st == 200 and out["devices"] == []
    body = _rec("e1" * 8).encode()
    h = _signed(app, clock, did, sk, "POST", "/v1/events", body)
    assert _j(app.handle("POST", "/v1/events", headers=h, body=body))[0] == 401


async def test_a_device_can_list_its_peers_names_but_only_in_its_own_vault():
    """pytmux-517 — 기기 서명으로 `GET /v1/devices` 를 부르면 같은 vault 기기들의
    `host_id`·`label`·`last_seen` **셋만** 온다(기기 id·공개키는 안 온다). 다른 vault 의
    기기는 안 보인다. 세션 갈래는 종전 그대로다(회귀 0)."""
    app, clock = _app()
    cookie_a, _va, _ = _enroll(app)
    did_a, sk_a = _device(app, cookie_a)
    # 둘째 기기(같은 vault · 이름 있음) — 등록 때 `label`·`host_id` 를 보낸다.
    st, out = _j(app.handle("POST", "/v1/pairing", headers=cookie_a, body=b"{}"))
    assert st == 200, out
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric import ed25519
    sk_b = ed25519.Ed25519PrivateKey.generate()
    pub_b = sk_b.public_key().public_bytes(ser.Encoding.Raw, ser.PublicFormat.Raw)
    body = json.dumps({"pairing_code": out["code"], "pubkey": wa.b64u_encode(pub_b),
                       "label": "alienware", "host_id": "ab" * 16}).encode()
    st, out_b = _j(app.handle("POST", "/v1/devices", body=body))
    assert st == 200, out_b
    # 다른 vault 의 기기 하나.
    cookie_c, _vc, _ = _enroll(app)
    did_c, sk_c = _device(app, cookie_c)
    # A 가 기기 서명으로 목록을 받는다 — 같은 vault 둘(A 자신 · B)만, 칸은 셋뿐.
    h = _signed(app, clock, did_a, sk_a, "GET", "/v1/devices", b"", "")
    st, got = _j(app.handle("GET", "/v1/devices", "", h, b""))
    assert st == 200, got
    rows = got["devices"]
    assert len(rows) == 2, rows
    assert all(set(r) == {"host_id", "label", "last_seen"} for r in rows), rows
    assert {r["label"] for r in rows if r["host_id"] == "ab" * 16} == {"alienware"}
    # C(다른 vault)가 부르면 제 vault 것만 — A·B 는 안 보인다.
    h = _signed(app, clock, did_c, sk_c, "GET", "/v1/devices", b"", "")
    st, got = _j(app.handle("GET", "/v1/devices", "", h, b""))
    assert st == 200 and len(got["devices"]) == 1, got
    assert got["devices"][0]["label"] != "alienware"
    # 서명이 틀리면 거절 — 기기 헤더만 있다고 열리지 않는다.
    h = _signed(app, clock, did_a, sk_a, "GET", "/v1/devices", b"", "")
    h["X-Sync-Sig"] = h["X-Sync-Sig"][:-4] + "AAAA"
    assert _j(app.handle("GET", "/v1/devices", "", h, b""))[0] == 401
    # 세션 갈래 회귀 0 — 종전처럼 전부(기기 id 포함).
    st, got = _j(app.handle("GET", "/v1/devices", headers=cookie_a))
    assert st == 200 and len(got["devices"]) == 2 and "device_id" in got["devices"][0]
