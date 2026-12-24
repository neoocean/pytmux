//! `pytmux cmd …` 한 줄. 정본 `server.handle_control` 과 기능들의 `server_control`.
//!
//! 회신은 글 하나다: `ok` · `on`/`off` · 값의 이름 · `empty` · `bad-line` · `no session` ·
//! `unknown: <명령>`.

use serde_json::Value;

use super::args::{int_text, is_space, onoff};
use super::dispatch::Ctx;
use super::names;
use crate::tree::{Orient, Session, SessionId};

/// 파이썬 `shlex.split`(posix). 따옴표가 안 닫혔거나 `\` 로 끝나면 None.
///
/// `base::cmdline::shell_words` 를 쓰지 않는 까닭: 그쪽은 클라의 명령 줄이라 유니코드 공백도
/// 가르고 `\`+줄바꿈을 지운다. 여기는 공백이 넷이고 줄바꿈도 글자로 남는다.
pub fn shlex_split(line: &str) -> Option<Vec<String>> {
    let mut out = Vec::new();
    let mut word: Option<String> = None;
    let mut quote: Option<char> = None;
    let mut chars = line.chars();
    while let Some(c) = chars.next() {
        match (quote, c) {
            (Some(q), c) if c == q => quote = None,
            (Some('"'), '\\') => {
                let next = chars.next()?;
                let w = word.get_or_insert_default();
                if next != '\\' && next != '"' {
                    w.push('\\');
                }
                w.push(next);
            }
            (Some(_), c) => word.get_or_insert_default().push(c),
            (None, '\'' | '"') => {
                quote = Some(c);
                word.get_or_insert_default();
            }
            (None, '\\') => {
                let next = chars.next()?;
                word.get_or_insert_default().push(next);
            }
            (None, ' ' | '\t' | '\r' | '\n') => out.extend(word.take()),
            (None, c) => word.get_or_insert_default().push(c),
        }
    }
    if quote.is_some() {
        return None;
    }
    out.extend(word);
    Some(out)
}

/// 명령 줄을 낱말로. 따옴표가 틀렸으면 공백으로만 가른다.
pub fn words(line: &str) -> Vec<String> {
    shlex_split(line).unwrap_or_else(|| {
        line.split(is_space).filter(|w| !w.is_empty()).map(str::to_string).collect()
    })
}

/// `flag` 바로 뒤 낱말. 첫 `flag` 만 본다.
fn opt<'a>(args: &'a [String], flag: &str) -> Option<&'a str> {
    let at = args.iter().position(|a| a == flag)?;
    args.get(at + 1).map(String::as_str)
}

/// `-` 로 시작하지 않는 낱말들. 정본처럼 `-t` 뒤의 이름도 낀다.
fn plain(args: &[String]) -> impl Iterator<Item = &String> {
    args.iter().filter(|a| !a.starts_with('-'))
}

fn joined(args: &[String]) -> String {
    plain(args).map(String::as_str).collect::<Vec<_>>().join(" ")
}

/// 첫 숫자 낱말. 앞의 `-` 는 떼고 읽는다.
fn first_int(args: &[String]) -> Option<i64> {
    args.iter().map(|a| a.trim_start_matches('-')).find(|d| {
        !d.is_empty() && d.bytes().all(|b| b.is_ascii_digit())
    }).and_then(int_text)
}

/// `send-keys` 의 낱말들을 바이트로.
///
/// 의도한 차이: `C-` 뒤의 글자가 바이트로 안 접히면(`C-한`) 정본은 예외로 회신 없이 끝난다.
/// 여기서는 그 낱말을 글자 그대로 보낸다.
pub fn key_bytes(args: &[String]) -> Vec<u8> {
    let mut out = Vec::new();
    for a in plain(args) {
        let ctrl = a.strip_prefix("C-").and_then(|r| {
            let mut it = r.chars();
            let c = it.next().filter(|c| c.is_alphabetic() && it.next().is_none())?;
            u8::try_from((c.to_lowercase().next()? as u32).checked_sub(96)?).ok()
        });
        match (a.as_str(), ctrl) {
            ("Enter", _) => out.push(b'\r'),
            ("Tab", _) => out.push(b'\t'),
            ("Space", _) => out.push(b' '),
            ("Escape", _) => out.push(0x1b),
            ("BSpace", _) => out.push(0x7f),
            (_, Some(b)) => out.push(b),
            (s, None) => out.extend_from_slice(s.as_bytes()),
        }
    }
    out
}

fn on_off(on: bool) -> String {
    if on { "on" } else { "off" }.into()
}

/// 바로 on/off 를 회신하는 명령이 고치는 옵션. 앞쪽 표는 세션이 있어야 한다.
fn flag_of(name: &str) -> Option<&'static str> {
    Some(match name {
        "coalesce-repaints" | "coalesce" => "coalesce_repaints",
        "nest-auto-attach" | "nest-attach" => "nest_auto_attach",
        "exit-empty" => "exit_empty",
        "exit-bang" => "exit_bang",
        "prompt-history-bar" => "prompt_history_bar",
        "claude-restore" => "claude_restore",
        "shell-integration" => "shell_integration",
        "claude-auto-yes" | "auto-yes" => "claude_auto_yes",
        "claude-edit-exact" => "claude_edit_exact",
        _ => return None,
    })
}

/// 한 줄을 실행하고 회신을 돌려준다. 정본이 예외를 내는 자리(셸을 못 띄움)는 `Err`.
pub fn handle_control(ctx: &mut Ctx, line: &Value) -> Result<String, String> {
    let Some(line) = line.as_str() else { return Ok("bad-line".into()) };
    let parts = words(line);
    let Some((name, args)) = parts.split_first() else { return Ok("empty".into()) };
    let target = opt(args, "-t").filter(|t| !t.is_empty());
    let sess = match target {
        Some(t) => ctx.tree.by_name(t),
        None => ctx.tree.first(),
    };
    match name.as_str() {
        "kill-server" => {
            ctx.stop_server();
            return Ok("ok".into());
        }
        "new-session" | "new" => {
            ctx.new_session((80, 24), opt(args, "-s").filter(|n| !n.is_empty()))?;
        }
        name => {
            let Some(s) = sess else { return Ok("no session".into()) };
            if let Some(reply) = in_session(ctx, s, name, args, target)? {
                return Ok(reply);
            }
        }
    }
    ctx.send_full_all();
    Ok("ok".into())
}

/// None 이면 모든 클라에 재동기를 보내고 `ok` 로 회신한다.
fn in_session(
    ctx: &mut Ctx,
    s: SessionId,
    name: &str,
    args: &[String],
    target: Option<&str>,
) -> Result<Option<String>, String> {
    let first = args.first().map_or(Value::Null, |a| a.as_str().into());
    if let Some(key) = flag_of(name) {
        return Ok(Some(on_off(ctx.flag(key, onoff(args)))));
    }
    let edit = |ctx: &mut Ctx, f: &dyn Fn(&mut Session)| {
        if let Some(x) = ctx.tree.session_mut(s) {
            f(x);
        }
    };
    match name {
        "vt-parser" => {
            ctx.set_vt_parser(&args.first().map(|a| a.to_lowercase()).into());
            return Ok(Some(ctx.options.vt_parser.clone()));
        }
        "new-window" | "neww" | "new-tab" | "newt" => ctx.new_window(s, opt(args, "-c"), None)?,
        "kill-window" | "killw" | "kill-tab" | "killt" => {
            ctx.kill_window(s, false);
        }
        "close-tab" => {
            ctx.kill_window(s, true);
        }
        "split-window" | "splitw" => {
            let o = if args.iter().any(|a| a == "-h") { Orient::Lr } else { Orient::Tb };
            ctx.split(s, o, opt(args, "-c"))?;
        }
        "select-window" | "selectw" | "select-tab" | "selectt" => {
            if let Some(i) = first_int(args) {
                edit(ctx, &|x| x.select(i));
            }
        }
        "rename-window" | "renamew" | "rename-tab" | "renamet" => {
            ctx.rename_window(s, &joined(args));
        }
        "move-tab-left" | "move-tab-right" | "move-tab-first" | "move-tab-last" => {
            edit(ctx, &|x| x.move_current(&name["move-tab-".len()..]));
        }
        "layout-save" | "save-tab-layout" => {
            ctx.save_tab_layout(s, &joined(args));
        }
        "layout-load" | "load-tab-layout" => {
            let new_tab = args.iter().any(|a| a == "-n");
            ctx.load_tab_layout(s, &joined(args), new_tab);
        }
        "kill-session" | "kills" => {
            let own = ctx.tree.session(s).map_or_else(String::new, |x| x.name().into());
            ctx.kill_session(target.unwrap_or(&own));
        }
        "restart-server" | "restart" | "restart-all" | "full-restart" | "restart-client-server" => {
            let clients = !matches!(name, "restart-server" | "restart");
            let ok = ctx.host.restart(clients);
            return Ok(Some(if ok { "restarting" } else { "unsupported" }.into()));
        }
        "send-keys" | "send" => {
            let bytes = key_bytes(args);
            let pane = ctx.tree.session(s).and_then(Session::active_window).map(|w| w.active_pane());
            if let Some(p) = pane.filter(|_| !bytes.is_empty()) {
                ctx.host.write_pane(p, &bytes);
            }
        }
        "single-border" | "pane-border" => {
            ctx.flag("single_border", onoff(args));
        }
        "win-mouse-motion" => {
            ctx.flag("win_mouse_motion", onoff(args));
        }
        "history-limit" => ctx.set_history_limit(&first),
        "window-size" | "winsize" => ctx.set_window_size(&first),
        "claude-auto-redraw" | "auto-redraw" => {
            ctx.set_auto_redraw(&names::redraw_arg(args).into());
            return Ok(Some(ctx.options.claude_auto_redraw.into()));
        }
        "prompt-clear" | "prompt-clear-mode" => {
            let pane = ctx.tree.session(s).and_then(Session::active_window).map(|w| w.active_pane());
            let on = pane.is_some_and(|p| ctx.host.set_prompt_clear(p, onoff(args)));
            return Ok(Some(on_off(on)));
        }
        name => {
            return Ok(Some(match names::retired(name) {
                Some(notice) => ctx.retired_text(notice).into(),
                None => format!("unknown: {name}"),
            }));
        }
    }
    Ok(None)
}
