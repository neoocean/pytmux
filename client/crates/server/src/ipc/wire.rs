//! 첫 프레임 읽기와 신뢰할 수 없는 값의 검사 — 정본 `protocol.read_msg`·`clamp_dim`·`serverio._cell_px_of`.
//!
//! 인증 뒤의 읽기·쓰기는 `proto::framing` 을 그대로 쓴다. 첫 프레임만 따로 읽는 까닭: 그쪽의 시한은
//! 「마지막 바이트 뒤로 흐른 시간」이라, 한 바이트씩 흘리는 상대는 끝없이 붙잡을 수 있다. 인증 전에는
//! **전체** 시한이 있어야 한다.

use std::io::{self, Read};
use std::time::{Duration, Instant};

use proto::transport::Stream;
use serde_json::{Map, Value};

/// 셀 픽셀 크기의 상한(정본 `_MAX_CELL_PX`).
pub const MAX_CELL_PX: i64 = 512;

/// 프레임 하나를 `deadline` 까지 읽는다. 끊김·시한·상한 초과·JSON 아님은 모두 `None`(= 연결을 닫는다).
pub fn read_frame_by(stream: &mut Stream, limit: usize, deadline: Instant) -> Option<Value> {
    let mut header = [0u8; 4];
    fill(stream, &mut header, deadline).ok()?;
    let len = u32::from_be_bytes(header) as usize;
    if len > limit {
        return None;
    }
    let mut payload = vec![0u8; len];
    fill(stream, &mut payload, deadline).ok()?;
    serde_json::from_slice(&payload).ok()
}

fn fill(stream: &mut Stream, buf: &mut [u8], deadline: Instant) -> io::Result<()> {
    let mut at = 0;
    while at < buf.len() {
        let left = deadline.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Err(io::ErrorKind::TimedOut.into());
        }
        match stream.set_read_timeout(Some(left.max(Duration::from_millis(1)))) {
            // macOS 는 상대가 답하고 닫은 소켓에 이 오류를 준다. 남은 바이트는 안 기다리고 읽힌다.
            Err(e) if cfg!(target_os = "macos") && e.kind() == io::ErrorKind::InvalidInput => {}
            r => r?,
        }
        match stream.read(&mut buf[at..]) {
            Ok(0) => return Err(io::ErrorKind::UnexpectedEof.into()),
            Ok(n) => at += n,
            Err(e) if e.kind() == io::ErrorKind::Interrupted || proto::framing::is_timeout(&e) => {}
            Err(e) => return Err(e),
        }
    }
    Ok(())
}

/// 값을 프레임 바이트로(정본 `frame_msg`).
pub fn encode_frame<T: serde::Serialize>(value: &T) -> Result<Vec<u8>, proto::framing::FrameError> {
    let mut out = Vec::new();
    proto::framing::write_frame(&mut out, value)?;
    Ok(out)
}

/// 길이가 다르면 바로 거짓이고, 같으면 어디서 달라졌는지 시간으로 드러내지 않는다
/// (정본 `hmac.compare_digest`).
pub fn constant_time_eq(a: &str, b: &str) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let diff = a
        .bytes()
        .zip(b.bytes())
        .fold(0u8, |acc, (x, y)| std::hint::black_box(acc | (x ^ y)));
    std::hint::black_box(diff) == 0
}

/// 클라가 보낸 치수를 `[lo, hi]` 로 자른다. 정수로 못 읽으면 `default`. 정본의 `int(val)` 과 같게
/// 소수는 0 쪽으로 버리고, 숫자 문자열과 bool 도 받는다.
pub fn clamp_dim(value: Option<&Value>, lo: u16, hi: u16, default: u16) -> u16 {
    let n = match value {
        Some(Value::Bool(b)) => i128::from(*b),
        // f64 → i128 은 넘치면 끝값으로 붙는다.
        Some(Value::Number(n)) => match (n.as_i64(), n.as_u64(), n.as_f64()) {
            (Some(i), _, _) => i.into(),
            (_, Some(u), _) => u.into(),
            (_, _, Some(f)) => f as i128,
            _ => return default,
        },
        Some(Value::String(s)) => match python_int(s) {
            Some(n) => n,
            None => return default,
        },
        _ => return default,
    };
    n.clamp(lo.into(), hi.into()) as u16
}

/// 파이썬 `int(str)` 의 십진수 문법: 양끝 공백, 부호 하나, 숫자 사이의 밑줄 하나.
fn python_int(s: &str) -> Option<i128> {
    let s = s.trim();
    let (neg, digits) = match s.as_bytes().first()? {
        b'-' => (true, &s[1..]),
        b'+' => (false, &s[1..]),
        _ => (false, s),
    };
    let mut n: i128 = 0;
    for part in digits.split('_') {
        if part.is_empty() || !part.bytes().all(|b| b.is_ascii_digit()) {
            return None;
        }
        for b in part.bytes() {
            n = n.saturating_mul(10).saturating_add((b - b'0').into());
        }
    }
    Some(if neg { -n } else { n })
}

/// hello·resize 의 `cw`·`ch`(장치 픽셀 셀 크기). 둘 다 1..=512 의 정수일 때만 준다.
pub fn cell_px(msg: &Map<String, Value>) -> Option<(u16, u16)> {
    let one = |k: &str| {
        let n = msg.get(k)?.as_i64()?;
        (1..=MAX_CELL_PX).contains(&n).then_some(n as u16)
    };
    Some((one("cw")?, one("ch")?))
}
