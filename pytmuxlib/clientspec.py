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
"""
from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Label, ListItem, ListView


def row_line(row) -> str:
    """줄 하나의 글 — `cols` 를 앞에, `label` 을 뒤에(턴 판: `#번호 시각 · 프롬프트 · 답 N자`).

    칸이 셋 이상이면 마지막 칸은 뒤에 붙인다 — 앞 두 칸(번호·시각)은 짧은 열쇠이고 마지막은
    덧말이다. 칸이 없으면 label 만."""
    cols = [str(c) for c in (row.get("cols") or []) if str(c)]
    label = str(row.get("label") or "")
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
            yield Label(str(self.spec.get("title") or ""), id="pltitle", markup=False)
            # 판 위 한 줄(`head` — 턴 판은 세션 파일 · 짝 확신도 · pytmux-707).
            yield Label(str(self.spec.get("head") or ""), id="plhead", markup=False)
            yield ListView(id="pllist")
            yield Label("", id="plnote", markup=False)
            yield Label(str(self.spec.get("hint") or ""), id="plhint", markup=False)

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
        self.query_one("#pltitle", Label).update(str(spec.get("title") or ""))
        head = self.query_one("#plhead", Label)
        head.update(str(spec.get("head") or ""))
        head.display = bool(spec.get("head"))
        self.query_one("#plhint", Label).update(str(spec.get("hint") or ""))
        self.query_one("#plnote", Label).update(str(spec.get("note") or ""))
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
