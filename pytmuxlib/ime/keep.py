"""Shared client exception file for IME autoswitch (one UTF-8 word per line)."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import time


FILENAME = "ime-keep.txt"


def entries(text: str) -> set[str]:
    return {word.strip().lower()
            for word in text.removeprefix("\ufeff").split("\n") if word.strip()}


def _read(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return ""


def load(path: Path) -> set[str]:
    return entries(path.read_bytes().decode("utf-8"))


def _lock(stream) -> None:
    # Rust File::try_lock uses flock on Unix and LockFileEx on Windows.
    if os.name == "nt":
        import msvcrt

        def lock():
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        def lock():
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)

    # Covers the writer's 250 ms replace retries, plus time to release the lock.
    retries = 30
    for attempt in range(retries + 1):
        try:
            lock()
            return
        except OSError:
            if attempt == retries:
                raise
            time.sleep(0.01)


def add(path: Path, word: str) -> set[str]:
    """Merge under a shared lock and publish with the config writer's atomic replace."""
    from ..keymap import _replace_with_retry

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a+b") as lock:
        lock.seek(0)
        _lock(lock)
        before = _read(path)
        words = entries(before)
        if word in words:
            return words
        newline = "\r\n" if "\r\n" in before or ("\n" not in before and os.name == "nt") else "\n"
        gap = newline if before.removeprefix("\ufeff") and not before.endswith("\n") else ""
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".tmp.",
                                             delete=False) as stream:
                tmp = Path(stream.name)
                stream.write((before + gap + word + newline).encode("utf-8"))
            _replace_with_retry(tmp, path)
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
        return words | {word}
