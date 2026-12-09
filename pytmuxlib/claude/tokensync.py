"""토큰 사용량 동기화 클라이언트 — 서버로 push/pull 하는 머신측 절반.

설계: docs/internal/TOKEN_SYNC_MULTI_MACHINE_DESIGN_2026-07-23.md §5.6.
서버측 절반은 `tools/synserver/`(별도 프로세스, pytmux 런타임 의존 아님).

P2 범위 = **`limits`(5h%/1w% 스냅샷) 동기화만**. 이유는 §1.3 — 한도 퍼센트는 이미
계정 전역 값이라 머신 간 어긋남의 원인이 "회계"가 아니라 **관측 부재**다. 그래서
행 수가 1/20 인 limits 만 먼저 돌려도 체감 문제의 절반이 사라진다. `usage_xc`
본체는 P4.

세 가지 규율:

1. **커서는 성공 뒤에만 전진**한다 — 실패 시 그대로 두는 것이 곧 재시도 큐다
   (별도 오프라인 큐가 없는 이유).
2. **서버 응답은 적대적 입력**이다 — AEAD 복호가 1차 방어, 그 뒤 필드별 검증.
3. **블로킹은 전부 executor** — HTTP·crypto·파일이 이벤트 루프에 올라가면 안 된다
   (이 프로젝트에서 4회 물린 항목).

전송은 `transport(method, path, query, body, headers) -> (status, headers, body)`
콜러블로 주입한다. 프로덕션은 urllib(아래 `http_transport`), 테스트는 서버 앱의
`handle` 을 직접 물려 소켓 없이 전 경로를 돈다.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time

from . import syncrypto, usagedb

# 기본 동기화 서버(요청: 머신마다 설정하지 않아도 되게).
#
# · 이 저장소는 **공개 미러**가 있으므로 여기 박히는 주소는 공개된다. 그래도 안전한
#   이유: ① 등록은 첫 vault 이후 잠겨 있어 남이 붙지 못하고, ② **등록 전에는 네트워크
#   요청이 아예 안 나간다**(워커가 NotEnrolled 에서 HTTP 이전에 멈춘다) — 즉 기본값을
#   들고만 있는 머신은 트래픽 0 이다.
# · 자기 서버를 쓰는 사람은 코드를 고칠 필요 없이 `PYTMUX_TOKEN_SYNC_URL` 이나
#   `claude-token-sync on <URL>` 로 덮어쓴다.
DEFAULT_SYNC_URL = "https://pytmux-sync.woojinkim.org"


def _check_sync_url(u) -> str:
    """동기화 주소 판정 — **파싱한 호스트**로 본다(pytmux-34 인프라 검수 #14).

    종전 접두 일치(`startswith("http://localhost")`)는 `http://localhost.evil.com` 같은
    평문 주소를 통과시켰다. https 면 통과, http 는 호스트가 정확히 루프백일 때만."""
    import urllib.parse
    u = str(u or "").strip().rstrip("/")
    if not u:
        return u
    parts = urllib.parse.urlsplit(u)
    host = (parts.hostname or "").lower()
    if parts.scheme == "https" and host:
        return u
    if parts.scheme == "http" and host in ("localhost", "127.0.0.1", "::1"):
        return u
    raise SyncError("동기화 URL 은 https 여야 합니다(개발용 localhost 예외)")


def default_sync_url() -> str:
    """기본 서버 주소. 환경변수가 있으면 그쪽이 우선(자기 서버·테스트용). 환경변수 값이
    판정을 못 지나면 **빈 값**이다 — 실 서버로 조용히 폴백하지 않는다(빈 URL 이면 워커가 잔다)."""
    env = os.environ.get("PYTMUX_TOKEN_SYNC_URL")
    if env:
        try:
            return _check_sync_url(env)
        except SyncError:
            return ""
    return DEFAULT_SYNC_URL.rstrip("/")


KIND_LIM = "lim"
KIND_XC = "xc"                  # 트랜스크립트 권위 회계(P4 본체)
PUSH_BATCH = 500
PULL_BATCH = 1000
MAX_SKEW_YEARS = 1.0
_YEAR = 365 * 24 * 3600.0
PCT_MAX = 1000                  # 퍼센트 상한(적대적 거대값 차단 — 100 초과도 실측 존재)
TOK_MAX = 10 ** 12              # 레코드 1건의 토큰 상한(적대적 거대값 → 합계 오염 차단)
TZOFF_MAX = 26 * 3600           # UTC 오프셋 상한(±14h 가 실존 최대, 여유 포함)


class SyncError(Exception):
    """동기화 실패. 사유는 `sync_remote.last_err` 로 남는다(조용한 실패 금지)."""


class NotEnrolled(SyncError):
    """이 머신이 아직 서버에 등록되지 않았다(`:claude-token-sync enroll <코드>`)."""


class SyncRejected(SyncError):
    """닿았고, 서버가 **사용자 행동이 필요한 상태**로 거절했다(401 폐기 · 429 상한 ·
    507 쿼터 — pytmux-34 인프라 검수 #11). 서버·우리 결함이 아니라 상태라 트레이스백 대신
    사유만 남긴다(`run_worker` 의 갈림)."""


def _raise_http(status, resp, what):
    raise (SyncRejected if status in (401, 429, 507) else SyncError)(
        _http_why(status, resp, what))


class SchemaNotReady(SyncError):
    """토큰 DB 가 동기화 칼럼(`usagedb.SYNC_COLUMNS`)까지 사다리를 못 올랐다(pytmux-546).

    사다리는 단계가 넘어지면(락 등) 버전을 낮춰 **다음 connect 가 다시 시도**하게 짓혀
    있다 — 곧 「덜 오른 DB」는 설계상 있을 수 있는 일시 상태다. 그 위에서 push 의 첫
    질의가 `no such column: lkey` 트레이스백을 쌓으면 서버 예외 가드가 그것을 조용한
    크래시로 읽어 **무관한 시험을 떨궜다.** 그래서 읽기 전용 DB·`SyncUnreachable` 과
    같은 갈래(사유만 · 다음 주기 재시도)로 보낸다. 메시지는 **그 DB 경로**를 싣는다 —
    종전에는 어느 파일이었는지가 안 남아 원인을 못 좁혔다."""


class SyncUnreachable(SyncError):
    """서버에 **닿지 못했다** — DNS·연결 거부·타임아웃·TLS 검증(전부 OSError 계열).

    `SyncError` 와 나누는 이유는 **로그 정책이 다르기 때문**이다: 닿지 못한 것은 이
    상자 밖의 일시 상태라 재시도로 풀리고, 사유는 `_net_why` 한 줄이면 충분하다.
    닿았는데 실패한 것(HTTP 상태·응답 형식)은 반대로 트레이스백이 필요하다
    (`run_worker` 의 갈림 참조). 메시지는 이미 `_net_why` 가 조치까지 담아 만든다.
    """


# ── 전송 ───────────────────────────────────────────────────────────────────

def http_transport(base_url: str, timeout: float = 15.0):
    """urllib 기반 전송. 돌려준 `send` 는 블로킹이라 반드시 executor 에서 부른다.

    **리다이렉트를 따라가지 않는다** — 302 로 다른 호스트에 데이터를 흘리지 않게
    (설계 §8.3). 사용자가 지정한 URL 그 자체로만 말한다.

    ☠ 이 함수 **자체는** 루프 위에서 불린다 — `_client_for` 가 워커 코루틴(과
    `:claude-token-sync` 명령) 안에서 일을 executor 로 밀기 **전에** 부른다. 그래서 무거운
    것(TLS 컨텍스트 = 인증서 저장소 읽기 · Windows 실측 0.19초)은 여기서 만들지 않고
    **첫 `send` 로 미룬다**(그것은 executor 스레드다). 종전엔 여기서 만들어 서버 기동 직후
    첫 동기화 회차가 루프를 그만큼 멈췄다 — blocking-on-loop 6회차(pytmux-838 · CI windows
    3.11/3.12 의 `test_loop_alive_pane_cwd_core_paths` 가 188~203ms 로 넘어진 원인. 3.13
    미만 Windows 의 15.6ms 루프 시계에서만 그 정지가 잼 구간 안으로 들어왔다)."""
    import urllib.error
    import urllib.request

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **kw):
            return None

    opener = None

    def _opener():
        nonlocal opener
        if opener is None:      # 스레드 경쟁이면 두 번 만들 뿐이다(컨텍스트는 프로세스당 하나)
            opener = urllib.request.build_opener(_NoRedirect,
                                                 urllib.request.HTTPSHandler(
                                                     context=_ssl_context()))
        return opener

    def send(method, path, query="", body=b"", headers=None):
        url = base_url.rstrip("/") + path + (("?" + query) if query else "")
        req = urllib.request.Request(url, data=(body or None), method=method)
        # **User-Agent 를 반드시 보낸다**. urllib 기본값(Python-urllib/3.x)은 CDN·WAF 가
        # 봇으로 보고 차단한다 — 실기동에서 Cloudflare 가 error 1010(브라우저 무결성
        # 검사)로 403 을 돌려줘 요청이 오리진에 닿지도 못했다. 브라우저 경로(등록
        # 페이지)만 멀쩡해서 원인이 서버인 줄 알고 한참 헤맸다.
        req.add_header("User-Agent", "pytmux-tokensync/1.0")
        req.add_header("Accept", "application/json, application/x-ndjson")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with _opener().open(req, timeout=timeout) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers or {}), e.read()
        except OSError as e:
            # ⛔ 부류를 **타입으로** 말한다(pytmux-474) — 문구로 갈랐다가는 워커가
            # "닿지 못함"과 "닿았는데 틀림"을 구분할 길이 없다.
            raise SyncUnreachable(_net_why(e)) from e

    return send


_SSL_CTX = None


def _ssl_context():
    """TLS 검증 컨텍스트. **검증을 끄지 않는다** — 끄면 이 설계의 전제(전송 무결성)가
    무너진다.

    macOS 의 python.org 빌드는 시스템 루트 저장소를 쓰지 않아 기본 컨텍스트가 비어
    있고, 그러면 정상 서버인데도 CERTIFICATE_VERIFY_FAILED 가 난다(실기동에서 다른
    머신이 그랬다). certifi 가 있으면 그 번들을 쓰고, 없으면 그대로 두되 실패 시
    **무엇을 해야 하는지** 알려 준다(_net_why).

    프로세스당 한 번만 만든다(pytmux-566) — 워커가 회차마다 http_transport 를 새로
    부르는데 그때마다 certifi 묶음을 다시 읽는 비용이 서버 CPU 표본의 4% 였다.
    SSLContext 는 스레드 사이에 공유해도 된다."""
    global _SSL_CTX
    if _SSL_CTX is not None:
        return _SSL_CTX
    import ssl
    ctx = ssl.create_default_context()
    try:
        import certifi
    except ImportError:
        certifi = None
    if certifi is not None:
        try:
            ctx.load_verify_locations(certifi.where())
        except OSError:
            pass
    _SSL_CTX = ctx
    return ctx


def _net_why(exc) -> str:
    """네트워크 실패 사유 — 원문만 던지면 사용자가 할 일을 모른다.

    **한 줄 안에 조치가 들어가야 한다**: 상태줄 알림은 한 줄이라 길면 잘린다(실기동에서
    "[SSL: CERTIFICATE_VERIFY_" 에서 끊겨 정작 조치가 안 보였다). 자세한 원문은
    서버 로그(error.log)로 가고, 여기서는 **무엇을 하면 되는지**만 짧게 준다."""
    text = str(exc)
    if "CERTIFICATE_VERIFY_FAILED" in text:
        return "TLS 인증서 검증 실패 — 'Install Certificates.command' 실행 후 재시작"
    if "Name or service not known" in text or "nodename nor servname" in text:
        return "서버 주소를 찾지 못했습니다(DNS) — token_sync_url 확인"
    if "Connection refused" in text:
        return "서버가 연결을 거부했습니다 — 서버가 떠 있는지 확인"
    if "timed out" in text:
        return "서버 응답 시간 초과 — 네트워크·서버 상태 확인"
    return "서버에 닿지 못했습니다: %s" % text[:60]


# ── 클라이언트 ─────────────────────────────────────────────────────────────

class SyncClient:
    """한 머신의 동기화 상태(키·기기 id·커서)와 push/pull 을 담는다.

    **블로킹 클래스**다 — 호출자가 executor 로 돌린다. 여기서 asyncio 를 몰라야
    테스트가 단순해진다."""

    REMOTE = "server"       # sync_remote 의 키(T5 는 원격이 서버 하나)

    def __init__(self, conn, db_dir: str, transport, *, accounts=(),
                 encrypt: bool = True, now=time.time, db_path: str = ""):
        # conn 을 주면 그대로 쓴다(테스트·같은 스레드 호출). db_path 만 주면 **쓰는
        # 스레드마다 자기 연결**을 연다 — 워커는 executor 스레드에서 도는데 sqlite
        # 연결은 만든 스레드에서만 쓸 수 있다(실기동: "SQLite objects created in a
        # thread can only be used in that same thread"). 서버 연결을 공유하지 않는
        # 이유는 한 연결을 두 스레드가 섞어 쓰면 **트랜잭션이 교차**하기 때문이다.
        # WAL + busy_timeout + 멱등 쓰기(INSERT OR IGNORE·커서 갱신)라 별도 연결이 안전.
        self._conn = conn
        self._db_path = db_path
        self._tls = threading.local()
        self.db_dir = db_dir
        self.transport = transport
        self.accounts = tuple(a for a in (accounts or ()) if a)
        self.encrypt = bool(encrypt)
        self._now = now
        self._master = None
        self._k_id = None
        self._k_enc = None
        self._device_sk = None

    # -- 키·신원 ----------------------------------------------------------

    @property
    def conn(self):
        """이 스레드에서 쓸 DB 연결(주입됐으면 그것, 아니면 스레드별 지연 오픈)."""
        if self._conn is not None:
            return self._conn
        c = getattr(self._tls, "conn", None)
        if c is None:
            if not self._db_path:
                raise SyncError("토큰 DB 경로를 모릅니다")
            c = usagedb.connect(self._db_path)
            self._tls.conn = c
        return c

    def release_thread_conn(self) -> None:
        """이 스레드가 지연 오픈한 연결을 닫는다(주입한 연결은 안 건드린다).

        ☠ 종전엔 아무도 안 닫았다(pytmux-773). 워커는 주기마다 클라이언트를 새로 짓고
        executor 스레드에서 연결을 여는데, 그 스레드는 풀에 살아 남는다 — 파이썬 3.13 에서는
        클라이언트가 사라져도 그 스레드의 `threading.local` 값(=연결)이 남아 **파일을 계속
        쥐었다**(CI windows 3.13: 「임시 토큰 DB 가 남았다」 · Restart Manager 가 쥔 쪽을 이
        프로세스로, 연 자리를 `_sync_once` 로 짚었다). 연결은 만든 스레드에서만 닫을 수
        있으므로, 연 그 자리(`_sync_once` 끝)에서 닫는다."""
        c = getattr(self._tls, "conn", None)
        if c is None:
            return
        self._tls.conn = None
        try:
            c.close()
        except Exception:                     # noqa: BLE001 — 닫기 실패가 회계를 깨면 안 된다
            pass

    @property
    def host_id(self) -> str:
        # 한 번 읽은 신원은 프로세스 수명 동안 고정한다(pytmux-34 인프라 검수 #4) — 매번
        # 파일을 다시 읽으면 일시적 읽기 실패가 신원 분기로 번질 자리가 생긴다.
        if getattr(self, "_host_id", None) is None:
            self._host_id = syncrypto.ensure_host_id(self.db_dir)
        return self._host_id

    def _keys(self):
        if self._k_id is None:
            self._master = syncrypto.load_or_create_master(
                os.path.join(self.db_dir, "sync_vault.key"))
            self._k_id, self._k_enc = syncrypto.derive_keys(self._master)
        return self._k_id, self._k_enc

    def invite_code(self) -> str:
        """다른 머신에 마스터 키를 옮길 1회용 문자열. **서버를 통과하지 않는다**."""
        self._keys()
        return syncrypto.format_invite(self._master)

    def adopt_invite(self, code: str, force: bool = False) -> None:
        """다른 머신에서 만든 마스터 키를 받아들인다.

        C-2(검수): 예전 주석은 "호출자가 확인을 받는다" 였지만 **실제 호출자는 아무
        확인도 하지 않았다**. 이미 이 머신이 자기 키로 올린 이력이 있으면 키 교체는
        그 데이터를 복호 불능으로 만든다 → 기본은 거부하고 force 로만 강행한다."""
        master = syncrypto.parse_invite(code)
        path = os.path.join(self.db_dir, "sync_vault.key")
        if not force and os.path.exists(path):
            sent = usagedb.get_export_cursor(self.conn, "limits")
            if sent:
                raise SyncError(
                    "이 머신은 이미 자기 키로 %d행까지 올렸습니다 — 키를 바꾸면 그"
                    " 데이터는 복호할 수 없게 됩니다. 정말 바꾸려면"
                    " ':claude-token-sync adopt <코드> force'" % sent)
        syncrypto.save_master(path, master)
        self._master, self._k_id, self._k_enc = None, None, None
        if force:
            # 키가 바뀌었으면 예전 키로 올린 것은 남의 것이나 마찬가지다 — **양쪽**
            # 커서를 되돌려 새 키로 다시 올리고 다시 받는다(멱등이라 안전).
            reset_cursors(self.conn)

    def _device_key(self):
        """머신 고유 Ed25519 키(파일 0600). 없으면 만든다."""
        if self._device_sk is not None:
            return self._device_sk
        try:
            from cryptography.hazmat.primitives import serialization as ser
            from cryptography.hazmat.primitives.asymmetric import ed25519
        except ImportError as e:
            # 원인만 던지면(=ImportError 원문) 사용자는 무엇을 해야 할지 모른다.
            raise syncrypto.SyncCryptoUnavailable(syncrypto.INSTALL_HINT) from e
        path = os.path.join(self.db_dir, "sync_device.key")
        # ⛔ **없을 때만** 만든다(pytmux-34 인프라 검수 #4). 종전엔 읽기의 어떤 OSError 든
        #   (백신·백업의 일시 잠금 포함) 새 키로 덮어써 서버의 공개키와 어긋났다 = 영구 401.
        try:
            with open(path, "rb") as f:
                raw = f.read()
        except FileNotFoundError:
            raw = None
        except OSError as e:
            raise SyncError("기기 키를 읽지 못했습니다(%s: %s) — 새로 만들지 않습니다"
                            "(만들면 서버의 공개키와 어긋나 영구 401)" % (path, e)) from e
        if raw is not None:
            if len(raw) != 32:
                raise SyncError("기기 키 파일이 손상됐습니다(%dB): %s — 지우고 다시 등록하세요"
                                % (len(raw), path))
            self._device_sk = ed25519.Ed25519PrivateKey.from_private_bytes(raw)
            return self._device_sk
        sk = ed25519.Ed25519PrivateKey.generate()
        raw = sk.private_bytes(ser.Encoding.Raw, ser.PrivateFormat.Raw,
                               ser.NoEncryption())
        if not syncrypto._write_private(path, raw, replace=False):
            return self._device_key()       # 동시 생성에서 졌다 — 승자의 키를 읽는다
        self._device_sk = sk
        return sk

    def _device_id(self):
        # 등록 직후 정리(_self_revoke)에는 아직 파일에 안 쓴 id 를 써야 한다.
        if getattr(self, "_device_id_override", None):
            return self._device_id_override
        try:
            with open(os.path.join(self.db_dir, "sync_device.id"),
                      encoding="ascii") as f:
                return f.read().strip() or None
        except OSError:
            return None

    def enroll(self, pairing_code: str, label=None) -> str:
        """1회용 페어링 코드로 이 머신을 서버에 등록한다 → device_id."""
        from cryptography.hazmat.primitives import serialization as ser
        # 선판정: 이미 **자기 키로 올린 이력**이 있으면 새 vault 키를 받아도 그 데이터가
        # 복호 불능이 된다. 예전에는 POST 뒤 키 설치 단계에서 막아, 서버에는 기기가
        # 만들어졌는데 클라이언트만 실패로 보고했다("메시지는 실패인데 목록엔 등록됨").
        # **네트워크를 타기 전에** 판정해 반쯤 성사되는 상태를 없앤다.
        key_path = os.path.join(self.db_dir, "sync_vault.key")
        if os.path.exists(key_path) and usagedb.get_export_cursor(self.conn, "limits"):
            raise SyncError(
                "이 머신은 이미 자기 키로 올린 이력이 있습니다 — 키를 맞추려면 "
                "sync_vault.key 를 지우고 다시 등록하세요(로컬 기록은 그대로입니다)")
        pub = self._device_key().public_key().public_bytes(
            ser.Encoding.Raw, ser.PublicFormat.Raw)
        # 코드 **원문 대신 해시**를 보낸다 — 원문을 보내면 서버가 pair_key 를 만들어
        # 함께 보관 중인 감싼 키를 풀 수 있다(§5.3a).
        # host_id(설치 시 1회 생성한 uuid)를 함께 보내 **같은 머신의 재등록이 옛
        # 등록을 대체**하게 한다 — 안 그러면 재시도할 때마다 유령 기기가 쌓인다.
        body = json.dumps({"pairing_code_h": syncrypto.code_hash(pairing_code),
                           "pubkey": _b64u(pub),
                           "label": label or _hostname(),
                           "host_id": self.host_id}).encode()
        status, _, resp = self.transport(
            "POST", "/v1/devices", "", body,
            {"Content-Type": "application/json"})
        if status != 200:
            # 사유를 뭉뚱그리지 않는다 — 예전엔 어떤 실패든 "코드 만료·오타" 라고만
            # 해서, 실제로는 앞단 CDN 이 막고 있었는데 코드를 계속 새로 발급했다.
            raise SyncError(_http_why(status, resp, "등록"))
        try:
            out = json.loads(resp)
            did = out["device_id"]
        except (ValueError, KeyError) as e:
            raise SyncError("서버 응답 형식 오류") from e
        # §5.3a: 응답에 **감싼 마스터 키**가 실려 오면 페어링 코드로 풀어 심는다 —
        # invite/adopt 로 손수 옮기던 단계가 사라진다. 키가 없으면(구 서버·폴백 vault)
        # 종전대로 사용자가 adopt 로 넣는다.
        if out.get("key_ct"):
            try:
                self._install_key_from_pairing(pairing_code, out)
            except SyncError:
                # 키를 못 심었으면 이 등록은 쓸모가 없다 — 서버에 남기지 않는다.
                self._self_revoke(did)
                raise
        path = os.path.join(self.db_dir, "sync_device.id")
        syncrypto._write_private(path, did.encode("ascii"), replace=True)
        return did

    def _self_revoke(self, device_id: str) -> None:
        """방금 만든 자기 기기를 서버에서 지운다(등록 실패 정리).

        세션 없이도 되도록 **자기 서명**으로 지운다 — 실패한 등록이 서버에 남으면
        목록에 유령이 쌓이고(제보) 기기 상한만 잡아먹는다."""
        self._device_id_override = device_id
        try:
            self._signed("DELETE", "/v1/devices/self")
        except Exception:       # noqa: BLE001 — 정리 실패가 원 오류를 덮으면 안 된다
            pass
        finally:
            self._device_id_override = None

    def _install_key_from_pairing(self, code: str, out: dict) -> None:
        """등록 응답에 실려 온 감싼 키를 코드로 풀어 저장한다.

        이미 자기 키로 **올린 이력이 있으면** 덮어쓰지 않는다 — 그 데이터가 복호 불능이
        되기 때문이다(검수 C-2 와 같은 규율). 그 경우 사용자가 무엇을 해야 하는지
        사유에 적는다."""
        key_path = os.path.join(self.db_dir, "sync_vault.key")
        try:
            k = syncrypto.aes_gcm_open(
                syncrypto.pair_key(code),
                _b64u_dec(out.get("key_nonce") or ""),
                _b64u_dec(out.get("key_ct") or ""))
        except (ValueError, syncrypto.SyncCryptoError) as e:
            raise SyncError("서버가 보낸 키를 풀지 못했습니다: %s" % e) from e
        if len(k) != syncrypto.MASTER_LEN:
            raise SyncError("서버가 보낸 키 길이가 올바르지 않습니다")
        if os.path.exists(key_path):
            try:
                cur = syncrypto.load_or_create_master(key_path)
            except syncrypto.SyncCryptoError:
                cur = None
            if cur == k:
                return                      # 같은 키 — 재등록은 무해
            if usagedb.get_export_cursor(self.conn, "limits"):
                raise SyncError(
                    "이 머신은 이미 다른 키로 올린 이력이 있습니다 — 계속하려면"
                    " 로컬 키를 지우거나 vault 를 맞추세요(데이터 복호 불능 방지)")
        syncrypto.save_master(key_path, k)
        self._master, self._k_id, self._k_enc = None, None, None

    # -- 서명 요청 --------------------------------------------------------

    def _signed(self, method, path, query="", body=b""):
        did = self._device_id()
        if not did:
            raise NotEnrolled("이 머신은 아직 등록되지 않았습니다")
        ts = "%.0f" % self._now()
        nonce = os.urandom(16).hex()
        full = path + (("?" + query) if query else "")
        import hashlib
        msg = "|".join(["v1", method, full, ts, nonce,
                        hashlib.sha256(body).hexdigest()]).encode()
        sig = _b64u(self._device_key().sign(msg))
        return self.transport(method, path, query, body, {
            "X-Sync-Device": did, "X-Sync-Ts": ts, "X-Sync-Nonce": nonce,
            "X-Sync-Sig": sig, "Content-Type": "application/x-ndjson"})

    def require_sync_schema(self) -> None:
        """동기화 칼럼이 다 있나 — 없으면 사다리를 한 번 더 올려 보고, 그래도 없으면
        `SchemaNotReady`(경로 포함)를 던진다. push/pull 의 첫 DB 질의보다 먼저 부른다."""
        conn = self.conn
        missing = usagedb.missing_sync_columns(conn)
        if not missing:
            return
        try:
            usagedb._ensure_schema(conn)
        except sqlite3.Error:
            pass                    # 아래 재판정이 말한다 — 여기서 새 예외를 만들지 않는다
        missing = usagedb.missing_sync_columns(conn)
        if missing:
            raise SchemaNotReady(
                "토큰 DB 스키마가 덜 올랐습니다(%s 없음) — 다음 주기에 다시 시도: %s"
                % (", ".join(missing), usagedb.db_file(conn)))

    # -- push(limits) -----------------------------------------------------

    def push_limits(self, batch: int = PUSH_BATCH) -> dict:
        """아직 안 보낸 자기 limits 행을 봉인해 올린다. {sent, accepted, ignored}.

        대상은 **자기 host 의 lkey 있는 행**뿐이다 — 남에게서 받은 행을 되돌려
        보내면 무한 왕복이 된다(합집합이라 정확성은 깨지지 않지만 낭비다)."""
        if not self.encrypt:
            raise SyncError("평문 업로드는 지원하지 않습니다(token_sync_encrypt=on)")
        k_id, k_enc = self._keys()
        host = self.host_id
        usagedb.backfill_limits_lkey(self.conn, host)
        cursor = usagedb.get_export_cursor(self.conn, "limits")
        rows = self.conn.execute(
            "SELECT rowid AS rid, * FROM limits WHERE rowid>? AND lkey IS NOT NULL"
            " AND (host IS NULL OR host=?) ORDER BY rowid LIMIT ?",
            (cursor, host, int(batch))).fetchall()
        if not rows:
            return {"sent": 0, "accepted": 0, "ignored": 0}
        lines, last = [], cursor
        vault = ""      # AAD 의 vault 자리 — 서버가 vault 를 알려주지 않으므로 빈값
        for r in rows:
            last = r["rid"]
            acct = r["account"]
            if self.accounts and acct not in self.accounts:
                continue                    # 내보내기 계정 화이트리스트(§8.5)
            payload = _limits_payload(r, host)
            rk = syncrypto.rkey(k_id, KIND_LIM, r["lkey"])
            aid = syncrypto.acct_id(k_id, acct)
            nonce, ct = syncrypto.seal(
                k_enc, syncrypto.aad(vault, KIND_LIM, rk, aid),
                json.dumps(payload, ensure_ascii=False).encode())
            lines.append(json.dumps({"kind": KIND_LIM, "rkey": rk,
                                     "acct_id": aid, "ct": _b64u(ct),
                                     "nonce": _b64u(nonce)}))
        if not lines:
            usagedb.set_export_cursor(self.conn, "limits", last, self._now())
            return {"sent": 0, "accepted": 0, "ignored": 0}
        body = ("\n".join(lines) + "\n").encode()
        status, _, resp = self._signed("POST", "/v1/events", "", body)
        if status != 200:
            _raise_http(status, resp, "업로드")
        try:
            out = json.loads(resp)
        except ValueError as e:
            raise SyncError("서버 응답 형식 오류") from e
        # 성공한 **뒤에만** 커서를 전진시킨다.
        usagedb.set_export_cursor(self.conn, "limits", last, self._now())
        return {"sent": len(lines), "accepted": int(out.get("accepted", 0)),
                "ignored": int(out.get("ignored", 0))}

    # -- push(usage_xc) ---------------------------------------------------

    def push_xc(self, batch: int = PUSH_BATCH) -> dict:
        """아직 안 보낸 자기 usage_xc 행을 봉인해 올린다. {sent, accepted, ignored}.

        limits 와 같은 규율(자기 host 행만·성공 뒤에만 커서 전진)이되 두 가지가
        다르다:
        - **rkey 는 xkey 로 만든다**(`message.id:requestId`). 전역 고유라 서버의
          `(vault,kind,rkey)` 유니크가 곧 머신 간 dedup 이 된다 — 이게 이 설계에서
          병합이 "단순 합집합"으로 성립하는 이유다(설계 §1.1).
        - 행이 limits 의 20배라 배치가 한 번에 다 못 나간다. 커서(rowid)가 남으므로
          다음 주기가 이어서 보낸다(따라잡을 때까지 반복)."""
        if not self.encrypt:
            raise SyncError("평문 업로드는 지원하지 않습니다(token_sync_encrypt=on)")
        k_id, k_enc = self._keys()
        host = self.host_id
        cursor = usagedb.get_export_cursor(self.conn, "usage_xc")
        rows = self.conn.execute(
            "SELECT rowid AS rid, * FROM usage_xc WHERE rowid>?"
            " AND (host IS NULL OR host=?) ORDER BY rowid LIMIT ?",
            (cursor, host, int(batch))).fetchall()
        if not rows:
            return {"sent": 0, "accepted": 0, "ignored": 0}
        lines, last = [], cursor
        vault = ""      # AAD 의 vault 자리 — 서버가 vault 를 알려주지 않으므로 빈값
        for r in rows:
            last = r["rid"]
            acct = r["account"]
            if self.accounts and acct not in self.accounts:
                continue                    # 내보내기 계정 화이트리스트(§8.5)
            xkey = r["xkey"]
            if not xkey:
                continue
            payload = _xc_payload(r, host)
            rk = syncrypto.rkey(k_id, KIND_XC, str(xkey))
            aid = syncrypto.acct_id(k_id, acct)
            nonce, ct = syncrypto.seal(
                k_enc, syncrypto.aad(vault, KIND_XC, rk, aid),
                json.dumps(payload, ensure_ascii=False).encode())
            lines.append(json.dumps({"kind": KIND_XC, "rkey": rk,
                                     "acct_id": aid, "ct": _b64u(ct),
                                     "nonce": _b64u(nonce)}))
        if not lines:
            usagedb.set_export_cursor(self.conn, "usage_xc", last, self._now())
            return {"sent": 0, "accepted": 0, "ignored": 0}
        body = ("\n".join(lines) + "\n").encode()
        status, _, resp = self._signed("POST", "/v1/events", "", body)
        if status != 200:
            _raise_http(status, resp, "업로드")
        try:
            out = json.loads(resp)
        except ValueError as e:
            raise SyncError("서버 응답 형식 오류") from e
        usagedb.set_export_cursor(self.conn, "usage_xc", last, self._now())
        return {"sent": len(lines), "accepted": int(out.get("accepted", 0)),
                "ignored": int(out.get("ignored", 0))}

    # -- pull -------------------------------------------------------------

    def pull(self, batch: int = PULL_BATCH) -> dict:
        """서버에서 새 이벤트를 받아 병합한다. {rows, merged, rejected}."""
        k_id, k_enc = self._keys()
        st = usagedb.get_sync_remote(self.conn, self.REMOTE) or {}
        since = _int(st.get("cursor"), 0)
        query = "since=%d&limit=%d" % (since, int(batch))
        status, _, resp = self._signed("GET", "/v1/events", query, b"")
        if status != 200:
            _raise_http(status, resp, "내려받기")
        merged = rejected = xc_new = 0
        last = since
        host = self.host_id
        for line in resp.decode("utf-8", "replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
                seq = int(ev["seq"])
            except (ValueError, KeyError, TypeError):
                rejected += 1
                continue
            if seq <= last:
                # 서버가 커서를 되돌리거나 재사용하면 무한 루프가 된다 — 방어적 중단.
                raise SyncError("서버 커서가 전진하지 않습니다(seq=%d)" % seq)
            last = seq
            rec = self._open_event(ev, k_id, k_enc)
            if rec is None:
                rejected += 1
                continue
            if rec.get("host") == host:
                continue            # 내가 올린 것 — 로컬에 이미 있다
            if rec.get("_kind") == KIND_XC:
                # usage_xc 는 xkey PK + INSERT OR IGNORE 라 멱등이 저장소에 있다.
                # tab/pane/pytmux_session 은 **원산지 로컬 좌표**라 받지 않는다
                # (그 머신의 3번 탭이 내 3번 탭이 아니다) → NULL 로 남기고 host 로
                # 출처를 구분한다.
                if usagedb.insert_xc(self.conn, rec, account=rec.get("account")):
                    merged += 1
                    xc_new += 1
            elif usagedb.import_limits(self.conn, rec, rec.get("host"),
                                       rec.get("_lkey")):
                merged += 1
        # C-3(검수): 성공을 쓴 뒤 오류를 또 쓰면 마지막 값이 성공을 덮어 상태가
        # 뒤집힌다. 한 번만 쓴다.
        # 전부 거부되면 사유가 하나뿐이다 — **키가 다르다**. "거부 N건" 만 적으면
        # 사용자는 무엇을 해야 할지 모른다(실기동에서 그랬다).
        why = ""
        if rejected and not merged:
            why = "거부 %d건 — 키 불일치(invite/adopt 로 키 통일)" % rejected
        elif rejected:
            why = "거부 %d건" % rejected
        usagedb.set_sync_remote(self.conn, self.REMOTE, cursor=str(last),
                                last_ok=self._now(), rows_in_delta=merged,
                                last_err=why)
        if xc_new:
            # 남의 머신 행이 들어오면 그 세션의 계정 미상 행을 회수할 근거가 새로
            # 생긴다(P3 §7.2 를 동기화 결과에도 적용 — 안 하면 받아온 41% 가 그대로
            # unknown 으로 남아 "합쳤는데도 계정별 통계가 비는" 상태가 된다).
            try:
                usagedb.backfill_xc_accounts(self.conn)
            except Exception:       # noqa: BLE001 — 회수 실패가 동기화를 깨면 안 된다
                pass
        return {"rows": last - since, "merged": merged, "rejected": rejected,
                "xc": xc_new}

    def pull_labels(self) -> dict:
        """같은 vault 기기들의 **이름**을 받아 둔다(pytmux-517) → `{host_id: label}`.

        `GET /v1/devices` 의 기기 서명 갈래(서버 `_device_list`). ⛔ **옛 서버는 조용히
        견딘다** — 그 갈래가 없는 서버는 401(세션 없음)이나 404 를 주고, 그때 이름 없음은
        종전 축약 표시 그대로다. 이름은 꾸밈이지 회계가 아니라 `pull` 의 성패와 **갈라**
        둔다(`_sync_once` 가 따로 부르고 실패를 삼킨다)."""
        status, _, resp = self._signed("GET", "/v1/devices")
        if status != 200:
            return {}
        try:
            devices = json.loads(resp.decode("utf-8", "replace")).get("devices") or []
        except (ValueError, AttributeError):
            return {}
        labels = {}
        for d in devices:
            if not isinstance(d, dict):
                continue
            host, label = d.get("host_id"), d.get("label")
            if host and label and str(host) != self.host_id:
                labels[str(host)] = str(label)
        if labels:
            usagedb.set_host_labels(self.conn, labels, now=self._now())
        return labels

    def _open_event(self, ev, k_id, k_enc):
        """이벤트 1건 복호·검증. 조금이라도 어긋나면 None(그 줄만 버린다).

        kind 로 갈라 각자의 검증기를 태운다 — **AAD 에 kind 가 들어가므로** 한 종류의
        레코드를 다른 종류로 재라벨해 밀어 넣는 재조합 공격은 복호 단계에서 이미
        실패한다(그래도 검증기는 kind 별로 따로 둔다: 필드 계약이 다르다)."""
        kind = ev.get("kind")
        if kind not in (KIND_LIM, KIND_XC):
            return None
        rk, aid = ev.get("rkey"), ev.get("acct_id")
        if not isinstance(rk, str) or not rk:
            return None
        try:
            ct = _b64u_dec(ev.get("ct") or "")
            nonce = _b64u_dec(ev.get("nonce") or "")
            raw = syncrypto.unseal(k_enc, syncrypto.aad("", kind, rk, aid),
                                   nonce, ct)
        except (ValueError, syncrypto.SyncCryptoError):
            return None                    # 위조·변조·재조합·키 불일치
        try:
            d = json.loads(raw)
        except ValueError:
            return None
        if kind == KIND_XC:
            rec = _validate_xc(d, self._now())
            if rec is None:
                return None
            rec["_kind"] = KIND_XC
            return rec
        rec = _validate_limits(d, self._now())
        if rec is None:
            return None
        rec["_kind"] = KIND_LIM
        rec["_lkey"] = usagedb.limits_lkey(rec.get("host"), rec["ts"],
                                           rec["source"], rec.get("account"))
        return rec


# ── 직렬화·검증(순수 함수 — 테스트의 큰 몫) ────────────────────────────────

_LIM_FIELDS = ("ts", "account", "session_pct", "session_reset", "week_all_pct",
               "week_all_reset", "week_sonnet_pct", "week_sonnet_reset",
               "source", "host")


def _limits_payload(row, host) -> dict:
    """limits 행 → 전송 레코드. **화이트리스트 직렬화**(dict 통째 dump 금지) —
    나중에 컬럼이 늘어도 조용히 새 필드가 새 나가지 않게(설계 §8.1)."""
    out = {}
    keys = row.keys() if hasattr(row, "keys") else row
    for f in _LIM_FIELDS:
        out[f] = row[f] if f in keys else None
    out["host"] = row["host"] if ("host" in keys and row["host"]) else host
    out["v"] = 1
    return out


_XC_FIELDS = ("xkey", "ts", "session_uuid", "model", "account", "input",
              "output", "cache_create", "cache_read", "is_sidechain",
              "tzoff", "host")
# **일부러 빠진 것**: tab·pane·pytmux_session. 이 셋은 원산지 머신의 로컬 좌표라
# 받는 쪽에서 의미가 없고(그 머신의 3번 탭 ≠ 내 3번 탭), 내보내면 "언제 어느 탭에서
# 무엇을 했는가"라는 로컬 작업 구조가 서버에 그대로 남는다(§8.1 화이트리스트 원칙).
_XC_COUNTS = ("input", "output", "cache_create", "cache_read")


def _xc_payload(row, host) -> dict:
    """usage_xc 행 → 전송 레코드(화이트리스트 직렬화)."""
    out = {}
    keys = row.keys() if hasattr(row, "keys") else row
    for f in _XC_FIELDS:
        out[f] = row[f] if f in keys else None
    out["host"] = row["host"] if ("host" in keys and row["host"]) else host
    out["v"] = 1
    return out


def _validate_xc(d, now: float):
    """신뢰불가 usage_xc 레코드 검증 → usagedb.insert_xc 가 받는 dict 또는 None.

    회계 테이블이라 **수치 검증이 핵심**이다 — 여기서 거대값/음수를 흘리면 남의
    머신 하나가 내 lifetime Σ 를 통째로 오염시킨다(로컬 원본은 무사하지만 표시가
    거짓이 된다). ts 는 epoch 초로 저장되므로 문자열 ISO 도 받아 정규화한다."""
    if not isinstance(d, dict) or d.get("v") != 1:
        return None
    xkey = d.get("xkey")
    if not isinstance(xkey, str) or not (0 < len(xkey) <= 256):
        return None
    ts = d.get("ts")
    if isinstance(ts, str):
        ts = usagedb._iso_to_epoch(ts)
    try:
        ts = float(ts)
    except (TypeError, ValueError):
        return None
    if not (now - MAX_SKEW_YEARS * _YEAR <= ts <= now + MAX_SKEW_YEARS * _YEAR):
        return None
    out = {"xkey": xkey, "ts": ts}
    for f, cap in (("session_uuid", 64), ("model", 64), ("account", 256),
                   ("host", 64)):
        v = d.get(f)
        if v is not None and (not isinstance(v, str) or len(v) > cap):
            return None
        out[f] = v
    for f in _XC_COUNTS:
        v = d.get(f, 0)
        if v is None:
            v = 0
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return None
        if not (0 <= v <= TOK_MAX):
            return None
        out[f] = int(v)
    sc = d.get("is_sidechain", 0)
    if isinstance(sc, bool):
        sc = int(sc)
    if sc not in (0, 1):
        return None
    out["is_sidechain"] = sc
    tz = d.get("tzoff")
    if tz is not None:
        if isinstance(tz, bool) or not isinstance(tz, (int, float)):
            return None
        if not (-TZOFF_MAX <= tz <= TZOFF_MAX):
            return None
        tz = int(tz)
    out["tzoff"] = tz
    return out


def _validate_limits(d, now: float):
    """신뢰불가 레코드 검증 → 정규화된 dict 또는 None. 복호에 성공했다는 것은
    "우리 키로 만든 것"이라는 뜻이지 "값이 온전하다"는 뜻이 아니다."""
    if not isinstance(d, dict) or d.get("v") != 1:
        return None
    try:
        ts = float(d.get("ts"))
    except (TypeError, ValueError):
        return None
    if not (now - MAX_SKEW_YEARS * _YEAR <= ts <= now + MAX_SKEW_YEARS * _YEAR):
        return None                        # 과거/미래 창 밖
    src = d.get("source")
    if not isinstance(src, str) or not (0 < len(src) <= 32):
        return None
    out = {"ts": ts, "source": src}
    acct = d.get("account")
    if acct is not None and (not isinstance(acct, str) or len(acct) > 256):
        return None
    out["account"] = acct
    host = d.get("host")
    if host is not None and (not isinstance(host, str) or len(host) > 64):
        return None
    out["host"] = host
    for f in ("session_pct", "week_all_pct", "week_sonnet_pct"):
        v = d.get(f)
        if v is None:
            out[f] = None
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return None
        if not (0 <= v <= PCT_MAX):
            return None
        out[f] = int(v)
    for f in ("session_reset", "week_all_reset", "week_sonnet_reset"):
        v = d.get(f)
        if v is not None and (not isinstance(v, str) or len(v) > 64):
            return None
        out[f] = v
    return out


# ── 설정(서버 속성 + opts 영속) ────────────────────────────────────────────

def configure(server, *, mode=None, url=None, sec=None, accounts=None,
              encrypt=None) -> dict:
    """동기화 설정을 바꾸고 opts 에 영속한다. 바뀐 값만 넘긴다(None=유지).

    설정을 켤 **경로가 코드 안에 있어야** 한다 — opts.json 직접 편집은 서버가 다음
    저장 때 덮어써 조용히 되돌아간다(실제로 물렸다). url 은 https 만 받는다: 평문
    http 로 보내면 요청 서명은 살아 있어도 가명·암호문·트래픽 메타가 그대로 노출되고,
    패스키 등록 자체도 브라우저가 막는다(localhost 는 개발용 예외)."""
    if mode is not None:
        m = str(mode).lower()
        if m not in ("off", "server"):
            raise SyncError("token_sync 는 off 또는 server 입니다")
        if m == "server" and not syncrypto.available():
            # 켜는 시점에 막는다 — 등록까지 가서야 알게 되면 코드를 몇 번이나 새로
            # 발급하며 헤맨다(라이브에서 그랬다).
            raise SyncError(syncrypto.INSTALL_HINT)
        server.token_sync = m
    if url is not None:
        server.token_sync_url = _check_sync_url(url)
    if sec is not None:
        server.token_sync_sec = max(30, int(sec))
    if accounts is not None:
        server.token_sync_accounts = str(accounts).strip()
    if encrypt is not None:
        server.token_sync_encrypt = bool(encrypt)
    save = getattr(server, "_save_opts", None)
    if save is not None:
        save()
    # 설정이 바뀌면 **옛 실패 사유는 더 이상 사실이 아니다**. 남겨 두면 status 가
    # 고쳐진 뒤에도 옛 오류를 계속 보여 준다(실기동에서 그렇게 오해를 샀다).
    conn = getattr(server, "_tokens_db", None)
    if conn is not None and (mode is not None or url is not None):
        try:
            usagedb.set_sync_remote(conn, SyncClient.REMOTE, last_err="")
        except Exception:       # noqa: BLE001 — 정리 실패가 설정을 막으면 안 된다
            pass
    return {"mode": getattr(server, "token_sync", "off"),
            "url": getattr(server, "token_sync_url", ""),
            "sec": getattr(server, "token_sync_sec", 300),
            "accounts": getattr(server, "token_sync_accounts", ""),
            "encrypt": bool(getattr(server, "token_sync_encrypt", True))}


# ── 워커(비동기 — 블로킹은 전부 executor) ──────────────────────────────────

def _sync_disabled_by_env() -> bool:
    """시험·스크래치 홈(PYTMUX_TOKENS_DB 주입 · PYTMUX_NO_DB_MIGRATE)은 URL 을 **명시**하지
    않는 한 동기화하지 않는다(pytmux-34 인프라 검수 #9 — 스크래치 DB 의 행이 사용자의 실
    동기화 계정으로 올라갈 수 있었다)."""
    if os.environ.get("PYTMUX_TOKEN_SYNC_URL"):
        return False
    return bool(os.environ.get("PYTMUX_TOKENS_DB")
                or os.environ.get("PYTMUX_NO_DB_MIGRATE"))


# 취소된 워커가 이미 돌고 있는 한 바퀴를 기다려 주는 상한(초). 그 바퀴는 스레드라 취소가
# 못 멈추고, 그 스레드가 연 DB 연결은 바퀴 끝(`_sync_once` 의 finally)에서만 닫힌다.
_CANCEL_GRACE = 5.0


async def _run_cycle(server, loop, client):
    """한 바퀴를 executor 에서 돌린다 — 취소돼도 **그 바퀴가 끝날 때까지 짧게 기다린다**.

    ☠ 종전엔 서버 종료가 워커를 취소하면 `await run_in_executor` 만 풀리고 스레드는 계속
    돌았다. 그 바퀴가 연 토큰 DB 연결은 바퀴 끝에서야 닫히므로, 종료 직후 그 파일을 지우려는
    쪽(시험 teardown · Windows 는 열린 파일을 못 지운다)과 경주했다(pytmux-776 · CI windows
    3.13: 닫힌 포트에 붙는 데 걸리는 동안 teardown 이 먼저 왔다). 진행 중인 바퀴는
    `server._token_sync_inflight` 로도 드러낸다 — 거두는 쪽이 그것을 기다릴 수 있게."""
    import asyncio
    fut = loop.run_in_executor(None, _sync_once, client)
    server._token_sync_inflight = fut
    try:
        await asyncio.shield(fut)
    except asyncio.CancelledError:
        await asyncio.wait({fut}, timeout=_CANCEL_GRACE)
        if fut.done() and not fut.cancelled():
            fut.exception()            # 취소된 뒤의 실패는 삼킨다(미회수 경고 방지)
        raise
    finally:
        if getattr(server, "_token_sync_inflight", None) is fut:
            server._token_sync_inflight = None


async def run_worker(server, make_client=None, sleep=None):
    """서버 수명 동안 도는 주기 워커. 설정이 off 면 그냥 잠만 잔다(켜면 다음
    주기에 붙는다 — 재시작 없이 토글되게).

    예외는 **삼키되 사유를 남긴다**(`sync_remote.last_err` + error.log 1회) —
    동기화가 죽어도 pytmux 는 계속 돌아야 하고, 조용히 멈추면 안 된다."""
    import asyncio
    sleep = sleep or asyncio.sleep
    fails = 0
    while getattr(server, "running", True):
        interval = max(30, int(getattr(server, "token_sync_sec", 300) or 300))
        mode = str(getattr(server, "token_sync", "off") or "off")
        if (mode != "server" or not getattr(server, "token_sync_url", "")
                or _sync_disabled_by_env()):
            await sleep(interval)
            continue
        try:
            client = (make_client or _client_for)(server)
            loop = asyncio.get_running_loop()
            await _run_cycle(server, loop, client)
            fails = 0
        except asyncio.CancelledError:
            raise
        except NotEnrolled:
            pass                # 등록 전에는 조용히 대기(사용자 행동 필요)
        except SchemaNotReady as e:
            # 덜 오른 토큰 DB 는 다음 connect 가 다시 올리는 일시 상태다(pytmux-546) —
            # 사유(경로 포함)만 남긴다. 트레이스백은 무관한 시험을 떨궜다.
            # 실패 횟수에는 안 넣는다 — 지수 백오프(최대 1시간)를 탈 일이 아니라 다음
            # 주기에 곧바로 다시 볼 일이다(pytmux-34 인프라 검수).
            _note_state(server, e)
        except SyncRejected as e:
            # 기기 폐기(401)·상한(429)·쿼터(507) — 사용자 행동이 필요한 상태(검수 #11).
            fails += 1
            _note_state(server, e)
        except SyncUnreachable as e:
            # 서버에 **닿지 못한 것**은 이 상자 밖의 상태다(pytmux-474 ⓐ). `_net_why` 가
            # 이미 한 줄로 진단해 뒀고 그 줄은 last_err 로 패널에 뜬다 — 트레이스백은
            # 더 알려주는 것이 없으면서 ①매 주기 같은 것이 쌓여 로그가 부풀고 ②서버
            # 예외 가드가 그것을 "조용한 서버 크래시"로 읽어 **무관한 테스트를 떨군다**.
            # SyncCryptoUnavailable·읽기전용 DB 가 같은 이유로 먼저 옮겨간 자리다.
            # ⛔ **닿았는데 실패한 것**(HTTP 4xx/5xx·응답 형식 = 그냥 `SyncError`)은
            #   여기 안 걸린다 — 그건 서버나 우리 쪽 결함일 수 있어 로그가 필요하다.
            #   ★ 기본 주소가 실 서버라(`default_sync_url`) **등록하지 않은 상자도**
            #   매 주기 이 길을 지난다. 그래서 이 갈림이 없으면 네트워크가 잠깐 흔들린
            #   것만으로 아무 상자에서나 S1 이 태어난다(실측이 그랬다).
            fails += 1
            _note_state(server, e)
        except syncrypto.SyncCryptoUnavailable as e:
            # 선택 의존성(cryptography) 미설치는 **크래시가 아니라 설정 상태**다 —
            # NotEnrolled 와 같은 부류(사용자 행동 필요)로 다룬다. 사유는 남기되
            # (last_err → 패널이 설치 안내를 보여 준다) error.log 에 트레이스백은
            # 안 쌓는다: ①매 주기 같은 것이 다시 나 로그가 부풀고 ②서버 예외 가드가
            # 그 트레이스백을 "조용한 서버 크래시"로 읽어 **무관한 테스트**를 떨군다
            # (GHA ubuntu · cryptography 없는 로컬 3.11 양쪽에서 실측).
            fails += 1
            _note_state(server, e)
        except sqlite3.OperationalError as e:
            # 읽기 전용 토큰 DB 도 같은 부류다(pytmux-124) — p4 워크스페이스는 열지
            # 않은 파일을 읽기 전용으로 두고, 그 자리에 DB 가 있으면 push 의 첫 쓰기
            # (backfill_limits_lkey)부터 전부 이 예외다. 고칠 것은 코드가 아니라 파일
            # 권한이므로 사유만 남기고(패널이 읽는다) 트레이스백은 안 쌓는다.
            fails += 1
            if usagedb.is_readonly_error(e):
                _note_state(server, e)
            else:
                _note_error(server, e)
        except Exception as e:  # noqa: BLE001
            fails += 1
            _note_error(server, e)
        # 지수 백오프(최대 1시간) — 서버가 죽었을 때 재연결 폭주를 막는다.
        await sleep(min(3600, interval * (2 ** min(fails, 5))))


def reset_cursors(conn) -> None:
    """내보내기·받기 커서를 0 으로 되돌린다 — **전량 재업로드/재수신**.

    키를 바꾸거나 서버를 비운 뒤에 필요하다. 병합은 멱등(xkey·lkey 유니크)이라 다시
    올려도 중복이 생기지 않는다 — 그래서 "처음부터 다시" 가 안전한 복구 수단이다."""
    usagedb.set_export_cursor(conn, "limits", 0)
    usagedb.set_export_cursor(conn, "usage_xc", 0)
    usagedb.set_sync_remote(conn, SyncClient.REMOTE, cursor="0", last_err="")


def _sync_once(client) -> dict:
    """push(limits→usage_xc) → pull 한 바퀴(블로킹). executor 안에서만 부른다.

    limits 를 먼저 올린다 — 행 수가 1/20 이라 체감 값(5h%/1w%)이 usage_xc 백로그를
    기다리지 않고 먼저 도착한다(설계 §1.3). usage_xc 는 배치가 남으면 다음 주기가
    이어 받는다.

    끝나면(실패해도) 이 스레드가 연 연결을 닫는다 — `SyncClient.release_thread_conn`."""
    try:
        return _sync_once_body(client)
    finally:
        release = getattr(client, "release_thread_conn", None)
        if release is not None:
            release()


def _sync_once_body(client) -> dict:
    client.require_sync_schema()    # push 의 첫 질의(백필)보다 먼저 — pytmux-546
    if not client._device_id():
        # 등록 전에는 _keys() 가 비밀 파일(sync_vault.key)을 만들지 않게 여기서 멈춘다
        # (pytmux-34 인프라 검수 #9).
        raise NotEnrolled("이 머신은 아직 등록되지 않았습니다")
    up = client.push_limits()
    up_xc = client.push_xc()
    down = client.pull()
    # 이름은 꾸밈이다(pytmux-517) — 못 받아도 한 바퀴는 성공이다.
    try:
        client.pull_labels()
    except Exception:           # noqa: BLE001 — 옛 서버·일시 오류가 회계를 깨면 안 된다
        pass
    return {"push": up, "push_xc": up_xc, "pull": down,
            "sent": up.get("sent", 0) + up_xc.get("sent", 0),
            "rejected": down.get("rejected", 0)}


def _client_for(server):
    # tokens_db_path 는 **@property(str)** 다 — 호출하면 'str' object is not callable
    # 로 죽는다(실기동에서 등록이 이 줄에서 실패했다. servermixin 은 같은 주의를
    # 주석으로 달아 두고 있었는데 이 경로만 놓쳤다).
    path = server.tokens_db_path
    # ⛔ **마이그레이션을 여기서 확정시킨다**(pytmux-474). 이 함수는 워커 코루틴이
    # 일을 executor 로 밀기 **전에**, 곧 서버의 단일 스레드 루프 위에서 불린다 —
    # 그 자리에서 이전을 끝내 두면 워커 스레드가 여는 제 연결은 **완성된 파일**만
    # 본다. 안 하면 두 경쟁이 남는다(둘 다 실측):
    #   ⑴ 이전이 <home>/db 로 72MB 를 복사하는 도중 워커가 그 경로를 열어
    #      `database disk image is malformed` — error.log 트레이스백(이 이슈의 원인).
    #      복사 자체도 원자적으로 고쳤지만(`_copy_db_tree`) 순서를 정하는 쪽이 원본이다.
    #   ⑵ **역경쟁** — 워커가 먼저 이기면 그 자리에 **빈 DB** 가 생기고, 이전은 멱등
    #      가드(`if os.path.exists(new_path): return`)에 걸려 영영 안 돈다. 그러면
    #      "PYTMUX_HOME 을 켜면 기존 토큰 이력이 따라온다"(2026-06-17)는 약속이 조용히
    #      깨진다 — 격리 홈의 토큰 DB 가 4KB 빈 파일로 남은 것을 실측했다.
    # ⚠ **연결까지 열지는 않는다**(`_tokens_db_conn` 을 부르지 않는다). 그러면 토큰
    #   DB 의 **최초 사용 시점**이 서버 기동으로 당겨져 레거시 JSONL 일회 임포트와
    #   연결 실패 진단이 기동 때 일어난다 — 그 시점을 단언하는 시험 둘이 실제로
    #   붉어졌다. 이 자리에 필요한 것은 «순서»뿐이지 «연결»이 아니다.
    migrate = getattr(server, "_migrate_legacy_db", None)
    if callable(migrate):
        migrate(path)
    # 연결은 넘기지 않는다 — 워커는 executor 스레드에서 도는데 sqlite 연결은 만든
    # 스레드에서만 쓸 수 있다(실기동 오류: "SQLite objects created in a thread…").
    # SyncClient.conn 이 쓰는 스레드마다 자기 연결을 연다. 지연 오픈이라 Claude 활동이
    # 아직 없는 새 머신에서도 등록이 막히지 않는다(등록이 활동보다 먼저인 게 정상).
    db_dir = os.path.dirname(path)
    accounts = [a.strip() for a in
                str(getattr(server, "token_sync_accounts", "") or "").split(",")
                if a.strip()]
    return SyncClient(None, db_dir,
                      http_transport(str(server.token_sync_url)),
                      accounts=accounts,
                      encrypt=bool(getattr(server, "token_sync_encrypt", True)),
                      db_path=path)


def _note_last_err(server, exc) -> None:
    """사유를 DB(`sync_remote.last_err`)에만 적는다 — 패널이 읽어 보여 주는 자리."""
    try:
        conn = getattr(server, "_tokens_db", None)
        if conn is not None:
            usagedb.set_sync_remote(conn, SyncClient.REMOTE, last_err=str(exc)[:200])
    except Exception:           # noqa: BLE001 — 기록 실패가 워커를 죽이면 안 된다
        pass


def _note_error(server, exc):
    """진짜 실패 — last_err + error.log(트레이스백)."""
    _note_last_err(server, exc)
    log = getattr(server, "_log_error", None)
    if log is not None:
        log("token_sync: %s" % exc)


def _note_state(server, exc):
    """사용자 행동이 필요한 **상태**(선택 의존성 미설치 등) — last_err 까지만.

    error.log 는 "서버가 조용히 터졌다"를 찾는 자리다. 설치 안내 한 줄이면 되는
    것을 트레이스백으로 쌓으면 진짜 크래시가 그 사이에 묻힌다."""
    _note_last_err(server, exc)


# ── 작은 유틸 ──────────────────────────────────────────────────────────────

def _b64u(raw: bytes) -> str:
    import base64
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64u_dec(s: str) -> bytes:
    import base64
    pad = "=" * ((-len(s)) % 4)
    return base64.urlsafe_b64decode(s + pad)


def _http_why(status: int, body, what: str) -> str:
    """실패 사유를 **구분해서** 돌려준다. 같은 문구로 뭉뚱그리면 엉뚱한 곳을 고치게 된다."""
    snippet = ""
    try:
        snippet = (body or b"").decode("utf-8", "replace").strip()[:80]
    except Exception:       # noqa: BLE001
        pass
    if status == 401:
        return "%s 거부(401) — 코드 만료·오타이거나 기기가 폐기됐습니다" % what
    if status == 403:
        hint = "앞단 CDN/WAF 차단으로 보입니다" if "1010" in snippet or "cloudflare" in snippet.lower() \
            else "서버가 접근을 거부했습니다"
        return "%s 거부(403) — %s: %s" % (what, hint, snippet)
    if status == 429:
        return "%s 거부(429) — 요청이 너무 잦습니다(잠시 후 재시도)" % what
    if status == 507:
        return "%s 거부(507) — 서버 저장 쿼터 초과" % what
    return "%s 거부(HTTP %d) %s" % (what, status, snippet)


def _int(v, default):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _hostname():
    import socket
    try:
        return socket.gethostname()[:64]
    except OSError:
        return "machine"
