//! 상류의 화면을 그것을 보는 클라들에게 넘긴다. 링크의 읽기 스레드가 코어를 거치지 않고 한다.
//!
//! 누가 보는지는 코어가 [`Relay::join`]·[`Relay::leave`]·[`Relay::close`] 로 고친다. 넘기는 동안 같은
//! 잠금을 쥐므로, 이 셋이 돌아온 뒤에는 옛 화면이 한 장도 더 나가지 않는다 — 코어가 이어서 보내는 로컬
//! 배치를 뒤늦은 원격 프레임이 덮지 않는다.

use std::collections::{BTreeSet, HashMap, HashSet, VecDeque};
use std::sync::{Arc, Mutex};

use serde_json::Value;

use super::link::Delivery;
use super::text::text;
use crate::ipc::wire::encode_frame;
use crate::ipc::{ClientWriter, SendError};
use crate::pipeline::lock;

/// 받는 클라의 줄이 이보다 길면 상류를 더 읽지 않고 기다린다. 오래 막힌 클라는 `ipc` 가 끊는다.
pub const SLOW_BYTES: usize = 1024 * 1024;
/// 쥐고 있는 그림 메타의 상한.
const IMG_META_MAX: usize = 1024;

/// 클라의 복사 순번. 늦게 온 회신이 그 뒤의 복사를 덮지 않게 한다.
#[derive(Debug, Default)]
struct Copies {
    asked: u64,
    remote: u64,
    sent: u64,
}

/// 클라 하나가 청했고 받은 것. 보는 상류가 바뀌어도 남는다.
#[derive(Debug, Default)]
pub struct Memo {
    /// 메타를 이미 보낸 그림.
    announced: HashSet<String>,
    copies: Copies,
}

impl Memo {
    /// 이 서버의 패널을 복사한다. 답은 그 자리에서 나간다.
    pub fn copied_here(&mut self) {
        self.copies.asked += 1;
        self.copies.sent = self.copies.asked;
    }

    /// 상류의 패널을 복사해 달라고 청한다.
    pub fn asked_upstream(&mut self) {
        self.copies.asked += 1;
        self.copies.remote = self.copies.asked;
    }

    /// 상류의 복사 회신을 보낸다. 더 나중에 한 복사가 이미 나갔으면 거짓이다.
    fn take_reply(&mut self) -> bool {
        let fresh = self.copies.remote >= self.copies.sent;
        if fresh {
            self.copies.sent = self.copies.remote;
        }
        fresh
    }
}

/// 이 상류를 보는 클라 하나.
pub struct Seat {
    pub client: u64,
    pub writer: ClientWriter,
    pub caps: BTreeSet<String>,
    pub memo: Arc<Mutex<Memo>>,
}

/// 연결 하나의 중계.
#[derive(Default)]
pub struct Relay(Mutex<State>);

#[derive(Default)]
struct State {
    seats: Vec<Seat>,
    images: Images,
}

/// [`Relay::deliver`] 뒤에 할 일.
#[derive(Default)]
pub struct After {
    /// 줄이 긴 클라. 빠질 때까지 상류를 더 읽지 않는다.
    pub slow: Vec<ClientWriter>,
    /// 못 보낸 클라와 까닭.
    pub failed: Vec<(u64, SendError)>,
}

impl Relay {
    pub fn join(&self, seat: Seat) {
        let mut st = lock(&self.0);
        st.seats.retain(|s| s.client != seat.client);
        st.seats.push(seat);
    }

    pub fn leave(&self, client: u64) {
        lock(&self.0).seats.retain(|s| s.client != client);
    }

    /// 링크를 내렸다. 아직 읽고 있는 프레임은 아무에게도 안 간다.
    pub fn close(&self) {
        lock(&self.0).seats.clear();
    }

    /// 거른 프레임 하나를 보는 클라들의 줄에 넣는다. 막지 않는다.
    pub fn deliver(&self, mut d: Delivery) -> After {
        let mut after = After::default();
        // 큰 화면을 글로 짓는 동안에는 잠그지 않는다. 그 사이 들어온 클라는 아래에서 마저 짓는다.
        let watched = !lock(&self.0).seats.is_empty();
        let encode = |m: &Value| encode_frame(m).ok().map(Arc::<[u8]>::from);
        let mut shared = if watched && !d.is_image() { encode(&d.msg) } else { None };
        let mut st = lock(&self.0);
        let State { seats, images } = &mut *st;
        images.note(&d.msg);
        for s in seats {
            if !d.reaches(s.client, |cap| s.caps.contains(cap)) {
                continue;
            }
            if s.writer.queued_bytes() > SLOW_BYTES {
                after.slow.push(s.writer.clone());
            }
            let frames: Vec<_> = if d.is_image() {
                let own = images.frames(&d.msg, &mut lock(&s.memo).announced);
                own.iter().filter_map(encode).collect()
            } else {
                if d.is_copy_reply() && !lock(&s.memo).take_reply() {
                    // 클라는 물은 만큼 회신을 기다리므로 글만 비운다. 이 회신은 한 클라의 것이다.
                    d.msg["text"] = "".into();
                    shared = None;
                }
                if shared.is_none() {
                    shared = encode(&d.msg);
                }
                shared.iter().cloned().collect()
            };
            for f in frames {
                if let Err(e) = s.writer.send_frame(f) {
                    after.failed.push((s.client, e));
                    break;
                }
            }
        }
        after
    }
}

/// 상류가 보낸 `img-put` 들. 오래된 것부터 버린다. 상류는 메타를 링크에 한 번만 주므로 나중에 보기
/// 시작한 클라에게는 여기서 준다.
#[derive(Debug, Default)]
pub struct Images {
    by_hash: HashMap<String, Value>,
    order: VecDeque<String>,
}

impl Images {
    /// 거른 프레임이 `img-put` 이면 적어 둔다.
    pub fn note(&mut self, msg: &Value) {
        if msg["t"] != "img-put" {
            return;
        }
        let Some(h) = text(msg, "hash") else { return };
        if self.by_hash.insert(h.to_owned(), msg.clone()).is_some() {
            self.order.retain(|x| x != h);
        }
        self.order.push_back(h.to_owned());
        while self.order.len() > IMG_META_MAX {
            if let Some(old) = self.order.pop_front() {
                self.by_hash.remove(&old);
            }
        }
    }

    /// 그림 프레임을 클라 하나에게 보낼 묶음으로 바꾼다. 이 클라가 아직 모르는 그림의 메타를 배치 앞에
    /// 붙인다. `announced` 는 그 클라의 것이다.
    pub fn frames(&self, msg: &Value, announced: &mut HashSet<String>) -> Vec<Value> {
        let mut out = Vec::new();
        match msg["t"].as_str() {
            Some("img-put") => {
                if let Some(h) = text(msg, "hash")
                    && announced.insert(h.to_owned())
                {
                    out.push(msg.clone());
                }
                return out;
            }
            Some("img-place") => {
                let placed = msg["placements"].as_array().into_iter().flatten();
                for h in placed.filter_map(|p| text(p, "hash")) {
                    if !announced.contains(h)
                        && let Some(meta) = self.by_hash.get(h)
                    {
                        announced.insert(h.to_owned());
                        out.push(meta.clone());
                    }
                }
            }
            _ => {}
        }
        out.push(msg.clone());
        out
    }
}

#[cfg(test)]
mod tests {
    use std::net::{TcpListener, TcpStream};

    use proto::framing::read_frame;
    use proto::message::MAX_FRAME;
    use proto::transport::Stream;
    use serde_json::json;

    use super::*;
    use crate::ipc::{ClientReader, PeerInfo, PendingConn};
    use crate::remote::link::{Intake, intake};

    /// 앉은 클라 하나와 그가 받는 쪽. 첫 프레임(`server_caps` 자리)은 읽어 버린다.
    fn seat(client: u64, caps: &[&str]) -> (Seat, TcpStream, ClientReader) {
        let door = TcpListener::bind("127.0.0.1:0").unwrap();
        let mut far = TcpStream::connect(door.local_addr().unwrap()).unwrap();
        far.set_read_timeout(Some(std::time::Duration::from_secs(20))).unwrap();
        let near = Stream::Tcp(door.accept().unwrap().0);
        let (writer, reader) =
            PendingConn::new(near, PeerInfo { local: true }).admit(&json!({})).unwrap();
        read_frame(&mut far, MAX_FRAME).unwrap();
        let caps = caps.iter().map(|c| (*c).to_owned()).collect();
        (Seat { client, writer, caps, memo: Arc::default() }, far, reader)
    }

    fn deliver(r: &Relay, msg: Value) -> After {
        match intake(msg) {
            Intake::Relay(d) => r.deliver(d),
            other => panic!("{other:?}"),
        }
    }

    fn screen(n: i64) -> Value {
        json!({"t": "screen", "pane": n, "rows": []})
    }

    #[test]
    fn nothing_arrives_after_leaving_or_closing() {
        let relay = Relay::default();
        let (a, mut at_a, _ra) = seat(1, &[]);
        let (b, mut at_b, _rb) = seat(2, &[]);
        let (to_a, to_b) = (a.writer.clone(), b.writer.clone());
        relay.join(a);
        relay.join(b);
        deliver(&relay, screen(1));
        relay.leave(1);
        to_a.send(&json!({"t": "layout"})).unwrap();
        deliver(&relay, screen(2));
        relay.close();
        to_b.send(&json!({"t": "layout"})).unwrap();
        deliver(&relay, screen(3));
        to_a.send(&json!({"t": "end"})).unwrap();
        to_b.send(&json!({"t": "end"})).unwrap();
        let got = |s: &mut TcpStream| -> Vec<Value> {
            let mut all = Vec::new();
            while all.last() != Some(&json!({"t": "end"})) {
                all.push(read_frame(s, MAX_FRAME).unwrap());
            }
            all.pop();
            all
        };
        assert_eq!(got(&mut at_a), [screen(1), json!({"t": "layout"})]);
        assert_eq!(got(&mut at_b), [screen(1), screen(2), json!({"t": "layout"})]);
    }

    #[test]
    fn a_late_viewer_learns_the_image_before_its_place() {
        let relay = Relay::default();
        let hash = "a".repeat(32);
        let put = json!({"t": "img-put", "pane": 1, "hash": hash, "w": 1, "h": 1, "size": 4, "fmt": 32});
        let place = json!({"t": "img-place", "pane": 1, "placements": [{"hash": hash}]});
        // 아무도 안 볼 때 온 메타다.
        deliver(&relay, put.clone());
        let (a, mut at_a, _ra) = seat(1, &["img"]);
        let (b, mut at_b, _rb) = seat(2, &[]);
        relay.join(a);
        relay.join(b);
        deliver(&relay, place.clone());
        deliver(&relay, screen(7));
        for want in [put, place, screen(7)] {
            assert_eq!(read_frame(&mut at_a, MAX_FRAME).unwrap(), want);
        }
        // 광고하지 않은 클라는 그림을 한 바이트도 안 받는다.
        assert_eq!(read_frame(&mut at_b, MAX_FRAME).unwrap(), screen(7));
    }

    #[test]
    fn a_client_that_does_not_read_is_reported_slow_and_then_dropped() {
        let relay = Relay::default();
        let (a, _at_a, _ra) = seat(1, &[]);
        relay.join(a);
        let big = json!({"t": "screen", "pane": 1, "rows": ["x".repeat(700_000)]});
        let mut slow = false;
        for _ in 0..40 {
            let after = deliver(&relay, big.clone());
            slow |= !after.slow.is_empty();
            if let Some((client, e)) = after.failed.first() {
                assert!(slow, "느리다는 말 없이 끊겼다");
                assert_eq!(*client, 1);
                assert!(matches!(e, SendError::Overflow { .. }), "{e}");
                return;
            }
        }
        panic!("밀린 클라가 안 끊겼다");
    }
}
