//! 서버가 제공하는 도구 명령의 영어 설명(pytmux-971).
//!
//! 서버는 설명을 한국어로 보낸다. 글이 조금 다른 옛 서버에서도 맞도록 설명 글이 아니라 **이름**으로 찾는다.
//! 값은 정본 카탈로그의 `cmd.<이름>` 과 같아야 하고 `canon_phrase_conformance.rs` 가 잰다.

pub static EN: &[(&str, &str)] = &[
    (
        "select-blocks",
        "Pick blocks (↑↓ move · Shift+↑↓ select range · y/Ctrl+C copy all · p copy prompt · r copy response · z fold/unfold · Z unfold all)",
    ),
    (
        "summary",
        "Block summary panel — blocks in the active pane (↑↓ scroll · any key closes)",
    ),
    (
        "calendar-mode",
        "Cover the current pane with this month's calendar (toggle, ←/→ previous/next month, ↑/↓ year, Home today)",
    ),
    (
        "open-calendar",
        "Show this month's calendar in the current pane (kept if already open)",
    ),
    (
        "close-calendar",
        "Close the calendar in the current pane",
    ),
    (
        "claude-usage",
        "Refresh usage now — call the OAuth usage API and update the status-bar limit badge (alias usage)",
    ),
    (
        "prompt-clear",
        "Toggle per-prompt clear mode (document + /clear each completion) [on|off]",
    ),
    (
        "prompt-clear-message",
        "Change the per-prompt-clear documentation directive",
    ),
    (
        "prompt-clear-queue",
        "Queue commands for per-prompt clear (empty=list, -c=clear)",
    ),
    (
        "claude-auto-redraw",
        "Auto-mitigate screen corruption — off | idle (repaint each completion) | corruption (repaint only when corruption is detected) (claude-auto-redraw off|idle|corruption|toggle, default off)",
    ),
    (
        "claude-detail",
        "Claude plan / denied-call panel — the last plan and the last blocked call (alias plan-detail; GUI: esc v)",
    ),
    (
        "turns",
        "Claude turn list — browse past turns from the session transcript (alias claude-turns)",
    ),
    (
        "claude-auto-yes",
        "In auto mode, auto-confirm a yes/no prompt whose selector already sits on the plain Yes on/off (claude-auto-yes on|off|toggle, default off)",
    ),
    (
        "namesync",
        "Per-directory name sync rules — when Claude runs in a listed path, unify the pytmux tab/pane and Claude session names by keyword (alias nsync)",
    ),
    (
        "prompt-history",
        "Claude prompt-history popup (preview while typing; alias prompts·ph)",
    ),
    (
        "prompt-history-lines",
        "Max prompt-preview rows (prompt-history-lines <1-3>)",
    ),
    (
        "claude-resume",
        "List this machine's Claude Code sessions — ↑↓ browse · Enter resume in a new tab (alias claude-sessions·cr)",
    ),
    (
        "clock-mode",
        "Cover the current pane with a large clock (toggle, click the pane or Shift+ESC to close)",
    ),
    (
        "open-clock",
        "Show a large clock in the current pane (kept if already open)",
    ),
    (
        "close-clock",
        "Close the large clock in the current pane",
    ),
    (
        "ime-autoswitch-mode",
        "Switch the OS input mode after a word correction [on|off] (default off)",
    ),
    (
        "ime-indicator",
        "Toggle the IME status badge at the right end of the cursor row in the active pane",
    ),
    (
        "ime-autoswitch",
        "IME auto-switch — correct words typed with the wrong keyboard layout when you type a space or . , ? ! [on|suggest|claude|off] (claude = Claude Code panes only · toggle with no argument, default off)",
    ),
    (
        "mdir",
        "Mdir III style file manager — multi-column list · tags · copy/move/delete · sort/filter · viewer · archives · F10 tree · F4 cd in the pane (alias m)",
    ),
    (
        "ncd",
        "Directory tree (Norton Change Directory style) — expanded from root to cwd · ↑↓ browse · type to find · Enter cd · ⇧Enter/^O new pane (alias nc)",
    ),
    (
        "p4changes",
        "List submitted changelists on the current Perforce server (p4changes [N], default 50; ↑↓ scroll · Enter details · Esc close; alias submitted)",
    ),
];
