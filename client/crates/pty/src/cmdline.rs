//! Windows 명령줄 — 인자를 한 줄로 잇기(`subprocess.list2cmdline`)와 쪼개기
//! (정본 `proc.split_win_cmdline` = `CommandLineToArgvW`). 순수 함수라 어느 OS 에서나 잰다.

/// argv 를 C 런타임 규칙의 한 줄로 잇는다.
pub fn join<S: AsRef<str>>(argv: &[S]) -> String {
    // pytmux-1077 — `[cmd.exe, "/s", "/c"|"/k", "\"<명령>\""]` 꼴은 날것으로 잇는다(정본
    // `proc.win_cmdline`): cmd.exe 는 C 런타임 규약을 몰라 안쪽 따옴표가 `\"` 로 바뀌면 못 읽는다.
    if let [exe, s, flag, tail] = argv {
        let (exe, s, flag, tail) = (exe.as_ref(), s.as_ref(), flag.as_ref(), tail.as_ref());
        if crate::shell::is_cmd_exe(exe)
            && s.eq_ignore_ascii_case("/s")
            && (flag.eq_ignore_ascii_case("/c") || flag.eq_ignore_ascii_case("/k"))
            && tail.len() >= 2
            && tail.starts_with('"')
            && tail.ends_with('"')
        {
            return format!("\"{exe}\" {s} {flag} {tail}");
        }
    }
    let mut out = String::new();
    for (i, arg) in argv.iter().enumerate() {
        let arg = arg.as_ref();
        if i > 0 {
            out.push(' ');
        }
        let quote = arg.is_empty() || arg.contains([' ', '\t']);
        if quote {
            out.push('"');
        }
        let mut slashes = 0usize;
        for c in arg.chars() {
            match c {
                '\\' => slashes += 1,
                '"' => {
                    push_slashes(&mut out, slashes * 2 + 1);
                    slashes = 0;
                    out.push('"');
                }
                _ => {
                    push_slashes(&mut out, slashes);
                    slashes = 0;
                    out.push(c);
                }
            }
        }
        push_slashes(&mut out, slashes);
        if quote {
            // 닫는 따옴표 앞의 역슬래시는 두 배여야 글자로 남는다.
            push_slashes(&mut out, slashes);
            out.push('"');
        }
    }
    out
}

fn push_slashes(out: &mut String, n: usize) {
    out.extend(std::iter::repeat_n('\\', n));
}

/// 명령줄 한 줄을 argv 로 쪼갠다.
///
/// argv[0] 은 따옴표만 본다. 나머지는 역슬래시 2n + `"` = n 개와 따옴표 토글, 2n+1 + `"` = n 개와
/// 글자 `"`, 따옴표 안의 `""` = 글자 `"`.
pub fn split(line: &str) -> Vec<String> {
    let s: Vec<char> = line.chars().collect();
    let blank = |c: char| c == ' ' || c == '\t';
    let at = |i: usize| s.get(i).copied();
    let mut out = Vec::new();
    let mut i = 0;
    while at(i).is_some_and(blank) {
        i += 1;
    }
    match at(i) {
        None => return out,
        Some('"') => {
            i += 1;
            let mut first = String::new();
            loop {
                match at(i) {
                    None => {
                        out.push(first);
                        return out;
                    }
                    Some('"') => break,
                    Some(c) => first.push(c),
                }
                i += 1;
            }
            i += 1;
            out.push(first);
        }
        Some(_) => {
            let mut first = String::new();
            while let Some(c) = at(i).filter(|&c| !blank(c)) {
                first.push(c);
                i += 1;
            }
            out.push(first);
        }
    }
    loop {
        while at(i).is_some_and(blank) {
            i += 1;
        }
        if at(i).is_none() {
            return out;
        }
        let mut cur = String::new();
        let mut quoted = false;
        while let Some(c) = at(i) {
            if c == '\\' {
                let start = i;
                while at(i) == Some('\\') {
                    i += 1;
                }
                let n = i - start;
                if at(i) == Some('"') {
                    push_slashes(&mut cur, n / 2);
                    if n % 2 == 1 {
                        cur.push('"');
                        i += 1;
                    }
                } else {
                    push_slashes(&mut cur, n);
                }
                continue;
            }
            if c == '"' {
                if quoted && at(i + 1) == Some('"') {
                    cur.push('"');
                    i += 2;
                    continue;
                }
                quoted = !quoted;
                i += 1;
                continue;
            }
            if blank(c) && !quoted {
                break;
            }
            cur.push(c);
            i += 1;
        }
        out.push(cur);
    }
}
