//! 파이썬 글 함수의 뜻을 그대로 옮긴 도우미(`str.splitlines` · `strip` · `round` …).

/// 파이썬 `str.isspace` — Rust `is_whitespace` 에 `\x1c`–`\x1f` 를 더한 것이다.
pub fn is_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

pub fn strip(s: &str) -> &str {
    s.trim_matches(is_space)
}

pub fn lstrip(s: &str) -> &str {
    s.trim_start_matches(is_space)
}

pub fn rstrip(s: &str) -> &str {
    s.trim_end_matches(is_space)
}

/// 파이썬 `str.splitlines()`.
pub fn splitlines(s: &str) -> Vec<&str> {
    let mut out = Vec::new();
    let mut from = 0;
    let mut it = s.char_indices().peekable();
    while let Some((i, c)) = it.next() {
        let mut end = i + c.len_utf8();
        match c {
            '\r' => {
                if let Some((j, '\n')) = it.peek().copied() {
                    it.next();
                    end = j + 1;
                }
            }
            '\n' | '\u{b}' | '\u{c}' | '\u{1c}'..='\u{1e}' | '\u{85}' | '\u{2028}' | '\u{2029}' => {}
            _ => continue,
        }
        out.push(&s[from..i]);
        from = end;
    }
    if from < s.len() {
        out.push(&s[from..]);
    }
    out
}

/// 파이썬 `" ".join(s.split())`.
pub fn squeeze(s: &str) -> String {
    s.split(is_space).filter(|w| !w.is_empty()).collect::<Vec<_>>().join(" ")
}

/// 앞에서 글자 `n` 개(파이썬 `s[:n]`).
pub fn head(s: &str, n: usize) -> &str {
    s.char_indices().nth(n).map_or(s, |(i, _)| &s[..i])
}

/// 길면 `n` 글자에서 자르고 `…` 를 단다.
pub fn clip(s: &str, n: usize) -> String {
    let cut = head(s, n);
    if cut.len() == s.len() { s.to_owned() } else { format!("{cut}…") }
}

/// C0 · DEL · C1 제어문자인가(단말에 그대로 그리면 안 되는 글자).
pub fn is_ctrl(c: char) -> bool {
    (c as u32) < 0x20 || (0x7f..=0x9f).contains(&(c as u32))
}