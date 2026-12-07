"""연결별 블록 접기의 screen 와이어를 검증한다."""
import asyncio
from contextlib import AsyncExitStack, asynccontextmanager

from harness import patched, server_only, teardown
from pytmuxlib import featurecalls_io, ipc
from pytmuxlib.protocol import PROTO_VERSION, read_msg, write_msg
from test_remote import _attach_client, _read_until


def _row_text(row):
    return "".join(text for text, _ in row).rstrip()


async def _screen(reader, pane, ready=lambda msg: True):
    async with asyncio.timeout(4):
        while (msg := await read_msg(reader)) is not None:
            if (msg.get("pane") == pane.id
                    and msg.get("t") in ("screen", "screen-delta") and ready(msg)):
                return msg
    raise AssertionError("screen 을 받기 전에 연결이 닫혔다")


@asynccontextmanager
async def _fold_pane(peers=1, history=4):
    srv, task, sock = await server_only()
    srv._on_pane_data = lambda pane, data: None
    writers = []
    real_blocks = featurecalls_io.pane_blocks
    try:
        clients = []
        for _ in range(peers):
            reader, writer = await ipc.open_connection(sock)
            writers.append(writer)
            await write_msg(writer, {"t": "hello", "proto": PROTO_VERSION,
                                     "cols": 80, "rows": 24, "token": srv.auth_token})
            async with asyncio.timeout(4):
                while (msg := await read_msg(reader))["t"] != "screen":
                    pass
            clients.append((reader, writer))

        pane = srv.clients[0].session.active_window.active_pane
        # 블록 출처만 갈아끼운다(`featurecalls_io.pane_blocks` · pytmux-809 S10 — 서버가 부르는
        # 자리). 화면 행은 실제 버퍼와 스크롤백에서 읽는다. finally 가 되돌린다.
        blocks = []
        featurecalls_io.pane_blocks = lambda p: blocks if p is pane else None
        pane.screen.history_skip = 0
        pane.feed(b"\x1bc" + b"\r\n".join(
            f"fold-row-{i}".encode() for i in range(pane.rows + history)))
        live = len(pane.screen.history.top)
        assert live == history, (live, pane.rows, pane.screen.lines)
        for reader, _ in clients:
            await _screen(reader, pane, lambda m: m.get("top") == live)
        yield pane, clients, blocks, live
    finally:
        featurecalls_io.pane_blocks = real_blocks
        for writer in writers:
            writer.close()
        await teardown(srv, task, sock)


async def _fold(writer, pane, op, **fields):
    await write_msg(writer, {"t": "cmd", "action": "fold", "pane": pane.id,
                             "op": op, **fields})


async def test_fold_wire_is_connection_local():
    async with _fold_pane(peers=2) as (pane, clients, blocks, live):
        (reader, writer), (other, other_writer) = clients
        start, end = live - 2, live + 3
        blocks.append({"start": start, "end": end, "cmd": "echo hello"})
        # flush 를 잠깐 미뤄 접힘 응답 직전의 출력이 다른 연결에도 가는지 본다.
        with patched(pane, sync_holding=lambda now: True):
            pane.feed(b"!")
            await _fold(writer, pane, "set", start=start, folded=True)
            folded = await _screen(reader, pane, lambda m: "view" in m)
        other_update = await _screen(other, pane)
        assert "view" not in other_update
        rows = (other_update["rows"] if other_update["t"] == "screen"
                else [row for _, row in other_update["rows"]])
        assert any(_row_text(row).endswith("!") for row in rows)
        mapping = folded["view"]["map"]
        assert folded["t"] == "screen"
        assert folded["view"]["folded"] == [start]
        assert mapping[0] == [0, 0], mapping
        assert _row_text(folded["rows"][0]) == "fold-row-0"
        assert folded["rows"][mapping.index([start, end - 1])] == [
            ["echo hello «… 4줄 접힘»", {"f": "#808080"}]]
        assert folded["cursor"] == [pane.screen.cursor.x, len(mapping) - 1]

        await write_msg(other_writer, {"t": "cmd", "action": "request_redraw"})
        plain = await _screen(other, pane, lambda m: m["t"] == "screen"
                              and m.get("top") == live and "view" not in m)
        assert _row_text(plain["rows"][0]) == "fold-row-4"

        await _fold(writer, pane, "clear")
        cleared = await _screen(reader, pane, lambda m: "view" not in m)
        assert cleared["t"] == "screen" and cleared["rows"] == plain["rows"]


async def test_fold_wire_alt_fallback_and_unset():
    async with _fold_pane() as (pane, clients, blocks, live):
        reader, writer = clients[0]
        start = live + 1
        blocks.append({"start": start, "end": start + 1, "cmd": "single"})
        await _fold(writer, pane, "set", start=start, folded=True)
        folded = await _screen(reader, pane, lambda m: "view" in m)
        summary = folded["view"]["map"].index([start, start])
        assert _row_text(folded["rows"][summary]) == "single «… 0줄 접힘»"

        pane.feed(b"\x1b[?1049hALT")
        alt = await _screen(reader, pane, lambda m: m.get("alt") is True)
        assert alt["t"] == "screen" and "view" not in alt
        assert _row_text(alt["rows"][0]) == "ALT"

        pane.feed(b"\x1b[?1049l")
        resumed = await _screen(reader, pane, lambda m: "view" in m)
        assert resumed["view"] == folded["view"]
        await _fold(writer, pane, "set", start=start, folded=False)
        unfolded = await _screen(reader, pane, lambda m: "view" not in m)
        assert unfolded["t"] == "screen"
        assert _row_text(unfolded["rows"][summary]) == f"fold-row-{start}"


async def test_fold_wire_invalidates_missing_block_and_hides_covered_cursor():
    async with _fold_pane() as (pane, clients, blocks, live):
        reader, writer = clients[0]
        end = live + pane.rows
        block = {"start": end - 3, "end": end, "cmd": "tail"}
        blocks.append(block)
        await _fold(writer, pane, "set", start=block["start"], folded=True)
        folded = await _screen(reader, pane, lambda m: "view" in m)
        assert folded["view"]["map"][-1] == [end - 3, end - 1], folded["view"]
        assert folded["cursor"] is None

        pane.feed(b"!")
        update = await _screen(reader, pane)
        assert update["t"] == "screen" and update["view"] == folded["view"]

        blocks.clear()
        pane.feed(b"?")
        invalidated = await _screen(reader, pane)
        assert invalidated["t"] == "screen" and "view" not in invalidated
        assert _row_text(invalidated["rows"][-1]).endswith("!?")

        blocks.append(block)
        pane.feed(b".")
        refreshed = await _screen(reader, pane)
        assert "view" not in refreshed


async def test_fold_wire_scroll_uses_display_rows_and_keeps_peer_live():
    async with _fold_pane(peers=2, history=16) as (pane, clients, blocks, live):
        (reader, writer), (other, other_writer) = clients
        start = live + 2
        blocks.append({"start": start, "end": start + 3, "cmd": "first"})
        await _fold(writer, pane, "set", start=start, folded=True)
        folded = await _screen(reader, pane, lambda m: "view" in m)

        await write_msg(writer, {"t": "scroll", "pane": pane.id, "delta": 3})
        scrolled = await _screen(reader, pane, lambda m: m.get("scr") == 3)
        assert scrolled["t"] == "screen" and scrolled["cursor"] is None
        assert scrolled["top"] == live - 5
        assert scrolled["view"]["map"][3:] == folded["view"]["map"][:-3]
        assert pane.scroll == 0
        plain = await _screen(other, pane)
        assert plain["top"] == live and "scr" not in plain and "view" not in plain

        await write_msg(writer, {"t": "scroll", "pane": pane.id, "top": True})
        top = await _screen(reader, pane, lambda m: m.get("top") == 0)
        assert top["scr"] == live - 2 and top["view"]["map"][0] == [0, 0]
        await write_msg(writer, {"t": "scroll", "pane": pane.id, "bottom": True})
        resumed = await _screen(reader, pane, lambda m: "scr" not in m)
        assert resumed["view"] == folded["view"] and resumed["cursor"] == folded["cursor"]

        await write_msg(other_writer, {"t": "scroll", "pane": pane.id, "top": True})
        await _screen(other, pane, lambda m: m.get("scr") == live)
        still_live = await _screen(reader, pane)
        assert "scr" not in still_live and still_live["view"] == folded["view"]
        assert still_live["rows"] == folded["rows"] and still_live["cursor"] == folded["cursor"]

        await _fold(other_writer, pane, "set", start=start, folded=True)
        anchored = await _screen(other, pane, lambda m: "view" in m)
        assert anchored["top"] == 0 and anchored["scr"] == live - 2
        await _fold(other_writer, pane, "clear")
        cleared = await _screen(other, pane, lambda m: m["t"] == "screen" and "view" not in m)
        assert cleared["top"] == 0 and cleared["scr"] == pane.scroll == live


async def test_fold_wire_toggle_anchors_and_input_and_paste_reset_all_peers():
    async with _fold_pane(peers=2, history=16) as (pane, clients, blocks, live):
        (reader, writer), (other, other_writer) = clients
        first, second = live + 2, live + 7
        blocks.extend({"start": start, "end": start + 3, "cmd": "block"}
                      for start in (first, second))
        for r, w in clients:
            await _fold(w, pane, "set", start=first, folded=True)
            await _screen(r, pane, lambda m: "view" in m)
            await write_msg(w, {"t": "scroll", "pane": pane.id, "delta": 3})
            await _screen(r, pane, lambda m: m.get("scr") == 3)

        await _fold(writer, pane, "set", start=second, folded=True)
        added = await _screen(reader, pane, lambda m: m.get("scr") == 1)
        assert added["view"]["map"][0] == [live - 5, live - 5]
        assert added["view"]["folded"] == [first, second]
        await _fold(writer, pane, "set", start=second, folded=False)
        removed = await _screen(reader, pane, lambda m: m.get("scr") == 3)
        assert removed["view"]["map"][0] == added["view"]["map"][0]
        assert removed["view"]["folded"] == [first]

        await write_msg(writer, {"t": "input", "pane": pane.id, "data": "eA=="})
        for r, _ in clients:
            resumed = await _screen(r, pane, lambda m: "scr" not in m)
            assert resumed["top"] == live - 2 and resumed["cursor"] is not None

        await write_msg(other_writer, {"t": "scroll", "pane": pane.id, "delta": 3})
        await _screen(other, pane, lambda m: m.get("scr") == 3)
        await write_msg(writer, {"t": "cmd", "action": "paste", "text": "x"})
        pasted = await _screen(other, pane, lambda m: "scr" not in m)
        assert pasted["top"] == live - 2 and pasted["cursor"] is not None

        await write_msg(other_writer, {"t": "scroll", "pane": pane.id, "delta": 3})
        await _screen(other, pane, lambda m: m.get("scr") == 3)
        await write_msg(writer, {"t": "cmd", "action": "set_buffer", "text": "x"})
        await write_msg(writer, {"t": "cmd", "action": "paste_buffer"})
        pasted = await _screen(other, pane, lambda m: "scr" not in m)
        assert pasted["top"] == live - 2 and pasted["cursor"] is not None


async def test_fold_wire_search_and_goto_unfold_only_hit_blocks_for_requester():
    async with _fold_pane(peers=2, history=16) as (pane, clients, blocks, live):
        (reader, writer), (other, other_writer) = clients
        first, second = live - 9, live + 5
        blocks.extend({"start": start, "end": start + 3, "cmd": "block"}
                      for start in (first, second))
        for r, w in clients:
            for start in (first, second):
                await _fold(w, pane, "set", start=start, folded=True)
                await _screen(r, pane, lambda m: start in m.get("view", {}).get("folded", ()))

        hit = first + 1
        await write_msg(writer, {"t": "cmd", "action": "search", "query": f"fold-row-{hit}",
                                 "y0": hit, "y1": hit})
        result = await _screen(reader, pane,
                               lambda m: m.get("view", {}).get("folded") == [second])
        y = result["view"]["map"].index([hit, hit])
        assert _row_text(result["rows"][y]) == f"fold-row-{hit}"
        assert any(style.get("rv") == 1 for _, style in result["rows"][y])

        await write_msg(other_writer, {"t": "cmd", "action": "request_redraw"})
        peer = await _screen(other, pane, lambda m: "view" in m)
        assert peer["view"]["folded"] == [first, second]

        hit = second + 1
        await write_msg(writer, {"t": "cmd", "action": "search_goto", "win": 0,
                                 "pane": pane.id, "line": hit, "query": f"fold-row-{hit}"})
        result = await _screen(reader, pane, lambda m: m["t"] == "screen" and "view" not in m)
        assert _row_text(result["rows"][hit - result["top"]]) == f"fold-row-{hit}"


async def test_fold_wire_relays_remote_pane_set_and_clear():
    async with AsyncExitStack() as stack:
        upstream, task, upstream_sock = await server_only()
        stack.push_async_callback(teardown, upstream, task, upstream_sock)
        local, task, sock = await server_only()
        stack.push_async_callback(teardown, local, task, sock)
        upstream._on_pane_data = lambda pane, data: None
        pane = upstream.ensure_default_session(80, 24).active_window.active_pane
        start, end = 1, 4
        # 두 서버가 한 프로세스라 블록 출처(`featurecalls_io.pane_blocks`)도 하나다 — 상류의
        # 그 패널만 블록을 내고 나머지는 None(종전 레지스트리 치환과 같은 결과).
        stack.enter_context(patched(featurecalls_io, pane_blocks=lambda p: (
            [{"start": start, "end": end, "cmd": "remote prompt"}] if p is pane else None)))
        pane.feed(b"\x1bc" + b"\r\n".join(f"remote-row-{i}".encode() for i in range(6)))

        reader, writer = await _attach_client(sock, caps=["blocks"])
        stack.callback(writer.close)
        await write_msg(writer, {"t": "cmd", "action": "remote_attach",
                                 "endpoint": upstream_sock})
        merged = await _read_until(reader, lambda m: m["t"] == "status"
                                   and any(w.get("remote") for w in m["windows"]),
                                   what="merged remote tab")
        remote_index = next(w["index"] for w in merged["windows"] if w.get("remote"))
        await write_msg(writer, {"t": "cmd", "action": "select_window", "index": remote_index})
        plain = await _screen(reader, pane, lambda m: m["t"] == "screen")
        assert "view" not in plain
        assert _row_text(plain["rows"][start]) == "remote-row-1"

        await _fold(writer, pane, "set", start=start, folded=True)
        folded = await _screen(reader, pane, lambda m: "view" in m)
        assert upstream.clients[0].fold[pane.id] == [(start, end - 1)]
        assert not local.clients[0].fold
        assert folded["t"] == "screen"
        assert folded["view"]["folded"] == [start]
        summary = folded["view"]["map"].index([start, end - 1])
        assert _row_text(folded["rows"][summary]) == "remote prompt «… 2줄 접힘»"

        await _fold(writer, pane, "clear")
        cleared = await _screen(reader, pane, lambda m: m["t"] == "screen" and "view" not in m)
        assert not upstream.clients[0].fold
        assert cleared["rows"] == plain["rows"]
