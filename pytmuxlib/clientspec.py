"""정본의 **범용 Tier C 목록 판** — 서버가 지은 `kind:"list"` 스펙을 그린다(pytmux-705).

# 왜 있나

서버는 화면 스펙을 짓고(`plugins/*/screenspec.py` · `claude-code/turnspanel.py`) GUI 는 그것을
그린다. 정본은 지금까지 `kind:"text"` 만 그렸고(`client._open_plugin_text`), 목록은 판마다 손으로
쓴 Textual 화면이었다. 턴 목록 판(pytmux-705)은 재료(세션 기록)를 **서버만** 갖고 있어 정본도
서버 스펙을 그려야 한다 — 그래서 목록 한 모양을 여기서 받는다.

# 계약(설계 Tier C §4.3)

- 줄 = `rows[]` 의 `label`(+ `cols`) · 처음 커서 = `selected`.
- 키: ↑↓ · PgUp/PgDn · Home/End 는 이 판이 든다. `keys` 에 적힌 키(`enter` · 글자)는
  `plugin_action {id, do, row, input=<줄 key>}` 로 서버에 묻는다.
- `Esc` 는 `do:"close"` 를 보내고 닫는다(서버가 판 상태를 정리할 기회).
- 서버가 같은 `id` 의 스펙을 다시 보내면 **제자리에서** 바꾼다. 다른 판(글 판)이 오면 그 위에
  얹는다 — 글 판을 닫으면 이 목록으로 돌아온다.

# 스펙의 글을 **이 클라의 로케일로** 읽는다 (pytmux-1046 후속)

스펙의 글은 서버가 지었고 서버는 늘 ko 다. 종전에 정본의 스펙 판(이 목록 판 · 글 판
`client._open_plugin_text` · 확인 판 `_open_plugin_confirm`)은 그 글을 **그대로** 그려, 영어
정본 클라에서 제목·머리줄·꼬리줄·줄의 칸·본문의 구분줄이 전부 한국어였다(GUI 는 처음부터
`PluginScreen::say_*` 로 다시 지었다). 아래 `say`·`say_text`·`say_label`·`say_cols` 가 그
`say_*` 의 정본 쪽 짝이고, **스펙을 그리는 자리는 전부 이 넷을 거친다** — 판마다 따로 옮기면
한 판만 한국어인 화면이 다시 생긴다.

어느 칸이 **말**이고 어느 칸이 **자료**인가는 Rust 받는 쪽(`proto/src/session.rs`)이 정한 것
그대로다:

| 칸 | 재료가 있으면 | 재료가 없으면 |
|---|---|---|
| `title`·`head`·`hint`·`scroll_hint`·`note` | 재료로 다시 짓는다 | 글을 원문 키로 옮긴다 |
| 줄의 `cols[i]`(재료 = `col<i>`) | 재료로 | 원문 키로(기능이 적은 말이다) |
| 줄의 `label` | 재료로 | **그대로**(이름·경로 = 자료) |
| 글 판 `text`(재료 = `text` 또는 줄마다 `line<k>`) | 재료로 | 줄 재료가 하나라도 있으면 나머지 줄은 **그대로**, 없으면 통째를 원문 키로 |

ko 클라는 서버가 지은 글을 한 글자도 안 건드린다(`i18n.say` 머리말).
"""
from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Label, ListItem, ListView

from . import i18n


def _carried(msg) -> dict:
    """그 메시지(스펙 · 줄)의 재료 칸 — 남이 보낸 값이라 dict 가 아니면 없는 것으로 본다."""
    got = msg.get("i18n") if isinstance(msg, dict) else None
    return got if isinstance(got, dict) else {}


def _has(carried, field) -> bool:
    """그 칸의 재료가 **실제로** 왔나 — 빈 `fmt` 는 없는 것이다(Rust `!p.fmt.is_empty()`)."""
    spec = carried.get(field)
    return isinstance(spec, dict) and bool(spec.get("fmt"))


def say(spec, field) -> str:
    """스펙의 **말 칸** 하나(`title`·`head`·`hint`·`scroll_hint`·`note`)를 이 로케일로.

    Rust `PluginScreen::say_title` · `say_head` · `say_hint` · `say_scroll_hint` · `say_note` 가
    한 함수다 — 다섯이 같은 규칙이라 칸 이름만 받는다. (여섯째 `foot` — 집계 줄 · `say_foot` — 은
    그 칸을 싣던 파일 관리자와 함께 은퇴했다 · pytmux-1057.)"""
    return i18n.say(_carried(spec), field, str(spec.get(field) or ""))


def say_text(spec, body=None) -> str:
    """**글 판의 본문**을 이 로케일로(Rust `PluginScreen::say_text`).

    본문이 거의 다 자료이고 몇 줄만 말인 판(턴 상세의 «──── 도구 3 ────»)은 서버가 **말인
    줄만** 줄 번호(0 부터 · `\\n` 으로 센다)로 재료를 싣는다 — 재료가 없는 줄은 자료라 원문
    키로도 안 찾는다(프롬프트 한 줄이 우연히 카탈로그의 글과 같다고 번역되면 안 된다).
    통째의 재료(`text`)가 함께 오면 그것이 이긴다.

    `body` 는 부르는 쪽이 이미 자른 본문이다(크기 상한) — 앞에서부터 자르므로 줄 번호는 안 밀린다.
    ⚠ `prompt` 판의 `text` 는 입력칸의 **초기값**(사람이 친 자료)이라 여기로 오면 안 된다."""
    text = str(spec.get("text") or "") if body is None else body
    carried = _carried(spec)
    if _has(carried, "text") or not any(
            isinstance(k, str) and k.startswith("line") for k in carried):
        return i18n.say(carried, "text", text)
    return "\n".join(
        i18n.say(carried, f"line{i}", line) if _has(carried, f"line{i}") else line
        for i, line in enumerate(text.split("\n")))


def say_label(row) -> str:
    """줄의 글 — **말이면**(재료가 왔으면) 이 로케일로, 자료면 그대로(Rust `PluginRow::say_label`).

    ⚠ 재료가 없을 때 원문 키로 찾지 않는다 — `label` 은 보통 이름·경로·사람이 친 글이다."""
    label = str(row.get("label") or "")
    carried = _carried(row)
    return i18n.say(carried, "label", label) if _has(carried, "label") else label


def say_cols(row) -> list:
    """줄의 부가 칸들을 이 로케일로(Rust `PluginRow::say_cols`). 칸은 기능이 **적은 말**이라
    재료(`col<차례>`)가 없으면 원문 키로 찾는다(`<상위>` · 실패 사유)."""
    carried = _carried(row)
    return [i18n.say(carried, f"col{i}", str(c)) for i, c in enumerate(row.get("cols") or [])]


def row_line(row) -> str:
    """줄 하나의 글 — `cols` 를 앞에, `label` 을 뒤에(턴 판: `#번호 시각 · 프롬프트 · 답 N자`).

    칸이 셋 이상이면 마지막 칸은 뒤에 붙인다 — 앞 두 칸(번호·시각)은 짧은 열쇠이고 마지막은
    덧말이다. 칸이 없으면 label 만. 글은 이 클라의 로케일로 읽는다(`say_cols`·`say_label`) —
    빈 칸을 거르는 것은 **그 뒤**다(재료의 `col<차례>` 는 거르기 전 차례를 가리킨다)."""
    cols = [c for c in say_cols(row) if c]
    label = say_label(row)
    if len(cols) >= 3:
        return f"{cols[0]:>3}  {cols[1]}  {label}   · {' · '.join(cols[2:])}"
    if cols:
        return f"{'  '.join(cols)}  {label}"
    return label


class PluginListScreen(ModalScreen):
    """서버 스펙 하나를 그리는 목록 판. `send(do, row, key)` 로 서버에 묻는다."""

    CSS = """
    PluginListScreen { align: center top; background: $background 80%; }
    #plbox { width: 96%; max-width: 120; height: auto; max-height: 95%; margin-top: 1;
             border: round $accent; background: $panel; padding: 0 1; }
    #pltitle { width: 100%; height: 1; color: $accent; text-style: bold; }
    #plhead { width: 100%; height: 1; color: $text-muted; }
    #pllist { width: 100%; height: auto; max-height: 40; }
    #pllist ListItem Label { width: 1fr; }
    #plnote { width: 100%; height: auto; color: $text-muted; }
    #plhint { width: 100%; height: 1; color: $text-muted; }
    """

    _NAV = ("up", "down", "pageup", "pagedown", "home", "end")
    pending_block_key = None

    def __init__(self, spec, send):
        super().__init__()
        self.spec = spec
        self._send = send

    @property
    def sid(self) -> str:
        return str(self.spec.get("id") or "")

    def compose(self) -> ComposeResult:
        with Vertical(id="plbox"):
            # 글은 전부 `say` 로 읽는다 — 서버가 지은 그대로 그리면 영어 클라에 한국어가 뜬다.
            yield Label(say(self.spec, "title"), id="pltitle", markup=False)
            # 판 위 한 줄(`head` — 턴 판은 세션 파일 · 짝 확신도 · pytmux-707).
            yield Label(say(self.spec, "head"), id="plhead", markup=False)
            yield ListView(id="pllist")
            yield Label("", id="plnote", markup=False)
            yield Label(say(self.spec, "hint"), id="plhint", markup=False)

    def on_mount(self):
        self.apply(self.spec)

    def apply(self, spec):
        """같은 판의 새 스펙 — 제자리에서 바꾼다."""
        self.pending_block_key = None
        self.spec = spec
        try:
            lv = self.query_one("#pllist", ListView)
        except Exception:                       # noqa: BLE001 — 아직 안 붙었다
            return
        self.query_one("#pltitle", Label).update(say(spec, "title"))
        head = self.query_one("#plhead", Label)
        head.update(say(spec, "head"))
        head.display = bool(spec.get("head"))
        self.query_one("#plhint", Label).update(say(spec, "hint"))
        self.query_one("#plnote", Label).update(say(spec, "note"))
        lv.clear()
        rows = list(spec.get("rows") or [])
        for row in rows:
            lv.append(ListItem(Label(row_line(row), markup=False)))
        if rows:
            sel = max(0, min(int(spec.get("selected") or 0), len(rows) - 1))
            lv.index = sel
            self.call_after_refresh(lambda: lv.scroll_to_widget(lv.children[sel])
                                    if sel < len(lv.children) else None)
        lv.focus()

    def _row(self):
        rows = list(self.spec.get("rows") or [])
        try:
            idx = self.query_one("#pllist", ListView).index
        except Exception:                       # noqa: BLE001
            idx = None
        if idx is None or not (0 <= idx < len(rows)):
            return None, None
        return idx, rows[idx].get("key")

    def on_key(self, event):
        key = event.key
        if key in self._NAV or key == "enter":
            return                              # ListView 가 든다(Enter 는 Selected 로 온다)
        keys = self.spec.get("keys") or {}
        if key == "escape":
            event.stop()
            idx, rkey = self._row()
            self._send("close", idx or 0, rkey)
            self.dismiss()
            return
        do = keys.get(key) or (keys.get(event.character) if event.character else None)
        if do:
            event.stop()
            idx, rkey = self._row()
            if idx is not None:
                if self.sid == "prompt-history" and do == "select_block":
                    self.pending_block_key = rkey
                self._send(do, idx, rkey)

    def on_list_view_selected(self, event):
        """Enter(또는 클릭) — 스펙이 `enter` 를 적었으면 그것을 묻는다."""
        do = (self.spec.get("keys") or {}).get("enter")
        if not do:
            return
        idx, rkey = self._row()
        if idx is not None:
            self._send(do, idx, rkey)
