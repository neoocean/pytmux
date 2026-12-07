"""pytmux-804 (플러그인 제거 S05) — 토큰 DB 의 기본 자리가 코드 위치에서 떨어졌는지.

사람 결정 D5: DB 는 **코드 옆**(`pytmuxlib/claude/db/` = `ipc.TOKENS_DB_DIR`)에 두되 그 자리를
DB 를 여는 모듈의 `__file__` 에서 고르지 않는다. 옛 기본 자리(`pytmuxlib/plugins/claude-code/db/`
= `ipc.TOKENS_DB_OLD_DIR`)의 DB 는 첫 기동에 **복사**해 온다(원본 보존).

⛔ 실 DB 를 안 건드린다 — 두 상수를 `harness.patched` 로 스크래치에 세우고 잰다.

되돌리면 실패해야 하는 오라클:
  · `tokens_db_path` 의 셋째 자리를 `os.path.dirname(__file__)` 로 되돌리면
      → test_default_location_is_the_explicit_constant · test_no_file_relative_db_path_in_source
  · `_tokens_db_copy_sources` 에서 옛 플러그인 자리를 빼면 → test_old_plugin_db_migrates_with_rows
  · `_copy_db_companions` 호출을 지우면 → test_sync_identity_files_follow_the_db
  · 그 호출을 `_copy_db_tree` 뒤로 옮기면 → test_companions_land_before_the_main_db
  · 신원 파일을 덮어쓰게 바꾸면 → test_existing_identity_is_not_overwritten
  · 가져오기 스크립트에서 `_migrate_like_server` 호출을 지우면 → test_import_script_migrates_first
"""
import importlib
import os
import sqlite3
import tempfile

import harness
from pytmuxlib import ipc, usagedb, usagelog

sm = importlib.import_module("pytmuxlib.plugins.claude-code.servermixin")


class _Env:
    """환경변수를 구간에 가둔다(None = 지움)."""
    def __init__(self, **kv):
        self.kv, self.saved = kv, {}

    def __enter__(self):
        for k, v in self.kv.items():
            self.saved[k] = os.environ.get(k)
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        return self

    def __exit__(self, *a):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        return False


# 이주가 실제로 도는 환경: 강제 경로·홈·스크래치 스위치 전부 없음.
_PLAIN = dict(PYTMUX_TOKENS_DB=None, PYTMUX_HOME=None, PYTMUX_NO_DB_MIGRATE=None)


class _Srv(sm.ServerClaudeMixin):
    """기본 소켓의 서버 흉내(파일명 = claude-tokens.db). 레거시 루트 db/ 는 스크래치로."""
    def __init__(self, scratch):
        self.sock_path = ipc.default_endpoint()
        self._legacy = os.path.join(scratch, "legacy-root-db", "claude-tokens.db")

    def _legacy_tokens_db_path(self):
        return self._legacy


def _scratch():
    d = tempfile.mkdtemp(prefix="pytmux-804-")
    return d, os.path.join(d, "pytmuxlib", "claude", "db"), \
        os.path.join(d, "pytmuxlib", "plugins", "claude-code", "db")


def _make_db(path, n):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = usagedb.connect(path)
    for i in range(n):
        usagedb.insert(conn, usagelog.make_record(
            ts=1.0 + i, tab=0, pane=1, session=1, account="me@x", tokens=10))
    conn.close()


def _rows(path):
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT COUNT(*) FROM usage").fetchone()[0]
    finally:
        conn.close()


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    os.chmod(path, 0o600)


async def test_default_location_is_the_explicit_constant():
    """평소(환경변수 없음) 자리는 `ipc.TOKENS_DB_DIR` 이고, 그 상수는 플러그인 디렉터리 밖
    코드 옆 `pytmuxlib/claude/db` 다. 옛 자리 상수는 옛 플러그인 db/ 를 가리킨다."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    assert ipc.TOKENS_DB_DIR == os.path.join(root, "pytmuxlib", "claude", "db"), ipc.TOKENS_DB_DIR
    assert ipc.TOKENS_DB_OLD_DIR == os.path.join(
        root, "pytmuxlib", "plugins", "claude-code", "db"), ipc.TOKENS_DB_OLD_DIR
    d, new_dir, _old = _scratch()
    with _Env(**_PLAIN), harness.patched(ipc, TOKENS_DB_DIR=new_dir):
        assert _Srv(d).tokens_db_path == os.path.join(new_dir, "claude-tokens.db")


async def test_no_file_relative_db_path_in_source():
    """DB 를 여는 모듈이 제 `__file__` 로 db/ 자리를 고르는 줄이 다시 들어오지 않는다."""
    src = open(sm.__file__, encoding="utf-8").read()
    assert 'os.path.dirname(__file__), "db"' not in src, \
        "토큰 DB 자리가 다시 모듈 위치(__file__)에 묶였다 — 모듈을 옮기면 이력이 갈라진다"


async def test_old_plugin_db_migrates_with_rows():
    """관문: 옛 자리에 DB 가 있으면 첫 기동에 새 자리에 **같은 행 수**의 DB 가 서고 옛 것은
    남는다. 두 번째 기동은 다시 복사하지 않는다."""
    d, new_dir, old_dir = _scratch()
    old_db = os.path.join(old_dir, "claude-tokens.db")
    _make_db(old_db, 37)
    new_db = os.path.join(new_dir, "claude-tokens.db")
    with _Env(**_PLAIN), harness.patched(ipc, TOKENS_DB_DIR=new_dir, TOKENS_DB_OLD_DIR=old_dir):
        srv = _Srv(d)
        assert srv.tokens_db_path == new_db
        srv._migrate_legacy_db(new_db)
        assert os.path.exists(new_db), "옛 자리 DB 가 새 자리로 안 왔다"
        assert _rows(new_db) == 37, "이주에서 행이 빠졌다"
        assert os.path.exists(old_db) and _rows(old_db) == 37, "원본이 보존되지 않았다"
        # 두 번째 기동: 새 자리에 행을 하나 더하고 옛 자리도 바꾼 뒤 다시 — 그대로여야.
        _make_db(new_db, 1)
        _make_db(old_db, 5)
        srv._migrate_legacy_db(new_db)
        assert _rows(new_db) == 38, "두 번째 기동이 다시 복사했다(멱등 위반)"


async def test_sync_identity_files_follow_the_db():
    """DB 옆의 기기 신원·동기화 비밀과 경고 이력이 바이트 그대로·0600 으로 따라온다.
    안 따라오면 새 자리에서 새 신원·새 마스터 키가 오류 없이 만들어진다."""
    d, new_dir, old_dir = _scratch()
    _make_db(os.path.join(old_dir, "claude-tokens.db"), 3)
    files = {"host_id": b"H" * 32, "sync_device.id": b"I" * 32,
             "sync_device.key": b"K" * 32, "sync_vault.key": b"V" * 44,
             "claude-tokens.warnhist.jsonl": b'{"w":1}\n'}
    for name, data in files.items():
        _write(os.path.join(old_dir, name), data)
    new_db = os.path.join(new_dir, "claude-tokens.db")
    with _Env(**_PLAIN), harness.patched(ipc, TOKENS_DB_DIR=new_dir, TOKENS_DB_OLD_DIR=old_dir):
        _Srv(d)._migrate_legacy_db(new_db)
    for name, data in files.items():
        p = os.path.join(new_dir, name)
        assert os.path.exists(p), "%s 가 안 따라왔다" % name
        assert open(p, "rb").read() == data, name
        if os.name != "nt":
            assert (os.stat(p).st_mode & 0o077) == 0, "%s 가 남에게 열렸다" % name
        assert os.path.exists(os.path.join(old_dir, name)), "원본 %s 가 사라졌다" % name
    left = [n for n in os.listdir(new_dir) if ".part-" in n]
    assert not left, left


async def test_companions_land_before_the_main_db():
    """메인 DB 가 «이주 끝» 표식이라 신원 파일이 그보다 먼저 서야 한다 — 메인이 놓이는
    순간에 이미 sync_vault.key 가 새 자리에 있어야 한다."""
    d, new_dir, old_dir = _scratch()
    _make_db(os.path.join(old_dir, "claude-tokens.db"), 2)
    _write(os.path.join(old_dir, "sync_vault.key"), b"V" * 44)
    new_db = os.path.join(new_dir, "claude-tokens.db")
    seen = []
    real_replace = os.replace

    def spy(src, dst, *a, **kw):
        if dst == new_db:
            seen.append(os.path.exists(os.path.join(new_dir, "sync_vault.key")))
        return real_replace(src, dst, *a, **kw)

    with _Env(**_PLAIN), harness.patched(ipc, TOKENS_DB_DIR=new_dir, TOKENS_DB_OLD_DIR=old_dir), \
            harness.patched(os, replace=spy):
        _Srv(d)._migrate_legacy_db(new_db)
    assert seen == [True], "메인 DB 가 신원 파일보다 먼저(또는 없이) 놓였다: %r" % seen


async def test_existing_identity_is_not_overwritten():
    """새 자리에 이미 신원이 있으면(그 자리에서 등록했다) 옛 것으로 덮지 않는다."""
    d, new_dir, old_dir = _scratch()
    _make_db(os.path.join(old_dir, "claude-tokens.db"), 2)
    _write(os.path.join(old_dir, "host_id"), b"OLD" * 8)
    _write(os.path.join(new_dir, "host_id"), b"NEW" * 8)
    new_db = os.path.join(new_dir, "claude-tokens.db")
    with _Env(**_PLAIN), harness.patched(ipc, TOKENS_DB_DIR=new_dir, TOKENS_DB_OLD_DIR=old_dir):
        _Srv(d)._migrate_legacy_db(new_db)
    assert open(os.path.join(new_dir, "host_id"), "rb").read() == b"NEW" * 8
    assert _rows(new_db) == 2


async def test_old_plugin_copy_is_atomic():
    """pytmux-474 의 원자성 규약이 새 원본(옛 플러그인 자리)에도 선다: 복사 도중 최종 이름이
    보이지 않는다."""
    if os.name == "nt":
        from run import skip
        skip("os.replace 원자성 규약은 POSIX 에서 잰다")
    import shutil
    d, new_dir, old_dir = _scratch()
    _make_db(os.path.join(old_dir, "claude-tokens.db"), 4)
    new_db = os.path.join(new_dir, "claude-tokens.db")
    wrote, real_copy2 = [], shutil.copy2

    def spy(s, dst, *a, **kw):
        wrote.append(dst)
        assert not os.path.exists(new_db), "복사 도중 최종 파일이 보인다"
        return real_copy2(s, dst, *a, **kw)

    with _Env(**_PLAIN), harness.patched(ipc, TOKENS_DB_DIR=new_dir, TOKENS_DB_OLD_DIR=old_dir), \
            harness.patched(shutil, copy2=spy):
        _Srv(d)._migrate_legacy_db(new_db)
    assert wrote and new_db not in wrote, wrote
    assert _rows(new_db) == 4


async def test_home_prefers_code_location_then_old_plugin():
    """PYTMUX_HOME 통합이면 원본 차례가 코드 옆 자리 → 옛 플러그인 자리다."""
    d, new_dir, old_dir = _scratch()
    home = os.path.join(d, "home")
    _make_db(os.path.join(old_dir, "claude-tokens.db"), 9)
    with _Env(PYTMUX_TOKENS_DB=None, PYTMUX_NO_DB_MIGRATE=None, PYTMUX_HOME=home), \
            harness.patched(ipc, TOKENS_DB_DIR=new_dir, TOKENS_DB_OLD_DIR=old_dir):
        srv = _Srv(d)
        target = srv.tokens_db_path
        assert target.startswith(os.path.join(home, "db")), target
        assert srv._tokens_db_copy_sources(target) == [
            os.path.join(new_dir, "claude-tokens.db"),
            os.path.join(old_dir, "claude-tokens.db")]
        srv._migrate_legacy_db(target)          # 코드 옆 자리는 없다 → 옛 자리에서
        assert _rows(target) == 9


async def test_import_script_migrates_first():
    """가져오기 스크립트가 서버보다 먼저 새 자리에 빈 DB 를 만들면 서버 이주가 건너뛰어
    이력이 갈라진다 — 스크립트도 같은 이주를 먼저 돈다."""
    import importlib.util
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location(
        "_import_transcript_tokens_804", os.path.join(root, "scripts", "import_transcript_tokens.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    d, new_dir, old_dir = _scratch()
    _make_db(os.path.join(old_dir, "claude-tokens.db"), 6)
    _write(os.path.join(old_dir, "sync_vault.key"), b"V" * 44)
    with _Env(**_PLAIN), harness.patched(ipc, TOKENS_DB_DIR=new_dir, TOKENS_DB_OLD_DIR=old_dir), \
            harness.patched(sm.ServerClaudeMixin, _legacy_tokens_db_path=lambda self: os.path.join(
                d, "legacy-root-db", "claude-tokens.db")):
        path = mod._resolve_db_path()
        assert path == os.path.join(new_dir, "claude-tokens.db"), path
        mod._migrate_like_server(path)
    assert _rows(path) == 6
    assert os.path.exists(os.path.join(new_dir, "sync_vault.key"))
    # 호출부: main 이 기본 자리일 때 그 함수를 부른다(호출 제거 뮤테이션을 문다).
    src = open(os.path.join(root, "scripts", "import_transcript_tokens.py"), encoding="utf-8").read()
    assert "_migrate_like_server(db_path)" in src
