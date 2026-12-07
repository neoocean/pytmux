#!/usr/bin/env python3
"""내장 서버 런타임 덩어리의 항목별 크기 표 (pytmux-778 ①).

``build_runtime.py`` 가 구운 ``.bin`` 을 풀어 «무엇이 얼마를 차지하나»를 잰다. 덩어리는
한 줄기 raw deflate 라 항목마다의 «압축 뒤 몫»은 그대로는 안 갈린다 — 그래서 항목을
**따로** deflate(같은 수준 9)해 근사한다. 따로 누르면 사전이 공유되지 않아 합이 실제
덩어리보다 조금 크다(표 끝에 그 비율을 적는다).

묶는 단위:
    python/lib/python3.12/<모듈>      stdlib 최상위 모듈·패키지 (macOS)
    python/lib/python3.12/lib-dynload/<확장>   확장 모듈 .so (macOS)
    python/python312.zip!<모듈>       stdlib 압축본 안의 모듈 (Windows embeddable)
    python/<파일>.pyd · .dll          확장·DLL (Windows)
    pytmux/<최상위>                    pytmux 자체·서버 의존
    pytmux/pytmuxlib/<패키지>          가장 깊은 패키지(mdir · claude/usageview · overlays/clock …)
                                       — 패키지 아닌 자산 디렉터리는 제 패키지 몫, 최상위 모듈은 pytmux/pytmuxlib
    그 밖                              첫 두 경로 마디

    python3 client/scripts/runtime_inventory.py client/target/runtime/macos-arm64.bin
    python3 client/scripts/runtime_inventory.py X.bin --json out.json --top 40
"""

from __future__ import annotations

import argparse
import io
import json
import struct
import sys
import zipfile
import zlib
from collections import defaultdict

MAGIC = b"PYTMUXRT1\n"
KIND_FILE = 0


def read_bundle(path: str):
    """(머리 정보, [(kind, mode, rel, data)], 압축 몸 크기)."""
    with open(path, "rb") as f:
        blob = f.read()
    if not blob.startswith(MAGIC):
        raise SystemExit(f"{path}: 런타임 덩어리가 아니다(머리 {blob[:10]!r})")
    rest = blob[len(MAGIC):]
    ident, interp, script, body = rest.split(b"\n", 3)
    stream = zlib.decompress(body, -15)
    entries, off = [], 0
    while off < len(stream):
        kind, mode, plen = struct.unpack_from("<BIH", stream, off)
        off += struct.calcsize("<BIH")
        rel = stream[off:off + plen].decode("utf-8")
        off += plen
        (dlen,) = struct.unpack_from("<Q", stream, off)
        off += 8
        entries.append((kind, mode, rel, stream[off:off + dlen]))
        off += dlen
    head = {"id": ident.decode(), "interpreter": interp.decode(), "script": script.decode(),
            "total": len(blob), "body": len(body), "raw": len(stream)}
    return head, entries


def _deflated(data: bytes) -> int:
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    return len(c.compress(data) + c.flush())


def package_dirs(entries) -> set[str]:
    """덩어리 안의 `pytmux/pytmuxlib/…` 패키지 디렉터리(= `__init__.py` 를 가진 곳)."""
    return {rel.rsplit("/", 1)[0] for kind, _m, rel, _d in entries
            if kind == KIND_FILE and rel.startswith("pytmux/pytmuxlib/")
            and rel.endswith("/__init__.py")}


def group_of(rel: str, packages: set[str] = frozenset()) -> str:
    parts = rel.split("/")
    if rel.startswith("python/lib/python3.12/lib-dynload/"):
        name = parts[4].split(".", 1)[0]
        return f"dynload/{name}"
    if rel.startswith("python/lib/python3.12/") and len(parts) > 4:
        return f"stdlib/{parts[3]}"
    if rel.startswith("python/lib/python3.12/"):
        return f"stdlib/{parts[3].removesuffix('.py')}"
    if rel.startswith("python/") and rel.endswith((".pyd", ".dll")):
        return f"win-native/{parts[-1]}"
    # 기능 패키지는 `pytmuxlib/<이름>/` 이고 중첩도 한다(`claude/usageview` · `overlays/clock`).
    # 디렉터리 배치를 박지 않고 **가장 깊은 패키지**(덩어리 안에 `__init__.py` 가 있는 곳)로 묶는다 —
    # 패키지 아닌 자산 디렉터리(`blocks/shellinteg/zsh`)는 제 패키지 몫이 된다. 이사 전 덩어리의
    # `pytmuxlib/plugins/<이름>/` 도 같은 규칙으로 플러그인마다 갈린다(따로 박은 줄이 없다).
    if rel.startswith("pytmux/pytmuxlib/") and len(parts) > 3:
        d = rel.rsplit("/", 1)[0]
        while d.count("/") > 2 and d not in packages:   # `pytmux/pytmuxlib/<x>` 에서 멈춘다
            d = d.rsplit("/", 1)[0]
        return d
    if rel.startswith("pytmux/") and len(parts) > 2:
        return f"pytmux/{parts[1]}"
    return "/".join(parts[:2])


def zip_rows(rel: str, data: bytes):
    """Windows 의 python312.zip — 안의 모듈별로 (그룹, 원 크기, zip 안 압축 크기)."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in z.infolist():
            top = info.filename.split("/", 1)[0].removesuffix(".pyc").removesuffix(".py")
            yield f"zip/{top}", info.file_size, info.compress_size


def inventory(entries):
    groups = defaultdict(lambda: {"files": 0, "raw": 0, "deflated": 0})
    packages = package_dirs(entries)
    for kind, _mode, rel, data in entries:
        if kind != KIND_FILE:
            continue
        if rel.endswith(".zip") and rel.startswith("python/"):
            # 압축본은 덩어리 안에서 거의 안 줄어든다 — 안쪽 내역을 따로 적고, 덩어리 몫은
            # zip 파일 자체 크기를 그 비율로 나눠 단다.
            inner = list(zip_rows(rel, data))
            whole = _deflated(data)
            csum = sum(c for _, _, c in inner) or 1
            for g, raw, comp in inner:
                row = groups[g]
                row["files"] += 1
                row["raw"] += raw
                row["deflated"] += whole * comp / csum
            continue
        row = groups[group_of(rel, packages)]
        row["files"] += 1
        row["raw"] += len(data)
        row["deflated"] += _deflated(data)
    return {k: {**v, "deflated": int(round(v["deflated"]))} for k, v in groups.items()}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("bundle")
    ap.add_argument("--top", type=int, default=30, help="표에 낼 줄 수(나머지는 한 줄로)")
    ap.add_argument("--json", help="전 항목을 JSON 으로도 쓴다")
    args = ap.parse_args(argv)

    head, entries = read_bundle(args.bundle)
    rows = inventory(entries)
    order = sorted(rows.items(), key=lambda kv: -kv[1]["deflated"])
    sum_d = sum(r["deflated"] for r in rows.values())
    sum_r = sum(r["raw"] for r in rows.values())

    print(f"# {args.bundle}")
    print(f"덩어리 {head['total']:,} B · 압축 몸 {head['body']:,} B · 풀린 줄기 {head['raw']:,} B · "
          f"항목 {len(entries)} · 인터프리터 {head['interpreter']}")
    print()
    print(f"| 그룹 | 파일 | 원 크기 | 압축 몫(근사) | 몫 % |")
    print(f"|---|---:|---:|---:|---:|")
    for name, r in order[:args.top]:
        print(f"| `{name}` | {r['files']} | {r['raw']:,} | {r['deflated']:,} | "
              f"{100 * r['deflated'] / sum_d:.1f} |")
    tail = order[args.top:]
    if tail:
        td = sum(r["deflated"] for _, r in tail)
        tr = sum(r["raw"] for _, r in tail)
        tf = sum(r["files"] for _, r in tail)
        print(f"| 나머지 {len(tail)} 그룹 | {tf} | {tr:,} | {td:,} | {100 * td / sum_d:.1f} |")
    print(f"| **합** | {sum(r['files'] for r in rows.values())} | {sum_r:,} | {sum_d:,} | 100 |")
    print()
    print(f"항목별 따로 누른 합 / 실제 압축 몸 = {sum_d / head['body']:.3f} "
          "(1 보다 크면 그만큼 사전 공유 덕을 본 것)")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"head": head, "groups": rows}, f, ensure_ascii=False, indent=1, sort_keys=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
