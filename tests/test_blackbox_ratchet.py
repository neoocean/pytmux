"""(가) 소켓만 시험의 수 래칫(pytmux-780 ④).

`scripts/classify_tests.py` 가 시험 파일을 (가) 소켓만 · (나) 서버+내부 · (다) 프로세스 안 으로 나눈다.
(가)는 서버 구현이 바뀌어도 그대로 쓸 수 있는 안전망이라 **줄면 안 된다**:

  · (가)의 수가 `FLOOR` 아래로 내려가면 운다 — 블랙박스 시험을 지웠거나, 그 시험이 내부를
    import 하기 시작해 (나)로 떨어졌다는 뜻이다.
  · `test_blackbox_*.py` 는 이름이 약속하는 대로 전부 (가)여야 한다.
  · 분류기 자체가 무는지(오라클 자가검사) 합성 파일 셋으로 잰다.

(가)를 늘렸으면 `FLOOR` 를 새 수로 올린다(래칫 — 내리지 않는다).
"""
import importlib.util
import os
import tempfile

import harness  # noqa: F401 (경로 설정)

FLOOR = 18      # 2026-12-07: 8 → 12 (safety · attach_snapshot · broadcast · session_end) · 2026-12-08: → 14 (requester_bye · handshake) · 2026-12-24: → 18 (pytmux-1043 — server_caps · scroll_wire · delta_baseline · kitty_kbd)

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _classifier():
    path = os.path.join(_ROOT, "scripts", "classify_tests.py")
    spec = importlib.util.spec_from_file_location("classify_tests_780", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_socket_only_count_does_not_drop():
    ct = _classifier()
    res = ct.classify(_ROOT)
    c = ct.counts(res)
    ga = sorted(n for n, v in res.items() if v["cls"] == "ga")
    assert c["ga"] >= FLOOR, (
        f"(가) 소켓만 시험이 {c['ga']}개로 래칫 {FLOOR} 아래다: {ga}\n" + ct.table(res))


def test_every_blackbox_named_file_is_socket_only():
    ct = _classifier()
    res = ct.classify(_ROOT)
    bad = {n: v["why"] for n, v in res.items() if n.startswith("test_blackbox_")
           and n != "test_blackbox_ratchet.py" and v["cls"] != "ga"}
    assert not bad, f"블랙박스 시험이 내부를 들여다본다((가)가 아니다): {bad}"


def test_the_classifier_bites():
    ct = _classifier()
    cases = {
        "socket": ("from blackbox_cmd import cmd_server\n", "ga"),
        "peeks": ("from blackbox_cmd import cmd_server\nfrom pytmuxlib import serverio\n", "na"),
        "inproc": ("import harness\nasync def t():\n    async with harness.running_server() as x:\n"
                   "        pass\n", "na"),
        "unit": ("from pytmuxlib import vtparse\n", "da"),
    }
    d = tempfile.mkdtemp(prefix="pbb-ratchet-")
    try:
        for name, (src, want) in cases.items():
            p = os.path.join(d, f"test_{name}.py")
            with open(p, "w", encoding="utf-8") as f:
                f.write(src)
            got = ct.classify_file(p)["cls"]
            assert got == want, f"{name}: {got} != {want}"
    finally:
        import shutil
        shutil.rmtree(d, ignore_errors=True)
