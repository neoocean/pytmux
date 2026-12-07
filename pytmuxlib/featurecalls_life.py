"""서버 수명·패널·옵션 자리에서 코어가 기능을 **직접** 부르는 차례표 (pytmux-808 S09).

종전에는 이 자리마다 `Registry` 훅(`self.plugins.server_init(...)`·`plugins.get().pane_init(...)` …)
이 실린 기능을 전부 훑어 `getattr` 으로 찾아 불렀다. 기능이 늘 실린 뒤로 그 간접은 비용만
남았다 — 무엇이 불리는지 읽으려면 훅 이름으로 기능 열넷을 뒤져야 했다. 여기서는 그 목록을
**적어 둔다**.

# 차례

함수마다 부르는 차례는 종전 레지스트리 순회 차례 = `plugins.PLUGIN_MODULES` 차례 그대로다
(blocks → calendar → claude → exitbang → namesync → prompthistory → resume → usageview → clock →
ime → mdir → ncd → p4changes → rec). 그 차례에 기대는 것이 있다:

- `server_opts_serialize`·`pane_serialize` 는 dict 를 **차례대로 덮어** 합친다(뒤가 이긴다).
- `pane_osc` 는 blocks 를 먼저, claude 를 다음에 부른다(둘 다 부른다 — 첫 처리자 채택이 아니다).
- `upstream_caps` 는 합집합을 정렬해 내므로 차례가 값을 안 바꾼다.

차례를 재는 시험: `tests/test_featurecalls_life.py`.

# 저장 형식 (R4)

`opts.json` 의 `plugin_opts` 와 패널 스냅샷의 `plugin_state` 는 **키 이름도 안쪽 모양도** 종전
그대로다 — 이 모듈은 부르는 길만 바꾼다.

# 무게

⛔ textual·rich 를 모듈 머리에서 import 하지 않는다 — 서버 프로세스와 `model.py` 가 읽는다.
기능 모듈은 **함수 안에서** 지연 import 한다(`ime` 는 `clientutil` → rich 를 끌고 온다; 종전에도
레지스트리가 `Server.__init__` 에서야 기능을 읽었으므로 import 시점이 같다).
"""
from __future__ import annotations


def _log(server, where):
    log = getattr(server, "_log_error", None)
    if callable(log):
        log(where)


# ---- 서버 수명 ----

def server_opts_init(server, opts):
    """`Server.__init__` 에서 opts.json 로드 직후 1회 — 기능마다 자기 설정을 server 속성으로 깐다."""
    from . import blocks, claude, ime, rec
    from .claude import namesync, prompthistory
    blocks.PLUGIN.server_opts_init(server, opts)
    claude.PLUGIN.server_opts_init(server, opts)
    namesync.PLUGIN.server_opts_init(server, opts)
    prompthistory.PLUGIN.server_opts_init(server, opts)
    ime.PLUGIN.server_opts_init(server, opts)
    rec.PLUGIN.server_opts_init(server, opts)


def server_opts_serialize(server) -> dict:
    """`_save_opts` 가 `plugin_opts` 밑에 담을 dict. 차례대로 덮어 합친다(키는 종전 그대로)."""
    from . import blocks, claude, ime, rec
    from .claude import namesync, prompthistory
    out = {}
    out.update(blocks.PLUGIN.server_opts_serialize(server) or {})
    out.update(claude.PLUGIN.server_opts_serialize(server) or {})
    out.update(namesync.PLUGIN.server_opts_serialize(server) or {})
    out.update(prompthistory.PLUGIN.server_opts_serialize(server) or {})
    out.update(ime.PLUGIN.server_opts_serialize(server) or {})
    out.update(rec.PLUGIN.server_opts_serialize(server) or {})
    return out


def server_init(server):
    """`Server.__init__` 마지막 1회 — 토큰 DB·statusline 다리(claude) · 캡처 상태(rec)."""
    from . import claude, rec
    claude.PLUGIN.server_init(server)
    rec.PLUGIN.server_init(server)


def server_shutdown(server):
    """서버 종료·재시작(re-exec) 경계 — REC 캡처 파일 닫기."""
    from . import rec
    rec.PLUGIN.server_shutdown(server)


async def server_background(server):
    """서버 수명 동안 도는 장기 작업(claude: 토큰 동기화 워커·statusline 루프·사용량 API 루프).

    종전 레지스트리처럼 `gather(return_exceptions=True)` 로 감싼다 — 기능 하나가 죽어도
    서버는 산다. 취소(CancelledError)는 그대로 전파된다. gather 가 코루틴을 새 태스크에
    싣는 것도 종전과 같다(워커 첫 걸음의 시점이 바뀌지 않게)."""
    import asyncio
    from . import claude
    await asyncio.gather(claude.PLUGIN.server_background(server),
                         return_exceptions=True)


async def server_usage_refresh(server):
    """그림자 /usage 자동 갱신 1회(claude)."""
    from . import claude
    await claude.PLUGIN.server_usage_refresh(server)


# ---- 패널 ----

def pane_init(pane):
    """Pane 생성 시 — 기능별 패널 필드를 깐다."""
    from . import claude
    from .claude import exitbang, prompthistory
    claude.PLUGIN.pane_init(pane)
    exitbang.PLUGIN.pane_init(pane)
    prompthistory.PLUGIN.pane_init(pane)


def pane_reset(pane):
    """respawn(새 셸) 시 — 기능별 패널 필드 리셋."""
    from . import claude
    from .claude import exitbang, namesync, prompthistory
    claude.PLUGIN.pane_reset(pane)
    exitbang.PLUGIN.pane_reset(pane)
    namesync.PLUGIN.pane_reset(pane)
    prompthistory.PLUGIN.pane_reset(pane)


def pane_closing(server, pane):
    """패널이 트리에서 빠지기 직전 — 확정 토큰 이관·재시도 타이머 거두기(claude)."""
    from . import claude
    claude.PLUGIN.pane_closing(server, pane)


def pane_serialize(pane) -> dict:
    """재시작 직렬화의 `plugin_state` — 평평한 dict 하나. 합치는 차례 claude → namesync →
    prompthistory(뒤가 이긴다) 는 종전 그대로다."""
    from . import claude
    from .claude import namesync, prompthistory
    out = {}
    out.update(claude.PLUGIN.pane_serialize(pane) or {})
    out.update(namesync.PLUGIN.pane_serialize(pane) or {})
    out.update(prompthistory.PLUGIN.pane_serialize(pane) or {})
    return out


def pane_restore(pane, data):
    """재시작 복원 — 같은 평평한 dict 를 기능마다 흡수한다."""
    from . import claude
    from .claude import namesync, prompthistory
    claude.PLUGIN.pane_restore(pane, data)
    namesync.PLUGIN.pane_restore(pane, data)
    prompthistory.PLUGIN.pane_restore(pane, data)


def pane_env(server, env, pane_key=None):
    """패널 셸 env 에 기능이 PATH·env 를 보탠다(claude statusline 심 · pytmux-527 §D1).

    ⛔ 기능의 실패가 **패널 spawn 을 막으면 안 된다** — 예외는 삼키되 서버 로그(`pane_env`)에
    남긴다(시험의 서버 예외 가드가 센다). 기능마다 따로 감싼다."""
    from . import claude
    try:
        claude.PLUGIN.pane_env(server, env, pane_key)
    except Exception:
        _log(server, "pane_env")


def shell_launch(server, argv, env):
    """대화형 셸 기동을 바꾼다(셸 통합 자동 주입 · pytmux-791). env 는 제자리에서 고치고 argv
    를 돌려준다. ⛔ 실패는 삼키고(로그 `shell_launch`) 원래 argv 로 간다."""
    from . import blocks
    try:
        argv = blocks.PLUGIN.shell_launch(server, argv, env) or argv
    except Exception:
        _log(server, "shell_launch")
    return argv


def pane_osc(pane, code, param):
    """패널이 받은 타이틀 밖 OSC 의 관찰자(`Pane.osc_handler` 로 꽂힌다).

    blocks(133·7·633 → 블록 경계·cwd) 다음 claude(777 cc-title 표식). 둘 다 부른다."""
    from . import blocks, claude
    blocks.PLUGIN.pane_osc(pane, code, param)
    claude.PLUGIN.pane_osc(pane, code, param)


def pane_cwd(pane):
    """셸이 OSC 7 로 알려 준 작업 디렉터리(프로브 0). 모르면 None(빈 값도 None)."""
    from . import blocks
    return blocks.PLUGIN.pane_cwd(pane) or None


def upstream_caps():
    """이 서버가 업스트림(페더레이션)에 붙을 때 링크 hello 에 실을 능력 — 정렬된 목록."""
    from . import blocks, claude
    return sorted(set(blocks.PLUGIN.upstream_caps) | set(claude.PLUGIN.upstream_caps))
