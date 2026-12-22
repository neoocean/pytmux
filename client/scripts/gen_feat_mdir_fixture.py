#!/usr/bin/env python3
"""정본 mdir(`pytmuxlib/mdir`)의 서버 쪽 답을 뽑는다(pytmux-1040).

임시 디렉터리에 나무를 세우고 정본에 **실제로** 복사·이동·삭제를 시킨다. 걸음마다 답과 남은 나무를 함께
적고, `crates/server/tests/feat_mdir.rs` 가 같은 나무를 세워 맞댄다. ⛔ 조작은 이 스크립트가 만든 임시
디렉터리 안에서만 한다.

상자마다 다른 것(드라이브·용량·시간대)은 고정된 값으로 갈아 끼우고, 경로는 `{R}/…` 로, OS 가 지은 오류
글은 클래스까지만 적는다. Windows 에서 뽑는다 — 패널 cd 의 방언과 읽기 전용의 뜻이 거기 것이다.

    python3 scripts/gen_feat_mdir_fixture.py [--pytmux ..]
"""

import argparse
import asyncio
import base64
import gzip
import io
import json
import os
import re
import shutil
import stat
import struct
import sys
import tarfile
import tempfile
import time
import zipfile
import zlib
from types import SimpleNamespace as NS

OUT = os.path.join("crates", "server", "tests", "fixtures", "features", "mdir.json")
T0 = 1_700_000_000
DRIVES = ["C:\\", "D:\\"]
FREE, TOTAL = 123_456_789_012, 500_000_000_000


# ---- 압축 파일 ----
def cd_zip(rows, comment=b"", lead=b"", version=20):
    """중앙 디렉터리만 있는 zip — 이름 바이트·덧칸을 마음대로 적는다."""
    cd = b"".join(struct.pack("<4s4B4HL2L5H2L", b"PK\1\2", 20, 0, version, 0, flag, 0, 0, 33, 0, size, size,
                              len(name), len(extra), 0, 0, 0, 0, 0) + name + extra
                  for name, flag, size, extra in rows)
    return lead + cd + struct.pack("<4s4H2LH", b"PK\5\6", 0, 0, len(rows), len(rows), len(cd), 0,
                                   len(comment)) + comment


def real_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in (("readme.txt", "hi"), ("src/main.rs", "fn main() {}" * 20), ("src/lib/a.py", "a"),
                           ("Docs/", ""), ("docs/x.md", "x"), ("한글/파일.txt", "가"), ("run.sh", "x"),
                           ("in.zip", "zz"), ("B.txt", "b" * 2048), ("a.txt", "a")):
            z.writestr(zipfile.ZipInfo(name, (2024, 1, 2, 3, 4, 6)), data)
    return buf.getvalue()


def zip64():
    """끝 기록이 zip64 인 것."""
    size = 5 << 32
    extra = struct.pack("<HHQQ", 1, 16, size, size)
    cd = struct.pack("<4s4B4HL2L5H2L", b"PK\1\2", 45, 0, 45, 0, 0, 0, 0, 33, 0, 0xFFFFFFFF, 0xFFFFFFFF, 3,
                     len(extra), 0, 0, 0, 0, 0) + b"big" + extra
    end64 = struct.pack("<4sQ2H2L4Q", b"PK\6\6", 44, 45, 45, 0, 0, 1, 1, len(cd), 0)
    return cd + end64 + struct.pack("<4sLQL", b"PK\6\7", 0, len(cd), 1) + struct.pack(
        "<4s4H2LH", b"PK\5\6", 0, 0, 0xFFFF, 0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0)


def tar(rows, fmt=tarfile.GNU_FORMAT, **kw):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=fmt, **kw) as t:
        for name, data, more in rows:
            i = tarfile.TarInfo(name)
            i.mtime = T0
            for k, v in more.items():
                setattr(i, k, v)
            if data is None:
                i.type = more.get("type", tarfile.DIRTYPE)
                t.addfile(i)
            else:
                i.size = len(data)
                t.addfile(i, io.BytesIO(data))
    return buf.getvalue()


def header(name, size, kind, extra=b""):
    """손으로 적은 tar 머리 — `extra` 는 (자리, 바이트) 로 덮는다."""
    b = bytearray(512)
    b[0:len(name)] = name
    b[100:108] = b[108:116] = b[116:124] = b"0000644\0"
    b[124:136] = size if isinstance(size, bytes) else b"%011o\0" % size
    b[136:148] = b"%011o\0" % T0
    b[156:157] = kind
    for at, part in extra or ():
        b[at:at + len(part)] = part
    b[148:156] = b" " * 8
    b[148:156] = b"%06o\0 " % sum(b)
    return bytes(b)


def archives():
    rows = [("a.txt", b"hello", {}), ("dir", None, {}), ("dir/b.txt", b"b" * 700, {}),
            ("deep/only/file", b"", {}), ("link", None, {"type": tarfile.SYMTYPE, "linkname": "a.txt"}),
            ("dir/" + "n" * 120 + ".txt", b"long", {}), ("한글/" + "가" * 40, b"k", {})]
    gnu, pax = tar(rows), tar(rows, tarfile.PAX_FORMAT)
    sparse_pax = {"pax_headers": {"GNU.sparse.major": "1", "GNU.sparse.minor": "0",
                                  "GNU.sparse.name": "real/name", "GNU.sparse.realsize": "99999"}}
    sparse = tar([("GNUSparseFile.0/name", b"1\n0\n5\n".ljust(512, b"\0") + b"hello", sparse_pax),
                  ("after", b"x", {})], tarfile.PAX_FORMAT)
    old_sparse = header(b"holes", 5, b"S", [(482, b"\1"), (483, b"%011o\0" % 70000)]) \
        + b"\0" * 512 + b"hello".ljust(512, b"\0") + tar([("after", b"x", {})])
    gz = gzip.compress(gnu, mtime=0)
    end = b"\0" * 1024
    broken = bytearray(gnu)
    broken[1024 + 3] ^= 0x55            # 둘째 머리의 이름
    first = bytearray(gnu)
    first[3] ^= 0x55
    uni = "유니.txt".encode()
    up = lambda raw, name, v=1: struct.pack("<HHBL", 0x7075, 5 + len(name), v, zlib.crc32(raw)) + name  # noqa: E731
    size_pax = tar([("f", b"abc", {"pax_headers": {"size": "3", "path": "renamed/"}}), ("g", b"", {})],
                   tarfile.PAX_FORMAT)
    out = [
        ("real.zip", real_zip()), ("real.JAR", real_zip()),
        ("comment.zip", cd_zip([(b"a", 0, 1, b"")], b"a comment\0\0")),
        ("lead.zip", cd_zip([(b"a", 0, 1, b"")], lead=b"MZ" * 40)),
        ("names.zip", cd_zip([(b"caf\x82.txt", 0, 3, b""), ("한.txt".encode(), 0x800, 4, b""),
                              (b"back\\slash\\", 0, 0, b""), (b"cut\0off", 0, 1, b""),
                              (bytes(range(128, 256)), 0, 9, b"")])),
        ("unicode.zip", cd_zip([(b"u.txt", 0, 1, up(b"u.txt", uni)), (b"v.txt", 0, 1, up(b"other", uni)),
                                (b"w.txt", 0, 1, up(b"w.txt", uni, 2)), (b"x", 0, 1, b"\x99\x99\1\0z")])),
        ("bad-extra.zip", cd_zip([(b"a", 0, 1, b"\x99\x99\x09\0z")])),
        ("bad-unicode.zip", cd_zip([(b"a", 0, 1, up(b"a", b"\xff\xff"))])),
        ("bad-utf8.zip", cd_zip([(b"a\xffb", 0x800, 1, b"")])),
        ("no-size.zip", cd_zip([(b"a", 0, 0xFFFFFFFF, struct.pack("<HHL", 1, 4, 7))])),
        ("newer.zip", cd_zip([(b"a", 0, 1, b"")], version=64)),
        ("zip64.zip", zip64()), ("empty.zip", cd_zip([])), ("zero.zip", b""), ("text.zip", b"not a zip" * 9),
        ("magic.zip", cd_zip([(b"a", 0, 1, b"")]).replace(b"PK\1\2", b"PK\1\3")),
        ("cut.zip", cd_zip([(b"abcdef", 0, 1, b"")])[20:]),
        ("many.zip", cd_zip([(b"%d" % i, 0, i, b"") for i in range(5003)])),
        ("gnu.tar", gnu), ("pax.tar", pax), ("ustar.tar", tar(rows[:5] + [("p" * 90 + "/" + "q" * 60, b"", {})],
                                                             tarfile.USTAR_FORMAT)),
        ("gz.tar.gz", gz), ("named-tar-but-gz.tar", gz), ("t.tgz", gz), ("plain.tgz", gnu),
        ("global.tar", tar(rows[:3], tarfile.PAX_FORMAT, pax_headers={"comment": "x", "path": "all/"})),
        ("sparse.tar", sparse), ("old-sparse.tar", old_sparse), ("size-pax.tar", size_pax),
        ("v7.tar", header(b"old/", 0, b"\0") + header(b"old/f", 0, b"\0") + end),
        ("unknown-type.tar", header(b"odd", 3, b"Z") + b"abc".ljust(512, b"\0") + header(b"n", 0, b"0") + end),
        ("signed.tar", signed_header() + end),
        ("huge.tar", header(b"huge", b"\x80" + (1 << 33).to_bytes(11, "big"), b"0") + b"x" * 512),
        ("bad-number.tar", header(b"n", b"zzzzzzzzzzz\0", b"0")),
        ("empty-number.tar", header(b"n", b" " * 12, b"0") + end),
        ("bad-first.tar", bytes(first)), ("bad-second.tar", bytes(broken)),
        ("bad-after-long.tar", header(b"././@LongLink", 5, b"L") + b"abcd\0".ljust(512, b"\0") + b"junk" * 128),
        ("zero-pax.tar", header(b"x", 9, b"x") + b"0 a=b\n".ljust(512, b"\0") + header(b"n", 0, b"0")),
        ("cut-data.tar", gnu[:512 * 4 + 100]), ("cut-header.tar", gnu[:100]), ("only-end.tar", end),
        ("zero.tar", b""), ("text.tar", b"plain text " * 90), ("cut.tar.gz", gz[:len(gz) // 2]),
        ("text.tar.gz", gzip.compress(b"plain text " * 90, mtime=0)), ("two.tar.gz", gz[:0] + gzip.compress(
            gnu[:1024], mtime=0) + gzip.compress(gnu[1024:], mtime=0)),
        ("many.tar.gz", gzip.compress(b"".join(header(b"%d" % i, 0, b"0") for i in range(5003)) + end, mtime=0)),
        ("b.tar.bz2", __import__("bz2").compress(gnu)), ("x.txz", __import__("lzma").compress(gnu)),
        ("a.7z", b"7z"), ("a.gz", gz),
    ]
    return out


def signed_header():
    """부호 있는 바이트로 더한 검사합(옛 도구)."""
    b = bytearray(header("é".encode(), 0, b"0"))
    b[148:156] = b" " * 8
    b[148:156] = b"%06o\0 " % sum(x - 256 if x > 127 else x for x in b)
    return bytes(b)


# ---- 나무 ----
def b64(b):
    return base64.b64encode(b).decode()


#: 이름(끝의 `/` = 디렉터리) → 내용. `ro` 는 읽기 전용이다.
def base_tree():
    small = [("a.txt", b"alpha\n"), ("B.md", b"# b\n" * 300), ("c.py", b"c"), ("tool.EXE", b"MZ"), ("run.sh", b"#!"),
             ("cmd.com", b"x"), (".hidden", b"h"), ("noext", b""), ("한글.txt", "가나다\n".encode()),
             ("sp ace.TXT", b"s" * 1024), ("bin.dat", b"ab\0cd"), ("bad.txt", b"ok\xff\xe0\x80\xed\xa0\x80 end\xe2\x82"),
             ("sub/x.txt", b"xx"), ("sub/deep/y.txt", b"yyy"), ("sub/a.txt", b"other"), ("Zdir/", None),
             ("empty/", None), (".dot/", None), ("arc.zip", real_zip()), ("arc.tar.gz", gzip.compress(tar(
                 [("top/in.txt", b"1", {}), ("z", b"22", {})]), mtime=0)), ("broken.zip", b"nope"), ("p.7z", b"7z")]
    return [{"p": p, **({} if d is None else {"b": b64(d)}), "m": T0 + 3600 * i} for i, (p, d) in enumerate(small)]


BIG = [{"p": "long.txt", "fill": 300_000, "m": T0}, {"p": "edge.txt", "fill": 256 * 1024, "m": T0},
       {"p": "late-nul", "fill": 9000, "nul": 8192, "m": T0}, {"p": "early-nul", "fill": 9000, "nul": 8191, "m": T0}]
SEVEN = [{"p": f"f{i}", "b": b64(b"%d" % i), "m": T0} for i in range(8)] + [
    {"p": "tree/in/leaf", "b": b64(b"leaf"), "m": T0}, {"p": "keep", "b": b64(b"k"), "m": T0},
    {"p": "ro", "b": b64(b"ro"), "m": T0, "ro": True}, {"p": "rotree/ro", "b": b64(b"r"), "m": T0, "ro": True}]
TWO = [{"p": p, "b": b64(d), "m": T0 + 60 * i} for i, (p, d) in enumerate([
    ("src/one", b"new one"), ("src/two", b"new two"), ("src/dir/k", b"new k"), ("src/dir/sub/m", b"m"),
    ("src/clash", b"file"), ("src/full/f", b"f"), ("src/full2/x/y", b"y"),
    ("dst/one", b"old"), ("dst/dir/k", b"old k"), ("dst/dir/stay", b"stay"), ("dst/clash/in", b"in"),
    ("dst/full", b"a file"), ("dst/full2/x", b"file x"), ("other/z", b"z")])]


def plant(root, tree):
    for t in tree:
        path = os.path.join(root, *t["p"].rstrip("/").split("/"))
        if t["p"].endswith("/"):
            os.makedirs(path)
            continue
        os.makedirs(os.path.dirname(path), exist_ok=True)
        data = bytearray(b"x" * t["fill"]) if "fill" in t else base64.b64decode(t["b"])
        if "nul" in t:
            data[t["nul"]] = 0
        with open(path, "wb") as f:
            f.write(data)
        os.utime(path, (t["m"], t["m"]))
        if t.get("ro"):
            os.chmod(path, stat.S_IREAD)


def snapshot(root):
    """남은 나무 — 디렉터리는 이름만, 파일은 `크기 crc 시각`."""
    out = []
    for here, dirs, files in os.walk(root):
        rel = os.path.relpath(here, root).replace("\\", "/")
        rel = "" if rel == "." else rel + "/"
        out += [[rel + d + "/", ""] for d in dirs]
        for f in files:
            p = os.path.join(here, f)
            with open(p, "rb") as fh:
                data = fh.read()
            out.append([rel + f, f"{len(data)} {zlib.crc32(data):08x} {int(os.stat(p).st_mtime)}"])
    return sorted(out)


def wipe(root):
    def force(fn, path, _e):
        os.chmod(path, stat.S_IWRITE)
        fn(path)
    shutil.rmtree(root, onexc=force)


class Place:
    def __init__(self, work, tree):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="mdirfx-", dir=work))
        plant(self.root, tree)

    def real(self, v):
        if isinstance(v, str) and v.startswith("{R}"):
            return self.root + v[3:].replace("/", os.sep)
        if isinstance(v, list):
            return [self.real(x) for x in v]
        if isinstance(v, dict):
            return {k: self.real(x) for k, x in v.items()}
        return v

    def norm(self, v):
        if isinstance(v, str):
            v = re.sub(r"\[(?:WinError|Errno) \d+\].*", "[…]", v, flags=re.S)
            v = v.replace(self.root.replace("\\", "\\\\"), "{R}").replace(self.root, "{R}")
            v = "{P}" if v == os.path.dirname(self.root) else v
            return v.replace("\\\\", "/").replace("\\", "/") if "{R}" in v else v
        if isinstance(v, (list, tuple)):
            return [self.norm(x) for x in v]
        if isinstance(v, dict):
            out = {k: self.norm(x) for k, x in v.items()}
            # 디렉터리의 시각은 세울 때마다 다르다.
            if out.get("cols", [""])[:1] == ["<DIR>"] and len(out["cols"]) > 1:
                out["cols"][1] = ""
            if out.get("d") is True and "m" in out:
                out["m"] = 0
            return out
        return v


def guard(srv, root):
    """⛔ 조작이 임시 나무 밖을 가리키면 **하기 전에** 멈춘다."""
    inner = srv.mdir_op_msg

    def checked(server, sess, msg):
        for p in [*(msg.get("src") or []), msg.get("base") or root]:
            full = os.path.normcase(os.path.realpath(p))
            if full != os.path.normcase(root) and not full.startswith(os.path.normcase(root) + os.sep):
                sys.exit(f"임시 나무 밖의 조작: {msg}")
        return inner(server, sess, msg)
    srv.mdir_op_msg = checked
    return lambda: setattr(srv, "mdir_op_msg", inner)


def s(do, inp="", row=0, sid="mdir"):
    return {"id": sid, "do": do, "input": inp, "row": row}


OPEN = {"do": "open", "name": "mdir"}
a = lambda do, inp="", row=0: s(do, inp, row, "mdir-arc")  # noqa: E731
ow = lambda inp, row=0: s("ow", inp, row, "mdir-ow")  # noqa: E731

SCREENS = [
    ("탐색", "base", "", [OPEN, s("into", "{R}/sub"), s("into", "{R}/sub/deep"), s("up"), s("up"), s("into", "", 3),
                        s("into", "{R}/empty"), s("up"), s("close"), s("zzz"), s("sort-x", row=2),
                        s("into", "{R}/gone"), {"do": "open", "name": "ncd"}, {"do": "open", "name": "m"},
                        {"id": "other", "do": "up"}, {"id": "mdir-ow", "do": "up"}, s("tag", "{R}/a.txt", 99)]),
    ("정렬", "base", "", [OPEN, s("hidden"), s("sort-n"), s("sort-e"), s("sort-e"), s("sort-s"), s("sort-s"),
                        s("sort-t"), s("sort-t"), s("sort-o"), s("sort-o"), s("hidden", row=5)]),
    ("마스크와 열", "base", "", [OPEN, s("mask", row=4), s("mask-apply", " *.txt  *.MD "), s("tagall"),
                            s("mask-apply", ""), s("cols-3", row=1), s("cols-0"), s("mask-apply", "[!a-c]*"),
                            s("mask-apply", "nothing")]),
    ("태그", "base", "", [OPEN, s("tag", "{R}/a.txt", 2), s("tag", "{R}/sub", 3), s("tag", "{R}/a.txt", 2),
                        s("tag", "{R}/nowhere", 2), s("invert", row=1), s("tagall"), s("tagall", row=7),
                        s("tagall"), s("tagmask"), s("apply", "*.txt"), s("untagmask"), s("apply", " sp* ", 3),
                        s("tagmask"), s("apply", ""), s("apply", "x", 2), s("into", "{R}/sub"), s("tagall"),
                        s("up"), s("tagmask"), s("apply", "*")]),
    ("보기", "base", "", [OPEN, s("view", "{R}/a.txt"), s("view", "{R}/bin.dat", 3), s("view", "{R}/sub", 2),
                        s("view", "{R}/gone", 2), s("into", "{R}/한글.txt"), s("into", "{R}/bad.txt"),
                        s("view", "{R}/noext")]),
    ("큰 파일", "big", "", [OPEN, s("view", "{R}/late-nul"), s("view", "{R}/early-nul")]),
    ("압축", "base", "", [OPEN, s("cols-2"), s("into", "{R}/arc.zip", 5), a("arc-into", "d:src"),
                        a("arc-into", "d:lib"), a("arc-up"), a("arc-into", ".."), a("arc-into", "f:a.txt", 3),
                        a("arc-into", "d:한글"), a("ro", "", 1), a("arc-root"), a("zzz"), a("arc-up"), a("arc-up"),
                        s("into", "{R}/arc.tar.gz"), a("arc-into", "d:top", 1), a("arc-root"), a("cd"),
                        s("into", "{R}/broken.zip", 2), s("into", "{R}/p.7z", 2), s("into", "{R}/gone.zip", 2)]),
    ("셸로 나가는 손", "base", "", [s("cd"), s("newpane"), OPEN, s("newpane", "{R}/sub"), s("newpane", "{R}/a.txt"),
                              s("newpane", ""), s("cd"), s("into", "{R}/sub"), s("cd", "{R}/a.txt")]),
    ("트리가 고른 자리", "base", "", [OPEN, {"closed": {"id": "ncd", "input": "{R}/sub"}},
                                {"closed": {"id": "ncd", "input": ""}}, {"closed": {"id": "p4", "input": "x"}},
                                {"closed": {"id": "ncd", "input": "{R}/gone"}}]),
    ("안 연 판은 안 튀어나온다", "base", "", [{"closed": {"id": "ncd", "input": "{R}/sub"}}]),
    ("복사", "two", "/src", [OPEN, s("copy", "", 1), s("copy", "{R}/src/one", 1), s("apply", ""),
                           s("copy", "{R}/src/one", 1), s("apply", "{R}/other"), s("tagall"), s("copy"),
                           s("apply", " {R}/dst ".strip(), 2), ow("cancel", 1), s("copy", "{R}/src/one"),
                           s("apply", "{R}/dst"), ow("skip"), s("tagall"), s("copy"), s("apply", "{R}/dst"),
                           ow("all", 3), s("tagall"), ow("all")]),
    ("복사의 거절", "two", "", [OPEN, s("copy", "{R}/src"), s("apply", "{R}/src/dir"), s("tagall"), s("copy"),
                          s("apply", "{R}"), s("copy", "{R}/src"), s("apply", "{R}/nowhere")]),
    ("이동", "two", "/src", [OPEN, s("tag", "{R}/src/one"), s("move", "{R}/src/two"), s("apply", "{R}/other"),
                           s("tagall"), s("move"), s("apply", "{R}/dst"), ow("all")]),
    ("삭제", "seven", "", [OPEN, s("delete", "{R}/keep"), s("tagmask"), s("apply", "f*"), s("delete"), s("apply", ""),
                         s("tag", "{R}/tree"), s("tag", "{R}/ro"), s("tag", "{R}/rotree"), s("delete"), s("apply"),
                         s("delete", "{R}/ro"), s("apply"), s("delete", "{R}/nope")]),
    ("이름", "base", "", [OPEN, s("rename", "{R}/a.txt"), s("apply", "new.txt"), s("rename", "{R}/new.txt"),
                        s("apply", "c.py"), s("rename", "{R}/new.txt"), s("apply", "a/b"),
                        s("rename", "{R}/new.txt"), s("apply", " "), s("rename", "{R}/sub"), s("apply", "sub2"),
                        s("tagmask"), s("apply", "*.txt"), s("rename"), s("mkdir"), s("apply", " made "),
                        s("mkdir"), s("apply", "made"), s("mkdir"), s("apply", ".."), s("mkdir"), s("apply", "")]),
]

LISTS = [
    ("base", "request_mdir_list", {}), ("base", "request_mdir_list", {"path": "{R}/sub"}),
    ("base", "request_mdir_list", {"path": "{R}/sub/../sub/deep/"}), ("base", "request_mdir_list", {"path": "{R}/no"}),
    ("base", "request_mdir_list", {"path": "{R}/a.txt"}), ("seven", "request_mdir_list", {"path": ""}),
    ("base", "request_mdir_view", {"path": "{R}/a.txt"}), ("base", "request_mdir_view", {"path": "{R}/bin.dat"}),
    ("base", "request_mdir_view", {"path": "{R}/sub"}), ("base", "request_mdir_view", {"path": "{R}/no"}),
    ("big", "request_mdir_view", {"path": "{R}/long.txt"}), ("big", "request_mdir_view", {"path": "{R}/edge.txt"}),
    ("base", "request_mdir_arc", {"path": "{R}/arc.zip"}), ("base", "request_mdir_arc", {"path": "{R}/no.zip"}),
    ("base", "request_mdir_arc", {"path": "{R}/no.rar"}), ("base", "request_other", {}),
]


def op(name, *src, dst=None, **kw):
    return {"op": name, "src": ["{R}/" + p for p in src], **({} if dst is None else {"dst": dst}), **kw}


OPS = [("two", [op("copy", "src/one", dst="")]), ("two", [op("copy", "src/one")]),
       ("two", [op("move", "src/one", dst="{R}/src/two")]),
       ("two", [op("copy", "src/one", "src/gone", "src/dir", dst="{R}/dst"),
                op("copy", "src/one", "src/gone", "src/dir", dst="{R}/dst", overwrite="all")]),
       ("two", [op("copy", "src/dir", "src/full2", "src/clash", "src/full", dst="{R}/dst", overwrite="all")]),
       ("two", [op("move", "src/dir", "src/full2", "src/clash", "src/one", dst="{R}/dst", overwrite="all")]),
       ("two", [op("move", "src/dir", "src/two", "src/one", dst="{R}/dst", overwrite="skip")]),
       ("two", [op("move", "src", dst="{R}/src/dir"), op("copy", "src", dst="{R}/src"),
                op("copy", "src/", dst="{R}"), op("move", "src/one", dst="{R}/src")]),
       ("two", [op("delete", "src/gone", "src/one", "src/dir")]),
       ("seven", [op("delete", "ro", "rotree", "tree"), op("copy", "keep", dst="{R}/rotree"),
                  op("copy", "ro", dst="{R}/rotree", overwrite="all"), op("copy", "ro", "rotree", dst="{R}/tree")]),
       ("two", [op("rename", "src/one", dst="uno"), op("rename", "src/two", dst="uno"),
                op("rename", "src/gone", dst="x"), op("rename", "src/dir/", dst="DIR2"),
                op("rename", "src/two", dst="a\\b"), op("rename", "src/two", dst=None), op("rename", "src/two", dst=".")]),
       ("two", [op("mkdir", dst="n", base="{R}"), op("mkdir", dst="n", base="{R}"), op("mkdir", dst="n", base="{R}/no"),
                op("mkdir", dst="", base="{R}"), op("mkdir", dst="a/b", base="{R}")]),
       ("two", [{"op": "zap"}, {}, {"op": ""}])]


def run(mdir, place, cwd, steps):
    typed, state, out = [], {}, []
    pane = NS(pty=NS(write=lambda b: typed.append(["type", b.decode("utf-8")])))
    server = NS(_resolve_start_cwd=lambda _s, _how: cwd,
                split_pane=lambda _s, orient, path: typed.append(["split-" + orient, path]),
                _broadcast_session=lambda _s: None)
    sess = NS(active_window=NS(active_pane=pane))
    before = snapshot(place.root)
    for step in steps:
        typed.clear()
        req = place.real(step)
        if "closed" in req:
            got = mdir.plugin_screen_closed(server, sess, {"state": state}, req["closed"])
        else:
            got = mdir.plugin_screen(server, sess, {**req, "state": state})
        got = got if isinstance(got, list) or got is None else [got]
        after = snapshot(place.root)
        out.append({"req": step, "effects": place.norm(typed), "want": place.norm(got),
                    **({"left": after} if after != before else {})})
        before = after
    return out


#: 뿌리인가만 묻는다 — 진짜 뿌리를 조작에 넘기지 않는다.
ROOTS = ["/", "//", "C:\\", "C:", "D:/", "", "C:\\a", "/a/", "ab", "a:b"]


def rules(mdir, listing, rowtag, srv):
    names = ["a.txt", "A.TXT", ".bashrc", ".a.zip", "x.tar.gz", "noext", "a.", "x.EXE", "y.Com", "z.sh", "b.zip", "[x]",
             "a-b", "abc", "한글", "İ.md", "a\nb", "-", "]", "^"]
    pats = ["*", "*.txt", "?", "a*", "*a*b*", "[ab]*", "[!a]*", "[a-c]?c", "[]]", "[!]]", "[", "[[]x]", "a[-]b", "[z-a]", "[!z-a]",
            "[a-]*", "[^]", "[a-b-c]*", "", "*.*", "a[+--]b", "?????", "[x-z]*", "[-a]*", "**", "[!a-c-x]*", "[!]", "[a"]
    import fnmatch
    globs = [[p, "".join("1" if fnmatch.fnmatch(n, p) else "0" for n in names)] for p in pats]
    rows = [{"n": n, "d": d, "s": sz, "m": m, "h": h, "x": x} for n, d, sz, m, h, x in (
        ("b.txt", False, 5, 9, False, False), ("B.txt", False, 5, 9, False, True), ("a.PY", False, 70, 1, False, True),
        (".env.d", False, 1, 5, True, False), ("z.zip", False, 7, 5, True, False), ("Dir", True, 0, 3, False, False),
        ("dir2", True, 0, 3, True, False), ("ä.gz", False, 1 << 40, -5, False, False), ("run", False, 2, 2, False, True),
        ("t.bat", False, 3, 3, False, True), ("q.btm", False, 3, 3, False, False))]
    arranged = [{"sort": k, "rev": r, "mask": mk, "want": [[e["n"] for e in part] for part in
                                                          listing.arrange(rows, k, r, mk)]}
                for k in "nesto" for r in (False, True) for mk in ([], ["*.txt", "*.gz"])]
    arc = [{"n": n, "d": n.endswith("/"), "s": i} for i, n in enumerate(
        ["b/c/d", "b/", "B/x", "a.txt", "/lead", "A.zip", "w\\in\\side", "b//e", "z/", "./dot", "b/c.txt"])]
    tallies = []
    for files, tags, free, total, kw in (
            (rows[:3], [], 0, 0, {}), (rows, ["b.txt", "Dir", "gone"], FREE, TOTAL, {"rev": True, "hidden": True}),
            ([], [], 1, 200, {"sort": "o"}), (rows[:1], ["b.txt"], 3, 200, {"sort": "e"}), (rows[:1], [], 5, 1000, {})):
        d, f = [e for e in files if e["d"]], [e for e in files if not e["d"]]
        bytes_ = sum(e["s"] for e in f if e["n"] in tags)
        tallies.append({"dirs": len(d), "files": [e["s"] for e in f], "tagged": len(tags), "bytes": bytes_, "free": free,
                        "total": total, "sort": kw.get("sort", "n"), "rev": kw.get("rev", False),
                        "hidden": kw.get("hidden", False), "want": listing.counts(d, f, tags, free, total, **kw)})
    return {
        "roots": [[p, srv._is_fs_root(p)] for p in ROOTS],
        "names": names, "globs": globs, "archive": [listing.is_archive(n) for n in names],
        "rows": rows, "tags": [[rowtag.row_tag("dir" if e["d"] else "file", e, t) for t in (False, True)] for e in rows],
        "arranged": arranged, "arc": arc,
        "levels": [[p, *listing.arc_level(arc, p)] for p in ("", "b/", "w/", "w/in/", "none/", "b")],
        "next": [[c, r, p, *listing.next_sort(c, r, p)] for c in "ne" for r in (False, True) for p in "nex"],
        "counts": tallies,
        "human": [[n, mdir._human(n)] for n in (0, 1023, 1024, 1280, 1792, 1536, 1 << 20, (1 << 20) - 1, 5 << 30,
                                               (1 << 40) + 7, 1075)],
        "cd": [[p, nt, mdir._cd_command(p, nt)] for p in (
            "C:\\a b", 'C:\\$(x)`y`%z%!&|<>^"q"', "/plain/a-b_c.d", "/it's", "", "/한글", "a\r\nb") for nt in (True, False)],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pytmux", default=os.path.join(os.path.dirname(__file__), "..", ".."))
    ap.add_argument("--out", default=OUT)
    ap.add_argument("--work", help="임시 나무를 세울 자리(기본 = 시스템 임시 디렉터리)")
    args = ap.parse_args()
    if os.name != "nt":
        # rc 3 = 이 상자에서는 못 잰다(`check_fixtures.py` 가 까닭과 함께 건너뛴다).
        print("Windows 에서 뽑는다(패널 cd 의 방언·읽기 전용의 뜻)", file=sys.stderr)
        sys.exit(3)
    sys.path.insert(0, os.path.abspath(args.pytmux))
    from pytmuxlib import mdir
    from pytmuxlib.mdir import listing, rowtag
    from pytmuxlib.mdir import server as srv

    time.localtime = time.gmtime
    shutil.disk_usage = lambda _p: NS(free=FREE, total=TOTAL)
    srv._drive_roots = lambda: list(DRIVES)
    asyncio.get_event_loop = lambda: NS(run_in_executor=lambda _pool, fn, *x: fn(*x))

    trees = {"base": base_tree(), "big": BIG, "two": TWO, "seven": SEVEN}
    server = NS(_resolve_start_cwd=lambda _s, _how: place.root)
    screens, requests, packed = [], [], []
    for name, tree, cwd, steps in SCREENS:
        place = Place(args.work, trees[tree])
        release = guard(srv, place.root)
        try:
            rows = run(mdir, place, place.real("{R}" + cwd), steps)
        finally:
            release()
            wipe(place.root)
        screens.append({"name": name, "tree": tree, "cwd": "{R}" + cwd, "steps": rows})
    for tree, jobs in [(t, [(act, msg)]) for t, act, msg in LISTS] + \
            [(t, [("request_mdir_op", m) for m in ms]) for t, ms in OPS]:
        place = Place(args.work, trees[tree])
        release = guard(srv, place.root)
        try:
            rows = []
            for act, msg in jobs:
                got = place.norm(mdir.handle_server_request(server, None, act, place.real(msg)))
                if got and len(got.get("text") or "") > 5000:
                    got["text"] = {"len": len(got["text"])}
                rows.append({"action": act, "msg": msg, "want": got,
                             **({"left": snapshot(place.root)} if act == "request_mdir_op" else {})})
        finally:
            release()
            wipe(place.root)
        requests.append({"tree": tree, "steps": rows})
    place = Place(args.work, [])
    try:
        for name, data in archives():
            path = os.path.join(place.root, name)
            with open(path, "wb") as f:
                f.write(data)
            got = srv.mdir_arc_msg(None, None, path)
            rows = [[e["n"], e["d"], e["s"]] for e in got["entries"]]
            if len(rows) > 100:
                rows = {"n": len(rows), "last": rows[-1]}
            # 큰 것은 접어서 싣는다(시험이 푼다).
            packed.append({"name": name, "z": b64(zlib.compress(data, 9)), "rows": rows, "err": place.norm(got["err"])})
    finally:
        wipe(place.root)

    if not any("left" in st for q in screens for st in q["steps"]):
        sys.exit("나무를 바꾼 걸음이 하나도 없다 — 공허한 픽스처")
    head = {"free": FREE, "total": TOTAL, "drives": DRIVES, "trees": trees, "rules": rules(mdir, listing, rowtag, srv)}
    with open(args.out, "w", encoding="utf-8", newline="\n") as f:
        f.write("{\n" + ",\n".join(f"{json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}" for k, v in head.items()))
        for k, v in (("screens", screens), ("requests", requests), ("archives", packed)):
            f.write(f",\n{json.dumps(k)}: [\n" + ",\n".join(json.dumps(c, ensure_ascii=False) for c in v) + "\n]")
        f.write("\n}\n")
    with open(args.out, encoding="utf-8") as f:
        if os.path.basename(os.path.expanduser("~")) in f.read():
            sys.exit("이 상자의 경로가 픽스처에 샜다")
    print(f"{args.out}: 화면 {len(screens)} · 요청 {len(requests)} · 압축 {len(packed)}")


if __name__ == "__main__":
    main()
