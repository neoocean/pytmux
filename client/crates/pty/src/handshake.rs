//! 번들 OpenConsole 의 시작 핸드셰이크(DA1) — 순수 판정(정본 `conpty.HANDSHAKE_DA1_*`).
//!
//! 번들 호스트는 **첫 콘솔 클라가 붙을 때** `ESC[1t ESC[c ESC[?1004h ESC[?9001h` 를 내고 DA1
//! 답을 약 3초 기다린다. 그 질의는 자식의 것이 아니라 호스트의 것이다. 그래서 **물었을 때 ·
//! 기다리는 동안 · 한 번만** 답하고, 답한 질의는 스트림에서 걷는다(남겨 두면 패널 파서가 두
//! 번째로 답하고 그 답이 셸의 키 입력이 된다 · pytmux-908·919).

/// 우리 답(VT102 — 패널 파서가 앱에게 하는 답과 같다).
pub const DA1_REPLY: &[u8] = b"\x1b[?6c";
/// 이것이 보이면 호스트가 핸드셰이크를 지나간 것이다(질의는 그 앞에만 온다).
pub const PAST: &[u8] = b"\x1b[?9001h";
/// 늦은 질의를 걷는 창의 상한(바이트).
pub const STRIP_MAX: usize = 4096;

const QUERIES: [&[u8]; 2] = [b"\x1b[c", b"\x1b[0c"];

fn find(hay: &[u8], needle: &[u8]) -> Option<usize> {
    hay.windows(needle.len()).position(|w| w == needle)
}

/// 가장 앞의 DA1 질의 `(시작, 끝)`.
pub fn find_query(buf: &[u8]) -> Option<(usize, usize)> {
    QUERIES
        .iter()
        .filter_map(|q| find(buf, q).map(|i| (i, i + q.len())))
        .min_by_key(|hit| hit.0)
}

/// 출력 머리를 보고 내린 판정.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Verdict {
    /// 물었다 — 답하고, 이 바이트(질의를 걷은 것)를 첫 read 로 돌려준다.
    Answer(Vec<u8>),
    /// 질의 없이 지나갔다.
    NotAsked,
    /// 아직 모른다 — 더 본다.
    More,
}

pub fn judge(head: &[u8]) -> Verdict {
    if let Some((a, b)) = find_query(head) {
        let mut rest = head[..a].to_vec();
        rest.extend_from_slice(&head[b..]);
        return Verdict::Answer(rest);
    }
    if find(head, PAST).is_some() {
        Verdict::NotAsked
    } else {
        Verdict::More
    }
}

/// 시한 안에 못 본 질의를 뒤늦게 걷는다. 답은 하지 않는다 — 늦은 답은 셸의 타이핑이 된다.
#[derive(Clone, Debug, Default)]
pub struct LateStrip {
    active: bool,
    seen: usize,
}

impl LateStrip {
    pub fn armed() -> Self {
        LateStrip {
            active: true,
            seen: 0,
        }
    }

    pub fn is_active(&self) -> bool {
        self.active
    }

    /// 걷을 구간 `(시작, 끝)`. 핸드셰이크가 지나갔거나 상한을 넘으면 스스로 꺼진다.
    pub fn cut(&mut self, data: &[u8]) -> Option<(usize, usize)> {
        if !self.active {
            return None;
        }
        self.seen = self.seen.saturating_add(data.len());
        let past = find(data, PAST);
        if past.is_some() || self.seen >= STRIP_MAX {
            self.active = false;
        }
        let hit = find_query(&data[..past.unwrap_or(data.len())]);
        if hit.is_some() {
            self.active = false; // 호스트는 한 번만 묻는다
        }
        hit
    }
}
