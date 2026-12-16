#!/usr/bin/env python3
"""수식 키 **격자** — 같은 조합에 두 클라가 패널로 같은 바이트를 보내는가(pytmux-608).

# 왜 필요한가

`gen_key_bytes.py` 는 정본 `clientutil.SPECIAL` 표의 이름 38 개만 뜬다. 그 표 **밖**의 갈래
(수식 붙은 특수키 · Alt+글자 · Ctrl+구두점)는 아무도 안 맞댔고, 그 자리에서 정본은 조합을
버리고(`b""`) GUI 는 수식 없는 바이트를 보내고 있었다. 이 생성기는 수식 × 키 **격자**를 만들어
칸마다 정본이 실제로 보내는 바이트를 뽑는다.

# 정본 바이트를 어떻게 뽑나 (서버·앱 없이)

칸마다 «호스트 단말이 보낼 바이트»를 만들어 정본이 쓰는 **Textual `XTermParser`** 에 먹이고, 나온
키 이벤트를 정본 `key_to_bytes` 에 넣는다 — 정본 클라가 그 단말 안에서 받는 그 길 그대로다.
호스트 바이트는 두 벌이다:

- `legacy` — xterm 기본(PC 식 수식 · Alt = ESC 접두 · Ctrl+글자 = 제어 문자). 거의 모든 단말.
- `csiu` — kitty 키보드 규약(`CSI 코드;N u`). 레거시가 **못 가르는** 조합(Ctrl+Enter · Alt+구두점 ·
  Ctrl+Tab …)에만 있다. 그런 단말에서 정본이 받는 것이 그 조합의 «받을 수 있었다면 보냈을 바이트»다.

칸의 기준 바이트(`bytes`)는 `csiu` 가 있으면 그 결과, 없으면 `legacy` 결과다. `legacy_lost` 는 레거시
단말에서 정본이 다른 것을 보내는 칸(«단말이 못 준다» = 허용 갈림 ⓐ)이다.

`kitty` 는 같은 키 이벤트를 **패널이 kitty 구별 플래그(1)를 켰을 때**(layout 칸 `kbd` · pytmux-785) 정본
`key_to_bytes(ev, kbd=1)` 이 보내는 바이트다 — GUI `base::keys::encode_kbd(.., 1)` 과 맞댄다.

`kitty5` 는 같은 키 이벤트를 **구별(1)+대체 키(4)** 를 켠 패널(Claude Code 가 청하는 `CSI > 5 u` ·
pytmux-893)에서 정본이 보내는 바이트 — GUI `encode_kbd(.., 5)` 와 맞댄다. `mok2` 는 kitty 플래그 0 ·
xterm modifyOtherKeys 2(`CSI > 4 ; 2 m`)인 패널에서 정본 `key_to_bytes(ev, 0, mok=2)` 가 보내는 바이트 —
GUI `encode_input(.., 0, 2)` 와 맞댄다.

`chrome` 은 정본 `clientio.on_key` 가 **패널에 보내기 전에** 먹는 키다(esc·탭 번호·F10/F12·prefix·
붙여넣기) — 그 칸은 바이트를 안 잰다.

    python3 scripts/gen_key_grid.py [--pytmux ..] [--out …]
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
DEFAULT_PYTMUX = HERE.parent.parent
DEFAULT_OUT = HERE.parent / "crates" / "proto" / "tests" / "fixtures" / "key_grid.json"

MODS = [(), ("shift",), ("ctrl",), ("alt",), ("ctrl", "shift"), ("alt", "shift"), ("alt", "ctrl")]
BITS = {"shift": 1, "alt": 2, "ctrl": 4}
CSI_FINAL = {"up": "A", "down": "B", "right": "C", "left": "D", "home": "H", "end": "F"}
SS3_FN = {"f1": "P", "f2": "Q", "f3": "R", "f4": "S"}
TILDE = {"insert": 2, "delete": 3, "pageup": 5, "pagedown": 6, "f5": 15, "f6": 17, "f7": 18,
         "f8": 19, "f9": 20, "f10": 21, "f11": 23, "f12": 24}
NAMED = ["enter", "tab", "backspace", "space", "escape"]
# `n` 은 GUI 의 새 창 조합키(`Ctrl+Shift+N` · pytmux-794 S4)가 가로채는 칸이라 든다 — 격자에 없으면
# 갈림 대장의 창 조합키 줄을 격자 자가 «더는 안 가로채진다» 로 읽는다(그 자는 격자 칸만 누른다).
CHARS = ["a", "z", "한", "/", "-", "2", "3", "6", "[", "]", "\\", ".", "0", "=", "b", "v", "n"]
# xterm 의 Ctrl+구두점(레거시 바이트).
XT_CTRL = {"/": 0x1f, "-": 0x1f, "2": 0x00, "3": 0x1b, "6": 0x1e, "[": 0x1b, "]": 0x1d,
           "\\": 0x1c}
CODEPOINT = {"enter": 13, "tab": 9, "backspace": 127, "space": 32, "escape": 27}


def n_of(mods) -> int:
    return 1 + sum(BITS[m] for m in mods)


def legacy(mods, key):
    """xterm 기본 설정의 호스트 바이트(못 내는 조합이면 None)."""
    n = n_of(mods)
    alt, ctrl, shift = "alt" in mods, "ctrl" in mods, "shift" in mods
    if key in CSI_FINAL:
        return f"\x1b[{CSI_FINAL[key]}" if n == 1 else f"\x1b[1;{n}{CSI_FINAL[key]}"
    if key in SS3_FN:
        return f"\x1bO{SS3_FN[key]}" if n == 1 else f"\x1b[1;{n}{SS3_FN[key]}"
    if key in TILDE:
        return f"\x1b[{TILDE[key]}~" if n == 1 else f"\x1b[{TILDE[key]};{n}~"
    esc = "\x1b" if alt else ""
    if key == "enter":
        return esc + "\r"
    if key == "tab":
        return esc + ("\x1b[Z" if shift else "\t")
    if key == "backspace":
        return esc + ("\x08" if ctrl else "\x7f")
    if key == "space":
        return esc + ("\x00" if ctrl else " ")
    if key == "escape":
        return None if ctrl or shift else esc + "\x1b"
    if key == "한":
        return None if ctrl or shift else esc + "한"
    c = key.upper() if shift and key.isalpha() else key
    if shift and not key.isalpha():
        return None             # Shift+구두점은 배열이 정한다 — 격자에 안 넣는다
    if ctrl:
        if key.isalpha():
            return esc + chr(ord(key) - 96)
        if key in XT_CTRL:
            return esc + chr(XT_CTRL[key])
        return esc + key        # xterm 은 뜻 없는 Ctrl+구두점에 글자를 낸다
    return esc + c


def csiu(mods, key):
    """kitty 키보드 규약 바이트 — 레거시가 못 가르는 칸에만."""
    if not mods:
        return None
    if key in CODEPOINT:
        return f"\x1b[{CODEPOINT[key]};{n_of(mods)}u"
    if key in CSI_FINAL or key in SS3_FN or key in TILDE:
        return None
    if not ("ctrl" in mods or "alt" in mods):
        return None             # Shift 만이면 kitty 도 글자를 낸다
    if "shift" in mods and not key.isalpha():
        return None
    return f"\x1b[{ord(key)};{n_of(mods)}u"


def chrome(mods, key) -> bool:
    """정본 `clientio.on_key` 가 패널로 보내기 **전에** 먹는 칸(평소 모드 · 기본 prefix ctrl+b)."""
    m = set(mods)
    if m == {"alt"} and key.isdigit():
        return True             # Alt+숫자 = 그 번호 탭(맥 ⌥숫자열 글자도 같은 길)
    if not m and key in ("f10", "f12"):
        return True             # 메뉴 · 명령 프롬프트
    if m == {"ctrl"} and key in ("b", "v"):
        return True             # prefix · 붙여넣기
    if m == {"ctrl"} and key in ("3", "["):
        return True             # 레거시 단말이 ESC 를 보낸다 → esc 모드(단말이 못 가르는 키)
    if not m and key == "escape":
        return True             # esc 모드 진입
    return False


def canon_bytes(parser_cls, events, key_to_bytes, seq, kbd=0, mok=0):
    if seq is None:
        return None
    p = parser_cls(debug=False)
    toks = list(p.feed(seq)) + list(p.feed(""))
    keys = [t for t in toks if isinstance(t, events.Key)]
    out = b"".join(key_to_bytes(k, kbd, mok) for k in keys)
    return list(out), [k.key for k in keys]


def collect(root: pathlib.Path):
    sys.path.insert(0, str(root))
    from textual import events
    from textual._xterm_parser import XTermParser
    from pytmuxlib.clientutil import install_alt_word_keys, key_to_bytes

    # 정본 클라가 기동할 때 하는 일 그대로(Textual 의 ESC b/f 접기를 푼다 · pytmux-608).
    install_alt_word_keys()
    rows = []
    keys = list(CSI_FINAL) + list(SS3_FN) + list(TILDE) + NAMED + CHARS
    for key in keys:
        for mods in MODS:
            leg = legacy(mods, key)
            cu = csiu(mods, key)
            if leg is None and cu is None:
                continue
            legacy_out = canon_bytes(XTermParser, events, key_to_bytes, leg)
            csiu_out = canon_bytes(XTermParser, events, key_to_bytes, cu)
            target = csiu_out or legacy_out
            # pytmux-785: 같은 키 이벤트를 «패널이 kitty 구별 플래그(1)를 켰을 때» 정본이 보내는 바이트.
            kitty_out = canon_bytes(XTermParser, events, key_to_bytes,
                                    cu if cu is not None else leg, kbd=1)
            # pytmux-893: 구별+대체 키(5) · modifyOtherKeys 2 — 같은 호스트 바이트에서.
            kitty5_out = canon_bytes(XTermParser, events, key_to_bytes,
                                     cu if cu is not None else leg, kbd=5)
            mok2_out = canon_bytes(XTermParser, events, key_to_bytes,
                                   cu if cu is not None else leg, mok=2)
            source = cu if cu is not None else leg
            pressed = {name: canon_bytes(XTermParser, events, key_to_bytes, source, kbd)[0]
                       for name, kbd in (("kitty2", 2), ("kitty8", 8), ("kitty24", 24), ("kitty31", 31))}
            mok1 = canon_bytes(XTermParser, events, key_to_bytes, source, mok=1)[0]
            name = "+".join(list(mods) + [key])
            rows.append({
                "chord": name,
                "key": key,
                "shift": "shift" in mods,
                "ctrl": "ctrl" in mods,
                "alt": "alt" in mods,
                "chrome": chrome(mods, key),
                "legacy": None if leg is None else [ord(c) for c in leg],
                "csiu": None if cu is None else [ord(c) for c in cu],
                "canon_key": target[1],
                "bytes": target[0],
                "kitty": kitty_out[0],
                "kitty5": kitty5_out[0],
                "mok2": mok2_out[0],
                "mok1": mok1,
                **pressed,
                "legacy_lost": legacy_out is not None and legacy_out[0] != target[0],
            })
    return rows


# ── Claude 프롬프트 편집 키 번역(pytmux-851) ─────────────────────────────────────────
#
# (패널 종류 × 프롬프트 상태 × kitty 플래그 × 설정 × 키) → 정본이 패널로 보내는 바이트. 정본 `on_key` 가
# 패스스루 직전에 하는 두 줄(`clientfeatures.claude_edit_key` → `key_to_bytes`)을 그대로 부른다 — 판정은
# 앱이 이미 들고 있는 `pane_claude`·`pane_content`·`pane_wrap` 에서 나오므로 같은 모양의 가짜 앱을 세운다.
# GUI 는 같은 화면·같은 키로 `claude_edit::prompt_ready` + `translate` + `encode_kbd` 를 부른다
# (`key_bytes_conformance.rs`). 대조군(비-Claude · 권한 상자 · 메뉴 · 박스 없음)은 종전 바이트여야 한다.
_PROMPT = ["● 이전 대답", "", "─" * 40, "❯ fix teh bug in parser", "─" * 40,
           "  ⏵⏵ auto mode on (shift+tab to cycle)"]
CLAUDE_EDIT_SCENARIOS = [
    # (이름, 서버 claude 상태, 화면 행, 커서 행, 번역돼야 하나)
    ("claude_prompt", "idle", _PROMPT, 3, True),
    ("claude_busy_prompt", "busy",
     ["● 이전 대답", "✽ Crunching… (3s · esc to interrupt)", "─" * 40, "❯ 다음 할 일", "─" * 40],
     3, True),
    ("claude_prompt_no_cursor", "idle", _PROMPT, None, True),
    ("shell", None, ["user@host:~/src$ ls", "a b c", "user@host:~/src$ "], 2, False),
    ("not_claude_same_box", None, _PROMPT, 3, False),
    ("permission_dialog", None,
     [" Bash command", " rm -rf build", " Do you want to proceed?", " ❯ 1. Yes", "   2. No",
      " Esc to cancel"], 3, False),
    ("menu_with_footer", "idle",
     ["─" * 40, " Select model", " ❯ 1. Default (recommended)", "   2. Opus", "─" * 40,
      "  ⏵⏵ auto mode on (shift+tab to cycle)"], 2, False),
    ("claude_no_box", "idle", ["● 긴 대답의 가운데", "계속되는 본문"], None, False),
    # 메뉴 판정의 창(스펙 menu_rows_above) — 이력 멀리 위의 `❯ 1. …`(번호로 시작한 지난 프롬프트의
    # 반향)는 안 센다(양성), 입력 구획 바로 위에 붙은 선택 판은 센다(대조군).
    ("history_numbered_far", "idle",
     ["❯ 1. parser 고쳐 줘", "", "● 고쳤습니다.", "  - 첫 단계", "  - 둘째 단계", "  - 셋째 단계",
      "  - 넷째 단계", "", "─" * 40, "❯ 다음 할 일", "─" * 40,
      "  ⏵⏵ auto mode on (shift+tab to cycle)"], 9, True),
    ("menu_above_box", "idle",
     ["● 어느 쪽으로 할까요?", "", " 어떤 방식으로 고칠까요?", " ❯ 1. 파서를 고친다", "   2. 테스트를 고친다",
      "   3. 둘 다", "", "─" * 40, "❯ ", "─" * 40, "  ⏵⏵ auto mode on (shift+tab to cycle)"], 8, False),
]
# (GUI 키 이름, shift, ctrl, alt, 정본 이벤트 key, 정본 이벤트 character)
CLAUDE_EDIT_KEYS = [
    ("left", False, True, False, "ctrl+left", None),
    ("right", False, True, False, "ctrl+right", None),
    ("home", False, False, False, "home", None),
    ("end", False, False, False, "end", None),
    ("backspace", False, True, False, "ctrl+backspace", None),   # 가려 주는 단말(kitty 호스트)
    ("h", False, True, False, "backspace", "\x08"),              # 레거시 ^H(= Ctrl+H · Ctrl+Backspace)
    ("delete", False, True, False, "ctrl+delete", None),
    ("z", False, True, False, "ctrl+z", "\x1a"),
    # 표 밖 — 어느 상태에서도 종전 바이트
    ("left", False, False, False, "left", None),
    ("a", False, True, False, "ctrl+a", "\x01"),
    ("a", False, False, False, "a", "a"),
    ("home", True, False, False, "shift+home", None),
    ("left", False, False, True, "alt+left", None),
    ("backspace", False, False, False, "backspace", "\x7f"),
]
CLAUDE_EDIT_SETTINGS = [(True, "off"), (False, "off"), (True, "ctrl+z")]


def collect_claude_edit(root: pathlib.Path):
    sys.path.insert(0, str(root))
    from textual import events
    from pytmuxlib import clientfeatures
    from pytmuxlib.clientutil import key_to_bytes

    class _App:  # 정본 앱이 판정에 쓰는 칸만
        pass

    rows = []
    for name, state, lines, cy, _want in CLAUDE_EDIT_SCENARIOS:
        for edit_on, undo in CLAUDE_EDIT_SETTINGS:
            for gkey, shift, ctrl, alt, ekey, ech in CLAUDE_EDIT_KEYS:
                for kbd in (0, 1):
                    app = _App()
                    app.layout = {"active": 1, "panes": [{"id": 1}]}
                    app.pane_claude = {1: {"id": 1, "claude": state}}
                    app.pane_content = {1: ([[(ln, {})] for ln in lines],
                                            None if cy is None else (0, cy))}
                    app.pane_wrap = {1: ()}
                    app.claude_edit_keys = edit_on
                    app.claude_edit_undo_key = undo
                    ev = events.Key(ekey, ech)
                    to = clientfeatures.claude_edit_key(app, ev)       # 정본 on_key 와 같은 두 줄
                    sent = key_to_bytes(events.Key(to, None) if to else ev, kbd)
                    rows.append({
                        "scenario": name, "edit": edit_on, "undo": undo, "kbd": kbd,
                        "key": gkey, "shift": shift, "ctrl": ctrl, "alt": alt,
                        "event": [ekey, ech], "to": to,
                        "bytes": list(sent), "before": list(key_to_bytes(ev, kbd)),
                    })
    scenarios = [{"name": n, "claude": st, "lines": ls, "cursor_y": cy, "prompt": on}
                 for n, st, ls, cy, on in CLAUDE_EDIT_SCENARIOS]
    return {"scenarios": scenarios, "rows": rows}


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pytmux", type=pathlib.Path, default=DEFAULT_PYTMUX)
    ap.add_argument("--out", type=pathlib.Path, default=DEFAULT_OUT)
    args = ap.parse_args()
    rows = collect(args.pytmux.resolve())
    if not any(r["bytes"] for r in rows):
        sys.exit("어느 칸도 아무것도 안 보냈다 — 뽑는 방법이 틀렸다")
    claude_edit = collect_claude_edit(args.pytmux.resolve())
    if not any(r["to"] for r in claude_edit["rows"]):
        sys.exit("Claude 편집 키가 한 칸도 번역되지 않았다 — 판정이 헛돌았다")
    payload = {
        "_comment": "python3 scripts/gen_key_grid.py 로 생성. 출처 = Textual XTermParser → "
                    "pytmuxlib/clientutil.key_to_bytes(정본 클라가 단말 안에서 받는 길).",
        "rows": rows,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fp:
        fp.write('{"_comment": ' + json.dumps(payload["_comment"], ensure_ascii=False)
                 + ',\n "rows": [\n')
        fp.write(",\n".join(json.dumps(r, ensure_ascii=False, sort_keys=True,
                                        separators=(",", ":")) for r in rows))
        fp.write('\n],\n "claude_edit": ')
        fp.write(json.dumps(claude_edit, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
        fp.write(',\n "event_cases": ')
        fp.write(json.dumps([
            {"chord": "a", "event": "repeat", "tui": "단말이 못 주는 키"},
            {"chord": "a", "event": "release", "tui": "단말이 못 주는 키"},
            {"chord": "left_shift", "event": "press", "tui": "단말이 못 주는 키"},
            {"chord": "left_shift", "event": "release", "tui": "단말이 못 주는 키"},
            {"chord": "keypad_enter", "event": "press", "tui": "단말이 못 주는 키"},
            {"chord": "keypad_enter", "event": "release", "tui": "단말이 못 주는 키"},
        ], ensure_ascii=False, separators=(",", ":")))
        fp.write("}\n")
    lost = sum(r["legacy_lost"] for r in rows)
    print(f"{args.out} — 칸 {len(rows)}개 · 레거시 단말이 못 주는 칸 {lost}개")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
