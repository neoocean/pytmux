"""정본 파이썬 클라 코드로 Rust 서버에 붙어 본다 — `ipc_server.rs` 가 띄운다.

    python canon_client.py <저장소 뿌리> <격리 홈> <엔드포인트>

정본의 `ipc`·`protocol` 을 그대로 쓴다. 먼저 상태 디렉터리가 격리 홈 안인지 보고, 아니면 아무 데도
붙지 않는다. 결과는 JSON 한 줄이다.
"""

import asyncio
import json
import os
import sys

root, home = sys.argv[1], os.path.abspath(sys.argv[2])
sys.path.insert(0, root)

from pytmuxlib import ipc, protocol  # noqa: E402

state = os.path.abspath(ipc.default_state_dir())
if os.path.commonpath([state, home]) != home:
    sys.exit(f"격리되지 않았다: {state}")
# 서버가 선 그 엔드포인트로 붙는다. OS 기본값을 쓰면 Unix 에서는 소켓 파일을 찾는데, 시험의 서버는
# 어디서나 TCP 로 선다.
ENDPOINT = sys.argv[3]


async def ask(msg, *, replies=1, raw=None):
    reader, writer = await ipc.open_connection(ENDPOINT)
    try:
        if raw is None:
            await protocol.write_msg(writer, msg)
        else:
            writer.write(raw)
            await writer.drain()
        return [await asyncio.wait_for(protocol.read_msg(reader), 10) for _ in range(replies)]
    except ConnectionError:
        return [None]
    finally:
        writer.close()


async def main():
    token = ipc.read_token(ENDPOINT)
    hello = {"t": "hello", "cols": 100, "rows": 30, "token": token,
             "proto": protocol.PROTO_VERSION}
    big = {**hello, "pad": "x" * protocol.HANDSHAKE_MAX_FRAME}
    print(json.dumps({
        "state": state,
        "private": ipc.verify_private_dir(state),
        "token_len": len(token or ""),
        "pid": ipc.read_server_pid(ENDPOINT),
        "port": ipc._read_portfile(ipc.portfile_for(ENDPOINT)),
        "hello": await ask(hello, replies=2),
        "wrong_token": await ask({**hello, "token": "0" * 64}),
        "no_token": await ask({"t": "list"}),
        "wrong_proto": await ask({**hello, "proto": protocol.PROTO_VERSION + 1}),
        "too_big": await ask(None, raw=protocol.frame_msg(big)),
        "not_dict": await ask([1, 2]),
        "list": await ask({"t": "list", "token": token, "proto": protocol.PROTO_VERSION}),
    }))


asyncio.run(main())
