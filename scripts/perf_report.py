"""선택형 서버·GUI 리포트 공통 출력과 비교.

  python scripts/srvperf.py compare _scratch/before_server.json _scratch/after_server.json
  python scripts/srvperf.py compare _scratch/before_gui.json _scratch/after_gui.json

비는 뒤/앞이다. 시간은 작을수록, 처리량은 클수록 빠르다.
"""
import json
from pathlib import Path


def print_report(report, path):
    payload = json.dumps(report, ensure_ascii=False, indent=1)
    if path == "-":
        print(payload)
        return
    if path:
        Path(path).write_text(payload + "\n", encoding="utf-8")
    print(f"{'측정':<40} {'단위':>9} {'중앙값':>11} {'최선':>11} {'최대':>11} {'반복':>5}")
    for name, m in report["metrics"].items():
        best = f"{m['best']:11.4f}" if m["better"] != "count" else f"{'—':>11}"
        print(f"{name:<40} {m['unit']:>9} {m['median']:11.4f} {best} {m['max']:11.4f} {m['n']:5d}")
    for name, reason in report["unmeasured"].items():
        print(f"{name} — 잴 수 없음: {reason}")


def compare_reports(before_path, after_path):
    before, after = [json.loads(Path(p).read_text(encoding="utf-8-sig"))
                     for p in (before_path, after_path)]
    if before["schema"] != after["schema"]:
        raise ValueError("두 리포트의 스키마가 다르다")
    if before["env"] != after["env"]:
        print("두 리포트의 실행 환경이 다르다")
    print(f"{'측정':<40} {'단위':>9} {'앞 중앙값':>11} {'뒤 중앙값':>11} {'중앙값 비':>11} {'최선 비':>11}")

    def ratio(a, b):
        return f"{b / a:.4f}" if a else "—"

    metrics = before["metrics"]
    current = after["metrics"]
    for name in dict.fromkeys([*metrics, *current]):
        a, b = metrics.get(name), current.get(name)
        if a is None or b is None:
            report = before if a is None else after
            side = "앞" if a is None else "뒤"
            present = b if a is None else a
            reason = report["unmeasured"].get(present["case"], "측정값 없음")
            print(f"{name:<40} {side}: {reason}")
            continue
        if (a["unit"] != b["unit"] or a["better"] != b["better"] or
                before["workloads"][a["case"]] != after["workloads"][b["case"]]):
            print(f"{name:<40} 비교할 수 없음: 측정 조건이 다르다")
            continue
        best = ratio(a["best"], b["best"]) if a["better"] != "count" else "—"
        print(f"{name:<40} {a['unit']:>9} {a['median']:11.4f} {b['median']:11.4f} "
              f"{ratio(a['median'], b['median']):>11} {best:>11}")
    for name in dict.fromkeys([*before["unmeasured"], *after["unmeasured"]]):
        if name in before["unmeasured"] and name in after["unmeasured"]:
            print(f"{name:<40} 잴 수 없음: 앞 {before['unmeasured'][name]} / 뒤 {after['unmeasured'][name]}")
