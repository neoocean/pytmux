#!/usr/bin/env python3
"""정본 시계·달력(`pytmuxlib/overlays`)의 서버 쪽 답을 뽑는다(pytmux-1040).

패널 크기를 훑어 폰트 단이 갈리는 문턱마다 런을 적고, 달 넘김·동작·네이티브 상태도 적는다.
현재 시각은 고정이다. `crates/server/tests/feat_overlays.rs` 가 맞댄다.

    python3 scripts/gen_feat_overlays_fixture.py [--pytmux ..]
"""

import argparse
import json
import os
import sys
from datetime import datetime

OUT = os.path.join("crates", "server", "tests", "fixtures", "features", "overlays.json")

NOWS = [datetime(2026, 12, 23, 9, 5, 7), datetime(2024, 2, 29, 23, 59, 59),
        datetime(2026, 2, 1, 0, 0, 0), datetime(2026, 8, 31, 12, 34, 56)]

#: 폭·높이 — 문턱(큰 폰트 118 · 작은 폰트 76 · 그리드 26..54 · 시계 55·31)의 양쪽.
WIDTHS = [1, 7, 8, 10, 25, 26, 33, 34, 46, 52, 54]
HEIGHTS = [1, 2, 8, 9, 10, 11, 15, 16, 21]
BIG = [(54, 5), (55, 4), (55, 5), (30, 3), (31, 2), (31, 3), (75, 30), (76, 25), (76, 26), (76, 30),
       (117, 40), (118, 35), (118, 36), (118, 42), (200, 60)]
OFFSETS = [0, 1, -1, 2, -11, -12, 14, 902, -24312, -24400, 100000]


def pack(runs):
    """런 하나를 한 줄 목록으로(픽스처 크기) — 시험이 같은 모양으로 접어 맞댄다."""
    return [[r["x"], r["y"], r["text"], r["style"], r["theme"]] for r in runs]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pytmux", default=os.path.join(os.path.dirname(__file__), "..", ".."))
    ap.add_argument("--out", default=OUT)
    a = ap.parse_args()
    sys.path.insert(0, os.path.abspath(a.pytmux))
    from pytmuxlib import featurecalls_screens as fs
    from pytmuxlib.overlays import calendar, clock
    from pytmuxlib.overlays.calendar import cells as cal_cells
    from pytmuxlib.overlays.clock import cells as clock_cells

    now = [NOWS[0]]

    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return now[0]

    clock_cells._datetime = cal_cells._datetime = Fixed
    import datetime as _dt
    _dt.datetime = Fixed                # `plugin_native` 가 부를 때 import 한다

    def ask(panes, overlays, native=False):
        req = {"panes": panes, "overlays": overlays, "facts": {}, "active": 1, "cols": 80,
               "rows": 24, "native": native}
        # 입력기·Claude 는 다른 모듈의 일이다 — 이 둘만 차례대로 부른다.
        zones, keys = [], []
        t = calendar.plugin_triggers(None, None, req) or {}
        zones += [{**z, "name": "calendar"} for z in t.get("zones") or []]
        keys += [{**k, "name": "calendar"} for k in t.get("keys") or []]
        return {"runs": pack(calendar.plugin_cells(None, None, req)
                             + clock.plugin_cells(None, None, req)),
                "dim": fs.plugin_dim_panes(None, None, req), "zones": zones, "keys": keys,
                "native": fs.plugin_native(None, None, req) if native else {}}

    def rect(w, h, i=1, x=3, y=2):
        return {"id": i, "x": x, "y": y, "w": w, "h": h}

    sizes = [(w, h) for w in WIDTHS for h in HEIGHTS] + BIG
    one = []
    for w, h in sizes:
        for name in ("clock", "calendar"):
            got = ask([rect(w, h)], {name: {1: {}}})
            one.append({"name": name, "w": w, "h": h, "runs": got["runs"], "zones": got["zones"]})
    months = []
    for i, moment in enumerate(NOWS):
        now[0] = moment
        for off in OFFSETS:
            on = {"calendar": {1: {"offset": off}}}
            months.append({"now": i, "offset": off, "runs": ask([rect(40, 14)], on)["runs"],
                           "native": ask([rect(40, 14)], on, True)["native"]})
    now[0] = NOWS[0]
    two = [rect(40, 14, 12), rect(60, 8, 3, 44, 0), rect(9, 1, 7, 0, 30)]
    mixed = []
    for native in (False, True):
        for on in ({}, {"clock": {3: {}, 12: {}, 99: {}}},
                   {"clock": {3: {}, 7: {}}, "calendar": {12: {}, 7: {"offset": 1}}},
                   {"calendar": {99: {}}}):
            mixed.append({"on": {k: {str(p): v.get("offset", 0) for p, v in d.items()}
                                 for k, d in on.items()},
                          "native": native, "want": ask(two, on, native)})
    acts, state = [], {}
    for do in ("prev", "prev", "next-year", "zz", "", None, "today", "prev-year", "next", "today"):
        ok = fs.plugin_overlay_action(None, None, {"name": "calendar", "pane": 1, "do": do,
                                                   "state": state})
        acts.append([do or "", ok, state["offset"]])
    assert not fs.plugin_overlay_action(None, None, {"name": "clock", "do": "prev", "state": {}})
    doc = {"nows": [n.strftime("%Y-%m-%dT%H:%M:%S") for n in NOWS], "one": one, "months": months,
           "panes": two, "mixed": mixed, "acts": acts}
    if len({len(c["runs"]) for c in one}) < 6:
        sys.exit("폰트 단이 안 갈렸다 — 공허한 픽스처")
    with open(a.out, "w", encoding="utf-8", newline="\n") as f:
        f.write("{\n")
        for i, (k, v) in enumerate(doc.items()):
            rows = ",\n".join(json.dumps(c, ensure_ascii=False, separators=(",", ":")) for c in v)
            f.write(f"{json.dumps(k)}: [\n{rows}\n]" + (",\n" if i + 1 < len(doc) else "\n"))
        f.write("}\n")
    print(f"{a.out}: 크기 {len(one)} · 달 {len(months)} · 섞임 {len(mixed)}")


if __name__ == "__main__":
    main()
