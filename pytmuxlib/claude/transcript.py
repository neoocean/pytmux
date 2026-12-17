"""Claude Code 트랜스크립트(`~/.claude/projects/<proj>/*.jsonl`) 토큰 회계 — §10-D.

배경(docs/internal/TOKEN_UNDERCOUNT_TRANSCRIPT_SOLUTION.md): pytmux 의 토큰 누계는
busy 푸터 `↑/↓ N tokens` 스크랩(tokens.py)이라 본질적으로 **비캐시 input+output**
근사다. API usage 4항목 중 `cache_read`/`cache_creation`(에이전트 세션 토큰 볼륨의
대다수)을 통째로 빠뜨려 실제의 0.4% 수준(약 230~265배 과소)만 집계한다. 다른 도구
(ccusage·`/usage`)는 트랜스크립트 JSONL 의 4항목을 모두 합산한다.

이 모듈은 그 권위 출처를 읽는 순수 파서 + 증분 테일러 + 패널↔트랜스크립트 매핑을
제공한다(코어/스크랩 경로와 분리, 어디서나 부담 없이 호출). 부수효과(ps·lsof·/proc)
는 전부 주입 가능한 lister 인자로 분리해 헤드리스 단위테스트가 실 프로세스/파일 없이
검증할 수 있게 한다.

집계 단위: assistant 메시지의 `message.usage` 만 회계 대상. 중복 제거 키 =
(message.id, requestId)(ccusage 동일) — resume·스트리밍 재기록이 같은 메시지를 여러
파일/줄에 복사하므로 필수. 둘 다 없으면 이벤트 top-level `uuid` 로 폴백(중복 불가능한
유일 키). `iterations`(폴백/서버툴 분해)는 top-level usage 와 이중계산하지 않는다.
"""
from __future__ import annotations

import fnmatch
import glob
import json
import os


def projects_dir() -> str:
    """트랜스크립트 루트(`<config>/projects`). $CLAUDE_CONFIG_DIR 우선, 없으면 ~/.claude."""
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    return os.path.join(base, "projects")


def encode_project_name(abs_path: str) -> str:
    r"""**이미 절대경로인** 값을 Claude Code 프로젝트 디렉터리명으로 인코딩한다.

    `/`·`.` 뿐 아니라 **`\`·`:` 도 바꾼다**(검수 2026-07-27g). 폴더 *이름* 에 경로
    구분자나 드라이브 콜론이 남으면 그건 이름이 아니라 경로가 된다 —
    `os.path.join(root, "C:\\Users\\me")` 는 POSIX 에서 중첩 경로가 되고 NT 에서는
    **절대경로로 해석돼 root 를 통째로 무시한다**(`ntpath.join` 실측). 그러면 Windows
    에서 트랜스크립트 조회가 조용히 빈손이 되고, 증상은 "세션이 없다"와 구분되지 않는다.
    (`:` 는 Win32 파일명에 애초에 못 쓰는 문자다.)

    OS 무관 순수 함수라 다른 OS 의 경로 표기도 검증할 수 있다(네이티브 클라 적합성
    픽스처가 이걸 쓴다).
    """
    for ch in ("/", "\\", ":"):
        abs_path = abs_path.replace(ch, "-")
    return abs_path.replace(".", "-")


def encode_project_dir(path: str) -> str:
    """경로를 절대경로로 정규화한 뒤 프로젝트 디렉터리명으로 인코딩."""
    return encode_project_name(os.path.abspath(os.path.expanduser(path)))


def project_dir_for(cwd: str, root: str | None = None) -> str:
    """cwd 에 해당하는 트랜스크립트 디렉터리 절대경로."""
    return os.path.join(root or projects_dir(), encode_project_dir(cwd))


def _win_path_form(path: str, long_form: bool) -> str | None:
    """Windows 의 긴 경로(`GetLongPathNameW`) 또는 짧은 8.3 경로(`GetShortPathNameW`)."""
    try:
        import ctypes
        fn = (ctypes.windll.kernel32.GetLongPathNameW if long_form
              else ctypes.windll.kernel32.GetShortPathNameW)
        buf = ctypes.create_unicode_buffer(1024)
        n = fn(path, buf, 1024)
        return buf.value if 0 < n < 1024 else None
    except Exception:                        # noqa: BLE001 — 없는 OS · 실패는 «다른 이름 없음»
        return None


def cwd_variants(cwd: str) -> list:
    """같은 폴더의 **다른 이름**들(pytmux-708 실측 · 첫째가 원래 값).

    Claude 는 기록 폴더 이름을 **자기 프로세스 cwd 의 표기 그대로** 인코딩한다. 그런데
    같은 폴더가 이름을 여럿 가질 수 있다 — Windows 의 긴 경로 대 짧은 8.3 경로
    (`C:\\Users\\WOOJIN~1\\…` · 실측: 셸이 짧은 이름으로 `cd` 하자 Claude 는 그 이름으로
    폴더를 만들었고 pytmux 는 긴 이름으로 찾아 **빈손**이었다), POSIX 의 심링크
    (macOS `/tmp` → `/private/tmp`). 있는 경로일 때만 다른 이름을 더한다."""
    out = [cwd]
    if cwd and os.path.exists(cwd):
        extra = [os.path.realpath(cwd)]
        if os.name == "nt":
            extra += [_win_path_form(cwd, True), _win_path_form(cwd, False)]
        for v in extra:
            if v and v not in out:
                out.append(v)
    return out


# ---- 파서(순수) ----

def _i(u: dict, key: str) -> int:
    v = u.get(key)
    return int(v) if isinstance(v, (int, float)) else 0


def parse_line(obj: dict):
    """JSON 이벤트 1건(dict) → (xkey, rec) 또는 None.

    assistant + message.usage 만 대상. rec = {ts(ISO 문자열), session_uuid, model,
    input, output, cache_create, cache_read, is_sidechain}. xkey = dedup 키
    'msgid:reqid'(둘 다 있으면), 아니면 이벤트 uuid, 그것도 없으면 None(셀 수 없음)."""
    if not isinstance(obj, dict) or obj.get("type") != "assistant":
        return None
    msg = obj.get("message")
    if not isinstance(msg, dict):
        return None
    usage = msg.get("usage")
    if not isinstance(usage, dict):
        return None
    msg_id = msg.get("id")
    req_id = obj.get("requestId")
    if msg_id and req_id:
        xkey = f"{msg_id}:{req_id}"
    else:
        xkey = obj.get("uuid") or msg_id          # 폴백: 유일 이벤트 uuid
    if not xkey:
        return None
    rec = {
        "xkey": str(xkey),
        "ts": obj.get("timestamp"),
        "session_uuid": obj.get("sessionId"),
        "model": msg.get("model"),
        "input": _i(usage, "input_tokens"),
        "output": _i(usage, "output_tokens"),
        "cache_create": _i(usage, "cache_creation_input_tokens"),
        "cache_read": _i(usage, "cache_read_input_tokens"),
        "is_sidechain": 1 if obj.get("isSidechain") else 0,
    }
    return rec["xkey"], rec


def iter_records(lines):
    """라인 이터러블 → (xkey, rec) 제너레이터. 빈 줄·JSON 오류·비대상은 건너뛴다."""
    for line in lines:
        line = line.strip() if isinstance(line, str) else line
        if not line:
            continue
        try:
            obj = json.loads(line)
        except (ValueError, TypeError):
            continue
        out = parse_line(obj)
        if out is not None:
            yield out


def sum_records(recs) -> dict:
    """rec 들의 4항목 합 + 파생값. footer=in+out(스크랩 근사), full=4항목 합, ratio."""
    b = {"input": 0, "output": 0, "cache_create": 0, "cache_read": 0, "turns": 0}
    for r in recs:
        b["input"] += r.get("input", 0)
        b["output"] += r.get("output", 0)
        b["cache_create"] += r.get("cache_create", 0)
        b["cache_read"] += r.get("cache_read", 0)
        b["turns"] += 1
    b["footer"] = b["input"] + b["output"]
    b["full"] = b["footer"] + b["cache_create"] + b["cache_read"]
    b["ratio"] = (b["full"] / b["footer"]) if b["footer"] else 0.0
    return b


# ---- 증분 테일러 ----

def tail_file(path: str, offset: int = 0):
    """path 의 offset(바이트) 이후 append 분만 읽어 (recs, new_offset) 반환.

    파일이 offset 보다 짧으면(truncate/rotate) 0 부터 다시 읽는다. 마지막 줄이
    개행으로 끝나지 않으면(쓰기 중) 그 줄은 보류하고 offset 을 그 줄 시작까지만
    전진시킨다(다음 호출에서 완성된 줄을 다시 읽음). 실패 시 ([], offset)."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return [], offset
    if offset > size:                      # 회전/절단 → 처음부터
        offset = 0
    try:
        with open(path, "rb") as fh:
            fh.seek(offset)
            data = fh.read()
    except OSError:
        return [], offset
    if not data:
        return [], offset
    # 마지막 줄이 미완성(개행 없음)이면 보류 — 완성 분만 처리.
    nl = data.rfind(b"\n")
    if nl == -1:
        return [], offset                  # 완성된 줄 없음
    consumed = data[:nl + 1]
    text = consumed.decode("utf-8", "replace")
    recs = [rec for _k, rec in iter_records(text.splitlines())]
    return recs, offset + len(consumed)


# ---- 패널 → 트랜스크립트 매핑(부수효과 주입 가능) ----

def _default_ps_list():
    """`ps -axo pid=,ppid=,comm=` → [(pid, ppid, comm)]. POSIX 전용. 실패 시 []."""
    if os.name == "nt":
        return []
    import subprocess
    try:
        out = subprocess.run(["ps", "-axo", "pid=,ppid=,comm="],
                             capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return []
    rows = []
    for ln in out.stdout.splitlines():
        parts = ln.split(None, 2)
        if len(parts) >= 2:
            try:
                rows.append((int(parts[0]), int(parts[1]),
                             parts[2] if len(parts) > 2 else ""))
            except ValueError:
                pass
    return rows


def claude_descendant_pid(shell_pid: int, ps_list=None):
    """shell_pid 의 후손 중 comm 에 'claude' 가 든 프로세스 pid(없으면 None).

    ps_list: () -> [(pid,ppid,comm)] 주입(테스트). 기본은 실 `ps`. BFS 로 후손을
    훑어 가장 얕은 claude 를 고른다(셸 직속 자식이 claude 인 일반 경우 1-hop)."""
    rows = (ps_list or _default_ps_list)()
    children: dict[int, list] = {}
    comm: dict[int, str] = {}
    for pid, ppid, c in rows:
        children.setdefault(ppid, []).append(pid)
        comm[pid] = c
    seen = set()
    frontier = [shell_pid]
    while frontier:
        nxt = []
        for pid in frontier:
            for ch in children.get(pid, []):
                if ch in seen:
                    continue
                seen.add(ch)
                if "claude" in (comm.get(ch, "") or "").lower():
                    return ch
                nxt.append(ch)
        frontier = nxt
    return None


def under_projects_root(path: str, root: str | None = None) -> bool:
    """`path` 가 트랜스크립트 루트 **밑**인가(경계 검사).

    종전엔 `root in path` **부분문자열**이었다(검수 2026-07-30). 그러면
    `/tmp/x/Users/me/.claude/projects/a.jsonl` 처럼 루트를 **품기만 한** 경로도 통과한다
    — 트랜스크립트로 오인된 파일은 이제 토큰 숫자만 세는 데 쓰이지 않고 **원문 꼬리가
    클라(및 페더레이션 하류)로 실려 나간다**(`clienttail`, 07-28 신설). 즉 같은 느슨함의
    결과가 '회계 오염'에서 '파일 내용 노출'로 올라갔다. 경계를 접두로 못박는다.

    (전제: 패널 안에서 `claude` 이름을 가진 후손이 그 파일을 열어야 하므로 이미 사용자
    코드 실행이 필요하다 — 그래서 Low 다. 다만 한 줄로 닫히는 경계다.)"""
    if not path:
        return False
    root = os.path.normpath(root or projects_dir())
    p = os.path.normpath(path)
    return p.startswith(root + os.sep)


def _default_open_jsonl(pid: int):
    """pid 가 연 `.jsonl` 경로들(projects 하위). /proc 우선, 없으면 lsof. 실패 시 []."""
    root = projects_dir()
    found = []
    # Linux: /proc/<pid>/fd/* 심볼릭 링크.
    fd_dir = f"/proc/{pid}/fd"
    if os.path.isdir(fd_dir):
        try:
            for fd in os.listdir(fd_dir):
                try:
                    tgt = os.readlink(os.path.join(fd_dir, fd))
                except OSError:
                    continue
                if tgt.endswith(".jsonl") and under_projects_root(tgt, root):
                    found.append(tgt)
        except OSError:
            pass
        return found
    # macOS/BSD: lsof.
    import subprocess
    try:
        out = subprocess.run(["lsof", "-p", str(pid), "-Fn"],
                             capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return found
    for ln in out.stdout.splitlines():
        if (ln.startswith("n") and ln.endswith(".jsonl")
                and under_projects_root(ln[1:], root)):
            found.append(ln[1:])
    return found


def find_transcript(shell_pid, cwd, ps_list=None, open_jsonl=None,
                    list_dir=None):
    """패널의 트랜스크립트 경로를 best-effort 로 찾는다(없으면 None).

    1차(견고): shell_pid 후손의 claude 프로세스가 연 projects 하위 `.jsonl`.
    2차(폴백): cwd → 프로젝트 디렉터리의 최신 mtime `.jsonl`.
    부수효과(ps_list·open_jsonl·list_dir)는 주입 가능(테스트)."""
    if shell_pid and (os.name != "nt" or ps_list is not None):
        cpid = claude_descendant_pid(shell_pid, ps_list)
        if cpid:
            opener = open_jsonl or _default_open_jsonl
            paths = opener(cpid)
            if paths:
                # 여러 개면 최신 mtime(현재 활성 세션이 append 중인 것).
                return _newest(paths, list_dir)
    if cwd:
        # 같은 폴더의 다른 이름들(긴/짧은 경로 · 심링크)의 기록 폴더를 모두 보고 그중
        # 가장 최근 파일을 고른다(`cwd_variants` · pytmux-708).
        best, best_t = None, -2.0
        seen = set()
        for c in cwd_variants(cwd):
            d = project_dir_for(c)
            if d in seen:
                continue
            seen.add(d)
            p = newest_in_dir(d, list_dir)
            if p is not None:
                t = _mtime(p) if list_dir is None else 0.0
                if best is None or t > best_t:
                    best, best_t = p, t
        return best
    return None


def _mtime(path, stat_fn=None):
    try:
        return (stat_fn or os.path.getmtime)(path)
    except OSError:
        return -1.0


def _newest(paths, stat_fn=None):
    paths = [p for p in paths if p]
    if not paths:
        return None
    return max(paths, key=lambda p: _mtime(p, stat_fn))


def newest_in_dir(d: str, list_dir=None, stat_fn=None):
    """디렉터리 d 의 `.jsonl` 중 최신 mtime(없으면 None). list_dir 주입 가능(테스트)."""
    if list_dir is not None:
        paths = list_dir(d)
    else:
        try:
            paths = glob.glob(os.path.join(d, "*.jsonl"))
        except OSError:
            return None
    return _newest(paths, stat_fn)


# ---- 활동 기반 /usage 프로브 지원(패널 밖 Claude) ----
# 살아있는 pytmux Claude 패널이 없어도 '방금 Claude 를 썼나'(활동)와 '어느 신뢰된
# 폴더에서'(cwd)를 트랜스크립트만으로 알아내, 별도 터미널에서 Claude 를 쓸 때도 그림자
# /usage 프로브가 시각별 한도%(5h/주간)를 기록하게 한다(패널 구동 프로브의 폴백).

def newest_transcript(root=None, list_dir=None, stat_fn=None):
    """projects 루트 전체(`*/*.jsonl`)에서 최신 mtime 트랜스크립트 경로(없으면 None).
    newest_in_dir 의 전-프로젝트판. list_dir(root→[paths])·stat_fn 주입 가능(테스트)."""
    root = root or projects_dir()
    if list_dir is not None:
        return _newest(list_dir(root), stat_fn)

    # glob("*/*.jsonl")처럼 점으로 시작하는 이름은 빼고 링크는 따라간다.
    # Windows에서는 열거한 항목에 이미 수정 시각이 들어 있다.
    best, best_t = None, None
    try:
        with os.scandir(root) as projects:
            for project in projects:
                if project.name.startswith("."):
                    continue
                try:
                    if not project.is_dir():
                        continue
                    with os.scandir(project.path) as entries:
                        for entry in entries:
                            if entry.name.startswith(".") or not fnmatch.fnmatch(entry.name, "*.jsonl"):
                                continue
                            try:
                                mt = stat_fn(entry.path) if stat_fn else entry.stat().st_mtime
                            except OSError:
                                mt = -1.0
                            if best is None or mt > best_t:
                                best, best_t = entry.path, mt
                except OSError:
                    continue
    except OSError:
        pass
    return best


def read_cwd(path, open_fn=None):
    """트랜스크립트 파일에 기록된 작업 디렉터리(top-level `cwd`)를 읽는다(없으면 None).
    Claude Code 는 각 이벤트에 `cwd` 를 실으므로, 살아있는 패널 없이도 **Claude 가 실제로
    돈 신뢰 폴더**(트러스트 대화상자 없음)를 얻어 그림자 /usage 프로브의 cwd 로 쓸 수
    있다. 첫 발견값(=런치 디렉터리=트러스트 폴더)만 읽고 즉시 반환해 큰 파일도 저렴하다.
    open_fn(path→파일객체) 주입 가능(테스트)."""
    opener = open_fn or (lambda p: open(p, "r", encoding="utf-8", errors="replace"))
    try:
        with opener(path) as fh:
            for line in fh:
                if '"cwd"' not in line:
                    continue
                try:
                    obj = json.loads(line)
                except (ValueError, TypeError):
                    continue
                c = obj.get("cwd") if isinstance(obj, dict) else None
                if isinstance(c, str) and c:
                    return c
    except OSError:
        return None
    return None


def recent_activity_cwd(window_sec, now, root=None, list_dir=None,
                        stat_fn=None, open_fn=None):
    """최근 window_sec 초 안에 갱신된 트랜스크립트가 있으면 그 cwd 를 반환(없으면 None).
    '패널 밖 Claude 활동 + 신뢰 cwd' 를 한 번에 주는 프로브 게이트. cwd 를 못 읽으면
    프로브해도 트러스트 화면에 막히므로 None(무의미한 숨은세션 spawn 방지). now 는
    호출부가 주입(테스트 결정성)."""
    path = newest_transcript(root, list_dir, stat_fn)
    if not path:
        return None
    mt = _mtime(path, stat_fn)
    if mt < 0 or (now - mt) > window_sec:
        return None
    return read_cwd(path, open_fn)
