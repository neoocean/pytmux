"""pytmux-964: 패널 PATH 에 레지스트리 PATH 를 합친다."""
import os

from pytmuxlib.serverpty import merge_path, registry_path


def test_merge_path_adds_missing_keeps_order():
    cur = r"C:\Python312;C:\WINDOWS\system32"
    extra = r"c:\windows\system32\;C:\Users\u\.local\bin;C:\Python312"
    out = merge_path(cur, extra)
    assert out == r"C:\Python312;C:\WINDOWS\system32;C:\Users\u\.local\bin"


def test_merge_path_empty_cur():
    assert merge_path("", r"A;B") == "A;B"
    assert merge_path("A", "") == "A"


def test_registry_path_windows_has_entries():
    if os.name != "nt":
        assert registry_path() == ""
        return
    assert ";" in registry_path()
