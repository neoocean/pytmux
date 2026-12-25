"""Windows 배포물의 번들 ConPTY(pytmux-1044) — `client/scripts/bundle_conpty.py`.

재는 것: 바이트를 **해시로 고정**했나(다른 판이면 싣지 않고 멈추나) · 굽는 스크립트가 서버 이진을
놓기 **전에** 이것을 부르나 · 고지가 신고한 파일과 이 스크립트가 놓는 파일이 같은 둘인가.
"""
import hashlib
import importlib.util
import os
import re
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CLIENT_SCRIPTS = os.path.join(ROOT, "client", "scripts")


def _load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(CLIENT_SCRIPTS, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bc = _load("bundle_conpty")
tpn = _load("third_party_notices")

GOOD = {"conpty.dll": b"dll-bytes", "OpenConsole.exe": b"exe-bytes"}
PINNED = {name: hashlib.sha256(data).hexdigest() for name, data in GOOD.items()}


def _folder(td, name, files):
    path = os.path.join(td, name)
    os.makedirs(path)
    for fname, data in files.items():
        with open(os.path.join(path, fname), "wb") as fh:
            fh.write(data)
    return path


def _never():
    raise AssertionError("깔린 pywinpty 를 볼 자리가 아니다")


def test_the_pin_names_exactly_the_two_files_the_server_looks_for():
    assert sorted(bc.PINNED) == ["OpenConsole.exe", "conpty.dll"]
    for name, digest in bc.PINNED.items():
        assert re.fullmatch(r"[0-9a-f]{64}", digest), name
    # 서버가 찾는 이름과 같은가(`crates/pty/src/win/host.rs`).
    with open(os.path.join(ROOT, "client", "crates", "pty", "src", "win", "host.rs"),
              encoding="utf-8") as fh:
        host = fh.read()
    for name in bc.PINNED:
        assert f'"{name}"' in host, f"서버는 {name} 을 그 이름으로 찾지 않는다"


def test_the_notice_declares_the_same_two_files():
    """놓는 파일과 고지가 신고한 파일이 어긋나면 `--check` 가 굽자마자 운다 — 미리 잰다."""
    ships = sorted(s.replace(os.sep, "/") for item in tpn.BUNDLED for s in item.get("ships", ()))
    assert ships == sorted(f"build/conpty/{name}" for name in bc.PINNED), ships
    assert os.path.normpath(bc.OUT) == os.path.normpath(
        os.path.join(ROOT, "client", "build", "conpty"))


def test_bundle_copies_only_bytes_that_match_the_pin():
    with tempfile.TemporaryDirectory() as td:
        src = _folder(td, "src", GOOD)
        out = os.path.join(td, "out", "conpty")
        rc, lines = bc.bundle(out, given=src, pinned=PINNED, installed=_never)
        assert rc == 0, lines
        assert sorted(os.listdir(out)) == ["OpenConsole.exe", "conpty.dll"]
        assert bc.verdict(out, PINNED) == []
        # 맞게 놓여 있으면 다시 쓰지 않는다 — 원본을 보지도 않는다(러너에는 pywinpty 가 없다).
        rc, lines = bc.bundle(out, given=None, pinned=PINNED, installed=_never)
        assert rc == 0 and "그대로 둔다" in lines[0], lines


def test_a_different_build_is_refused_and_nothing_is_written():
    """⛔ 다른 판이 깔린 상자에서 «조용히 다른 것» 을 싣지 않는다."""
    with tempfile.TemporaryDirectory() as td:
        other = _folder(td, "other", dict(GOOD, **{"conpty.dll": b"another build"}))
        partial = _folder(td, "partial", {"conpty.dll": GOOD["conpty.dll"]})
        for src, why in ((other, "sha256 이 다르다"), (partial, "OpenConsole.exe 없다")):
            out = os.path.join(td, "out-" + os.path.basename(src))
            rc, lines = bc.bundle(out, given=src, pinned=PINNED, installed=_never)
            assert rc == 1, lines
            assert not os.path.exists(out), "거절했는데 무언가를 놓았다"
            assert why in "\n".join(lines), lines
        # 볼 자리가 아예 없을 때도 실패다(통과가 아니다).
        rc, lines = bc.bundle(os.path.join(td, "o3"), given=None, pinned=PINNED,
                              installed=lambda: None)
        assert rc == 1 and "pywinpty" in "\n".join(lines), lines


def test_the_installed_pywinpty_is_the_fallback_source():
    with tempfile.TemporaryDirectory() as td:
        site = _folder(td, "winpty", GOOD)
        out = os.path.join(td, "out")
        rc, lines = bc.bundle(out, given=None, pinned=PINNED, installed=lambda: site)
        assert rc == 0 and bc.verdict(out, PINNED) == [], lines
        # `--from` 을 줬으면 그것만 본다 — 못 맞추면 깔린 것으로 슬쩍 넘어가지 않는다.
        bad = _folder(td, "bad", {"conpty.dll": b"x", "OpenConsole.exe": b"y"})
        rc, _ = bc.bundle(os.path.join(td, "out2"), given=bad, pinned=PINNED, installed=_never)
        assert rc == 1


def test_what_the_tree_ships_is_the_pinned_build():
    """`client/build/conpty/` 가 있으면 그것은 고정한 바이트여야 한다."""
    if not os.path.isdir(bc.OUT):
        from run import skip
        skip("client/build/conpty 가 아직 없다(서버 선빌드 전)")
    assert bc.verdict(bc.OUT) == [], bc.verdict(bc.OUT)


def test_the_windows_bake_places_conpty_before_the_server_binary():
    """서버 이진만 나가고 ConPTY 가 빠지면 서버가 시스템 conhost 로 조용히 떨어진다 — 차례를 잰다."""
    with open(os.path.join(CLIENT_SCRIPTS, "build_release.ps1"), encoding="utf-8-sig") as fh:
        ps1 = fh.read()
    call = ps1.index('"scripts\\bundle_conpty.py")')
    refuse = ps1.index("번들 ConPTY 를 못 놓았다")
    # 산출물 자리는 `$dist` 다(`PYTMUX_RELEASE_OUT` 이 없으면 `build\` — pytmux-1080).
    ship = ps1.index('Copy-Item $binServer (Join-Path $dist $outServer)')
    assert call < refuse < ship, (call, refuse, ship)
