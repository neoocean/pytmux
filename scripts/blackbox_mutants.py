#!/usr/bin/env python3
"""블랙박스 시험의 뮤테이션 반증 — **서버 사본**에 한 줄을 고쳐 그 시험이 우는지 본다(pytmux-780).

블랙박스 시험은 서버를 별 프로세스로 띄우므로 `harness.patched` 같은 프로세스 안 치환으로 서버
동작을 끌 수 없다. 대신 하니스가 **서버 실행 명령을 인자로 받는다**(`tests/blackbox_cmd.py` ·
환경변수 `PYTMUX_BLACKBOX_SERVER`). 이 스크립트는

  ① 저장소의 `pytmux.py` + `pytmuxlib/`(토큰 DB·캐시 제외)를 스크래치에 복사하고
  ② (대조) 고치지 않은 사본으로 그 시험을 돌려 **통과**를 확인한 뒤        ← 사본이 멀쩡하다는 증거
  ③ 사본의 한 줄을 고쳐 같은 시험을 돌려 **실패**를 확인한다             ← 시험이 그 동작을 잰다는 증거

표 `MUTANTS` 의 줄마다 그렇게 한다. 시험 쪽(`tests/`)과 와이어 층은 저장소 원본 그대로다 —
바뀌는 것은 서버 프로세스뿐이다.

    python scripts/blackbox_mutants.py              # 이 OS 에 맞는 뮤턴트 전부
    python scripts/blackbox_mutants.py --list
    python scripts/blackbox_mutants.py --only endpoint-no-evict --keep
    python scripts/blackbox_mutants.py --no-control # 대조(②)를 건너뛴다(빠르지만 증거가 약하다)

종료코드: 0 = 전부 «대조 통과 + 뮤턴트 실패» · 1 = 살아남은 뮤턴트(시험이 공허)나 대조 실패 ·
2 = 낡은 뮤턴트(고칠 줄을 정확히 한 번 못 찾음 — 서버 코드가 움직였다. 표를 고칠 것).

⛔ 사본 서버도 블랙박스 하니스로만 띄운다 — 격리(`PYTMUX_HOME` + `default_state_dir` 사전검사)와
pid 로만 하는 정리는 하니스가 맡는다. 이 스크립트는 프로세스를 하나도 직접 죽이지 않는다.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUN_PY = os.path.join(ROOT, "tests", "run.py")
IS_WINDOWS = os.name == "nt"

#: (id, 시험 `모듈.함수`, 고칠 파일(pytmuxlib 기준), 원문, 바꿀 글, OS(None=전부 · "nt" · "posix"), 무엇을 끄나)
MUTANTS = [
    ("restart-host-reattach", "test_blackbox_restart.test_restart_keeps_the_same_shell_and_screen",
     "serverpersist.py", 'hpid = ps.get("host_pane_id")', "hpid = None", "nt",
     "후속 서버가 pty-host 의 살아 있는 패널에 다시 붙지 않는다(새 셸)"),
    ("restart-execv-no-fd", "test_blackbox_restart.test_restart_keeps_the_same_shell_and_screen",
     "serverpersist.py", 'mfd, cpid = ps.get("master_fd"), ps.get("child_pid")',
     'mfd, cpid = -1, ps.get("child_pid")', "posix",
     "execv 재시작이 상속한 master fd 를 버린다(새 셸)"),
    ("endpoint-publish-pid", "test_blackbox_endpoint.test_a_running_server_publishes_its_pid_and_token",
     "serverio.py", "            self._publish_server_pid()\n", "            pass\n", None,
     "listen 뒤 pid 게시를 안 한다"),
    ("endpoint-no-evict", "test_blackbox_endpoint.test_a_second_owner_evicts_the_first",
     "serverio.py", "self._evicted_owner = self._evict_previous_owner()",
     'self._evicted_owner = "none"', None,
     "새 주인이 앞 주인을 거두지 않는다"),
    ("endpoint-no-heal", "test_blackbox_endpoint.test_deleted_token_is_republished_with_the_same_value",
     "serverio.py", 'self._heal_endpoint_soon("auth_failed")', "pass", None,
     "인증 실패가 게시 파일 자가 점검을 부르지 않는다"),
    ("fed-detach-noop", "test_blackbox_federation.test_attach_merges_remote_tabs_and_detach_removes_them",
     "serverio.py", 'self.remote_detach(msg.get("host"))', "pass", None,
     "remote_detach 가 링크를 끊지 않는다"),
    ("fed-no-reconnect", "test_blackbox_federation.test_an_upstream_crash_is_followed_by_automatic_reconnect",
     "serverremote.py", "_RECONNECT_DELAYS = (1, 2, 4, 8, 16, 30, 30, 30)", "_RECONNECT_DELAYS = ()", None,
     "끊긴 링크를 다시 붙이려 하지 않는다"),
    ("cmd-handled-to-full", "test_blackbox_cmd_table.test_handled_queries_reply_with_their_own_frame_and_no_resync",
     "servercmd.py", '@_cmd("request_tree", HANDLED)', '@_cmd("request_tree", FULL)', None,
     "HANDLED 질의에 full 재동기가 붙는다"),
    ("cmd-full-to-handled", "test_blackbox_cmd_table.test_full_commands_resync_only_the_requester",
     "servercmd.py", '@_cmd("cycle_pane", FULL)', '@_cmd("cycle_pane", HANDLED)', None,
     "FULL 명령이 요청 클라를 재동기하지 않는다"),
    ("cmd-kill-pane-noop", "test_blackbox_cmd_table.test_kill_pane_broadcasts_the_new_layout_to_every_client",
     "servercmd.py", "            self.kill_pane(sess, pane)\n            return HANDLED",
     "            return HANDLED", None,
     "kill_pane 이 패널을 죽이지 않는다(방송도 없다)"),
    ("cmd-unknown-replies", "test_blackbox_cmd_table.test_an_unknown_action_is_ignored_and_the_connection_lives",
     "serverio.py",
     "            # 그때도 조용히 끝났다).\n            return\n",
     "            # 그때도 조용히 끝났다).\n            await self._send_full(client)\n            return\n", None,
     "모르는 action 에 full 재동기로 답한다"),
    ("cmd-missing-arg-raises", "test_blackbox_cmd_table.test_no_action_logs_an_error_when_its_arguments_are_missing",
     "servercmd.py", 'self.move_tab(sess, int(msg.get("index", 0)),', 'self.move_tab(sess, int(msg["index"]),', None,
     "칸이 빠진 move_tab 이 기본값 대신 예외를 낸다(오류 로그에 트레이스백)"),
    ("cmd-retired-mdir-silent",
     "test_blackbox_cmd_table.test_the_retired_file_manager_answers_with_one_notice_and_touches_nothing",
     "servercmd.py", '@_cmd("request_mdir_op", HANDLED)', '@_cmd("request_mdir_op_gone", HANDLED)', None,
     "은퇴한 파일 조작 요청이 표에서 빠져 조용히 무시된다(안내가 없다)"),
    ("screen-state-empty-store",
     "test_blackbox_cmd_table.test_a_screen_keeps_its_state_for_a_client_that_told_the_server_nothing_else",
     "ncd/__init__.py",
     '    state = req.get("state")\n    if state is None:\n        state = {}\n    mine = state.setdefault("ncd", {})',
     '    state = req.get("state") or {}\n    mine = state.setdefault("ncd", {})', None,
     "빈 보관함을 «없음» 으로 읽어 연 트리를 새 dict 에 넣고 버린다"),
    ("namesync-retired-silent", "test_blackbox_cmd_table.test_the_retired_namesync_names_answer_with_the_notice",
     "servercmd.py",
     '        await self._retired_request(client, "namesync_get")', '        pass', None,
     "옛 클라의 namesync_get 에 은퇴 안내로 답하지 않는다(조용히 무시)"),
    ("namesync-name-not-retired", "test_blackbox_cmd_table.test_the_retired_namesync_names_answer_with_the_notice",
     "claude/cmdmap.py", '    "nsync": RETIRED_NAMESYNC_NOTICE,\n', "", None,
     "별칭 nsync 가 은퇴 표에서 빠진다(안내 없이 모르는 이름이 된다)"),
    ("namesync-screen-not-retired", "test_blackbox_cmd_table.test_the_retired_namesync_names_answer_with_the_notice",
     "claude/cmdmap.py", '    "namesync-form": RETIRED_NAMESYNC_NOTICE,\n', "", None,
     "은퇴한 규칙 편집기의 폼 id 가 은퇴 화면 표에서 빠진다(그 판의 키가 안내 없이 «화면 스펙 없음» 이 된다)"),
    ("namesync-rules-dropped", "test_blackbox_cmd_table.test_the_retired_namesync_names_answer_with_the_notice",
     "server.py", '_RETIRED_PLUGIN_OPTS = ("capture", "namesync_auto")',
     '_RETIRED_PLUGIN_OPTS = ("capture", "namesync_auto", "namesync_rules")', None,
     "저장해 둔 이름 동기화 규칙을 은퇴한 칸처럼 읽고 버린다(다음 저장에서 사라진다)"),
    ("screen-state-copied",
     "test_blackbox_cmd_table.test_a_screen_keeps_its_state_for_a_client_that_told_the_server_nothing_else",
     "servercmd.py", 'req = dict(req, state=getattr(client, "plugin_state", None))',
     'req = dict(req, state=dict(getattr(client, "plugin_state", None) or {}))', None,
     "화면 요청에 연결의 보관함이 아니라 그 사본을 넘긴다(화면이 적은 것이 안 남는다)"),
    ("wsize-largest-ignored", "test_blackbox_window_size.test_window_size_rule_picks_the_shared_grid_for_every_client",
     "server.py", 'if mode == "largest":', 'if mode == "__pbb780_never__":', None,
     "window-size largest 가 smallest 처럼 군다"),
    ("wsize-resize-ignored", "test_blackbox_window_size.test_a_resize_frame_regrids_the_session",
     "serverio.py", 'elif mt == "resize":', 'elif mt == "__pbb780_resize__":', None,
     "resize 프레임을 무시한다"),
    ("attach-no-snapshot",
     "test_blackbox_attach_snapshot.test_a_late_client_gets_the_current_screen_in_its_first_full_frame",
     "serverio.py", "panes = sorted(win.panes(), key=lambda p: p is not ap)", "panes = []", None,
     "full 재동기가 패널 화면을 빼고 보낸다(늦게 붙은 클라가 지금 화면을 못 받는다)"),
    ("reattach-no-snapshot",
     "test_blackbox_attach_snapshot.test_reattach_after_every_client_left_restores_the_same_pane",
     "serverio.py", "panes = sorted(win.panes(), key=lambda p: p is not ap)", "panes = []", None,
     "재접속 full 재동기가 패널 화면을 빼고 보낸다"),
    ("full-tail-interleaved",
     "test_blackbox_attach_snapshot.test_the_tail_of_a_full_resync_goes_out_kind_by_kind",
     "serverio.py",
     '                                            {"t": "blocks", "pane": p.id,\n'
     '                                             "blocks": payload})\n',
     '                                            {"t": "blocks", "pane": p.id,\n'
     '                                             "blocks": payload})\n'
     '                        if "cwd" in getattr(client, "caps", ()) and featurecalls_life.pane_cwd(p):\n'
     '                            await write_msg(client.writer, {"t": "cwd", "pane": p.id,\n'
     '                                                            "cwd": featurecalls_life.pane_cwd(p)})\n',
     None,
     "full 재동기의 꼬리를 패널마다 엮어 보낸다(blocks 바로 뒤에 그 패널의 cwd — 종류별 묶음이 깨진다)"),
    ("broadcast-first-client-only",
     "test_blackbox_broadcast.test_pane_output_reaches_a_passive_client_on_the_same_session",
     "serverio.py", "if c.remote_view:   # §1.7 원격 보기 중 — 로컬 화면 미전송",
     "if c.remote_view or c is not clients[0]:", None,
     "flush 가 세션의 첫 클라에게만 화면을 보낸다"),
    ("end-no-bye", "test_blackbox_session_end.test_killing_the_last_window_says_bye_and_the_server_leaves",
     "serverio.py", 'self._spawn(self._send_to(c, {"t": "bye"}), "notify_no_sessions")', "pass", None,
     "빈 서버가 bye 없이 물러난다"),
    ("end-shell-exit-keeps-server",
     "test_blackbox_session_end.test_the_last_shell_exiting_by_itself_ends_the_server",
     "servertree.py", "if not self.sessions and self.exit_empty and not spawn_failed:", "if False:", None,
     "마지막 셸이 끝나도 서버가 안 물러난다(bye 도 없다)"),
    ("detach-others-wrong-side",
     "test_blackbox_session_end.test_detach_others_says_bye_only_to_the_other_clients",
     "servercmd.py", "if c is not client and c.session is sess:", "if c is client and c.session is sess:",
     None, "detach_others 의 bye 가 요청 클라에게 간다"),
    ("hs-proto-ignored",
     "test_blackbox_handshake.test_a_hello_from_another_protocol_version_is_refused_by_name",
     "serverio.py", "if cproto is not None and cproto != PROTO_VERSION:", "if False:", None,
     "다른 proto 의 hello 를 거절하지 않는다"),
    ("hs-no-auth", "test_blackbox_handshake.test_a_hello_without_a_token_is_refused",
     "serverio.py", "if self.auth_token is not None:", "if False:", None,
     "토큰 없는 hello 를 받아 준다(F1 인증이 꺼진다)"),
    ("hs-any-first-frame", "test_blackbox_handshake.test_a_first_frame_that_is_not_hello_attaches_nothing",
     "serverio.py", '        if t != "hello":\n            writer.close()',
     '        if False:\n            writer.close()', None,
     "hello 가 아닌 첫 프레임도 attach 로 받는다"),
    ("hs-caps-unfiltered", "test_blackbox_handshake.test_unhashable_caps_are_filtered_and_the_attach_lives",
     "serverio.py", "for c in caps[:_MAX_CAPS] if isinstance(c, str)}", "for c in caps[:_MAX_CAPS]}", None,
     "caps 항목 타입을 거르지 않는다(해시 못 하는 항목에 attach 가 죽는다)"),
    ("hs-control-no-broadcast",
     "test_blackbox_handshake.test_control_replies_once_and_broadcasts_a_state_change",
     "server.py", 'self._spawn(self._send_full(cl), "control_broadcast")', "pass", None,
     "control 이 상태를 바꾸고도 붙은 클라에 방송하지 않는다"),
    ("hs-list-miscount", "test_blackbox_handshake.test_list_counts_sessions_windows_and_panes",
     "serverio.py", '{"name": s.name, "windows": len(s.tabs),', '{"name": s.name, "windows": 1,', None,
     "list 가 탭 수를 세지 않는다"),
    # ── pytmux-1043: 내부 시험에서 옮긴 블랙박스(능력 광고 · 스크롤 · 델타 기준 · 탭 이름 · 키보드 플래그) ──
    ("caps-no-advert", "test_blackbox_server_caps.test_the_advert_is_the_first_frame_and_comes_once",
     "serverio.py", "        await self._advertise_server_caps(client)\n", "        pass\n", None,
     "hello 뒤에 능력 광고를 보내지 않는다(옛 서버 모양)"),
    ("caps-extra-action", "test_blackbox_server_caps.test_the_advert_names_only_canonical_actions_and_caps",
     "serverio.py", '"actions": sorted(set(_CMD_TABLE) | set(_DIRECT_ACTIONS)),',
     '"actions": sorted(set(_CMD_TABLE) | set(_DIRECT_ACTIONS) | {"pbb_made_up_action"}),', None,
     "표에 없는 action 을 광고한다(픽스처와 어긋난다)"),
    ("scr-never-sent", "test_blackbox_scroll_wire.test_screen_frames_carry_scr_only_while_scrolled_up",
     "serverio.py", '    return {"scr": scroll} if scroll else {}', "    return {}", None,
     "올라간 화면의 프레임에 스크롤 위치를 싣지 않는다"),
    ("scr-full-forgets", "test_blackbox_scroll_wire.test_a_late_client_gets_scr_in_its_first_full_screen",
     "serverio.py", "p._last_wrap, p._last_top, p.scroll,\n                                                "
     "alt=p.alt_active, pane=p, full=True,",
     "p._last_wrap, p._last_top, 0,\n                                                "
     "alt=p.alt_active, pane=p, full=True,", None,
     "full 재동기(attach)의 screen 이 스크롤 위치를 빼고 나간다 — 델타 경로만 배선된 꼴"),
    ("delta-always-full",
     "test_blackbox_delta_baseline.test_the_first_frame_is_full_and_later_output_comes_as_deltas",
     "serverio.py", "        if prev is not None and len(prev) == len(rows):", "        if False:", None,
     "기준이 있어도 델타를 안 만든다(매번 full)"),
    ("rename-no-sanitize",
     "test_blackbox_delta_baseline.test_rename_window_strips_control_characters_from_the_tab_name",
     "servertree.py", "if ord(c) >= 0x20 and not (0x7f <= ord(c) <= 0x9f))", "if True)", None,
     "탭 이름의 제어 문자를 거르지 않는다"),
    ("rename-no-cap", "test_blackbox_delta_baseline.test_rename_window_caps_the_tab_name_length",
     "servertree.py", "return out[:cls._TAB_NAME_MAX]", "return out", None,
     "탭 이름 길이를 자르지 않는다"),
    ("kbd-not-in-layout",
     "test_blackbox_kitty_kbd.test_an_app_pushing_kitty_keyboard_flags_shows_up_as_kbd_in_layout",
     "serverpty.py", 'msg["kbd"] = flags & Pane.KBD_LEGACY_BITS', "pass", None,
     "layout 의 패널 항목에 kitty 키보드 플래그를 싣지 않는다"),
    ("mok-not-in-layout",
     "test_blackbox_kitty_kbd.test_an_app_setting_modify_other_keys_shows_up_as_mok_in_layout",
     "serverpty.py", '            msg["mok"] = mok', "            pass", None,
     "layout 의 패널 항목에 modifyOtherKeys 레벨을 싣지 않는다"),
    # ── 죽은 앱이 남긴 모드의 회수(POSIX — Windows 는 전경 프로세스 그룹이 없어 정본도 안 걷는다) ──
    ("kbd-no-stale-sweep", "test_blackbox_kitty_kbd.test_kitty_keyboard_flags_left_by_a_dead_app_are_reaped",
     "servertree.py", "            self._sweep_stale_kbd()\n", "            pass\n", "posix",
     "켠 앱이 사라진 패널의 키보드 플래그를 걷지 않는다(셸 프롬프트의 Ctrl+C 가 CSI u 로 간다)"),
    ("mok-no-stale-sweep", "test_blackbox_kitty_kbd.test_modify_other_keys_left_by_a_dead_app_is_reaped",
     "serverpty.py", "            if getattr(pane, \"kbd_flags\", 0) or getattr(pane, \"mok\", 0):\n"
     "                self._reap_stale_kbd(pane)\n",
     "            if getattr(pane, \"kbd_flags\", 0):\n                self._reap_stale_kbd(pane)\n", "posix",
     "회수 주기가 kitty 플래그가 켜진 패널만 본다(modifyOtherKeys 만 켠 앱이 죽으면 남는다)"),
    ("mouse-no-stale-sweep", "test_blackbox_kitty_kbd.test_mouse_tracking_left_by_a_dead_app_is_reaped",
     "servertree.py", "            self._sweep_stale_mouse()\n", "            pass\n", "posix",
     "켠 앱이 사라진 패널의 마우스 추적을 걷지 않는다(마우스 보고가 프롬프트에 글자로 박힌다)"),
    ("mouse-untracked-passthrough", "test_blackbox_kitty_kbd.test_mouse_tracking_left_by_a_dead_app_is_reaped",
     "serverio.py", "        if not pane.mouse_track:\n            return True\n        return self._reap_stale_mouse(pane)",
     "        if not pane.mouse_track:\n            return False\n        return self._reap_stale_mouse(pane)", "posix",
     "추적이 꺼진 패널로 온 마우스 보고를 셸에 그대로 쓴다(프롬프트에 글자로 박힌다)"),
    ("kbd-reap-live-app", "test_blackbox_kitty_kbd.test_kitty_keyboard_flags_left_by_a_dead_app_are_reaped",
     "serverpty.py",
     "        if fg and fg == owner:\n            return False\n        shell = getattr(pane, \"child_pid\", -1)\n"
     "        if fg and isinstance(shell, int) and shell > 1 and fg == shell and owner != shell:",
     "        if fg and fg == owner:\n            return True\n        shell = getattr(pane, \"child_pid\", -1)\n"
     "        if fg and isinstance(shell, int) and shell > 1 and fg == shell and owner != shell:", "posix",
     "켠 앱이 아직 전경인데도 키보드 플래그를 걷는다(살아 있는 앱의 키가 레거시로 돌아간다)"),
    ("restart-all-no-relaunch-host", "test_blackbox_restart.test_restart_all_tells_attached_clients_to_relaunch",
     "serverpersist.py", 'self._save_opts()\n        note = {"t": "restarting"}\n        if relaunch_clients:',
     'self._save_opts()\n        note = {"t": "restarting"}\n        if False:', "nt",
     "restart-all 의 재시작 통지에 relaunch 를 싣지 않는다(host 모드 길)"),
    ("restart-all-no-relaunch-execv", "test_blackbox_restart.test_restart_all_tells_attached_clients_to_relaunch",
     "serverpersist.py", '플래그를 싣는다.\n        note = {"t": "restarting"}\n        if relaunch_clients:',
     '플래그를 싣는다.\n        note = {"t": "restarting"}\n        if False:', "posix",
     "restart-all 의 재시작 통지에 relaunch 를 싣지 않는다(execv 길)"),
]

_SUMMARY = re.compile(r"(\d+) passed, (\d+) failed")


def applicable(m) -> bool:
    os_ = m[5]
    return os_ is None or (os_ == "nt") == IS_WINDOWS


def make_copy(dst: str) -> str:
    """서버 사본을 만든다. 토큰 DB·캐시는 뺀다(수백 MB · 개인 데이터)."""
    shutil.copy2(os.path.join(ROOT, "pytmux.py"), os.path.join(dst, "pytmux.py"))
    shutil.copytree(os.path.join(ROOT, "pytmuxlib"), os.path.join(dst, "pytmuxlib"),
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "db", "*.db",
                                                  "*.db-wal", "*.db-shm"))
    return os.path.join(dst, "pytmux.py")


def mutate(dst: str, rel: str, old: str, new: str) -> int:
    """사본의 `rel` 에서 `old` 를 `new` 로. 찾은 횟수를 돌려준다(1 이 아니면 안 고친다).
    줄끝(CRLF/LF)을 보존하려고 바이트로 읽고 쓴다."""
    path = os.path.join(dst, "pytmuxlib", rel)
    with open(path, "rb") as f:
        raw = f.read()
    crlf = b"\r\n" in raw
    text = raw.decode("utf-8")
    if crlf:
        text = text.replace("\r\n", "\n")
    n = text.count(old)
    if n == 1:
        text = text.replace(old, new)
        if crlf:
            text = text.replace("\n", "\r\n")
        with open(path, "wb") as f:
            f.write(text.encode("utf-8"))
    return n


def run_test(test: str, server_py: str | None, timeout: float) -> tuple:
    """`tests/run.py <test>` 를 돌려 (passed, failed, 걸린 초, 꼬리 출력) 을 돌려준다."""
    env = dict(os.environ)
    env.pop("NO_COLOR", None)
    env["PYTMUX_TEST_TIMEOUT_RETRIES"] = "0"     # 뮤턴트의 실패를 재시도로 덮지 않는다
    env["PYTMUX_TEST_ADJUDICATE"] = "off"
    env["PYTMUX_TEST_REPORT"] = "off"            # 리포트(reports/testrun.jsonl)를 뮤턴트 런으로 더럽히지 않는다
    if server_py:
        env["PYTMUX_BLACKBOX_SERVER"] = json.dumps([sys.executable, server_py])
    else:
        env.pop("PYTMUX_BLACKBOX_SERVER", None)
    # 뮤턴트는 **파이썬 서버 사본**이다 — 부모 셸에 서버 구현 스위치가 서 있으면 사본의 런처가
    # 그 이진을 띄워 사본의 한 줄이 아무것도 못 바꾼다(전부 «살아남음» 으로 읽힌다 · pytmux-1043).
    env.pop("PYTMUX_SERVER_BIN", None)
    t0 = time.monotonic()
    try:
        r = subprocess.run([sys.executable, RUN_PY, test], cwd=ROOT, env=env, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=timeout)
        out = (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired as e:
        out = ((e.stdout or "") if isinstance(e.stdout, str) else "") + "\n(시한 초과)"
    dt = time.monotonic() - t0
    m = _SUMMARY.findall(out)
    if not m:
        return None, None, dt, out[-1500:]
    p, f = m[-1]
    return int(p), int(f), dt, out[-6000:]


def _fail_reason(out: str) -> str:
    """러너 출력의 `FAIL <시험>: <이유>` 한 줄에서 이유만(시한 초과로 죽였는지 단언으로 죽였는지
    가르려고 — 시한 초과는 약한 증거다)."""
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("FAIL "):
            return line.split(": ", 1)[-1][:140]
    for line in out.splitlines():          # 여러 줄 메시지면 FAIL 줄이 꼬리 밖에 있다
        line = line.strip()
        if line.startswith("AssertionError:"):
            return line[len("AssertionError:"):].strip()[:140]
    return "?"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--list", action="store_true", help="뮤턴트 표만 찍는다")
    ap.add_argument("--only", action="append", default=[], help="이 id 만(여러 번 가능)")
    ap.add_argument("--no-control", action="store_true", help="고치지 않은 사본으로 하는 대조를 건너뛴다")
    ap.add_argument("--keep", action="store_true", help="사본 디렉터리를 지우지 않는다")
    ap.add_argument("--workdir", default=None, help="사본을 만들 자리(기본 = 임시 디렉터리)")
    ap.add_argument("--timeout", type=float, default=300.0, help="시험 한 번의 시한(초)")
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")   # Windows 콘솔 cp1252 에서 한글 표가 죽지 않게
        except (AttributeError, ValueError):
            pass

    todo = [m for m in MUTANTS if applicable(m) and (not a.only or m[0] in a.only)]
    if a.list:
        for m in MUTANTS:
            mark = " " if applicable(m) else "-"
            print(f"{mark} {m[0]:<24} {m[2]:<18} {m[1]}\n    └ {m[6]}")
        return 0
    if a.only and len(todo) != len(a.only):
        print(f"모르는(또는 이 OS 에 안 맞는) id: {sorted(set(a.only) - {m[0] for m in todo})}",
              file=sys.stderr)
        return 2

    rows, rc = [], 0
    for mid, test, rel, old, new, _os, what in todo:
        work = tempfile.mkdtemp(prefix=f"pbb-mut-{mid}-", dir=a.workdir)
        try:
            server_py = make_copy(work)
            ctl = "건너뜀"
            if not a.no_control:
                p, f, dt, tail = run_test(test, server_py, a.timeout)
                ctl = f"통과 {dt:.0f}s" if (p and not f) else f"실패({p},{f})"
                if not (p and not f):
                    rows.append((mid, test, ctl, "-", "대조 실패 — 사본 서버가 원본과 다르게 군다"))
                    print(tail, file=sys.stderr)
                    rc = max(rc, 1)
                    continue
            n = mutate(work, rel, old, new)
            if n != 1:
                rows.append((mid, test, ctl, "-", f"낡음 — 원문을 {n}번 찾았다({rel})"))
                rc = max(rc, 2)
                continue
            p, f, dt, tail = run_test(test, server_py, a.timeout)
            if f:
                why = _fail_reason(tail)
                rows.append((mid, test, ctl, f"실패 {dt:.0f}s", f"죽였다 ✓ — {why}"))
            else:
                rows.append((mid, test, ctl, f"통과({p}) {dt:.0f}s", "✗ 살아남았다 — 시험이 이 동작을 안 잰다"))
                print(tail, file=sys.stderr)
                rc = max(rc, 1)
        finally:
            if a.keep:
                print(f"사본 보존: {work}")
            else:
                shutil.rmtree(work, ignore_errors=True)
        print(f"{rows[-1][0]}: 대조 {rows[-1][2]} · 뮤턴트 {rows[-1][3]} · {rows[-1][4]}", flush=True)

    print()
    print("| 뮤턴트 | 시험 | 대조(원본 사본) | 뮤턴트 | 판정 |")
    print("|---|---|---|---|---|")
    for mid, test, ctl, mut, verdict in rows:
        print(f"| {mid} | {test} | {ctl} | {mut} | {verdict} |")
    return rc


if __name__ == "__main__":
    sys.exit(main())
