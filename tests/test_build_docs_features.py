"""플러그인 제거 S16(pytmux-815) — 문서 빌드가 «플러그인 디렉터리» 를 전제하지 않는가.

기능 README·`screenshot.svg` 의 자리는 **제 기능 패키지 옆**(`pytmuxlib/<기능>/README.md`)이다.
`scripts/build_docs.py` 는 그 디렉터리들을 기능 목록에서 읽는다(한 자리 `scripts/feature_list.py` · AST) — 목록의 정본은
`pytmuxlib/features.py` 의 `FEATURE_PACKAGES` 하나다 — 옛 `plugins.PLUGIN_MODULES` 뒷길은
S13b(pytmux-812)가 레지스트리와 함께 지웠다.

되돌리면 실패해야 하는 오라클:
  · 목록을 못 읽게 하면(또는 `plugins/` 접두로만 분류하면) → test_every_feature_readme_lands_in_the_feature_section
  · `FEATURE_PACKAGES` 를 안 보고 옛 목록을 보면 → test_feature_packages_wins_over_the_old_list
  · 옛 목록 뒷길을 되살리면 → test_the_old_registry_list_is_no_longer_read
  · 가장 깊은 패키지가 아니라 첫 접두가 이기게 하면 → test_the_deepest_feature_package_owns_the_readme
  · README 가 가리키는 그림이 패키지 옆에 없으면 → test_feature_readme_images_sit_next_to_the_readme
"""
import glob
import importlib.util
import os
import re
import sys
import tempfile

from run import skip

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load():
    try:
        import markdown_it  # noqa: F401  — build_docs 가 import 때 요구한다
    except ImportError:
        skip("markdown-it-py 없음 — scripts/build_docs.py 를 못 싣는다")
        return None
    spec = importlib.util.spec_from_file_location(
        "build_docs_s16", os.path.join(_ROOT, "scripts", "build_docs.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod   # @dataclass 가 제 모듈을 sys.modules 에서 찾는다
    spec.loader.exec_module(mod)
    return mod


def _feature_readmes():
    out = []
    for p in glob.glob(os.path.join(_ROOT, "pytmuxlib", "**", "README.md"), recursive=True):
        out.append(os.path.relpath(p, _ROOT).replace(os.sep, "/"))
    return sorted(out)


def test_every_feature_readme_lands_in_the_feature_section():
    bd = _load()
    if bd is None:
        return
    readmes = _feature_readmes()
    # 8→7(pytmux-881): `claude/usageview` 가 기능 패키지째 은퇴하며 README 하나가 줄었다.
    assert len(readmes) >= 7, ("기능 README 가 줄었다 — 모집단 전제가 깨졌다", readmes)
    wrong = {r: bd.classify(r) for r in readmes if bd.classify(r) != "기능"}
    assert not wrong, ("기능 README 가 「기능」 섹션 밖으로 샜다", wrong)
    assert not any("/plugins/" in r for r in readmes), readmes
    titles = [name for name, _ in bd.SECTIONS]
    assert "기능" in titles and "플러그인" not in titles, titles


def _tree(features=None, plugins=None):
    root = tempfile.mkdtemp(prefix="pytmux-bd-s16-")
    os.makedirs(os.path.join(root, "pytmuxlib", "plugins"))
    if features is not None:
        with open(os.path.join(root, "pytmuxlib", "features.py"), "w", encoding="utf-8") as f:
            f.write("FEATURE_PACKAGES = %r\n" % (tuple(features),))
    if plugins is not None:
        with open(os.path.join(root, "pytmuxlib", "plugins", "__init__.py"), "w",
                  encoding="utf-8") as f:
            f.write("PLUGIN_MODULES = %r\n" % (tuple(plugins),))
    return root


def test_feature_packages_wins_over_the_old_list():
    bd = _load()
    if bd is None:
        return
    root = _tree(features=["pytmuxlib.new_one"], plugins=["pytmuxlib.old_one"])
    assert bd.feature_modules(root) == ("pytmuxlib.new_one",)


def test_the_old_registry_list_is_no_longer_read():
    """S13b(pytmux-812) — `features.py` 가 없고 옛 `plugins/__init__.py` 의 `PLUGIN_MODULES` 만
    있는 트리에서 목록은 **비어야** 한다(옛 뒷길이 되살아나지 않았다). 대조군: 같은 목록을
    `features.py` 에 두면 읽힌다 — 빈 결과가 «아무것도 못 읽는 함수» 의 공허가 아니다."""
    bd = _load()
    if bd is None:
        return
    assert bd.feature_modules(_tree(plugins=["pytmuxlib.old_one"])) == ()
    assert bd.feature_modules(_tree()) == ()
    assert bd.feature_modules(_tree(features=["pytmuxlib.old_one"])) == ("pytmuxlib.old_one",)


def test_the_deepest_feature_package_owns_the_readme():
    bd = _load()
    if bd is None:
        return
    assert bd._feature_of("pytmuxlib/claude/prompthistory") == "prompthistory"
    assert bd._feature_of("pytmuxlib/claude") == "claude"
    assert bd._feature_of("pytmuxlib") is None


def test_feature_readme_images_sit_next_to_the_readme():
    missing = []
    for rel in _feature_readmes():
        d = os.path.join(_ROOT, os.path.dirname(rel))
        with open(os.path.join(_ROOT, rel), encoding="utf-8") as f:
            text = f.read()
        for src in re.findall(r"!\[[^\]]*\]\(([^)\s]+)\)", text):
            if "://" in src:
                continue
            if not os.path.isfile(os.path.join(d, src)):
                missing.append((rel, src))
    assert not missing, ("기능 README 의 그림이 패키지 옆에 없다", missing)
