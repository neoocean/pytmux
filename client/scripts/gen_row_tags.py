#!/usr/bin/env python3
"""줄의 **의미 태그 → 색** 표를 정본에서 뽑는다(pytmux-11·12 A).

# 왜 이 표가 필요한가

제보: *"`:mdir` 는 정본 동작과 완전히 같게. **컬러 스킴 일치가 특히 중요하다.**"*

정본은 줄마다 색을 달리 칠한다 — 디렉터리는 붉고, 숨은 파일은 보라, 드라이브는 주황,
태그된 것은 노랑, 압축은 자홍, 실행 파일은 초록. 네이티브 클라의 그 화면은 **전부 같은
색**이었다: 판정이 Textual 화면 안에 있어 서버가 못 불렀고, 스펙의 줄에는 실을 칸도
없었다.

이제 서버가 이름을 스펙에 싣는다. 남은 것은 그 이름을 **같은 색**으로 푸는 일이고, 그 값의
주인은 정본이다.

⚠ 그 파일 관리자(`:mdir`)는 pytmux-1057 에서 은퇴했다 — 판정 모듈과 그 화면만 쓰던 이름
열하나(dir·hidden·drive·tagged·archive …)가 함께 걷혔고, 남은 이름은 ncd 의 `cwd` 하나다.
장치(스펙 줄의 `tag` 칸 → 이 표 → 클라의 색)는 그대로 남는다.

# 왜 클라 테마로 안 푸나

이 화면의 색은 테마가 아니라 **제품의 정체성**이다(Norton Commander 계열의 그림 —
정본이 hex 를 하드코딩한 이유가 그것이다). 상태줄 표식(`theme::resolve`)은 반대로 의미
색이라 클라 테마가 푼다. 두 규칙이 갈리는 지점이고, 갈리는 이유가 이것이다.

⚠ **서버는 여전히 이름만 싣는다** — hex 는 소켓을 안 건넌다(설계 §10 위험표 그대로).
이 표는 클라 안에서 이름을 값으로 바꾸는 사전일 뿐이다.

# 무엇을 읽나 (pytmux-779)

언어 중립 스펙 `pytmuxlib/spec/row_tags.json` 의 `tags` **만** 읽는다 — 정본 소스를
정규식으로 걷지도, import 하지도 않는다. 정본(`ncd/screen.py` 의 `_CWD`)이 같은 파일을
읽어 색을 만든다.
정본이 명세와 갈리지 않는지는 `tests/test_spec_tables.py::test_row_tags_canon_equals_spec` 가
정본의 Style 을 직접 풀어 잰다(종전 정규식이 잡던 «표가 옮겨졌다» 도 거기서 운다). (토큰
팝업의 «활성 세션» 색 `active` 와 그 Rich 색 이름은 pytmux-885 에서 걷었다.)

**표가 비었거나 `cwd` 가 없으면 실패로 떨어뜨린다** — 빈 결과를 통과로 두면 안 우는 게이트가
된다(`check_licenses.sh` 가 한 번 밟은 자리). (종전 문턱 «10 미만» 은 mdir 의 이름이 있을 때의
것이다 — pytmux-1057.)

    python3 scripts/gen_row_tags.py [--pytmux ..]
"""

import argparse
import json
import os
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_PYTMUX = HERE.parent
DEFAULT_OUT = HERE / "crates" / "proto" / "tests" / "fixtures" / "row_tags.json"

SPEC = ("pytmuxlib", "spec", "row_tags.json")
_HEX = re.compile(r"#[0-9a-f]{6}")


def collect(pytmux_root: pathlib.Path) -> dict:
    path = pytmux_root.joinpath(*SPEC)
    tags = json.loads(path.read_text(encoding="utf-8")).get("tags") or {}
    bad = {k: v for k, v in tags.items() if not isinstance(v, str) or not _HEX.fullmatch(v)}
    if bad:
        raise SystemExit(f"{path.name}: hex(#rrggbb 소문자)가 아닌 값: {bad}")
    if "cwd" not in tags:
        raise SystemExit(f"{path.name}: `cwd` 가 없다(태그 {len(tags)}) — 표가 비었나?")
    return {"tags": dict(sorted(tags.items()))}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pytmux", type=pathlib.Path, default=DEFAULT_PYTMUX)
    ap.add_argument("--out", type=pathlib.Path, default=DEFAULT_OUT)
    ap.add_argument("--print", action="store_true", help="파일 대신 표준출력으로")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    data = collect(args.pytmux)
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if args.print:
        sys.stdout.write(text)
        return 0
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8", newline="\n")
    print(f"{os.fspath(args.out)}: 태그 {len(data['tags'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
