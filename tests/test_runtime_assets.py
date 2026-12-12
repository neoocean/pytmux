"""플러그인 제거 S16(pytmux-815) — 내장 서버 런타임 덩어리에 기능 패키지가 **빠짐없이** 실리는가.

`client/scripts/build_runtime.py` 는 `pytmuxlib` 을 **허용 목록**으로 옮긴다(실 데이터가 새지 않게).
허용 목록은 확장자라 `.py` 가 아닌 런타임 자산이 빠지기 쉽다 — 실제로 블록 셸 통합의 zsh shim
`blocks/shellinteg/zsh/.zshenv` 가 확장자가 없어 2026-12-07 까지 덩어리에서 조용히 빠져 있었다
(`blocks/launch.py` 는 그 파일이 없으면 주입을 건너뛴다 — 오류 없이 zsh 에서만 블록이 안 생긴다).

그래서 «무엇이 실리나» 를 자산 하나하나가 아니라 **모집단**으로 잰다: `pytmuxlib` 아래 파일 중
데이터 디렉터리·캐시·기능 문서(`README.md`·`screenshot.svg`)를 뺀 **전부**가 실려야 한다. 새 자산
종류가 생기면 여기서 먼저 운다 — 싣거나(`SOURCE_EXT`/`SOURCE_NAMES`) 문서로 분류하거나 정한다.

되돌리면 실패해야 하는 오라클:
  · `SOURCE_NAMES` 에서 `.zshenv` 를 빼면 → test_every_runtime_asset_is_copied · test_shell_integration_assets_are_copied
  · `NEVER_DIRS` 에서 `db` 를 빼면(실 토큰 DB 가 실린다) → test_no_data_or_docs_are_copied
  · 인벤토리가 중첩 패키지를 첫 마디로 접으면 → test_inventory_groups_by_the_deepest_package
  · 기능 패키지가 모듈 수준에서 Textual/rich 를 물면 → test_features_import_without_textual_or_rich
  · `stage_pytmux` 에서 `copy_extra_assets` 를 빼거나 `EXTRA_ASSETS` 에서 변경 피드를 빼면(pytmux-843 ·
    release-note 탭이 덩어리에서 «찾지 못했습니다» 로만 뜬다) → test_release_note_feed_is_staged_where_the_server_reads_it
"""
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SCRIPTS = os.path.join(_ROOT, "client", "scripts")


def _load(name):
    spec = importlib.util.spec_from_file_location(
        "s16_" + name, os.path.join(_SCRIPTS, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _copied():
    br = _load("build_runtime")
    dest = tempfile.mkdtemp(prefix="pytmux-rt-assets-")
    try:
        out = os.path.join(dest, "pytmuxlib")
        br.copy_source_tree(os.path.join(_ROOT, "pytmuxlib"), out)
        got = set()
        for base, _dirs, files in os.walk(out):
            for f in files:
                got.add(os.path.relpath(os.path.join(base, f), out).replace(os.sep, "/"))
        return br, got
    finally:
        shutil.rmtree(dest, ignore_errors=True)


def _expected(br):
    src = os.path.join(_ROOT, "pytmuxlib")
    want = set()
    for base, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if d not in br.NEVER_DIRS and not d.startswith(".")]
        for f in files:
            if f.endswith((".pyc", ".pyo")) or f.endswith(br.DOC_ONLY_EXT):
                continue
            want.add(os.path.relpath(os.path.join(base, f), src).replace(os.sep, "/"))
    return want


def test_every_runtime_asset_is_copied():
    br, got = _copied()
    want = _expected(br)
    missing = sorted(want - got)
    assert not missing, ("덩어리에서 빠지는 pytmuxlib 자산 — 싣거나(SOURCE_EXT/SOURCE_NAMES) "
                         "문서로 분류할 것(DOC_ONLY_EXT)", missing)


def test_shell_integration_assets_are_copied():
    _br, got = _copied()
    for rel in ("blocks/shell-integration.sh", "blocks/shell-integration.ps1",
                "blocks/shell-integration.fish",
                "blocks/shellinteg/bash/rcfile.sh", "blocks/shellinteg/zsh/.zshenv",
                "blocks/launch.py"):
        assert rel in got, ("셸 통합 자산이 덩어리에서 빠졌다", rel)


def test_release_note_feed_is_staged_where_the_server_reads_it():
    """`pytmux/` 가 덩어리 안의 `PROJECT_DIR` 이다 — 서버(`releasenotes.feed_path`)가 읽는 상대 경로에
    변경 피드가 서야 하고, 그 자리를 읽으면 실제로 판이 나와야 한다(양성)."""
    from pytmuxlib import releasenotes
    br = _load("build_runtime")
    root = tempfile.mkdtemp(prefix="pytmux-rt-feed-")
    try:
        br.stage_pytmux(root, [])
        staged = os.path.join(root, "pytmux", *releasenotes.FEED_REL)
        assert os.path.isfile(staged), ("변경 피드가 덩어리에 안 실렸다", staged)
        src = os.path.join(_ROOT, *releasenotes.FEED_REL)
        with open(staged, "rb") as a, open(src, "rb") as b:
            assert a.read() == b.read()
        vs = releasenotes.load_versions(staged)
        assert len(vs) >= 2 and vs[-1]["date"] == "2026-06-02", [v["date"] for v in vs[-2:]]
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_every_feature_package_is_copied():
    _br, got = _copied()
    # 기능 목록은 도구용 한 자리(`scripts/feature_list.py` — FEATURE_PACKAGES 우선)에서 읽는다.
    spec = importlib.util.spec_from_file_location(
        "s16_feature_list", os.path.join(_ROOT, "scripts", "feature_list.py"))
    fl = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fl)
    feats = fl.feature_dirs(_ROOT)
    assert len(feats) >= 10, ("기능 목록을 못 읽었다", feats)
    for f in feats:
        assert f.startswith("pytmuxlib/"), f
        rel = f[len("pytmuxlib/"):] + "/__init__.py"
        assert rel in got, ("기능 패키지가 덩어리에서 빠졌다", f)


def test_no_data_or_docs_are_copied():
    br, got = _copied()
    bad = [r for r in got
           if r.endswith(br.DOC_ONLY_EXT) or r.endswith((".db", ".db-wal", ".db-shm", ".key"))
           or any(part in br.NEVER_DIRS for part in r.split("/")[:-1])]
    assert not bad, ("데이터·문서가 덩어리에 실렸다", bad)


def test_inventory_groups_by_the_deepest_package():
    ri = _load("runtime_inventory")
    F = ri.KIND_FILE
    entries = [(F, 0o644, rel, b"") for rel in (
        "pytmux/pytmuxlib/__init__.py",
        "pytmux/pytmuxlib/server.py",
        "pytmux/pytmuxlib/claude/__init__.py",
        "pytmux/pytmuxlib/claude/servermixin.py",
        "pytmux/pytmuxlib/claude/namesync/__init__.py",
        "pytmux/pytmuxlib/claude/namesync/screen.py",
        "pytmux/pytmuxlib/overlays/__init__.py",
        "pytmux/pytmuxlib/overlays/clock/__init__.py",
        "pytmux/pytmuxlib/overlays/clock/render.py",
        "pytmux/pytmuxlib/blocks/__init__.py",
        "pytmux/pytmuxlib/blocks/shellinteg/zsh/.zshenv",
        "pytmux/pytmuxlib/spec/box_bits.json",
        "pytmux/pytmuxlib/plugins/__init__.py",
        "pytmux/pytmuxlib/plugins/mdir/__init__.py",
        "pytmux/pytmuxlib/plugins/mdir/screen.py",
    )]
    pk = ri.package_dirs(entries)
    g = lambda rel: ri.group_of(rel, pk)  # noqa: E731
    assert g("pytmux/pytmuxlib/server.py") == "pytmux/pytmuxlib"
    assert g("pytmux/pytmuxlib/claude/servermixin.py") == "pytmux/pytmuxlib/claude"
    assert g("pytmux/pytmuxlib/claude/namesync/screen.py") == "pytmux/pytmuxlib/claude/namesync"
    assert g("pytmux/pytmuxlib/overlays/clock/render.py") == "pytmux/pytmuxlib/overlays/clock"
    assert g("pytmux/pytmuxlib/blocks/shellinteg/zsh/.zshenv") == "pytmux/pytmuxlib/blocks"
    assert g("pytmux/pytmuxlib/spec/box_bits.json") == "pytmux/pytmuxlib/spec"
    # 이사 전 덩어리도 같은 규칙으로 플러그인마다 갈린다.
    assert g("pytmux/pytmuxlib/plugins/mdir/screen.py") == "pytmux/pytmuxlib/plugins/mdir"


# 덩어리의 파이썬에는 wcwidth(·pywinpty)만 있다 — Textual 도 rich 도 없다. 서버는 기동에서 기능
# 패키지를 **전부** import 하므로(`features.import_all` · 실패를 삼키지 않는다) 기능 하나가 모듈
# 수준에서 rich 를 물면 내장 서버가 통째로 안 뜬다. 2026-12-07 실측: `pytmuxlib/ime/__init__.py`
# 의 `from pytmuxlib.clientutil import has_hangul`(clientutil 이 rich 를 문다) 때문에 푼 덩어리에서
# start-server 가 「필수 의존성 'rich' 이(가) 없습니다」로 죽었다. 옛 훑기 로더는 깨진 import 를
# 조용히 건너뛰어 이 결함이 안 보였다.
_NO_UI_PROBE = r"""
import sys
class _Block:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in ("rich", "textual"):
            raise ModuleNotFoundError("blocked: " + name, name=name)
sys.meta_path.insert(0, _Block())
sys.path.insert(0, sys.argv[1])
import pytmuxlib.server  # noqa: F401
from pytmuxlib import features
features.import_all()
print("OK")
"""


def test_features_import_without_textual_or_rich():
    r = subprocess.run([sys.executable, "-c", _NO_UI_PROBE, _ROOT],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=120)
    tail = (r.stdout + r.stderr).strip().splitlines()[-3:]
    assert r.returncode == 0 and "OK" in r.stdout, (
        "Textual/rich 없는 파이썬(= 내장 런타임)에서 서버 쪽 기능 import 가 깨졌다", tail)
