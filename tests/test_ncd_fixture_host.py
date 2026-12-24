"""ncd 픽스처(`client/…/fixtures/features/ncd.json`)는 **어느 OS 에서 뽑아도 같은 글자**여야 한다.

`ntpath.normcase` 는 도는 OS 마다 규칙이 다르다 — Windows 는 `LCMapStringEx`(글자 하나가 하나로 ·
`İ` 그대로 · 끝의 `Σ` → `σ`), 그 밖은 `str.lower()`(`İ` → `i̇` · 끝의 `Σ` → `ς`). 생성기
(`client/scripts/gen_feat_ncd_fixture.py`)가 뽑은 상자의 값을 그대로 싣던 때에는 맥에서 뽑으면 두
줄이 갈려 `check_fixtures.py` 가 맥에서 늘 붉었고, 맥에서 `--write` 하면 Rust 의 `feat_ncd` 가
떨어졌다(pytmux-1036 후속). 이제 `nt` 갈래는 언제나 **Windows 서버의 답**이다(`nt_case`).

여기서는 «다른 상자» 를 흉내 내 그 성질을 **이 상자에서** 잰다 — Windows 게이트가 맥에서 뽑을 값을,
맥 게이트가 Windows 에서 뽑을 값을 본다. 진짜 두 상자의 판정은 `check_fixtures.py` 다.
"""
import importlib.util
import json
import ntpath
import os

import harness  # noqa: F401 (경로 설정)

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_CLIENT = os.path.join(_ROOT, "client")


def _gen():
    path = os.path.join(_CLIENT, "scripts", "gen_feat_ncd_fixture.py")
    spec = importlib.util.spec_from_file_location("gen_feat_ncd_fixture_host", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _committed():
    """픽스처에 실린 `nt` 갈래의 경로 사례들(생성기의 `paths()` 가 낸 것)."""
    with open(os.path.join(_CLIENT, "crates", "server", "tests", "fixtures", "features", "ncd.json"),
              encoding="utf-8") as f:
        return [c for c in json.load(f)["paths"] if c["nt"]]


def _off_windows(p):
    """Windows 밖의 CPython 이 `ntpath.normcase` 로 내는 값(`Lib/ntpath.py` 의 그 줄)."""
    return p.replace("/", "\\").lower()


class _Host:
    """`ntpath` 인 척하되 `normcase` 만 **그 상자의 규칙**인 모듈 — 생성기의 `ntpath` 자리에 끼운다."""

    def __init__(self, normcase):
        self.normcase = normcase

    def __getattr__(self, name):
        return getattr(ntpath, name)


def _generated(gen, windows, normcase):
    """그 상자에서 생성기가 낼 `nt` 갈래의 경로 사례들."""
    with harness.patched(gen, HOST_WINDOWS=windows, ntpath=_Host(normcase)):
        return [c for c in gen.paths() if c["nt"]]


def test_either_host_generates_the_committed_windows_answer():
    gen, want = _gen(), _committed()
    case = {c["p"]: c["case"] for c in want}
    assert list(case) == gen.NT_PATHS, "픽스처와 생성기의 경로 목록이 다르다(다시 뽑는다)"
    # 대조군: 두 규칙이 실제로 갈리는 경로가 있고, 그것이 표가 적은 그 경로들이다.
    split = [p for p in gen.NT_PATHS if _off_windows(p) != case[p]]
    assert split and split == [p for p in gen.NT_PATHS if p in gen.NT_CASE_WINDOWS], split
    # Windows 밖에서 뽑는다 — 잰 값은 `str.lower()` 인데 실리는 것은 Windows 의 답이다.
    assert _generated(gen, False, _off_windows) == want
    # Windows 에서 뽑는다 — 잰 값(= 픽스처의 값)이 그대로 실린다.
    assert _generated(gen, True, case.__getitem__) == want
    # 이 상자의 진짜 `ntpath` 로.
    assert [c for c in gen.paths() if c["nt"]] == want


def test_a_path_the_two_hosts_disagree_on_stops_the_generator_unless_tabled():
    gen = _gen()
    case = {c["p"]: c["case"] for c in _committed()}
    p = next(iter(gen.NT_CASE_WINDOWS))
    with harness.patched(gen, NT_CASE_WINDOWS={}):
        # 표에 없으면 Windows 에서 멈춘다(그대로 두면 맥에서 다른 픽스처가 나온다).
        try:
            _generated(gen, True, case.__getitem__)
        except SystemExit as e:
            assert "NT_CASE_WINDOWS" in str(e) and repr(p) in str(e), e
        else:
            raise AssertionError("두 OS 가 갈리는 경로를 표 없이 받아들였다")
        # 표에 없으면 Windows 밖에서는 `str.lower()` 값이 실린다 — 종전의 결함 모양.
        got = {c["p"]: c["case"] for c in _generated(gen, False, _off_windows)}
        assert got[p] != case[p] and got[p] == _off_windows(p)
