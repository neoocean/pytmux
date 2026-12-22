"""Windows DX12 실제 창에서 키 입력부터 present 반환까지 측정한다.

저장소 루트에서 python client/scripts/frame_latency.py [--dry-run]
기본 실행은 release GUI를 오프라인으로 빌드한다. --gui로 같은 수정본의 이진을 지정할 수 있다.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
SCRATCH = ROOT / "_scratch"
TARGET = ROOT / "_target"
CASES = [(depth, composition) for depth in (2, 1) for composition in (1, 0)]
STAGES = ("build", "layout", "acquire", "submit", "present", "input_to_present")
KEYS = ["x", "backspace"] * 16


def measure(directory, gui, build):
    config = directory / "empty.conf"
    config.touch()
    # ipc의 현재 프로세스와 모든 자식이 같은 전용 포트파일·토큰을 보게 한다.
    os.environ.update(PYTMUX_HOME=str(directory), PYTMUX_CONFIG=str(config),
                      PYTHONDONTWRITEBYTECODE="1", TMP=str(directory), TEMP=str(directory),
                      CARGO_TARGET_DIR=str(TARGET),
                      PYTMUX_CLAUDE_USAGE_API="0")     # 실 계정의 사용량 API 를 안 부른다
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT))
    from pytmuxlib import ipc

    py = [sys.executable, "-B"]
    probe = subprocess.check_output(
        [*py, "-c", "from pytmuxlib import ipc; print(ipc.default_state_dir())"],
        cwd=ROOT, text=True,
    )
    if Path(probe.strip()).resolve() != directory / "state":
        raise RuntimeError(f"격리 홈 확인 실패: {probe.strip()}")
    if build:
        cargo = shutil.which("cargo") or str(Path.home() / ".cargo/bin/cargo.exe")
        subprocess.run([cargo, "build", "--locked", "--offline", "--release", "-p", "gui",
                        "--bin", "pytmux-gui"], cwd=ROOT / "client", check=True)
    if not gui.is_file():
        raise FileNotFoundError(gui)

    endpoint = ipc.default_endpoint()
    cli = [*py, str(ROOT / "pytmux.py"), "--socket", endpoint]
    hidden = subprocess.CREATE_NO_WINDOW
    results = []
    with subprocess.Popen([*cli, "server"], cwd=ROOT, creationflags=hidden) as server:
        try:
            deadline = time.monotonic() + 60
            while not (ipc.read_server_pid(endpoint) == server.pid and ipc.probe(endpoint)):
                if server.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError("전용 서버 기동 실패")
                time.sleep(0.1)
            for depth, composition in CASES:
                dest = directory / f"timings-{depth}-{composition}.json"
                env = {**os.environ, "WGPU_BACKEND": "dx12", "PYTMUX_GUI_FRAME_LATENCY": str(depth),
                       "WARP_USE_DIRECT_COMPOSITION": str(composition)}
                startup = subprocess.STARTUPINFO()
                startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startup.wShowWindow = 4  # SW_SHOWNOACTIVATE
                subprocess.run([str(gui), "--socket", endpoint, f"--frame-timing={dest}",
                                "--frame-keys=" + ",wait,".join(KEYS)], cwd=ROOT, env=env,
                               startupinfo=startup, check=True, timeout=90)
                stages = json.loads(dest.read_text(encoding="utf-8"))
                if (set(stages) != set(STAGES) or any(s["count"] < 1 for s in stages.values())
                        or stages["input_to_present"]["count"] != len(KEYS)):
                    raise RuntimeError(f"키 또는 프레임 표본 누락: {dest.name} {stages}")
                results.append({"frame_latency": depth, "direct_composition": bool(composition),
                                "stages": {name: stages[name] for name in STAGES}})
        finally:
            if server.poll() is None:
                try:
                    if ipc.read_server_pid(endpoint) == server.pid:
                        subprocess.run([*cli, "kill-server", "--yes"], cwd=ROOT,
                                       timeout=15, check=True, creationflags=hidden)
                    server.wait(timeout=10)
                finally:
                    if server.poll() is None:
                        server.kill()
                        server.wait()
    return {"backend": "dx12", "unit": "ms", "keys_per_case": len(KEYS), "cases": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--gui", type=Path)
    parser.add_argument("--json", type=Path, default=SCRATCH / "frame_latency.json")
    args = parser.parse_args()
    gui = (args.gui or TARGET / "release/pytmux-gui.exe").resolve()
    if args.dry_run:
        print("PYTMUX_HOME =", SCRATCH / "home" / "<run>")
        print("PYTMUX_CONFIG = <run>/empty.conf (empty file)")
        if not args.gui:
            print("cargo build --locked --offline --release -p gui --bin pytmux-gui")
        print("Verify state directory; start private foreground server and verify its PID.")
        for depth, composition in CASES:
            print(f"PYTMUX_GUI_FRAME_LATENCY={depth} WARP_USE_DIRECT_COMPOSITION={composition}",
                  gui, f"--frame-timing=<run>/timings-{depth}-{composition}.json",
                  f"({len(KEYS)} synthetic keys, DX12, no activation)")
        print("kill-server --yes (owned PID); remove private home; write", args.json)
        return
    if os.name != "nt":
        parser.error("DX12와 DirectComposition을 비교하려면 Windows가 필요하다.")
    parent = SCRATCH / "home"
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="frame-latency-", dir=parent) as tmp:
        result = measure(Path(tmp).resolve(), gui, args.gui is None)
    args.json.parent.mkdir(parents=True, exist_ok=True)
    args.json.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(args.json)


if __name__ == "__main__":
    main()

