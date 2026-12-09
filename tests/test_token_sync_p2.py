"""토큰 동기화 P2 — 클라 워커(limits push/pull) E2E + 검증.

설계 §5.6. **소켓 없이** 클라이언트의 transport 를 서버 앱(`SyncApp.handle`)에 직접
물려 두 머신을 한 프로세스에서 돌린다 — 실제 코드 경로(서명·인가·멱등·복호)는 전부
지나가면서 네트워크 플레이크가 없다.

되돌리면 실패해야 하는 오라클:
  · 화이트리스트 직렬화를 dict 통째 dump 로 바꾸면 → test_payload_is_whitelisted 실패
  · 커서를 실패 시에도 전진시키면 → test_cursor_not_advanced_on_failure 실패
  · import_limits 를 insert_limits(로컬 dedup 가드)로 바꾸면 → test_pull_merges 실패
  · seq 후퇴 방어를 빼면 → test_rejects_server_cursor_rollback 실패(무한 루프 대신)
"""
import json
import os
import sys
import tempfile

import harness  # noqa: F401
from pytmuxlib import syncrypto, usagedb
from pytmuxlib import tokensync

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
from synserver import app as sapp        # noqa: E402
from synserver import db as sdb          # noqa: E402
from synserver import webauthnlib as wa  # noqa: E402

from test_synserver_app import Clock, _enroll, _j   # noqa: E402
from test_synserver_webauthn import FakeAuthenticator, RP_ID, ORIGIN  # noqa: E402


def _server():
    conn = sdb.connect(":memory:")
    clock = Clock()
    return sapp.SyncApp(conn, RP_ID, ORIGIN, now=clock), clock


def _transport(app):
    """클라 transport → 서버 handle 직결(HTTP 계층만 생략)."""
    def send(method, path, query="", body=b"", headers=None):
        return app.handle(method, path, query, headers or {}, body or b"")
    return send


class Machine:
    """머신 하나 = 토큰 DB + 동기화 클라이언트."""

    def __init__(self, app, clock, code, master=None):
        self.dir = tempfile.mkdtemp(prefix="pytmux-sync-m-")
        self.conn = usagedb.connect(os.path.join(self.dir, "tokens.db"))
        if master is not None:
            syncrypto.save_master(os.path.join(self.dir, "sync_vault.key"), master)
        self.cli = tokensync.SyncClient(self.conn, self.dir, _transport(app),
                                        now=clock)
        self.cli.enroll(code)

    def add_limits(self, ts, pct, account="me@example.com", source="probe"):
        usagedb.insert_limits(self.conn, {
            "ts": ts, "account": account, "session_pct": pct,
            "session_reset": "3am", "week_all_pct": pct // 2,
            "source": source}, host=self.cli.host_id)


def _pair_code(app, cookie):
    return _j(app.handle("POST", "/v1/pairing", headers=cookie))[1]["code"]


def _two_machines():
    """같은 vault·같은 마스터 키를 쓰는 머신 2대(= 같은 사람의 노트북/데스크톱)."""
    app, clock = _server()
    cookie, _vault, _auth = _enroll(app)
    m1 = Machine(app, clock, _pair_code(app, cookie))
    master = syncrypto.load_or_create_master(
        os.path.join(m1.dir, "sync_vault.key"))
    m2 = Machine(app, clock, _pair_code(app, cookie), master=master)
    return app, clock, m1, m2


# ── 순수 함수(직렬화·검증) ─────────────────────────────────────────────────

async def test_payload_is_whitelisted():
    """전송 레코드는 **정해진 필드만** 싣는다 — 나중에 컬럼이 늘어도 조용히 새 필드가
    새 나가지 않게(§8.1)."""
    row = {"ts": 100.0, "account": "a@b.c", "session_pct": 10,
           "session_reset": "3am", "week_all_pct": 5, "week_all_reset": None,
           "week_sonnet_pct": None, "week_sonnet_reset": None,
           "source": "probe", "host": None,
           "secret_new_column": "이건 나가면 안 된다"}
    out = tokensync._limits_payload(row, "hostA")
    assert set(out) == set(tokensync._LIM_FIELDS) | {"v"}
    assert "secret_new_column" not in out
    assert out["host"] == "hostA"          # host 없으면 자기 것으로 채움
    assert json.dumps(out)                 # 직렬화 가능


async def test_validate_rejects_adversarial():
    now = 1_000_000.0
    ok = {"v": 1, "ts": now, "source": "probe", "account": "a@b.c",
          "session_pct": 42, "host": "h1"}
    assert tokensync._validate_limits(dict(ok), now)["session_pct"] == 42
    bad = [
        dict(ok, v=2),                                  # 버전 불일치
        dict(ok, ts=now + 400 * 24 * 3600),             # 미래 창 밖
        dict(ok, ts=now - 400 * 24 * 3600),             # 과거 창 밖
        dict(ok, ts="어제"),                             # 타입
        dict(ok, session_pct=-1),                       # 음수
        dict(ok, session_pct=10 ** 9),                  # 거대값
        dict(ok, session_pct=True),                     # bool 은 숫자가 아니다
        dict(ok, source=""),                            # 빈 source
        dict(ok, source="x" * 100),                     # 과장 길이
        dict(ok, account="a" * 500),
        dict(ok, host="h" * 100),
        dict(ok, session_reset=123),                    # 타입
        "문자열",
    ]
    for b in bad:
        assert tokensync._validate_limits(b, now) is None, b


# ── E2E: 머신 2대 ──────────────────────────────────────────────────────────

async def test_push_pull_merges_between_machines():
    app, clock, m1, m2 = _two_machines()
    m1.add_limits(1_000_000.0, 40)
    m1.add_limits(1_000_100.0, 55)
    up = m1.cli.push_limits()
    assert up["sent"] == 2 and up["accepted"] == 2
    down = m2.cli.pull()
    assert down["merged"] == 2 and down["rejected"] == 0
    rows = usagedb.query_limits(m2.conn)
    assert sorted(r["session_pct"] for r in rows) == [40, 55]
    # 원산지 host 가 보존된다(누가 관측했는지 잃지 않는다).
    hosts = {r["host"] for r in m2.conn.execute("SELECT host FROM limits")}
    assert hosts == {m1.cli.host_id}


async def test_pull_is_idempotent_and_resumes():
    app, clock, m1, m2 = _two_machines()
    m1.add_limits(1_000_000.0, 40)
    m1.cli.push_limits()
    assert m2.cli.pull()["merged"] == 1
    assert m2.cli.pull()["merged"] == 0            # 커서 재개 — 중복 0
    assert usagedb.limits_count(m2.conn) == 1
    # 커서를 0 으로 되돌려 전량 재수신해도 행이 늘지 않는다(lkey 멱등).
    usagedb.set_sync_remote(m2.conn, tokensync.SyncClient.REMOTE, cursor="0")
    assert m2.cli.pull()["merged"] == 0
    assert usagedb.limits_count(m2.conn) == 1


async def test_push_does_not_echo_foreign_rows():
    """받은 행을 되돌려 보내지 않는다(무한 왕복 방지)."""
    app, clock, m1, m2 = _two_machines()
    m1.add_limits(1_000_000.0, 40)
    m1.cli.push_limits()
    m2.cli.pull()
    up = m2.cli.push_limits()
    assert up["sent"] == 0


async def test_own_rows_are_skipped_on_pull():
    app, clock, m1, m2 = _two_machines()
    m1.add_limits(1_000_000.0, 40)
    m1.cli.push_limits()
    before = usagedb.limits_count(m1.conn)
    out = m1.cli.pull()                 # 자기가 올린 것을 도로 받음
    assert out["merged"] == 0 and usagedb.limits_count(m1.conn) == before


async def test_account_whitelist_limits_what_leaves():
    app, clock, m1, m2 = _two_machines()
    m1.cli.accounts = ("work@corp.com",)
    m1.add_limits(1_000_000.0, 40, account="personal@example.com")
    m1.add_limits(1_000_100.0, 41, account="work@corp.com")
    up = m1.cli.push_limits()
    assert up["sent"] == 1
    m2.cli.pull()
    accts = {r["account"] for r in m2.conn.execute("SELECT account FROM limits")}
    assert accts == {"work@corp.com"}


# ── 실패 경로 ──────────────────────────────────────────────────────────────

async def test_cursor_not_advanced_on_failure():
    """업로드가 거부되면 커서를 전진시키지 않는다 — 그게 곧 재시도 큐다."""
    app, clock, m1, m2 = _two_machines()
    m1.add_limits(1_000_000.0, 40)
    m1.cli.transport = lambda *a, **kw: (503, {}, b'{"error":"down"}')
    try:
        m1.cli.push_limits()
    except tokensync.SyncError:
        pass
    else:
        raise AssertionError("실패가 조용히 성공으로 처리됐다")
    assert usagedb.get_export_cursor(m1.conn, "limits") == 0
    m1.cli.transport = _transport(app)
    assert m1.cli.push_limits()["accepted"] == 1     # 다음 주기에 그대로 올라간다


async def test_rejects_server_cursor_rollback():
    """서버가 seq 를 되돌리면 무한 pull 대신 **중단**한다(§9.11)."""
    app, clock, m1, m2 = _two_machines()
    m1.add_limits(1_000_000.0, 40)
    m1.cli.push_limits()
    m2.cli.pull()
    def bad(method, path, query="", body=b"", headers=None):
        if method == "GET":
            line = json.dumps({"seq": 1, "kind": "lim", "rkey": "aa",
                               "acct_id": None, "ct": "AAAA", "nonce": "AAAA"})
            return 200, {}, (line + "\n").encode()
        return app.handle(method, path, query, headers or {}, body or b"")
    m2.cli.transport = bad
    try:
        m2.cli.pull()
    except tokensync.SyncError as e:
        assert "커서" in str(e)
    else:
        raise AssertionError("커서 후퇴를 통과시켰다")


async def test_forged_records_are_rejected_without_polluting_db():
    """악성 서버가 조작 레코드를 돌려줘도 AEAD 가 전부 거른다(DB 무오염)."""
    app, clock, m1, m2 = _two_machines()
    other = syncrypto.gen_master()
    k_id, k_enc = syncrypto.derive_keys(other)      # 남의 키로 만든 레코드
    rk = syncrypto.rkey(k_id, "lim", "x")
    nonce, ct = syncrypto.seal(k_enc, syncrypto.aad("", "lim", rk, None),
                               json.dumps({"v": 1, "ts": 1_000_000.0,
                                           "source": "evil",
                                           "session_pct": 99}).encode())
    def evil(method, path, query="", body=b"", headers=None):
        if method == "GET":
            line = json.dumps({"seq": 7, "kind": "lim", "rkey": rk,
                               "acct_id": None,
                               "ct": tokensync._b64u(ct),
                               "nonce": tokensync._b64u(nonce)})
            return 200, {}, (line + "\n").encode()
        return app.handle(method, path, query, headers or {}, body or b"")
    m2.cli.transport = evil
    out = m2.cli.pull()
    assert out["merged"] == 0 and out["rejected"] == 1
    assert usagedb.limits_count(m2.conn) == 0
    st = usagedb.get_sync_remote(m2.conn, tokensync.SyncClient.REMOTE)
    assert st["last_err"]                    # 사유가 남는다(조용한 실패 금지)


async def test_not_enrolled_is_its_own_error():
    if not syncrypto.available():
        from run import skip
        skip("cryptography 미설치 — push_limits 의 로컬 봉인이 NotEnrolled 판정보다 먼저 실행됨")
    app, clock = _server()
    d = tempfile.mkdtemp(prefix="pytmux-sync-n-")
    conn = usagedb.connect(os.path.join(d, "t.db"))
    cli = tokensync.SyncClient(conn, d, _transport(app), now=clock)
    usagedb.insert_limits(conn, {"ts": 1_000_000.0, "account": "a@b.c",
                                 "session_pct": 1, "source": "probe"},
                          host=cli.host_id)
    try:
        cli.push_limits()
    except tokensync.NotEnrolled:
        pass
    else:
        raise AssertionError("미등록인데 통과했다")


async def test_plaintext_mode_is_refused():
    """`token_sync_encrypt=off` 는 아직 구현하지 않았다 — **조용히 평문을 올리지
    않고** 거부한다(설계 권고는 on 고정)."""
    app, clock, m1, _m2 = _two_machines()
    m1.cli.encrypt = False
    m1.add_limits(1_000_000.0, 40)
    try:
        m1.cli.push_limits()
    except tokensync.SyncError as e:
        assert "평문" in str(e)
    else:
        raise AssertionError("평문 업로드가 통과했다")


# ── 워커(비동기) ───────────────────────────────────────────────────────────

async def test_worker_skips_when_off_and_never_blocks_loop():
    """설정이 off 면 클라이언트를 만들지도 않는다. 그리고 켜졌을 때 블로킹 작업은
    **executor** 로 나간다(이벤트 루프에서 직접 부르면 서버가 멈춘다)."""
    import asyncio
    import threading

    def stop_after(n, log):
        """N 번 자면 워커를 취소한다 — running 플래그로 멈추면 상속·인스턴스 함정에
        걸려 테스트가 무한 루프가 된다(실제로 한 번 물렸다)."""
        async def _sleep(secs):
            log.append(secs)
            if len(log) >= n:
                raise asyncio.CancelledError
        return _sleep

    class OffServer:
        running = True
        token_sync = "off"
        token_sync_url = ""
        token_sync_sec = 30

    made, slept = [], []
    try:
        await tokensync.run_worker(OffServer(),
                                   make_client=lambda s: made.append(s),
                                   sleep=stop_after(2, slept))
    except asyncio.CancelledError:
        pass
    assert made == [] and slept == [30, 30]

    class OnServer(OffServer):
        token_sync = "server"
        token_sync_url = "https://x"

    main_thread = threading.get_ident()
    seen, slept2 = [], []

    class FakeClient:
        def require_sync_schema(self):
            seen.append(threading.get_ident())

        def push_limits(self):
            seen.append(threading.get_ident())
            return {"sent": 0}

        def pull(self):
            return {"merged": 0}

    try:
        await tokensync.run_worker(OnServer(), make_client=lambda s: FakeClient(),
                                   sleep=stop_after(1, slept2))
    except asyncio.CancelledError:
        pass
    assert seen and all(t != main_thread for t in seen), "루프 스레드에서 블로킹했다"


async def test_worker_records_error_and_backs_off():
    import asyncio

    class FakeServer:
        running = True
        token_sync = "server"
        token_sync_url = "https://x"
        token_sync_sec = 60

        def __init__(self):
            self.logged = []

        def _log_error(self, m):
            self.logged.append(m)

    srv = FakeServer()
    slept = []

    async def fake_sleep(n):
        slept.append(n)
        if len(slept) >= 3:
            raise asyncio.CancelledError

    def boom(_s):
        raise tokensync.SyncError("서버에 닿지 못했습니다")

    try:
        await tokensync.run_worker(srv, make_client=boom, sleep=fake_sleep)
    except asyncio.CancelledError:
        pass
    assert srv.logged and "token_sync" in srv.logged[0]
    assert slept[1] > slept[0]           # 지수 백오프
    assert max(slept) <= 3600


async def test_missing_crypto_backs_off_without_logging_a_traceback():
    """`cryptography` 미설치는 **설정 상태**지 서버 크래시가 아니다 — error.log 를
    안 건드린다(백오프는 그대로).

    error.log 는 "데몬이 조용히 터졌다"를 찾는 자리라 전 스위트의 teardown 가드가
    거기 쌓인 트레이스백을 실패로 읽는다. 매 주기 다시 나는 설치 안내가 거기 쌓이면
    ①무관한 테스트가 떨어지고(GHA ubuntu 3.12 · cryptography 없는 3.11 실측)
    ②진짜 크래시가 그 사이에 묻힌다."""
    import asyncio

    class FakeServer:
        running = True
        token_sync = "server"
        token_sync_url = "https://x"
        token_sync_sec = 60

        def __init__(self):
            self.logged = []

        def _log_error(self, m):
            self.logged.append(m)

    srv = FakeServer()
    slept = []

    async def fake_sleep(n):
        slept.append(n)
        if len(slept) >= 3:
            raise asyncio.CancelledError

    def no_crypto(_s):
        raise syncrypto.SyncCryptoUnavailable(syncrypto.INSTALL_HINT)

    try:
        await tokensync.run_worker(srv, make_client=no_crypto, sleep=fake_sleep)
    except asyncio.CancelledError:
        pass
    assert srv.logged == [], "선택 의존성 미설치를 error.log 에 적었다: %r" % srv.logged
    assert slept[1] > slept[0], "그래도 백오프는 해야 한다(매 30s 재시도 금지)"


async def test_unreachable_server_backs_off_without_logging_a_traceback():
    """**닿지 못한 것**은 이 상자 밖의 일시 상태다 — error.log 를 안 건드린다
    (pytmux-474 ⓐ).

    ⚠ 값이 큰 이유: `token_sync_url` 의 기본값이 **실 주소**라(`default_sync_url`)
    등록조차 안 한 상자도 매 주기 이 길을 지난다. 네트워크가 잠깐 흔들리기만 해도
    트레이스백이 쌓이고, 그러면 서버 예외 가드가 그것을 "조용한 서버 크래시"로 읽어
    **무관한 테스트를 떨군다** — 실제로 QA T3 의 여섯 스텝이 그런 한 건을 S1 로
    신고했다. 사유는 남는다(패널이 읽는 last_err).

    ⛔ **닿았는데 실패한 것은 여전히 로그로 간다** — 아래에서 같이 잰다. 그 갈림이
       없으면 이 고침은 "동기화 실패를 통째로 감추기"가 된다."""
    import asyncio

    class FakeServer:
        running = True
        token_sync = "server"
        token_sync_url = "https://x"
        token_sync_sec = 60

        def __init__(self):
            self.logged = []

        def _log_error(self, m):
            self.logged.append(m)

    async def drive(boom):
        srv, slept = FakeServer(), []

        async def fake_sleep(n):
            slept.append(n)
            if len(slept) >= 3:
                raise asyncio.CancelledError

        try:
            await tokensync.run_worker(srv, make_client=boom, sleep=fake_sleep)
        except asyncio.CancelledError:
            pass
        return srv, slept

    def unreachable(_s):
        raise tokensync.SyncUnreachable("서버 응답 시간 초과 — 네트워크·서버 상태 확인")

    srv, slept = await drive(unreachable)
    assert srv.logged == [], "닿지 못한 것을 error.log 에 적었다: %r" % srv.logged
    assert slept[1] > slept[0], "그래도 백오프는 해야 한다"

    # 대조군 — 닿았는데 실패한 것(HTTP 상태·응답 형식)은 **로그가 필요하다**.
    def http_500(_s):
        raise tokensync.SyncError("업로드 실패(HTTP 500)")

    srv2, _ = await drive(http_500)
    assert srv2.logged, "닿았는데 실패한 것까지 조용히 넘겼다 — 갈림이 무너졌다"


async def test_transport_raises_unreachable_not_bare_sync_error():
    """부류를 **타입으로** 말한다 — 문구로 가르면 워커가 구분할 길이 없다."""
    send = tokensync.http_transport("https://127.0.0.1:1")   # 아무도 안 듣는 포트
    try:
        send("GET", "/v1/health")
    except tokensync.SyncUnreachable as e:
        assert "확인" in str(e) or "서버" in str(e), str(e)
    except Exception as e:                                   # noqa: BLE001
        raise AssertionError(
            "닿지 못한 것을 %s 로 던졌다 — 워커가 조용한 갈래로 못 보낸다"
            % type(e).__name__)
    else:
        raise AssertionError("127.0.0.1:1 에 닿았다고 한다(시험 전제가 깨졌다)")


async def test_client_for_settles_the_db_migration_before_the_worker_thread():
    """`_client_for` 는 워커가 일을 executor 로 밀기 **전에** 서버의 토큰 DB 연결을
    확정시킨다(pytmux-474 의 근본 고침).

    안 하면 두 경쟁이 남는다(둘 다 실측):
      ⑴ 마이그레이션이 <home>/db 로 72MB 를 복사하는 **도중** 워커 스레드가 그 경로를
         열어 `database disk image is malformed` → error.log 트레이스백.
      ⑵ 역경쟁 — 워커가 먼저 이겨 **빈 DB** 를 만들면 마이그레이션의 멱등 가드가
         걸려 이력이 영영 안 따라온다(격리 홈에서 4KB 빈 파일을 실측).
    """
    import os
    import tempfile

    d = tempfile.mkdtemp()
    order = []

    class FakeServer:
        token_sync_url = "https://x"
        token_sync_accounts = ""
        token_sync_encrypt = True

        @property
        def tokens_db_path(self):
            order.append("path")
            return os.path.join(d, "claude-tokens.db")

        def _migrate_legacy_db(self, path):
            order.append("migrate")

        def _tokens_db_conn(self):          # 대조군 — 여기까지 열면 안 된다
            order.append("connect")
            return None

    tokensync._client_for(FakeServer())
    assert "migrate" in order, \
        "_client_for 가 이전을 확정 안 하고 지나갔다 — 워커 스레드가 그것과 경쟁한다"
    assert "connect" not in order, \
        ("연결까지 열었다 — 토큰 DB 의 최초 사용 시점이 기동으로 당겨져 레거시 JSONL "
         "임포트·연결 실패 진단의 시점 단언이 깨진다: %r" % order)


async def test_readonly_db_backs_off_without_logging_a_traceback():
    """읽기 전용 토큰 DB 도 **환경 상태**다 — error.log 를 안 건드린다(pytmux-124).

    p4 워크스페이스는 열지 않은 파일을 읽기 전용으로 둔다. 그 자리에 DB 가 있으면
    push 의 첫 쓰기(backfill_limits_lkey)부터 전부 같은 예외라 **매 주기** 다시 난다 —
    cryptography 미설치와 똑같은 모양이고, 그래서 처방도 같다(사유는 남기고
    트레이스백은 안 쌓는다). 락(`database is locked`)은 여기 안 걸린다: 그건 재시도로
    풀리는 일이고 안 풀리면 진짜 신호다."""
    import asyncio
    import sqlite3

    class FakeServer:
        running = True
        token_sync = "server"
        token_sync_url = "https://x"
        token_sync_sec = 60

        def __init__(self):
            self.logged = []

        def _log_error(self, m):
            self.logged.append(m)

    async def run(exc):
        srv, slept = FakeServer(), []

        async def fake_sleep(n):
            slept.append(n)
            if len(slept) >= 3:
                raise asyncio.CancelledError

        def boom(_s):
            raise exc

        try:
            await tokensync.run_worker(srv, make_client=boom, sleep=fake_sleep)
        except asyncio.CancelledError:
            pass
        return srv, slept

    srv, slept = await run(
        sqlite3.OperationalError("attempt to write a readonly database"))
    assert srv.logged == [], "읽기 전용 DB 를 error.log 에 적었다: %r" % srv.logged
    assert slept[1] > slept[0], "그래도 백오프는 해야 한다"
    # 같은 예외형의 다른 사유는 여전히 진짜 실패로 남는다(가드를 넓히면 이게 깨진다).
    srv2, _ = await run(sqlite3.OperationalError("database is locked"))
    assert srv2.logged and "token_sync" in srv2.logged[0], \
        "락까지 조용히 삼켰다 — 진짜 실패가 묻힌다"


def test_sync_url_is_judged_by_the_parsed_host():
    """접두 일치가 `http://localhost.evil.com` 을 통과시키던 것(pytmux-34 인프라 #14)."""
    ok = tokensync._check_sync_url
    assert ok("https://sync.example.org/") == "https://sync.example.org"
    assert ok("http://localhost:8080") == "http://localhost:8080"
    assert ok("http://127.0.0.1:9") == "http://127.0.0.1:9"
    for bad in ("http://localhost.evil.com", "http://127.0.0.1.evil.com",
                "http://example.org", "ftp://x"):
        try:
            ok(bad)
        except tokensync.SyncError:
            continue
        raise AssertionError("평문 원격 주소를 받아들였다: %s" % bad)
    with harness.patched(tokensync.os, environ=dict(tokensync.os.environ,
                                                    PYTMUX_TOKEN_SYNC_URL="http://evil.example")):
        assert tokensync.default_sync_url() == "", "나쁜 env 주소에서 실 서버로 폴백했다"


def test_scratch_homes_do_not_sync_unless_a_url_is_explicit():
    env = {k: v for k, v in tokensync.os.environ.items()
           if k not in ("PYTMUX_TOKEN_SYNC_URL", "PYTMUX_TOKENS_DB", "PYTMUX_NO_DB_MIGRATE")}
    with harness.patched(tokensync.os, environ=dict(env, PYTMUX_NO_DB_MIGRATE="1")):
        assert tokensync._sync_disabled_by_env()
    with harness.patched(tokensync.os, environ=dict(env, PYTMUX_TOKENS_DB="x.db",
                                                    PYTMUX_TOKEN_SYNC_URL="https://a.b")):
        assert not tokensync._sync_disabled_by_env()
    with harness.patched(tokensync.os, environ=env):
        assert not tokensync._sync_disabled_by_env()


def test_an_unreadable_device_key_is_not_regenerated():
    """읽기 실패(백신의 일시 잠금 등)에 새 키로 덮어쓰면 서버 공개키와 어긋나 영구 401
    이었다(pytmux-34 인프라 #4) — 실패로 올리고 파일은 그대로 둔다."""
    from pytmuxlib import syncrypto
    if not syncrypto.available():
        from run import skip
        skip("cryptography 미설치 — 기기 키 읽기 경로 미검증(soft dep · pytmux-773)")
    d = tempfile.mkdtemp(prefix="pytmux-devkey-")
    path = os.path.join(d, "sync_device.key")
    with open(path, "wb") as f:
        f.write(b"k" * 32)
    cli = tokensync.SyncClient(None, d, None)
    real_open = open

    def flaky(p, *a, **k):
        if str(p) == path:
            raise PermissionError("locked by AV")
        return real_open(p, *a, **k)
    import builtins
    with harness.patched(builtins, open=flaky):
        try:
            cli._device_key()
        except tokensync.SyncError:
            pass
        else:
            raise AssertionError("읽기 실패인데 키를 새로 만들었다")
    with open(path, "rb") as f:
        assert f.read() == b"k" * 32, "기기 키 파일이 덮어써졌다"


async def test_a_revoked_device_is_a_state_not_a_traceback():
    """401(기기 폐기)·429·507 은 사용자 행동이 필요한 상태다(pytmux-34 인프라 #11)."""
    import asyncio

    class FakeServer:
        running = True
        token_sync = "server"
        token_sync_url = "https://x"
        token_sync_sec = 60

        def __init__(self):
            self.logged = []

        def _log_error(self, m):
            self.logged.append(m)

    srv, slept = FakeServer(), []

    async def fake_sleep(n):
        slept.append(n)
        if len(slept) >= 2:
            raise asyncio.CancelledError

    def boom(_s):
        tokensync._raise_http(401, b'{"error":"revoked"}', "업로드")
    try:
        await tokensync.run_worker(srv, make_client=boom, sleep=fake_sleep)
    except asyncio.CancelledError:
        pass
    assert srv.logged == [], srv.logged


def _legacy_db(path):
    """v9 이전 모양의 토큰 DB — 지금 스키마에서 동기화 칼럼만 걷어 user_version 8 로."""
    import sqlite3
    usagedb.connect(path).close()
    c = sqlite3.connect(path)
    c.execute("DROP INDEX IF EXISTS ux_limits_lkey")
    c.execute("DROP INDEX IF EXISTS ix_xc_host")
    for table, col in usagedb.SYNC_COLUMNS:
        c.execute(f"ALTER TABLE {table} DROP COLUMN {col}")
    c.execute("PRAGMA user_version=8")
    c.commit()
    c.close()


async def test_half_migrated_db_is_a_state_not_a_traceback():
    """사다리를 덜 오른 토큰 DB 위에서 동기화 한 바퀴가 `no such column: lkey`
    트레이스백을 쌓지 않는다(pytmux-546) — 사유(그 DB 경로 포함)만 남기고 다음 주기로.

    종전: `_sync_once` → `push_limits` → `backfill_limits_lkey` 의 첫 SELECT 가
    OperationalError 로 죽고, 워커가 그것을 error.log 트레이스백으로 남겨 서버 예외
    가드가 **무관한 시험**(test_client·test_compose_prompt·test_remote …)을 첫 시도에
    떨궜다. 되돌리면: `_sync_once` 의 `require_sync_schema` 를 지우면 ⑵가,
    워커의 `SchemaNotReady` 갈래를 지우면 ⑶이 떨어진다."""
    import asyncio
    import sqlite3

    # ⑴ 사다리가 다시 오를 수 있으면 그 자리에서 고친다 — 사유도 안 남긴다.
    d = tempfile.mkdtemp(prefix="pytmux-546-")
    p = os.path.join(d, "tokens.db")
    _legacy_db(p)
    conn = sqlite3.connect(p)
    conn.row_factory = sqlite3.Row
    assert usagedb.missing_sync_columns(conn), "시험 전제: 칼럼이 없어야 한다"
    tokensync.SyncClient(conn, d, None).require_sync_schema()
    assert usagedb.missing_sync_columns(conn) == []
    conn.close()

    # ⑵ 못 오르면(락 등) `SchemaNotReady` — 메시지가 **그 파일**을 말한다.
    p2 = os.path.join(d, "stuck.db")
    _legacy_db(p2)
    conn2 = sqlite3.connect(p2)
    conn2.row_factory = sqlite3.Row

    def locked(_c):
        raise sqlite3.OperationalError("database is locked")

    with harness.patched(usagedb, _ensure_schema=locked):
        try:
            tokensync._sync_once(tokensync.SyncClient(conn2, d, None))
        except tokensync.SchemaNotReady as e:
            assert "lkey" in str(e) and "stuck.db" in str(e), str(e)
        else:
            raise AssertionError("덜 오른 DB 를 push 까지 끌고 갔다")
    conn2.close()

    # ⑶ 워커는 그것을 **상태**로 다룬다 — error.log 에 안 적고 백오프한다.
    class FakeServer:
        running = True
        token_sync = "server"
        token_sync_url = "https://x"
        token_sync_sec = 60

        def __init__(self):
            self.logged = []

        def _log_error(self, m):
            self.logged.append(m)

    srv, slept = FakeServer(), []

    async def fake_sleep(n):
        slept.append(n)
        if len(slept) >= 3:
            raise asyncio.CancelledError

    def boom(_s):
        raise tokensync.SchemaNotReady("토큰 DB 스키마가 덜 올랐습니다(limits.lkey 없음)")

    try:
        await tokensync.run_worker(srv, make_client=boom, sleep=fake_sleep)
    except asyncio.CancelledError:
        pass
    assert srv.logged == [], "덜 오른 DB 를 error.log 트레이스백으로 남겼다: %r" % srv.logged
    # 일시 상태라 지수 백오프를 안 탄다 — 다음 주기에 곧바로 다시 본다.
    assert slept[0] == slept[1] == 60, slept


# ── 설정 경로(켜는 방법이 코드 안에 있어야 한다) ────────────────────────────

async def test_configure_persists_and_validates_url():
    """opts.json 직접 편집은 서버가 다음 저장 때 덮어쓴다 — 그래서 설정 변경은
    configure() 를 지나야 하고, 여기서 opts 영속까지 끝나야 한다."""
    if not syncrypto.available():
        from run import skip
        skip("cryptography 미설치 — configure(mode=server) 가 설계상 즉시 거부")
    saved = []

    class S:
        token_sync = "off"
        token_sync_url = ""
        token_sync_sec = 300
        token_sync_accounts = ""
        token_sync_encrypt = True

        def _save_opts(self):
            saved.append(True)

    s = S()
    st = tokensync.configure(s, mode="server",
                             url="https://sync.example.org/")
    assert st["mode"] == "server"
    assert s.token_sync_url == "https://sync.example.org"      # 끝 / 제거
    assert saved, "opts 영속이 안 됐다"
    # 평문 http 는 거부 — 가명·암호문·메타가 그대로 노출되고 패스키도 못 쓴다.
    for bad in ("http://sync.example.org", "ftp://x", "//sync.example.org"):
        try:
            tokensync.configure(s, url=bad)
        except tokensync.SyncError:
            continue
        raise AssertionError("평문/이상 URL 이 통과했다: %s" % bad)
    # localhost 는 개발용 예외.
    tokensync.configure(s, url="http://localhost:8788")
    assert s.token_sync_url == "http://localhost:8788"
    # 모드 값 검증
    try:
        tokensync.configure(s, mode="maybe")
    except tokensync.SyncError:
        pass
    else:
        raise AssertionError("알 수 없는 모드가 통과했다")
    # 주기는 하한이 있다(너무 잦은 폴링 방지).
    assert tokensync.configure(s, sec=1)["sec"] == 30


async def test_configure_clears_stale_error():
    """설정을 바꾸면 옛 실패 사유는 사실이 아니다 — status 가 고쳐진 뒤에도 옛 오류를
    보여 주면 사용자가 고장으로 오해한다(실기동에서 그랬다)."""
    if not syncrypto.available():
        from run import skip
        skip("cryptography 미설치 — configure(mode=server) 가 설계상 즉시 거부")
    d = tempfile.mkdtemp(prefix="pytmux-sync-cfg-")
    conn = usagedb.connect(os.path.join(d, "t.db"))
    usagedb.set_sync_remote(conn, tokensync.SyncClient.REMOTE,
                            last_err="옛날 오류")

    class S:
        token_sync = "off"
        token_sync_url = ""
        token_sync_sec = 300
        token_sync_accounts = ""
        token_sync_encrypt = True
        _tokens_db = conn

        def _save_opts(self):
            pass

    tokensync.configure(S(), mode="server", url="https://sync.example.org")
    st = usagedb.get_sync_remote(conn, tokensync.SyncClient.REMOTE)
    assert st["last_err"] is None, st


# ── 검수 처방 회귀(SYNSERVER_REVIEW_2026-07-23) ─────────────────────────────

async def test_corrupt_master_key_is_hard_error():
    """C-1: 키 파일이 깨졌는데 조용히 새 키를 만들면, 이 머신은 다른 vault 키로
    올리고 서버의 기존 레코드는 복호 불능이 된다. 파일이 **있는데** 못 읽으면 실패."""
    d = tempfile.mkdtemp(prefix="pytmux-sync-k-")
    p = os.path.join(d, "sync_vault.key")
    m1 = syncrypto.load_or_create_master(p)          # 없을 때는 생성(정상)
    assert syncrypto.load_or_create_master(p) == m1
    with open(p, "w", encoding="ascii") as f:
        f.write("!!! not base64 !!!")
    try:
        syncrypto.load_or_create_master(p)
    except syncrypto.SyncCryptoError as e:
        assert "손상" in str(e) or "길이" in str(e)
    else:
        raise AssertionError("손상된 키 파일을 조용히 새 키로 갈아치웠다")
    # 길이가 모자란 경우도 마찬가지(잘린 파일).
    import base64
    with open(p, "wb") as f:
        f.write(base64.b64encode(b"\x01" * 16))
    try:
        syncrypto.load_or_create_master(p)
    except syncrypto.SyncCryptoError:
        pass
    else:
        raise AssertionError("길이가 틀린 키를 받아들였다")


async def test_adopt_refuses_to_clobber_uploaded_key():
    """C-2: 이미 올린 이력이 있는데 키를 갈아치우면 그 데이터는 복호 불능이 된다."""
    app, clock, m1, m2 = _two_machines()
    m1.add_limits(1_000_000.0, 40)
    m1.cli.push_limits()                              # 자기 키로 업로드 이력 생성
    other = syncrypto.format_invite(syncrypto.gen_master())
    try:
        m1.cli.adopt_invite(other)
    except tokensync.SyncError as e:
        assert "force" in str(e)
    else:
        raise AssertionError("업로드 이력이 있는데 키를 덮어썼다")
    # force 면 강행하되, 커서를 되돌려 새 키로 다시 올리게 한다.
    m1.cli.adopt_invite(other, force=True)
    assert usagedb.get_export_cursor(m1.conn, "limits") == 0


async def test_pull_error_reason_not_overwritten_by_success():
    """C-3: 성공을 쓴 뒤 오류를 또 쓰면 마지막 값이 상태를 뒤집는다."""
    app, clock, m1, m2 = _two_machines()
    m1.add_limits(1_000_000.0, 40)
    m1.cli.push_limits()
    out = m2.cli.pull()
    st = usagedb.get_sync_remote(m2.conn, tokensync.SyncClient.REMOTE)
    assert out["merged"] == 1 and out["rejected"] == 0
    assert st["last_ok"] and st["last_err"] is None    # 성공엔 사유가 남지 않는다


async def test_client_for_uses_real_server_contract():
    """`_client_for` 는 **실기동에서만** 지나는 경로라 지금까지 아무 테스트도 안 밟았다.
    그 사이 `server.tokens_db_path`(@property)를 함수처럼 불러 등록이
    `'str' object is not callable` 로 죽었다(사용자 화면에 그대로 노출).

    그래서 실제 Server(플러그인 믹스인 합성본)로 이 경로를 밟는다 — 스텁을 만들면
    같은 실수를 스텁이 따라 해 또 초록불이 된다."""
    if not syncrypto.available():
        from run import skip
        skip("cryptography 미설치 — configure(mode=server) 가 설계상 즉시 거부")
    from harness import server_only, teardown
    srv, task, sock = await server_only()
    try:
        srv.new_session(80, 24)
        tokensync.configure(srv, mode="server",
                            url="https://sync.example.org")
        cli = tokensync._client_for(srv)
        assert isinstance(cli, tokensync.SyncClient)
        # db_dir 는 토큰 DB 가 있는 디렉터리여야 한다(키·host_id 가 여기 놓인다).
        assert cli.db_dir == os.path.dirname(srv.tokens_db_path)
        assert cli.encrypt is True
        # 워커는 executor 스레드에서 돈다 — **그 스레드에서** DB 를 쓸 수 있어야 한다
        # (한 연결을 스레드 간 공유하면 "SQLite objects created in a thread…" 로 죽는다).
        import threading
        seen = []

        def touch():
            try:
                usagedb.get_export_cursor(cli.conn, "limits")
                seen.append("ok")
            except Exception as e:      # noqa: BLE001
                seen.append(repr(e))

        t = threading.Thread(target=touch)
        t.start()
        t.join(10)
        assert seen == ["ok"], seen
        # CLI 경로(pytmux cmd)도 같은 함수를 지난다 — 사유가 문자열로 나오되
        # 'not callable' 같은 내부 타입 오류는 없어야 한다.
        out = srv.handle_control("claude-token-sync enroll ABCD-EFGH")
        assert "not callable" not in out, out
    finally:
        await teardown(srv, task, sock)


# ── §5.3a 패스키 기반 키 배포(invite 없이 머신 다중 등록) ───────────────────

def _browser_pair(app, cookie, master):
    """브라우저가 하는 일을 그대로 흉내낸다 — **코드를 브라우저가 만들고**, 코드에서
    파생한 키로 마스터 키를 감싸 해시와 함께 올린다. 서버는 코드 원문을 못 본다."""
    import secrets
    raw = secrets.token_bytes(16)
    code = "-".join(raw.hex().upper()[i:i + 4] for i in range(0, 32, 4))
    nonce, ct = syncrypto.aes_gcm_seal(syncrypto.pair_key(code), master)
    st, out = _j(app.handle("POST", "/v1/pairing", headers=cookie,
                            body=json.dumps({
                                "code_h": syncrypto.code_hash(code),
                                "key_ct": tokensync._b64u(ct),
                                "key_nonce": tokensync._b64u(nonce)}).encode()))
    assert st == 200 and out["carries_key"] is True, out
    return code


async def test_second_machine_gets_key_from_pairing():
    """같은 패스키(vault)면 **invite 없이** 두 번째 머신이 붙고 통계가 합쳐진다."""
    app, clock = _server()
    cookie, vault, _auth = _enroll(app)
    master = syncrypto.gen_master()               # 브라우저가 만든 vault 키

    m1 = Machine(app, clock, _browser_pair(app, cookie, master))
    m2 = Machine(app, clock, _browser_pair(app, cookie, master))
    # 두 머신 모두 **서버가 준 키**를 심었다(손으로 옮긴 적 없음).
    for m in (m1, m2):
        got = syncrypto.load_or_create_master(
            os.path.join(m.dir, "sync_vault.key"))
        assert got == master

    m1.add_limits(1_000_000.0, 40)
    assert m1.cli.push_limits()["accepted"] == 1
    assert m2.cli.pull()["merged"] == 1           # 같은 키라 복호된다
    rows = usagedb.query_limits(m2.conn)
    assert [r["session_pct"] for r in rows] == [40]


async def test_server_cannot_unwrap_pairing_key():
    """서버는 코드 **원문을 본 적이 없다** — 저장된 것은 해시와 암호문뿐이라
    서버 DB 만으로는 마스터 키를 풀 수 없다."""
    app, clock = _server()
    cookie, vault, _auth = _enroll(app)
    master = syncrypto.gen_master()
    code = _browser_pair(app, cookie, master)
    row = app.conn.execute(
        "SELECT code_h, key_ct, key_nonce FROM pairing").fetchone()
    blob = b"".join([str(row["code_h"]).encode(), bytes(row["key_ct"]),
                     bytes(row["key_nonce"])])
    assert master not in blob
    assert syncrypto.normalize_code(code).encode() not in blob
    # 해시에서 코드를 되돌릴 수 없으므로 pair_key 도 못 만든다(=복호 불가).
    assert row["code_h"] == syncrypto.code_hash(code)


async def test_machine_sends_hash_not_code():
    """머신이 코드 원문을 보내면 서버가 감싼 키를 풀 수 있게 된다 — 해시만 보낸다."""
    app, clock = _server()
    cookie, vault, _auth = _enroll(app)
    master = syncrypto.gen_master()
    code = _browser_pair(app, cookie, master)
    seen = []

    real = _transport(app)

    def spy(method, path, query="", body=b"", headers=None):
        seen.append(body or b"")
        return real(method, path, query, body, headers)

    d = tempfile.mkdtemp(prefix="pytmux-sync-h-")
    conn = usagedb.connect(os.path.join(d, "t.db"))
    cli = tokensync.SyncClient(conn, d, spy, now=clock)
    cli.enroll(code)
    joined = b"".join(seen)
    assert syncrypto.normalize_code(code).encode() not in joined, "코드 원문이 나갔다"
    assert syncrypto.code_hash(code).encode() in joined


async def test_pairing_key_refuses_short_code():
    """코드가 키 전달 통로가 된 이상 짧으면 오프라인 대입이 가능하다(§5.3a)."""
    for bad in ("A1B2-C3D4-EF", "SHORT", ""):
        try:
            syncrypto.pair_key(bad)
        except syncrypto.SyncCryptoError:
            continue
        raise AssertionError("짧은 코드를 키 전달에 허용했다: %r" % bad)


async def test_missing_cryptography_says_what_to_do():
    """다른 머신에서 `No module named 'cryptography'` 만 보고 멈췄다(제보).
    원인만 알려주고 조치를 안 알려주는 오류는 절반만 일한 것이다 — 설치 명령까지."""
    hint = syncrypto.INSTALL_HINT
    assert "pip install cryptography" in hint and "restart-server" in hint

    # ① 켜는 시점에 막는다(등록까지 가서야 알게 되지 않도록).
    class S:
        token_sync = "off"
        token_sync_url = ""
        token_sync_sec = 300
        token_sync_accounts = ""
        token_sync_encrypt = True
        _tokens_db = None

        def _save_opts(self):
            pass

    real = syncrypto.available
    syncrypto.available = lambda: False
    try:
        try:
            tokensync.configure(S(), mode="server", url="https://x.example.org")
        except tokensync.SyncError as e:
            assert "pip install cryptography" in str(e)
        else:
            raise AssertionError("cryptography 없이 동기화가 켜졌다")
    finally:
        syncrypto.available = real

    # ② 디바이스 키 경로도 같은 문구를 낸다(등록 중 ImportError 원문 노출 금지).
    import builtins
    d = tempfile.mkdtemp(prefix="pytmux-sync-nc-")
    conn = usagedb.connect(os.path.join(d, "t.db"))
    cli = tokensync.SyncClient(conn, d, lambda *a, **kw: (200, {}, b"{}"))
    real_import = builtins.__import__

    def blocked(name, *a, **kw):
        if name.startswith("cryptography"):
            raise ImportError("No module named 'cryptography'")
        return real_import(name, *a, **kw)

    builtins.__import__ = blocked
    try:
        cli._device_sk = None
        cli._device_key()
    except syncrypto.SyncCryptoUnavailable as e:
        assert "pip install cryptography" in str(e)
    else:
        raise AssertionError("설치 안내 없이 지나갔다")
    finally:
        builtins.__import__ = real_import


async def test_tls_failure_says_what_to_do():
    """macOS python.org 빌드는 루트 인증서가 없어 정상 서버인데도 검증이 깨진다
    (실기동 제보). **검증을 끄지 않고**, 대신 조치를 알려 준다."""
    import ssl
    why = tokensync._net_why(
        ssl.SSLCertVerificationError("[SSL: CERTIFICATE_VERIFY_FAILED] unable to "
                                     "get local issuer certificate"))
    assert "Install Certificates.command" in why
    # 상태줄 알림은 한 줄이라 길면 **조치가 잘려 안 보인다**(실기동에서 그랬다).
    assert len(why) <= 60, "알림이 길어 잘린다: %r" % why
    # 사유별로 갈린다 — 뭉뚱그리면 엉뚱한 곳을 고친다.
    dns = tokensync._net_why(OSError("nodename nor servname provided"))
    assert "token_sync_url" in dns and "Certificates" not in dns
    assert "거부" in tokensync._net_why(OSError("Connection refused"))
    assert "시간 초과" in tokensync._net_why(OSError("timed out"))

    # 컨텍스트는 **검증하는** 기본값이어야 한다(끄는 순간 전송 무결성이 사라진다).
    ctx = tokensync._ssl_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname is True
    # 프로세스당 한 번만 만든다(pytmux-566) — 회차마다 certifi 묶음을 다시 읽던 비용.
    assert tokensync._ssl_context() is ctx, "호출마다 컨텍스트를 새로 만들었다"


async def test_default_server_needs_no_configuration():
    """머신마다 주소를 치지 않아도 되게(요청) — 기본 서버가 박혀 있고 기본 on 이다.

    켜져 있어도 **등록 전에는 네트워크 요청이 나가지 않는다**(NotEnrolled 에서 HTTP
    이전에 멈춘다). 그래서 기본값을 들고만 있는 머신은 트래픽이 0 이다 — 이 성질이
    깨지면 남의 서버를 두드리게 되므로 회귀로 못박는다."""
    if not syncrypto.available():
        from run import skip
        skip("cryptography 미설치 — push_limits/pull 의 로컬 봉인이 NotEnrolled 판정보다 먼저 실행됨")
    keys = dict((k, (d, c)) for k, d, c in
                __import__("importlib").import_module(
                    "pytmuxlib.claude")._OPTS_KEYS)
    assert keys["token_sync"][0] == "server"
    assert tokensync.default_sync_url().startswith("https://")

    # 환경변수가 있으면 그쪽이 이긴다(자기 서버를 쓰는 사람은 코드 수정 불필요).
    old = os.environ.get("PYTMUX_TOKEN_SYNC_URL")
    os.environ["PYTMUX_TOKEN_SYNC_URL"] = "https://my.example.org/"
    try:
        assert tokensync.default_sync_url() == "https://my.example.org"
    finally:
        if old is None:
            os.environ.pop("PYTMUX_TOKEN_SYNC_URL", None)
        else:
            os.environ["PYTMUX_TOKEN_SYNC_URL"] = old

    # 미등록 머신은 요청을 **한 번도** 보내지 않는다.
    d = tempfile.mkdtemp(prefix="pytmux-sync-def-")
    conn = usagedb.connect(os.path.join(d, "t.db"))
    calls = []

    def spy(*a, **kw):
        calls.append(a)
        return (200, {}, b"{}")

    cli = tokensync.SyncClient(conn, d, spy)
    usagedb.insert_limits(conn, {"ts": 1_000_000.0, "account": "a@b.c",
                                 "session_pct": 1, "source": "probe"},
                          host=cli.host_id)
    for fn in (cli.push_limits, cli.pull):
        try:
            fn()
        except tokensync.NotEnrolled:
            pass
    assert calls == [], "등록 전에 네트워크 요청이 나갔다: %r" % (calls,)


async def test_resync_resets_cursors_for_full_reupload():
    """서버를 비웠거나 키를 바꾼 뒤에는 **전량 재업로드**가 필요하다. 병합이 멱등이라
    '처음부터 다시'가 안전한 복구 수단이고, 그 수단이 코드 안에 있어야 한다."""
    app, clock, m1, m2 = _two_machines()
    m1.add_limits(1_000_000.0, 40)
    assert m1.cli.push_limits()["accepted"] == 1
    assert m1.cli.push_limits()["sent"] == 0          # 커서가 전진해 보낼 것이 없다

    # 서버를 비운 상황을 만든다(사용자가 실제로 한 조치).
    app.conn.execute("DELETE FROM event")
    app.conn.execute("UPDATE vault SET rows_used=0, bytes_used=0")
    app.conn.commit()

    tokensync.reset_cursors(m1.conn)
    assert usagedb.get_export_cursor(m1.conn, "limits") == 0
    st = usagedb.get_sync_remote(m1.conn, tokensync.SyncClient.REMOTE)
    assert st["cursor"] == "0" and st["last_err"] is None
    assert m1.cli.push_limits()["accepted"] == 1     # 다시 올라간다


async def test_all_rejected_says_key_mismatch():
    """전부 거부되면 사유는 하나뿐이다 — 키가 다르다. '거부 N건'만 적으면 사용자는
    무엇을 해야 할지 모른다(실기동에서 merged 0 만 보고 원인을 못 찾았다)."""
    app, clock, m1, _m2 = _two_machines()
    other = syncrypto.gen_master()
    k_id, k_enc = syncrypto.derive_keys(other)
    rk = syncrypto.rkey(k_id, "lim", "x")
    nonce, ct = syncrypto.seal(k_enc, syncrypto.aad("", "lim", rk, None),
                               json.dumps({"v": 1, "ts": 1_000_000.0,
                                           "source": "probe"}).encode())

    def evil(method, path, query="", body=b"", headers=None):
        if method == "GET":
            line = json.dumps({"seq": 9, "kind": "lim", "rkey": rk, "acct_id": None,
                               "ct": tokensync._b64u(ct),
                               "nonce": tokensync._b64u(nonce)})
            return 200, {}, (line + "\n").encode()
        return _transport(app)(method, path, query, body, headers)

    m1.cli.transport = evil
    out = m1.cli.pull()
    assert out["merged"] == 0 and out["rejected"] == 1
    st = usagedb.get_sync_remote(m1.conn, tokensync.SyncClient.REMOTE)
    assert "키 불일치" in st["last_err"], st


async def test_enroll_is_atomic_on_key_conflict():
    """등록이 **반쯤 성사되면 안 된다**(제보: "이미 등록된 적 있다" 메시지가 떴는데
    목록에는 등록됨). 예전에는 서버에 기기를 만든 **뒤** 키 설치에서 막았다.

    ① 이미 자기 키로 올린 이력이 있으면 **네트워크를 타기 전에** 거부한다.
    ② 그래도 키 설치가 실패하면 방금 만든 기기를 스스로 지운다(자기 서명 폐기)."""
    app, clock = _server()
    cookie, vault, _auth = _enroll(app)
    master = syncrypto.gen_master()

    # ① 자기 키로 올린 이력이 있는 머신은 요청 자체를 보내지 않는다.
    m1 = Machine(app, clock, _browser_pair(app, cookie, master))
    m1.add_limits(1_000_000.0, 40)
    m1.cli.push_limits()
    sent = []
    real = m1.cli.transport

    def spy(*a, **kw):
        sent.append(a[:2])
        return real(*a, **kw)

    m1.cli.transport = spy
    app._unauth = [0.0, 0]
    code = _browser_pair(app, cookie, syncrypto.gen_master())   # 다른 키
    try:
        m1.cli.enroll(code)
    except tokensync.SyncError as e:
        assert "이력" in str(e), e
    else:
        raise AssertionError("이력이 있는데 등록이 진행됐다")
    assert sent == [], "거부해야 하는데 서버로 요청이 나갔다: %r" % (sent,)

    # ② 키 설치가 실패하면(복호 불가) 기기가 서버에 남지 않는다.
    d = tempfile.mkdtemp(prefix="pytmux-sync-atomic-")
    conn = usagedb.connect(os.path.join(d, "t.db"))
    cli = tokensync.SyncClient(conn, d, _transport(app), now=clock)
    app._unauth = [0.0, 0]
    bad = _browser_pair(app, cookie, master)
    before = len(sdb.list_devices(app.conn, vault))
    real_open = syncrypto.aes_gcm_open

    def boom(*a, **kw):
        raise syncrypto.SyncCryptoError("복호 실패(시험)")

    syncrypto.aes_gcm_open = boom
    try:
        cli.enroll(bad)
    except tokensync.SyncError:
        pass
    else:
        raise AssertionError("키 설치 실패인데 등록이 성공했다")
    finally:
        syncrypto.aes_gcm_open = real_open
    assert len(sdb.list_devices(app.conn, vault)) == before, "실패한 등록이 남았다"


async def test_pull_labels_stores_peer_names_and_tolerates_a_server_without_the_route():
    """pytmux-517 — 한 바퀴 뒤 다른 머신의 **이름**이 `host_label` 표에 서고(자기 것은
    안 담는다), 그 길이 없는 옛 서버(404)에서는 **조용히** 빈 dict 다 — 회계(`pull`)와
    갈라져 있어 한 바퀴의 성패를 안 흔든다."""
    app, clock = _server()
    cookie, _vault, _auth = _enroll(app)
    a = Machine(app, clock, _pair_code(app, cookie))
    b = Machine(app, clock, _pair_code(app, cookie))
    # 등록 때 보낸 라벨은 hostname 이다 — 시험에서는 서버 쪽 레코드를 직접 이름 짓는다.
    app.conn.execute("UPDATE device SET label=? WHERE host_id=?",
                     ("alienware", b.cli.host_id))
    app.conn.commit()
    got = a.cli.pull_labels()
    assert got == {b.cli.host_id: "alienware"}, got
    assert usagedb.host_labels(a.conn) == {b.cli.host_id: "alienware"}
    assert usagedb.host_label(usagedb.host_labels(a.conn), b.cli.host_id) == "alienware"
    # 모르는 host 는 지어내지 않고 축약 id 다 — 세 표시층이 같은 길이로.
    assert usagedb.host_label({}, "91ddca94d1f44dc281efe8b64e76cbe1") == "91ddca94"
    # 옛 서버 — 그 길이 없다(404). 조용히 빈 dict 이고 표는 그대로다.
    real = a.cli.transport

    def old_server(method, path, query="", body=b"", headers=None):
        if path == "/v1/devices" and method == "GET":
            return 404, {}, b'{"error":"not_found"}'
        return real(method, path, query, body, headers)
    a.cli.transport = old_server
    assert a.cli.pull_labels() == {}
    assert usagedb.host_labels(a.conn) == {b.cli.host_id: "alienware"}
    # 한 바퀴(`_sync_once`)는 그 실패를 삼킨다.
    out = tokensync._sync_once(a.cli)
    assert "pull" in out


async def test_a_sync_cycle_closes_the_connection_it_opened_on_its_thread():
    """`_sync_once` 는 executor 스레드에서 지연 오픈한 DB 연결을 **끝에 닫는다**(pytmux-773).

    종전엔 아무도 안 닫아, 파이썬 3.13 에서 그 연결이 풀 스레드에 남아 파일을 쥐었다
    (CI windows 3.13 이 임시 토큰 DB 를 못 지웠다). 등록 전이라 한 바퀴가 `NotEnrolled`
    로 끝나는 갈래 — 실패로 끝나도 닫혀야 한다. 스레드에서 돌리는 이유: 연결은 만든
    스레드에서만 쓰고 닫을 수 있다(워커와 같은 모양)."""
    import sqlite3
    import threading
    d = tempfile.mkdtemp(prefix="pytmux-tsync-close-")
    cli = tokensync.SyncClient(None, d, None, db_path=os.path.join(d, "t.db"))
    seen = {}

    def run():
        try:
            tokensync._sync_once(cli)
        except tokensync.NotEnrolled:
            seen["enrolled"] = False
        seen["left"] = getattr(cli._tls, "conn", None)
        # 닫혔나는 **연 스레드에서** 잰다 — 다른 스레드에서 쓰면 열려 있어도 같은 예외다.
        states = []
        for c in opened:
            try:
                c.execute("SELECT 1")
                states.append("open")
            except sqlite3.ProgrammingError as e:
                states.append("closed" if "closed" in str(e) else repr(e))
        seen["states"] = states

    orig = usagedb.connect
    opened = []

    def spy(path):
        c = orig(path)
        opened.append(c)
        return c
    with harness.patched(usagedb, connect=spy):
        t = threading.Thread(target=run)
        t.start()
        t.join(10)
    assert seen.get("enrolled") is False, seen
    assert opened, "한 바퀴가 DB 를 열지도 않았다 — 시험이 재는 것이 없다"
    assert seen["left"] is None, "스레드의 연결이 남았다"
    assert seen["states"] and all(x == "closed" for x in seen["states"]), seen["states"]


async def test_a_cancelled_worker_waits_for_its_in_flight_cycle_to_finish():
    """서버 종료가 워커를 취소해도 **이미 도는 한 바퀴가 끝난 뒤에** 워커가 끝난다(pytmux-776).

    그 바퀴는 executor 스레드라 취소가 못 멈추고, 그 바퀴가 연 DB 연결은 바퀴 끝에서만
    닫힌다. 종전엔 워커가 곧바로 끝나 거두는 쪽이 아직 열린 파일을 지우려 했다(CI windows
    3.13 「임시 토큰 DB 가 남았다」). 진행 중인 바퀴는 `_token_sync_inflight` 로도 보인다."""
    import asyncio
    import threading

    class Srv:
        running = True
        token_sync = "server"
        token_sync_url = "https://x"
        token_sync_sec = 60
        token_sync_accounts = ""
        token_sync_encrypt = True

    started, release, finished = threading.Event(), threading.Event(), []

    def slow_cycle(_client):
        started.set()
        release.wait(5)
        finished.append(True)
        return {}

    srv = Srv()
    with harness.patched(tokensync, _sync_once=slow_cycle), \
            harness.patched(os, environ={**os.environ, "PYTMUX_TOKEN_SYNC_URL": "https://x"}):
        task = asyncio.ensure_future(tokensync.run_worker(srv, make_client=lambda s: object()))
        assert await harness.wait_for(started.is_set, timeout=5.0), "한 바퀴가 안 시작됐다"
        assert getattr(srv, "_token_sync_inflight", None) is not None, "진행 중인 바퀴가 안 보인다"
        task.cancel()
        # 부정 단언 — 0.2초 안에 끝나면 안 된다(고정 sleep 대신 그 태스크를 시한 걸고 기다린다)
        done, _ = await asyncio.wait({task}, timeout=0.2)
        assert not done, "워커가 도는 바퀴를 두고 먼저 끝났다"
        release.set()
        try:
            await asyncio.wait_for(task, 5.0)
        except asyncio.CancelledError:
            pass
    assert finished, "바퀴가 끝나기 전에 워커가 끝났다"
    assert getattr(srv, "_token_sync_inflight", None) is None


async def test_transport_defers_the_tls_context_to_the_first_send():
    """`http_transport` 는 루프 위에서 불린다(`_client_for` · 워커 코루틴 안) — TLS 컨텍스트
    (인증서 저장소 읽기 · Windows 실측 0.19초)는 **첫 `send`**(executor 스레드)로 미룬다
    (pytmux-838 · blocking-on-loop 6회차). 루프 정지 자체는 test_redteam 의
    `test_loop_alive_token_sync_client_for` 가 잰다 — 여기는 «언제 만드나» 의 계약이다."""
    built = []

    def spy():
        built.append(1)
        return real()

    real = tokensync._ssl_context
    with harness.patched(tokensync, _ssl_context=spy):
        send = tokensync.http_transport("https://127.0.0.1:1")   # 아무도 안 듣는 포트
        assert built == [], "http_transport 가 TLS 컨텍스트를 만들었다 — 루프 위에서 인증서를 읽는다"
        try:
            send("GET", "/v1/health")
        except tokensync.SyncUnreachable:
            pass
        # 대조군 — 첫 send 에서는 만든다(안 그러면 위 단언은 스파이가 안 물린 공허 통과다).
        assert built == [1], f"첫 send 가 TLS 컨텍스트를 안 만들었다: {built}"
        try:
            send("GET", "/v1/health")
        except tokensync.SyncUnreachable:
            pass
        assert built == [1], f"send 마다 opener 를 다시 지었다: {built}"
