//! 스크롤백 검색의 짝 맞추기. 정본 `model.compile_search`·`search_spans`.
//!
//! 검색어는 글자 그대로이고, `re:` 접두가 붙으면 정규식이다(엔진은 `rx.rs`). 둘 다 대소문자를
//! 무시한다.

use super::rx::{Rx, fold};

/// 검색어가 이것으로 시작하면 나머지는 정규식이다.
pub const SEARCH_REGEX_PREFIX: &str = "re:";
/// 정규식 길이 상한(글자 수).
pub const SEARCH_MAX_PATTERN: usize = 200;

/// 표시 글은 정본 `compile_search` 의 둘째 값과 같다(정본에 없는 `RegexUnsupported` 만 우리 것).
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum SearchError {
    Empty,
    TooLong,
    /// 파이썬은 받지만 여기 엔진에 없는 문법(역참조·전후방 탐색·소유 수량자·`\N{}`·묶음 플래그 등).
    RegexUnsupported,
    /// 틀린 식. 글은 파이썬 `str(re.error)` 그대로다.
    BadPattern(String),
    /// 되풀이를 펼친 프로그램이 상한을 넘었다.
    TooComplex,
}

impl std::fmt::Display for SearchError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(match self {
            SearchError::Empty => "empty",
            SearchError::TooLong => "too long",
            SearchError::RegexUnsupported => {
                "unsupported regex syntax (backreference, lookaround, possessive, flag group)"
            }
            SearchError::BadPattern(why) => why,
            SearchError::TooComplex => "too complex",
        })
    }
}

impl std::error::Error for SearchError {}

#[derive(Clone, PartialEq, Eq, Debug)]
enum Kind {
    /// 접은 글자들.
    Text(Vec<char>),
    Regex(Rx),
}

#[derive(Clone, PartialEq, Eq, Debug)]
pub struct Matcher {
    kind: Kind,
}

impl Matcher {
    pub fn new(query: &str) -> Result<Matcher, SearchError> {
        let kind = match query.strip_prefix(SEARCH_REGEX_PREFIX) {
            Some("") => return Err(SearchError::Empty),
            Some(pat) if pat.chars().count() > SEARCH_MAX_PATTERN => return Err(SearchError::TooLong),
            Some(pat) => Kind::Regex(Rx::new(pat)?),
            None => Kind::Text(query.chars().map(fold).collect()),
        };
        Ok(Matcher { kind })
    }

    /// 맞은 곳 `(시작, 끝)` 바이트 자리들. 서로 겹치지 않고, 빈 일치는 없다.
    pub fn spans(&self, text: &str) -> Vec<(usize, usize)> {
        match &self.kind {
            Kind::Regex(rx) => rx.spans(text, usize::MAX),
            Kind::Text(needle) => {
                let mut out = Vec::new();
                let mut from = 0;
                while let Some(hit) = find_text(needle, text, from) {
                    from = hit.1;
                    out.push(hit);
                }
                out
            }
        }
    }

    /// 비지 않은 일치가 하나라도 있나.
    pub fn is_match(&self, text: &str) -> bool {
        match &self.kind {
            Kind::Regex(rx) => !rx.spans(text, 1).is_empty(),
            Kind::Text(needle) => find_text(needle, text, 0).is_some(),
        }
    }
}

/// `text[at..]` 가 `needle` 로 시작하면 그 끝 자리.
fn text_at(needle: &[char], text: &str, at: usize) -> Option<usize> {
    let mut it = text.get(at..)?.char_indices();
    let mut end = at;
    for &n in needle {
        let (i, c) = it.next()?;
        if fold(c) != n {
            return None;
        }
        end = at + i + c.len_utf8();
    }
    Some(end)
}

fn find_text(needle: &[char], text: &str, from: usize) -> Option<(usize, usize)> {
    let first = *needle.first()?;
    text.get(from..)?
        .char_indices()
        .filter(|&(_, c)| fold(c) == first)
        .find_map(|(i, _)| text_at(needle, text, from + i).map(|end| (from + i, end)))
}
