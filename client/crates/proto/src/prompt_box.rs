//! 라이브 **입력박스 긁기** — 작성창이 프롬프트를 인계할 때 쓴다(패리티 G9c).
//!
//! # 무엇을 하나
//!
//! 활성 패널의 렌더된 행에서 **지금 입력칸에 들어 있는 글**을 뽑는다. 작성창
//! (`esc Insert`)이 그 값으로 시작하고, 투입할 때 **그 길이만큼 백스페이스로 비운 뒤**
//! 새 글을 넣는다. 시드와 비우기가 **같은 값**을 써야 중복도 잔여도 없다.
//!
//! # 왜 화면을 긁나 (키 추적이 아니라)
//!
//! 파이썬 클라도 처음에는 자기가 받은 키를 쌓아 추적했다. 그 값은 **줄바꿈이 CR 로
//! 도착하면 '제출'로 오인해 버퍼를 비운다** — Claude 의 멀티라인 입력이 정확히 그 꼴이라
//! 마지막 줄만 남았다(p4 64741 에서 화면 긁기를 1차로 역전). 화면은 자식이 실제로 들고
//! 있는 것 그대로라, 이 클라를 안 거친 입력(원격 제어·재접속)도 잡힌다.
//!
//! # 이 파서는 **정본을 옮긴 것**이다
//!
//! 정본은 `pytmuxlib/claude/claude.py::claude_input_box` 다. 주석마다 실제
//! 결함에서 온 예외가 붙어 있어(모서리 없는 현행 UI · busy 중 구획선 없음 · 멀티라인
//! 중간의 빈 줄 · 마커 뒤 비분리공백 · 연속 줄 정렬 폭 학습 · 큐 대기 플레이스홀더)
//! 기대값을 우리가 다시 해석하지 않는다 — `scripts/gen_prompt_box_fixture.py` 가 그
//! 함수를 **직접 호출해** 표를 만들고 `tests/prompt_box_conformance.rs` 가 대조한다.
//!
//! # 세 가지 반환값은 **서로 다른 뜻**이다
//!
//! - `None` — 긁을 수 없다(입력박스를 못 찾았다). 호출부는 **초안으로 떨어진다**.
//! - `Some("")` — 박스가 실제로 **비어 있다**. 빈 시드가 맞다.
//! - `Some(글)` — 그 글이 지금 입력칸에 있다.
//!
//! 앞의 둘을 하나로 뭉치면 빈 입력칸이 지난 초안을 되살린다.

/// 박스 위/아래 모서리(좌) — 구 Claude UI.
const BOX_TOP: [char; 2] = ['╭', '┌'];
const BOX_BOTTOM: [char; 2] = ['╰', '└'];
/// 박스 세로 테두리(유니코드/ASCII 폴백).
const BOX_SIDE: [char; 2] = ['│', '|'];
/// 입력 프롬프트 마커: 최신 Claude=`❯`(U+276F), 구=`>`.
const PROMPT_MARK: [char; 2] = ['❯', '>'];
/// 가로줄 구획(유니코드 실선/굵은선/겹선 + ASCII 폴백).
const RULE_CHARS: [char; 4] = ['─', '━', '═', '-'];
/// 이보다 짧으면 구획선으로 안 본다(`--` 같은 본문 배제).
const RULE_MIN: usize = 3;

/// 마커 앞 패딩으로 쓰이는 것들 — 공백과 **비분리공백**이다.
///
/// 최신 Claude 는 마커 뒤에 `\u{a0}` 를 넣는다. 보통 공백만 떼면 그 한 칸이 남아
/// 작성창 시드가 한 칸 밀린다.
fn is_pad(c: char) -> bool {
    c == ' ' || c == '\u{a0}'
}

fn lstrip_pad(line: &str) -> &str {
    line.trim_start_matches(is_pad)
}

/// 모서리·세로 테두리 없이 **가로줄만**으로 입력 구획을 그리는 현행 UI 의 구획선인가.
///
/// 대화 본문의 `---`(마크다운 구분선)도 참이 될 수 있지만, 탐색은 커서에서 **가장
/// 가까운** 줄만 취하므로(커서 = 입력 구획 안) 먼 오검출은 닿지 않는다.
fn is_box_rule(line: &str) -> bool {
    let s = line.trim();
    s.chars().count() >= RULE_MIN && s.chars().all(|c| RULE_CHARS.contains(&c))
}

/// 가려진 줄 수를 적은 구획선(`─── ↑ 19 more ───` · `─── ↓ 10 more ───`)인가 — 정본
/// `claude._is_more_rule`(정규식 `^[rule]{2,}\s*[↑↓]\s*[0-9]+\s+more\s*[rule]*$`).
///
/// fullscreen 렌더러는 입력이 박스 높이를 넘으면 박스 안에서 스크롤하고 가려진 쪽을 경계에
/// 적는다(실측 `pytmux/claude-prompt-edit-keys-measurement-2026-12-09` §4). 글자가 섞여
/// [`is_box_rule`] 로는 경계로 안 보여, 탐색이 구획을 지나쳐 대화 이력의 `❯` 를 집을 수 있었다.
fn is_more_rule(line: &str) -> bool {
    let s = line.trim();
    let lead = s.chars().take_while(|c| RULE_CHARS.contains(c)).count();
    if lead < 2 {
        return false;
    }
    let rest = s.chars().skip(lead).collect::<String>();
    let rest = rest.trim_start();
    let Some(arrow) = rest.chars().next() else {
        return false;
    };
    if arrow != '↑' && arrow != '↓' {
        return false;
    }
    let rest = rest[arrow.len_utf8()..].trim_start();
    let digits = rest.chars().take_while(char::is_ascii_digit).count();
    if digits == 0 {
        return false;
    }
    let rest = &rest[digits..];
    let spaced = rest.trim_start();
    if spaced.len() == rest.len() {
        return false; // `\s+` — 숫자와 `more` 사이에 공백이 하나 이상
    }
    let Some(tail) = spaced.strip_prefix("more") else {
        return false;
    };
    tail.trim_start().chars().all(|c| RULE_CHARS.contains(&c))
}

/// 입력 구획의 가로 경계 — 맨 구획선이거나 «N more» 구획선(정본 `_is_edge_rule`).
fn is_edge_rule(line: &str) -> bool {
    is_box_rule(line) || is_more_rule(line)
}

/// 경계 탐색 결과가 **넘친 입력**인가(정본 `_input_box_scan` 의 `clipped`) — 이때는 글도
/// 구획도 내지 않는다. ⑴ 아래 경계는 보이는데 위 경계가 없다(default 렌더러 — 박스 윗부분이
/// 스크롤백으로 밀렸다 · 하드웨어 커서가 0행에 걸려 논리 커서와 어긋날 수 있다). ⑵ 경계 한쪽이
/// «N more» 구획선이다(fullscreen 박스 안 스크롤 — 보이는 것은 조각이다).
fn clipped(lines: &[String], top: Option<usize>, bottom: Option<usize>) -> bool {
    match (top, bottom) {
        (Some(t), Some(b)) if t < b => is_more_rule(&lines[t]) || is_more_rule(&lines[b]),
        (None, Some(_)) => true,
        _ => false,
    }
}

/// footer 힌트 줄인가(정본 `_FOOTER_HINT_RE` — 대소문자 무시).
///
/// 정규식 크레이트를 들이지 않는다 — 의존을 하나 더 넣으면 라이선스 경계
/// (`PROVENANCE.md`)까지 넓어지고, 이 표는 다섯 갈래뿐이다.
fn footer_hint(s: &str) -> bool {
    let lower = s.to_lowercase();
    if lower.contains("for shortcuts") || lower.contains("/help") || lower.contains("esc to") {
        return true;
    }
    // `shift\s*\+\s*tab` · `ctrl\s*\+` — `+` 앞뒤 공백이 있을 수 있다.
    plus_after(&lower, "shift").is_some_and(|rest| rest.trim_start().starts_with("tab"))
        || plus_after(&lower, "ctrl").is_some_and(|_| true)
}

/// `word` 뒤에 (공백들 +) `+` 가 오면 그 다음 조각. 아니면 `None`.
fn plus_after<'a>(hay: &'a str, word: &str) -> Option<&'a str> {
    let mut from = 0;
    while let Some(at) = hay[from..].find(word) {
        let after = from + at + word.len();
        let rest = hay[after..].trim_start();
        if let Some(rest) = rest.strip_prefix('+') {
            return Some(rest);
        }
        from = after;
    }
    None
}

/// 박스 한 줄에서 좌우 세로 테두리와 **바깥 패딩 한 칸**을 떼고 안쪽 내용을.
///
/// 테두리가 없으면(박스 없는 입력 줄) 줄 전체를 우측 공백만 떼고 돌려준다.
fn box_inner(line: &str) -> String {
    let chars: Vec<char> = line.chars().collect();
    let Some(l) = chars.iter().position(|c| BOX_SIDE.contains(c)) else {
        return line.trim_end().to_owned();
    };
    // 오른쪽 테두리는 **왼쪽 것보다 뒤에서만** 찾는다(한 칸짜리 줄에서 같은 문자를
    // 두 번 세지 않으려는 것 — 정본의 `range(len-1, l, -1)` 과 같다).
    let r = (l + 1..chars.len())
        .rev()
        .find(|&i| BOX_SIDE.contains(&chars[i]))
        .unwrap_or(chars.len());
    let inner: String = chars[l + 1..r].iter().collect();
    let inner = inner.strip_prefix(' ').unwrap_or(&inner);
    inner.trim_end().to_owned()
}

/// `box_inner` 가 잘라 낸 안쪽이 줄의 **몇 번째 글자**에서 시작하나(열을 재려고 — pytmux-942).
fn inner_start(line: &str) -> usize {
    let chars: Vec<char> = line.chars().collect();
    match chars.iter().position(|c| BOX_SIDE.contains(c)) {
        None => 0,
        Some(l) => l + 1 + usize::from(chars.get(l + 1) == Some(&' ')),
    }
}

/// 글자 `n` 개 앞까지의 표시 폭(열).
fn col_of(line: &str, n: usize) -> usize {
    crate::compose::display_width(&line.chars().take(n).collect::<String>())
}

/// 접힘 판정을 켜는 최소 글 폭 — 정본 `FOLD_MIN_WIDTH`.
const FOLD_MIN_WIDTH: usize = 20;

/// Claude 가 글을 접는 폭 — 정본 `claude_fold_width`(폭 − 글 시작 열 − 2 · 0 이면 안 본다).
fn fold_width(pane_cols: usize, origin: usize) -> usize {
    let w = pane_cols.saturating_sub(origin + 2);
    if w >= FOLD_MIN_WIDTH { w } else { 0 }
}

/// 두 행 사이가 Claude 가 **스스로 접은** 자리인가 — 정본 `fold_join` 을 옮긴 것(pytmux-942).
/// `None` = 진짜 줄바꿈 · `Some(" ")` = 낱말 접힘(사이 공백 하나) · `Some("")` = 긴 낱말을 칸으로 자름.
///
/// ★ 꽉 찬 윗행(`upper_w >= width`) 뒤 낱말 경계의 공백은 화면에 **없다**(pytmux-948 — Claude 는 접힌 행을
/// `trimStart` 로 그린다). 자름과는 낱말 길이로 가른다: 윗행 마지막 낱말(앞 행에서 잘려 넘어온 조각까지)과
/// 아랫행 첫 낱말이 합쳐 폭 이하면 자름일 수 없다 → 숨은 공백 `" "`. 같은 까닭으로 공백으로 시작하는
/// 아랫행(`lower_word == 0`)은 접힌 행이 아니다.
fn fold_join(upper: (usize, usize, usize), lower_word: usize, lower_first: usize, width: usize)
    -> Option<&'static str> {
    let (upper_w, upper_last, upper_word) = upper;
    if width == 0 || lower_first == 0 || lower_word == 0 || upper_w > width
        || upper_w + 1 + lower_word <= width {
        return None;
    }
    if upper_w >= width {
        // 숨은 공백 뒤에서 시작한 긴 낱말은 폭 − 1 칸을 채운다(정본 `fold_join` 머리말).
        let hidden = upper_word + lower_word <= width || (lower_word + 1 == width && upper_word + 1 < upper_w);
        return Some(if hidden { " " } else { "" });
    }
    if upper_w + 1 == width && upper_last == 2 && lower_first == 2 && upper_word + lower_word > width {
        return Some("");
    }
    Some(" ")
}

/// 방금 끝난 행의 접힘 재료 `(글 폭, 마지막 글자 폭, 마지막 낱말 폭)` — 정본 `_fold_upper`.
/// `carry` = 이 행이 사이 글자 없이 윗행에 이어졌을 때(칸으로 자름 · 단말 wrap) 윗행의 마지막 낱말 폭 —
/// 행에 공백이 없으면 그 낱말이 이 행까지 이어진다(정본은 묶음을 공백·개행까지 거슬러 센다 · pytmux-948).
fn fold_upper(content: &str, width: usize, carry: Option<usize>) -> (usize, usize, usize) {
    let w = crate::compose::display_width;
    let last = content.chars().last().map_or(0, |c| w(&c.to_string()));
    let word = content.rsplit(' ').next().map_or(0, w);
    let word = match carry {
        Some(c) if !content.contains(' ') => c + word,
        _ => word,
    };
    (width, last, word)
}

/// 큐 대기 중 라이브 입력칸에 뜨는 플레이스홀더인가(실제 입력이 아니다).
///
/// 2026-07-18 제보: 이 안내문이 작성창 시드로 딸려 왔다.
fn is_placeholder(text: &str) -> bool {
    text.to_lowercase()
        .starts_with("press up to edit queued messages")
}

/// 구획선이 없을 때 — 현행 Claude 는 **busy·큐 대기 중** 입력 구획선을 안 그린다 —
/// 커서를 품은 **논리 프롬프트 블록**의 행들. 입력줄이 아니면 `None`.
///
/// 블록 = 마커 줄 하나 + 그 아래로 이어지는 들여쓴 연속 줄(다음 마커·빈 줄·구획선·
/// footer 힌트 전까지). 종전 정본은 여기서 커서 한 줄만 긁어, 여러 줄 프롬프트에서
/// 이웃 줄이 빠졌다.
fn prompt_block_rows(lines: &[String], anchor: usize) -> Option<Vec<usize>> {
    let n = lines.len();
    let mut start = None;
    for i in (0..=anchor).rev() {
        let s = lines[i].trim();
        if s.is_empty() {
            break; // 위쪽 빈 줄 = 블록 경계
        }
        if lstrip_pad(&lines[i])
            .chars()
            .next()
            .is_some_and(|c| PROMPT_MARK.contains(&c))
        {
            start = Some(i);
            break;
        }
        if is_edge_rule(&lines[i]) || footer_hint(s) {
            break; // 구획선/footer 를 먼저 만남 = 입력 블록 밖
        }
    }
    let start = start?;
    let mut rows = vec![start];
    for i in start + 1..n {
        let s = lines[i].trim();
        if s.is_empty() || is_edge_rule(&lines[i]) || footer_hint(s) {
            break;
        }
        if lstrip_pad(&lines[i])
            .chars()
            .next()
            .is_some_and(|c| PROMPT_MARK.contains(&c))
        {
            break; // 다음 프롬프트 블록 시작
        }
        rows.push(i);
    }
    Some(rows)
}

/// 커서 행을 모를 때의 앵커 — 아래에서부터 박스 테두리·footer·빈 줄을 건너뛴 첫 줄.
fn find_anchor(lines: &[String]) -> Option<usize> {
    for i in (0..lines.len()).rev() {
        let s = lines[i].trim();
        if s.is_empty() {
            continue;
        }
        let first = s.chars().next()?;
        if BOX_TOP.contains(&first) || BOX_BOTTOM.contains(&first) || is_edge_rule(s) {
            continue;
        }
        if footer_hint(s) {
            continue;
        }
        return Some(i);
    }
    None
}

/// 앵커를 감싸는 박스의 `(top, bottom)`. 둘 다 못 찾으면 박스 없는 입력이다.
///
/// 구획선(현행 UI)은 위아래가 **같은 모양**이라 탐색 **방향**이 top/bottom 을 정한다:
/// 커서 위의 첫 구획선 = top, 아래의 첫 구획선 = bottom.
///
/// ⚠ 첫 글자를 볼 때 **비었는지 먼저** 본다. 정본이 이 자리에서 결함을 냈다 —
/// 파이썬에서 `"" in _BOX_TOP` 은 `True` 라(빈 문자열은 모든 문자열의 부분문자열)
/// 멀티라인 프롬프트 **중간의 빈 줄**이 거짓 top 으로 잡혔고, 그러면 커서 줄만
/// 인계됐다(2026-07-16). Rust 에서는 `Option<char>` 이 그 함정을 타입으로 막지만,
/// 같은 판정을 지키려면 빈 줄에서 **아무 결정도 하지 않아야** 한다.
fn box_bounds(lines: &[String], cursor_y: usize) -> (Option<usize>, Option<usize>) {
    let mut top = None;
    for i in (0..=cursor_y).rev() {
        if i != cursor_y && is_edge_rule(&lines[i]) {
            top = Some(i);
            break;
        }
        // 여기는 정본이 `lstrip()`(모든 공백)을 쓴다 — 아래 블록 탐색의
        // `lstrip("\xa0 ")` 와 다르다. 다르게 옮기면 탭이 든 줄에서 갈린다.
        let Some(c) = lines[i].trim_start().chars().next() else {
            continue;
        };
        if BOX_TOP.contains(&c) {
            top = Some(i);
            break;
        }
        if BOX_BOTTOM.contains(&c) && i != cursor_y {
            break;
        }
    }
    let mut bottom = None;
    for i in cursor_y..lines.len() {
        if i != cursor_y && is_edge_rule(&lines[i]) {
            bottom = Some(i);
            break;
        }
        let Some(c) = lines[i].trim_start().chars().next() else {
            continue;
        };
        if BOX_BOTTOM.contains(&c) {
            bottom = Some(i);
            break;
        }
        if BOX_TOP.contains(&c) && i != cursor_y {
            break;
        }
    }
    (top, bottom)
}

/// 입력 구획이 화면에서 차지하는 **행 범위** `(위, 아래)`(양끝 포함) — 정본
/// `claude.claude_input_region`(pytmux-851). [`input_text`] 와 **같은 탐색**이 찾은 자리다:
/// 박스면 위아래 경계 행 그 자체(박스가 비어도 경계는 있다), 경계가 없으면(busy·큐 대기) 마커로
/// 찾은 프롬프트 블록의 첫·끝 행, 못 찾으면 `None`.
pub fn input_region(lines: &[String], cursor_y: Option<usize>) -> Option<(usize, usize)> {
    if lines.is_empty() {
        return None;
    }
    let cursor_y = match cursor_y {
        Some(c) if c < lines.len() => c,
        _ => find_anchor(lines)?,
    };
    let (top, bottom) = box_bounds(lines, cursor_y);
    if clipped(lines, top, bottom) {
        return None;
    }
    match (top, bottom) {
        (Some(t), Some(b)) if t < b => Some((t, b)),
        _ => {
            let rows = prompt_block_rows(lines, cursor_y)?;
            Some((*rows.first()?, *rows.last()?))
        }
    }
}

/// 패널 화면 행에서 **라이브 입력박스의 지금 텍스트**를 뽑는다(best-effort).
///
/// `wrap` 은 서버가 `screen` 프레임에 실어 보내는 값 **그대로**다 — 자동 줄바꿈으로
/// **다음 행으로 넘어가는** 행 인덱스(서버 `model.render._last_wrap`). 행 `i` 가 들어
/// 있으면 행 `i+1` 을 개행 없이 잇는다. 하드 개행(`Shift+Enter`)과 갈리는 유일한
/// 자리다.
///
/// ★ 종전에는 「윗줄에 이어 붙는 행」으로 읽었다(정본도 같았다) — 서버 값과 한 칸
/// 어긋나 넘어간 자리에 개행이 끼었다(pytmux-852). 지금은 정본과 함께 서버 규약 하나다.
///
/// Claude 가 스스로 접은 행(단말 wrap 표식 없음 · pytmux-942)은 정본 `fold_join` 과 같은 판정으로 잇는다 —
/// 접힌 공백은 공백, 꽉 찬 행은 빈 이음이다. 반환값 세 가지의 뜻은 모듈 문서 참조.
pub fn input_text(lines: &[String], wrap: &[usize], cursor_y: Option<usize>) -> Option<String> {
    scrape(lines, wrap, cursor_y, false)
}

/// [`input_text`] 와 같은 긁기인데 Claude 가 접은 자리마다 **행을 나눈** 글(정본 `fold_rows_text`) — 통째
/// 대체가 `End`·`Ctrl+U` 횟수를 화면 행으로 세게 쓴다(그 두 키는 접힌 행 단위다 · pytmux-942).
pub fn input_rows_text(lines: &[String], wrap: &[usize], cursor_y: Option<usize>) -> Option<String> {
    scrape(lines, wrap, cursor_y, true)
}

fn scrape(lines: &[String], wrap: &[usize], cursor_y: Option<usize>, rows_mode: bool) -> Option<String> {
    if lines.is_empty() {
        return None;
    }
    let cursor_y = match cursor_y {
        Some(c) if c < lines.len() => c,
        _ => find_anchor(lines)?,
    };
    let (top, bottom) = box_bounds(lines, cursor_y);
    if clipped(lines, top, bottom) {
        return None; // 넘친 입력 — 보이는 조각을 글로 내지 않는다(정본 `clipped`)
    }
    let rows: Vec<usize> = match (top, bottom) {
        (Some(t), Some(b)) if t < b => (t + 1..b).collect(),
        // 박스를 못 찾음 — 마커로 논리 프롬프트 블록을 찾는다. 그것도 없으면 입력줄이
        // 아니므로 **긁지 않는다**(호출부가 초안으로 떨어진다).
        _ => prompt_block_rows(lines, cursor_y)?,
    };
    if rows.is_empty() {
        return Some(String::new());
    }
    let mut parts: Vec<String> = Vec::new();
    // 접는 폭(pytmux-942 · 정본 `claude_input_map`) — 박스면 위 경계 행이 패널 폭을 다 덮는다. 경계가
    // 없는 블록(busy)은 폭을 모른다(문자열 행 — 정본도 접힘을 안 본다).
    let pane_cols = match (top, bottom) {
        (Some(t), Some(b)) if t < b => crate::compose::display_width(lines[t].trim_end()),
        _ => 0,
    };
    let mut origin = 0usize;
    let mut upper: Option<(usize, usize, usize)> = None;
    // 연속 줄에서 떼어낼 **정렬 들여쓰기 폭**. 첫 줄에서 학습한다 — 연속 줄은 첫 줄의
    // 텍스트 시작 열에 맞춰 들여써지므로, 첫 줄이 마커·패딩으로 소비한 폭이 곧 그 값이다.
    // 종전 정본은 2칸으로 못박아, 세로 테두리가 없어 바깥 패딩이 안쪽에 남는 현행 UI 에서
    // 한 칸이 덜 떼여 둘째 줄부터 공백이 붙어 나왔다(2026-07-16).
    let mut indent = 2usize;
    for (k, &ri) in rows.iter().enumerate() {
        let inner = box_inner(&lines[ri]);
        if k == 0 {
            let t = lstrip_pad(&inner);
            // 마커와 **그 뒤 한 칸**을 뗀다. 안 떼면 시드에 `❯` 가 딸려 온다.
            let t = match t.chars().next() {
                Some(c) if PROMPT_MARK.contains(&c) => {
                    let rest = &t[c.len_utf8()..];
                    match rest.chars().next() {
                        Some(p) if is_pad(p) => &rest[p.len_utf8()..],
                        _ => rest,
                    }
                }
                _ => t,
            };
            // 폭은 **문자 수**로 센다(바이트로 세면 한글이 섞인 줄에서 어긋난다).
            indent = inner.chars().count().saturating_sub(t.chars().count());
            origin = col_of(&lines[ri], inner_start(&lines[ri]) + indent);
            let body = t.trim_end();
            upper = Some(fold_upper(body, crate::compose::display_width(body), None));
            parts.push(body.to_owned());
            continue;
        }
        // 연속 줄: 정렬용 들여쓰기(indent 칸까지)만 떼고 잇는다. 그 이상은 사용자가 친
        // 것이므로 **보존한다**(붙여넣은 코드 블록 등).
        let chars: Vec<char> = inner.chars().collect();
        let mut j = 0;
        while j < indent && j < chars.len() && chars[j] == ' ' {
            j += 1;
        }
        let body: String = chars[j..].iter().collect();
        let body = body.trim_end();
        let start = col_of(&lines[ri], inner_start(&lines[ri]) + j);
        // 묻는 것은 **윗행**이다 — 윗행이 이 행으로 넘어왔으면 개행 없이 잇는다. 아니면 Claude 가 스스로
        // 접은 자리인지 본다(pytmux-942 · 정본 `_fold_between`).
        let fw = fold_width(pane_cols, origin);
        let fold = if rows_mode || start != origin || body.is_empty() {
            None
        } else {
            let w = crate::compose::display_width;
            let first = body.chars().next().map_or(0, |c| w(&c.to_string()));
            let word = body.split(' ').next().map_or(0, w);
            upper.and_then(|u| fold_join(u, word, first, fw))
        };
        let soft = ri > 0 && wrap.contains(&(ri - 1));
        // 꽉 찬 윗행 뒤 낱말 접힘 = 숨은 공백(pytmux-948) — 이 행의 폭은 그 공백만큼 넓다(wrap-ansi 셈).
        let hidden = !soft && fold == Some(" ") && upper.is_some_and(|u| u.0 >= fw);
        let carry = if soft || fold == Some("") { upper.map(|u| u.2) } else { None };
        parts.push(if soft {
            body.to_owned()
        } else if let Some(sep) = fold {
            format!("{sep}{body}")
        } else {
            format!("\n{body}")
        });
        let width = (start + crate::compose::display_width(body)).saturating_sub(origin) + usize::from(hidden);
        upper = Some(fold_upper(body, width, carry));
    }
    let text = parts.concat();
    if is_placeholder(text.trim()) {
        return Some(String::new());
    }
    Some(text)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn lines(raw: &[&str]) -> Vec<String> {
        raw.iter().map(|s| (*s).to_owned()).collect()
    }

    #[test]
    fn nothing_to_scrape_is_not_the_same_as_an_empty_box() {
        // ★ 이 구분이 이 모듈의 계약이다. 뭉치면 **빈 입력칸이 지난 초안을 되살린다**.
        assert_eq!(input_text(&lines(&[]), &[], None), None, "빈 화면");
        assert_eq!(
            input_text(&lines(&["────────────", "❯", "────────────"]), &[], Some(1)),
            Some(String::new()),
            "빈 입력칸"
        );
    }

    #[test]
    fn the_prompt_marker_and_its_padding_are_stripped() {
        // 최신 Claude 는 마커 뒤에 **비분리공백**을 쓴다. 보통 공백만 떼면 한 칸이 남는다.
        let nbsp = lines(&["──────", "❯\u{a0}hello", "──────"]);
        assert_eq!(input_text(&nbsp, &[], Some(1)), Some("hello".to_owned()));
    }

    #[test]
    fn a_footer_hint_is_not_part_of_the_input() {
        // 힌트 줄이 블록에 들려 오면 작성창에 안내문이 딸려 온다.
        assert!(footer_hint("? for shortcuts"));
        assert!(footer_hint("shift + tab to cycle"));
        assert!(footer_hint("ctrl+c to quit"));
        assert!(footer_hint("esc to interrupt"));
        assert!(!footer_hint("shifting tabs by hand"), "낱말만 겹치는 줄");
    }

    #[test]
    fn a_line_of_dashes_is_a_rule_but_two_dashes_are_not() {
        assert!(is_box_rule("────"));
        assert!(is_box_rule("---"));
        assert!(!is_box_rule("--"), "본문의 `--` 를 구획선으로 보면 안 된다");
        assert!(!is_box_rule("- 목록 항목"));
    }

    /// fullscreen 의 «N more» 경계(실측 §4) — 경계로 보되 넘친 입력이라 긁지 않는다.
    #[test]
    fn a_more_rule_is_an_edge_and_means_clipped() {
        assert!(is_more_rule("─── ↑ 19 more ───"));
        assert!(is_more_rule("  ──────── ↓ 10 more ─"));
        assert!(is_more_rule("─── ↑ 3 more"));
        assert!(!is_more_rule("─── ↑ more ───"), "줄 수가 없다");
        assert!(!is_more_rule("─── ↑ 3more ───"), "숫자와 more 사이 공백");
        assert!(!is_more_rule("↑ 19 more"), "앞 구획선이 없다");
        assert!(!is_more_rule("────────"));
        let screen = lines(&["⏺ 이전", "", "❯\u{a0}지난 프롬프트", "", "─── ↑ 19 more ───", "  line 19",
            "────────", "  ? for shortcuts"]);
        assert_eq!(input_text(&screen, &[], Some(5)), None, "이력의 ❯ 를 집으면 안 된다");
        assert_eq!(input_region(&screen, Some(5)), None);
        // default 렌더러 — 아래 경계만 보이고 위 경계가 화면 위(마커가 0행에 걸려도).
        let screen = lines(&["❯\u{a0}line 00", "  line 01", "", "  line 03", "────────"]);
        assert_eq!(input_text(&screen, &[], Some(3)), None);
        assert_eq!(input_text(&screen, &[], Some(0)), None);
    }

    #[test]
    fn claude_folds_read_as_spaces_but_rows_text_keeps_one_line_per_row() {
        // pytmux-942 — Claude 가 스스로 접은 긴 줄(실측 108열). 시드는 원 버퍼(공백) · 통째 대체의 셈은 화면 행.
        let lorem = "Lorem ipsum dolor sit amet consectetur adipiscing elit sed do eiusmod tempor \
                     incididunt ut labore et dolore magna aliqua Ut enim ad minim veniam";
        let rule = "─".repeat(108);
        let screen = vec![
            String::new(),
            rule.clone(),
            format!("❯\u{a0}{}", &lorem[..100]),
            format!("  {}", &lorem[101..]),
            rule,
        ];
        assert_eq!(input_text(&screen, &[], Some(3)).as_deref(), Some(lorem));
        let rows = format!("{}\n{}", &lorem[..100], &lorem[101..]);
        assert_eq!(input_rows_text(&screen, &[], Some(3)), Some(rows));
        // 대조군 — 짧은 줄 뒤 진짜 줄바꿈은 그대로.
        let short = vec!["─".repeat(108), "❯\u{a0}short".to_owned(), "  next".to_owned(), "─".repeat(108)];
        assert_eq!(input_text(&short, &[], Some(2)).as_deref(), Some("short\nnext"));
    }

    #[test]
    fn a_full_row_hides_the_space_between_words_and_it_is_read_back() {
        // pytmux-948 — 실측(108열 · W=104 · v2.1.337 · 코멘트 251577 의 9x 원 화면): 2행 `… eiusmod tempor`
        // 가 정확히 104칸이고 사이 공백은 화면에 없다(Claude 가 접힌 행을 trimStart 로 그린다).
        let lorem = "Lorem ipsum dolor sit amet consectetur adipiscing elit sed do eiusmod tempor \
                     incididunt ut labore et dolore magna aliqua Ut enim ad minim veniam";
        let raw = format!("{lorem} Lorem amet consectetur adipiscing elit sed do eiusmod tempor \
                           incididunt ut labore et dolore magna aliqua Ut enim ad minim veniam");
        let rule = "─".repeat(108);
        let row2 = &raw[101..205];
        assert_eq!(row2.chars().count(), 104, "표본 2행이 꽉 찬 행이어야 한다");
        let screen = vec![
            String::new(),
            rule.clone(),
            format!("❯\u{a0}{}", &raw[..100]),
            format!("  {row2}"),
            format!("  {}", &raw[206..]),
            rule,
        ];
        assert_eq!(input_text(&screen, &[], Some(4)).as_deref(), Some(raw.as_str()));
        let rows = format!("{}\n{}\n{}", &raw[..100], row2, &raw[206..]);
        assert_eq!(input_rows_text(&screen, &[], Some(4)), Some(rows));
    }

    #[test]
    fn a_long_word_cut_by_cells_still_joins_with_nothing() {
        // 대조군(pytmux-948) — 폭(36)보다 긴 낱말은 칸으로 잘린다: 합친 낱말이 폭을 넘으면 자름이다.
        let rule = "─".repeat(40);
        let cut = vec![rule.clone(), format!("❯\u{a0}{}", "x".repeat(36)), format!("  {}", "x".repeat(20)),
                       rule.clone()];
        assert_eq!(input_text(&cut, &[], Some(2)), Some("x".repeat(56)));
        // 넓은 글자로 꽉 찬 행 · 낱말 경계 — 숨은 공백(합친 낱말이 폭 이하).
        let first = "가나다라마 가나다라마 가나다라 가나a";
        let wide = vec![rule.clone(), format!("❯\u{a0}{first}"), "  라마".to_owned(), rule.clone()];
        assert_eq!(crate::compose::display_width(&first), 36);
        assert_eq!(input_text(&wide, &[], Some(2)), Some(format!("{first} 라마")));
        // 공백으로 시작하는 아랫행은 접힌 행이 아니다(접힌 행은 머리 공백을 안 그린다) — 진짜 줄바꿈.
        let indented = vec![rule.clone(), format!("❯\u{a0}{}", "x".repeat(36)), "   tail".to_owned(), rule.clone()];
        assert_eq!(input_text(&indented, &[], Some(2)), Some(format!("{}\n tail", "x".repeat(36))));
        // 숨은 공백 뒤에서 시작한 긴 낱말은 폭 − 1 칸을 채운다 — 윗행에 사이 공백이 있으면 숨은 공백.
        let long_after = vec![rule.clone(), format!("❯\u{a0}{} abcde", "w".repeat(30)),
                              format!("  {}", "x".repeat(35)), format!("  {} end", "x".repeat(5)), rule.clone()];
        assert_eq!(input_text(&long_after, &[], Some(3)),
                   Some(format!("{} abcde {} end", "w".repeat(30), "x".repeat(40))));
        // 대조군 — 잘려 넘어온 긴 낱말의 꼬리가 폭 − 1 칸이어도 윗행이 통째로 그 낱말이면 자름.
        let tail = vec![rule.clone(), format!("❯\u{a0}a {}", "y".repeat(34)), format!("  {}", "y".repeat(36)),
                        format!("  {}", "y".repeat(35)), rule];
        assert_eq!(input_text(&tail, &[], Some(3)), Some(format!("a {}", "y".repeat(105))));
    }

}
