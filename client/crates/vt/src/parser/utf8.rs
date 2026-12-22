//! 증분 UTF-8 디코더 — 정본의 `codecs.getincrementaldecoder("utf-8")("replace")` 와 같은 답.
//!
//! 깨진 자리의 U+FFFD 개수도 같다: 둘 다 «잘못된 가장 긴 앞토막 하나 = U+FFFD 하나» 규칙이다.
//! 읽기 경계에서 끊긴 글자(최대 3바이트)는 다음 조각까지 들고 있는다.

use std::borrow::Cow;

#[derive(Debug, Default, Clone)]
pub(super) struct Utf8Decoder {
    /// 아직 끝나지 않은 글자의 앞 바이트(유효한 앞토막일 때만 · 최대 3바이트).
    pending: Vec<u8>,
}

impl Utf8Decoder {
    pub(super) fn reset(&mut self) {
        self.pending.clear();
    }

    /// `data` 를 글로 푼다. 이월도 깨진 바이트도 없으면 복사하지 않는다.
    pub(super) fn decode<'a>(&mut self, data: &'a [u8]) -> Cow<'a, str> {
        if self.pending.is_empty() {
            if let Ok(s) = std::str::from_utf8(data) {
                return Cow::Borrowed(s);
            }
            let mut out = String::with_capacity(data.len());
            self.push_lossy(data, &mut out);
            return Cow::Owned(out);
        }
        let mut joined = std::mem::take(&mut self.pending);
        joined.extend_from_slice(data);
        let mut out = String::with_capacity(joined.len());
        self.push_lossy(&joined, &mut out);
        Cow::Owned(out)
    }

    fn push_lossy(&mut self, mut rest: &[u8], out: &mut String) {
        loop {
            match std::str::from_utf8(rest) {
                Ok(s) => {
                    out.push_str(s);
                    return;
                }
                Err(e) => {
                    let (good, bad) = rest.split_at(e.valid_up_to());
                    // 앞부분은 `valid_up_to` 가 보증하므로 여기서 대체 문자가 생기지 않는다.
                    out.push_str(&String::from_utf8_lossy(good));
                    match e.error_len() {
                        Some(n) => {
                            out.push('\u{FFFD}');
                            rest = bad.get(n..).unwrap_or(&[]);
                        }
                        None => {
                            self.pending.extend_from_slice(bad);
                            return;
                        }
                    }
                }
            }
        }
    }
}
