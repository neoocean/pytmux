use super::*;
use serde_json::{error::Category, value::RawValue};
use std::collections::{BTreeMap, VecDeque};
use std::fs;
use std::path::Path;

fn framed(payload: &[u8]) -> Vec<u8> {
    let mut wire = u32::try_from(payload.len()).unwrap().to_be_bytes().to_vec();
    wire.extend_from_slice(payload);
    wire
}

fn legacy(reader: &mut impl Read, limit: usize) -> Result<ServerMessage, FrameError> {
    Ok(serde_json::from_value(read_frame(reader, limit)?)?)
}

fn assert_same(
    before: &Result<ServerMessage, FrameError>,
    after: &Result<ServerMessage, FrameError>,
    context: &str,
) {
    assert_eq!(format!("{before:?}"), format!("{after:?}"), "{context}");
}

fn compare_json(payload: &[u8]) -> Result<ServerMessage, FrameError> {
    let frame = framed(payload);
    let before = legacy(&mut frame.as_slice(), MAX_FRAME);
    let after = read_server_message(&mut frame.as_slice(), MAX_FRAME);
    assert_same(&before, &after, &String::from_utf8_lossy(payload));
    after
}

#[test]
fn direct_decode_preserves_wire_messages() {
    for payload in [
        r#"{"t":"screen","pane":9}"#,
        r#"{"rows":[[["a",{"f":"blue","b":null}]]],"t":"screen","pane":4,"future":[1,{"x":false}]}"#,
        r#"{"t":"screen","pane":-9223372036854775808,"switch":18446744073709551615}"#,
        r#"{"t":"screen-delta","pane":7,"rows":[[0,[["a",{}]]]]}"#,
        r#"{"t":"version","pid":9223372036854775807,"uptime":9007199254740993}"#,
        r#"{"t":"pong","ts":1.2345678901234567e-120}"#,
        r#"{"t":"pong","ts":-0.0}"#,
        r#"{"t":"status","large":[18446744073709551615,18446744073709551616,-9223372036854775809,1.0,1e300,-0]}"#,
        r#"{"t":"future","payload":17}"#,
        r#"{"t":"layout","cols":8,"rows":4,"panes":[{"id":1,"x":0,"y":0,"w":8,"h":4}]}"#,
        r#"{"t":"blocks","pane":1,"blocks":[{"cmd":"type","exit":3221225477}]}"#,
        r#"{"t":"ok","data":{"title":"a","title":"b"}}"#,
        r#"{"t":"status","fields":{"a":1,"a":2},"x":17,"x":18}"#,
    ] {
        compare_json(payload.as_bytes()).unwrap();
    }

    let screen = compare_json(br#"{"t":"status","t":"screen","pane":false,"pane":19}"#).unwrap();
    assert!(matches!(
        screen,
        ServerMessage::Screen(crate::message::Screen { pane: 19, .. })
    ));
    let screen =
        compare_json(br#"{"t":"screen","pane":1,"view":{"map":[],"map":[[4,5]],"folded":[]}}"#)
            .unwrap();
    assert!(
        matches!(screen, ServerMessage::Screen(s) if s.view.as_ref().is_some_and(|view| view.map == [(4, 5)]))
    );
    let screen =
        compare_json(br#"{"t":"screen","pane":1,"rows":[[["a",{"f":"red","f":"blue"}]]]}"#)
            .unwrap();
    assert!(matches!(screen, ServerMessage::Screen(s) if s.rows[0][0].style["f"] == "blue"));
    assert!(matches!(
        compare_json(br#"{"t":"unrecognized","new":{"nested":true}}"#).unwrap(),
        ServerMessage::Unknown
    ));
}

#[test]
fn direct_decode_preserves_json_error_details() {
    for (bytes, expected) in [
        (br#"{"t":"screen","pane":1,}"#.as_slice(), Category::Syntax),
        (
            br#"{"t":"screen","pane":"wrong","rows":[}"#,
            Category::Syntax,
        ),
        (br#"{"t":"screen","pane":1"#, Category::Eof),
        (b"", Category::Eof),
        (b"{\"t\":\"ok\",\"text\":\"\xff\"}", Category::Syntax),
        (br#"{"t":"screen","pane":"wrong"}"#, Category::Data),
        (br#"{"t":"screen","pane":1.0}"#, Category::Data),
        (
            br#"{"t":"screen","pane":9223372036854775808}"#,
            Category::Data,
        ),
        (br#"{"t":"future","ignored":[1e999]}"#, Category::Syntax),
        (br#"{"t":"future"} []"#, Category::Syntax),
        (br#"{"pane":1}"#, Category::Data),
    ] {
        match compare_json(bytes) {
            Err(FrameError::Decode(error)) => assert_eq!(error.classify(), expected),
            other => panic!("{other:?}"),
        }
    }
}

#[test]
fn direct_decode_keeps_serde_json_value_tokens_compatible() {
    for raw_key in [
        r#""$serde_json::private::RawValue""#,
        r#""\u0024serde_json::private::RawValue""#,
    ] {
        let payload = format!(r#"{{{raw_key}:"{{\"t\":\"screen\",\"pane\":1}}"}}"#);
        assert!(matches!(
            compare_json(payload.as_bytes()).unwrap(),
            ServerMessage::Screen(_)
        ));
        let payload = format!(r#"{{"t":"screen","pane":1,"ignored":{{{raw_key}:"invalid"}}}}"#);
        assert!(matches!(
            compare_json(payload.as_bytes()),
            Err(FrameError::Decode(_))
        ));
    }
}

#[test]
fn direct_decode_keeps_frame_boundaries_and_length_limits() {
    let wire = framed(br#"{"t":"status"}"#);
    for size in 0..wire.len() {
        let mut before = &wire[..size];
        let mut after = before;
        let expected = legacy(&mut before, MAX_FRAME);
        let actual = read_server_message(&mut after, MAX_FRAME);
        assert_same(&expected, &actual, "truncated frame");
        assert!(matches!(actual, Err(FrameError::Closed)));
    }

    for limit in [wire.len() - 5, wire.len() - 4, MAX_FRAME] {
        let both = [wire.as_slice(), wire.as_slice()].concat();
        let mut before = both.as_slice();
        let mut after = before;
        let expected = legacy(&mut before, limit);
        let actual = read_server_message(&mut after, limit);
        assert_same(&expected, &actual, "length limit");
        assert_eq!(before, after);
        if limit < wire.len() - 4 {
            assert!(matches!(actual, Err(FrameError::TooLarge { .. })));
            assert_eq!(after.len(), both.len() - 4);
        } else {
            assert!(actual.is_ok());
            assert_eq!(after, wire.as_slice());
        }
    }

    let header = ((MAX_FRAME + 1) as u32).to_be_bytes();
    let actual = read_server_message(&mut header.as_slice(), MAX_FRAME);
    assert_same(
        &legacy(&mut header.as_slice(), MAX_FRAME),
        &actual,
        "64 MiB cap",
    );
    assert!(matches!(actual, Err(FrameError::TooLarge { .. })));
}

#[derive(Clone)]
struct Scripted<'a>(VecDeque<Result<&'a [u8], io::ErrorKind>>);

impl Read for Scripted<'_> {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        match self.0.pop_front().expect("scripted read") {
            Ok(bytes) => {
                let count = bytes.len().min(buf.len());
                buf[..count].copy_from_slice(&bytes[..count]);
                if count < bytes.len() {
                    self.0.push_front(Ok(&bytes[count..]));
                }
                Ok(count)
            }
            Err(kind) => Err(kind.into()),
        }
    }
}

#[test]
fn direct_decode_keeps_partial_reads_and_timeouts() {
    let frame = framed(br#"{"t":"screen","pane":1}"#);
    for timeout in [io::ErrorKind::WouldBlock, io::ErrorKind::TimedOut] {
        let script = Scripted(VecDeque::from([
            Err(timeout),
            Ok(&frame[..2]),
            Err(io::ErrorKind::Interrupted),
            Err(timeout),
            Ok(&frame[2..4]),
            Err(timeout),
            Ok(&frame[4..8]),
            Err(timeout),
            Ok(&frame[8..]),
        ]));
        let mut before = script.clone();
        let mut after = script;
        let expected = legacy(&mut before, MAX_FRAME);
        let actual = read_server_message(&mut after, MAX_FRAME);
        assert_same(&expected, &actual, "idle timeout");
        assert!(matches!(actual, Err(FrameError::Io(ref e)) if is_timeout(e)));
        let expected = legacy(&mut before, MAX_FRAME);
        let actual = read_server_message(&mut after, MAX_FRAME);
        assert_same(&expected, &actual, "partial header and body");
        assert!(matches!(actual, Ok(ServerMessage::Screen(_))));

        for offset in [2, 6] {
            let mut script = Scripted(VecDeque::from([Ok(&frame[..offset]), Err(timeout)]));
            let closed = read_payload(&mut script, MAX_FRAME, Duration::ZERO).unwrap_err();
            let (got, want) = if offset < 4 {
                (offset, 4)
            } else {
                (offset - 4, frame.len() - 4)
            };
            assert!(
                matches!(closed, FrameError::Stalled { got: g, want: w } if (g, w) == (got, want))
            );
        }
    }
}

fn compare_messages(raw: &RawValue) -> usize {
    let json = raw.get();
    match json.as_bytes().first() {
        Some(b'{') => {
            let fields: BTreeMap<String, &RawValue> = serde_json::from_str(json).unwrap();
            let message = fields
                .get("t")
                .is_some_and(|kind| kind.get().starts_with('"'));
            if message {
                let _ = compare_json(json.as_bytes());
            }
            usize::from(message)
                + fields
                    .values()
                    .map(|value| compare_messages(value))
                    .sum::<usize>()
        }
        Some(b'[') => {
            let items: Vec<&RawValue> = serde_json::from_str(json).unwrap();
            items.into_iter().map(compare_messages).sum()
        }
        _ => 0,
    }
}

fn compare_fixture_dir(dir: &Path) -> usize {
    let mut count = 0;
    for entry in fs::read_dir(dir).unwrap() {
        let entry = entry.unwrap();
        let path = entry.path();
        if entry.file_type().unwrap().is_dir() {
            count += compare_fixture_dir(&path);
        } else if let Some(extension @ ("json" | "jsonl")) =
            path.extension().and_then(|p| p.to_str())
        {
            let bytes = fs::read(&path).unwrap();
            let mut stream = serde_json::Deserializer::from_slice(&bytes).into_iter::<&RawValue>();
            let parse = |value: Result<&RawValue, _>| {
                compare_messages(value.unwrap_or_else(|e| panic!("{}: {e}", path.display())))
            };
            if extension == "json" {
                count += parse(stream.next().unwrap());
                assert!(stream.next().is_none(), "{}", path.display());
            } else {
                count += stream.map(parse).sum::<usize>();
            }
        }
    }
    count
}

#[test]
fn direct_decode_matches_all_fixture_messages() {
    let crate_root = Path::new(env!("CARGO_MANIFEST_DIR"));
    let messages: usize = [
        "tests/fixtures",
        "../claude/tests/fixtures",
        "../../../tests/fixtures",
    ]
    .into_iter()
    .map(|dir| compare_fixture_dir(&crate_root.join(dir)))
    .sum();
    assert!(messages > 0);
    let wire_rows: BTreeMap<&str, BTreeMap<&str, &RawValue>> =
        serde_json::from_str(include_str!("../tests/fixtures/wire_rows.json")).unwrap();
    for fields in wire_rows.values() {
        let rows = fields["rows"].get();
        let payload = format!(r#"{{"t":"screen","pane":1,"rows":{rows}}}"#);
        assert!(matches!(
            compare_json(payload.as_bytes()).unwrap(),
            ServerMessage::Screen(_)
        ));
    }
    println!(
        "{messages} fixture messages, {} screen-row samples",
        wire_rows.len()
    );
}
