//! 압축 파일의 목록(읽기 전용). 정본은 파이썬 `zipfile`·`tarfile` 이고 여기서는 같은 것을 읽는다 —
//! zip 은 끝의 중앙 디렉터리, tar 는 512 바이트 머리의 줄.
//!
//! 의도한 차이:
//! - `.tar.bz2`·`.tar.xz` 는 못 푼다(크레이트가 없다) → `arc_unsupported`.
//! - 음수 크기의 tar 머리는 거절한다. 정본은 같은 자리를 상한(5000)까지 되풀이해 읽는다.
//! - UTF-8 이 아닌 tar 이름은 `U+FFFD` 로 뭉갠다. 정본의 대리 글자는 JSON 글자로 못 싣는다.

use std::fs::File;
use std::io::{self, BufReader, ErrorKind, Read, Seek, SeekFrom};

use flate2::read::MultiGzDecoder;

use super::super::ncd::{pypath, pytext};
use super::disk::Fail;
use super::listing::Packed;

/// 압축 안의 목록 상한.
const MAX_ENTRIES: usize = 5000;
const BLOCK: usize = 512;
/// 긴 이름·pax 머리 하나의 상한. 넘으면 깨진 파일로 본다.
const MAX_META: i128 = 16 << 20;

const TAR_EXTS: [&str; 7] = [".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz"];

/// 이름으로 고른 형식.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Format {
    Zip,
    Tar,
}

impl Format {
    pub fn of(path: &str) -> Option<Self> {
        let low = path.to_lowercase();
        if low.ends_with(".zip") || low.ends_with(".jar") {
            Some(Self::Zip)
        } else {
            TAR_EXTS.iter().any(|e| low.ends_with(e)).then_some(Self::Tar)
        }
    }
}

/// 목록. `Ok(None)` 은 이 서버가 못 푸는 압축 방식이다.
pub fn list(path: &str, format: Format) -> Result<Option<Vec<Packed>>, Fail> {
    let mut file = File::open(path).map_err(|e| Fail::open(&e, path))?;
    match format {
        Format::Zip => zip(&mut file).map(Some),
        Format::Tar => tar(path, file),
    }
}

fn read_up_to(r: &mut impl Read, n: u64) -> io::Result<Vec<u8>> {
    let mut buf = Vec::new();
    r.take(n).read_to_end(&mut buf)?;
    Ok(buf)
}

// ---- zip ----

fn bad_zip(text: impl Into<String>) -> Fail {
    Fail::new("BadZipFile", text)
}

fn io_fail(e: io::Error) -> Fail {
    Fail::os(&e, None)
}

/// 리틀엔디언 정수. 자리가 모자라면 `None`.
fn le(b: &[u8], at: usize, n: usize) -> Option<u64> {
    let part = b.get(at..at.checked_add(n)?)?;
    Some(part.iter().rev().fold(0, |v, &x| v << 8 | u64::from(x)))
}

/// 중앙 디렉터리의 `(크기, 끝 기록의 자리, zip64 인가)`.
fn end_record(f: &mut File) -> io::Result<Option<Result<(u64, u64, bool), Fail>>> {
    const END: usize = 22;
    let size = f.seek(SeekFrom::End(0))?;
    // 끝 기록 뒤에는 주석이 최대 64K 붙는다. 주석이 없으면 파일의 마지막 22 바이트다.
    let from = size.saturating_sub((1 << 16) + END as u64);
    f.seek(SeekFrom::Start(from))?;
    let tail = read_up_to(f, size - from)?;
    let bare = tail.len().checked_sub(END).filter(|&at| {
        tail[at..].starts_with(b"PK\x05\x06") && tail.ends_with(&[0, 0])
    });
    let Some(at) = bare.or_else(|| tail.windows(4).rposition(|w| w == b"PK\x05\x06")) else {
        return Ok(None);
    };
    let Some(cd) = le(&tail, at + 12, 4).filter(|_| tail.len() >= at + END) else { return Ok(None) };
    let here = from + at as u64;
    let plain = Ok(Some(Ok((cd, here, false))));
    let Some(loc_at) = here.checked_sub(20) else { return plain };
    f.seek(SeekFrom::Start(loc_at))?;
    let loc = read_up_to(f, 20)?;
    if !loc.starts_with(b"PK\x06\x07") {
        return plain;
    }
    if le(&loc, 4, 4) != Some(0) || le(&loc, 16, 4).is_some_and(|disks| disks > 1) {
        return Ok(Some(Err(bad_zip("zipfiles that span multiple disks are not supported"))));
    }
    let Some(rec_at) = loc_at.checked_sub(56) else { return plain };
    f.seek(SeekFrom::Start(rec_at))?;
    let rec = read_up_to(f, 56)?;
    match le(&rec, 40, 8).filter(|_| rec.len() == 56 && rec.starts_with(b"PK\x06\x06")) {
        Some(cd) => Ok(Some(Ok((cd, here, true)))),
        None => plain,
    }
}

fn zip(f: &mut File) -> Result<Vec<Packed>, Fail> {
    let (size, here, zip64) =
        end_record(f).map_err(io_fail)?.unwrap_or_else(|| Err(bad_zip("File is not a zip file")))?;
    // 앞에 다른 것(실행 파일 따위)이 붙은 zip 은 적힌 자리보다 뒤에 있다 — 끝에서 거꾸로 센다.
    let start = i128::from(here) - i128::from(size) - if zip64 { 76 } else { 0 };
    let start = u64::try_from(start).map_err(|_| bad_zip("Bad offset for central directory"))?;
    f.seek(SeekFrom::Start(start)).map_err(io_fail)?;
    let dir = read_up_to(f, size).map_err(io_fail)?;

    let mut out = Vec::new();
    let mut at = 0usize;
    while (at as u64) < size {
        let Some(head) = dir.get(at..at + 46) else {
            return Err(bad_zip("Truncated central directory"));
        };
        if !head.starts_with(b"PK\x01\x02") {
            return Err(bad_zip("Bad magic number for central directory"));
        }
        let field = |i: usize, n: usize| le(head, i, n).unwrap_or(0);
        let (nlen, elen, clen) = (field(28, 2) as usize, field(30, 2) as usize, field(32, 2) as usize);
        let clip = |from: usize, n: usize| &dir[from.min(dir.len())..(from + n).min(dir.len())];
        let raw = clip(at + 46, nlen);
        let extra = clip(at + 46 + nlen, elen);
        let mut name = if field(8, 2) & 0x800 != 0 { utf8(raw)? } else { cp437(raw) };
        if head[6] > 63 {
            return Err(Fail::new(
                "NotImplementedError",
                format!("zip file version {:.1}", f64::from(head[6]) / 10.0),
            ));
        }
        let mut bytes = field(24, 4);
        zip_extra(extra, raw, &mut name, &mut bytes)?;
        let name = clean_name(&name);
        out.push(Packed { dir: name.ends_with('/'), name, size: i64::try_from(bytes).unwrap_or(i64::MAX) });
        at += 46 + nlen + elen + clen;
    }
    out.truncate(MAX_ENTRIES);
    Ok(out)
}

/// 덧붙은 칸 가운데 zip64 크기와 유니코드 이름.
fn zip_extra(mut extra: &[u8], raw: &[u8], name: &mut String, bytes: &mut u64) -> Result<(), Fail> {
    while let (Some(kind), Some(len)) = (le(extra, 0, 2), le(extra, 2, 2)) {
        let len = len as usize;
        let Some(data) = extra.get(4..4 + len) else {
            return Err(bad_zip(format!("Corrupt extra field {kind:04x} (size={len})")));
        };
        match kind {
            0x0001 if *bytes == u64::from(u32::MAX) => {
                *bytes = le(data, 0, 8)
                    .ok_or_else(|| bad_zip("Corrupt zip64 extra field. File size not found."))?;
            }
            0x7075 => {
                let Some(crc) = le(data, 1, 4) else {
                    return Err(bad_zip("Corrupt unicode path extra field (0x7075)"));
                };
                let mut sum = flate2::Crc::new();
                sum.update(raw);
                if data[0] == 1 && crc == u64::from(sum.sum()) {
                    let text = std::str::from_utf8(&data[5..]).map_err(|_| {
                        bad_zip("Corrupt unicode path extra field (0x7075): invalid utf-8 bytes")
                    })?;
                    if !text.is_empty() {
                        *name = text.to_owned();
                    }
                }
            }
            _ => {}
        }
        extra = &extra[4 + len..];
    }
    Ok(())
}

/// 첫 NUL 에서 자르고 구분자를 `/` 로 모은다.
fn clean_name(name: &str) -> String {
    let name = name.split('\0').next().unwrap_or("");
    if pypath::HOST_NT { name.replace('\\', "/") } else { name.to_owned() }
}

fn utf8(raw: &[u8]) -> Result<String, Fail> {
    std::str::from_utf8(raw).map(str::to_owned).map_err(|e| {
        let at = e.valid_up_to();
        let byte = raw.get(at).copied().unwrap_or(0);
        Fail::new("UnicodeDecodeError", format!("'utf-8' codec can't decode byte 0x{byte:02x} in position {at}"))
    })
}

/// 옛 zip 의 이름 글자표(위쪽 절반).
const CP437: &str = "ÇüéâäàåçêëèïîìÄÅÉæÆôöòûùÿÖÜ¢£¥₧ƒáíóúñÑªº¿⌐¬½¼¡«»░▒▓│┤╡╢╖╕╣║╗╝╜╛┐└┴┬├─┼╞╟╚╔╩╦╠═╬╧╨╤╥╙╘╒╓╫╪┘┌█▄▌▐▀αßΓπΣσµτΦΘΩδ∞φε∩≡±≥≤⌠⌡÷≈°∙·√ⁿ²■\u{a0}";

fn cp437(raw: &[u8]) -> String {
    let high: Vec<char> = CP437.chars().collect();
    raw.iter()
        .map(|&b| match b.checked_sub(128) {
            None => char::from(b),
            Some(i) => high.get(usize::from(i)).copied().unwrap_or('\u{fffd}'),
        })
        .collect()
}

// ---- tar ----

fn read_error(text: impl Into<String>) -> Fail {
    Fail::new("ReadError", text)
}

/// 앞으로만 가는 읽개. 파일은 건너뛰고 압축된 것은 풀며 버린다.
trait Forward: Read {
    fn forward(&mut self, n: u64) -> io::Result<()>;
    /// 읽다 난 오류를 정본의 이름으로.
    fn fail(e: &io::Error) -> Fail;
}

impl Forward for BufReader<File> {
    fn forward(&mut self, n: u64) -> io::Result<()> {
        self.seek_relative(i64::try_from(n).map_err(|_| ErrorKind::InvalidInput)?)
    }
    fn fail(e: &io::Error) -> Fail {
        Fail::os(e, None)
    }
}

impl Forward for MultiGzDecoder<BufReader<File>> {
    fn forward(&mut self, n: u64) -> io::Result<()> {
        io::copy(&mut self.take(n), &mut io::sink()).map(drop)
    }
    fn fail(e: &io::Error) -> Fail {
        if e.kind() == ErrorKind::UnexpectedEof {
            Fail::new("EOFError", "Compressed file ended before the end-of-stream marker was reached")
        } else {
            read_error(format!("zlib error: {e}"))
        }
    }
}

/// 압축 방식을 이름이 아니라 **내용**으로 가린다(정본 `r:*`). 어느 것도 아니면 방식마다의 까닭을 적는다.
fn tar(path: &str, mut file: File) -> Result<Option<Vec<Packed>>, Fail> {
    let magic = read_up_to(&mut file, 6).map_err(|e| Fail::open(&e, path))?;
    file.rewind().map_err(io_fail)?;
    let gz_why = if magic.starts_with(&[0x1f, 0x8b]) {
        match Tar::open(MultiGzDecoder::new(BufReader::new(file))) {
            Ok(list) => return list.map(Some),
            Err(why) if why.class != "ReadError" => return Err(why),
            Err(why) => {
                file = File::open(path).map_err(|e| Fail::open(&e, path))?;
                why.text
            }
        }
    } else if magic.is_empty() {
        "empty file".into()
    } else {
        "not a gzip file".into()
    };
    if magic.starts_with(b"BZh") || magic.starts_with(b"\xfd7zXZ\0") {
        return Ok(None);
    }
    match Tar::open(BufReader::new(file)) {
        Ok(list) => list.map(Some),
        Err(why) if why.class != "ReadError" => Err(why),
        Err(why) => Err(read_error(format!(
            "file could not be opened successfully:\n- method gz: ReadError({})\n\
             - method bz2: ReadError('not a bzip2 file')\n- method xz: ReadError('not an lzma file')\n\
             - method tar: ReadError({})",
            pytext::repr(&gz_why), pytext::repr(&why.text),
        ))),
    }
}

/// 머리 하나를 못 읽은 까닭. 첫 자리냐 도중이냐, 딸린 머리냐에 따라 뜻이 갈린다.
enum Stop {
    /// 끝을 알리는 0 블록.
    End,
    Header(&'static str),
    /// 긴 이름·pax 머리 바로 뒤가 깨졌다.
    Subsequent(&'static str),
    Fail(Fail),
}

impl Stop {
    fn follow(self) -> Self {
        match self {
            Self::End => Self::Subsequent("end of file header"),
            Self::Header(why) => Self::Subsequent(why),
            other => other,
        }
    }
}

struct Member {
    name: String,
    kind: u8,
    size: i128,
    data: i128,
}

impl Member {
    fn is_dir(&self) -> bool {
        self.kind == b'5'
    }

    /// 뒤에 자료 블록이 따르는가(모르는 갈래는 보통 파일로 친다).
    fn has_data(&self) -> bool {
        !matches!(self.kind, b'1'..=b'6' | b'L' | b'K')
    }

    fn trim_dir(&mut self) {
        if self.is_dir() {
            self.name.truncate(self.name.trim_end_matches('/').len());
        }
    }
}

type Pax = Vec<(String, String)>;

struct Tar<R> {
    src: R,
    /// 지금까지 읽은 자리.
    at: i128,
    /// 다음 머리의 자리.
    next: i128,
    global: Pax,
}

/// 바이트 수를 블록으로 올림한다. 터무니없는 크기는 «아주 크다» 만 남긴다.
fn blocks(n: i128) -> i128 {
    (n.min(1 << 100) + BLOCK as i128 - 1) / BLOCK as i128 * BLOCK as i128
}

impl<R: Forward> Tar<R> {
    /// 바깥 `Err` = 이 방식으로는 못 연다(첫 머리), 안쪽 `Err` = 열었는데 도중에 깨졌다.
    fn open(src: R) -> Result<Result<Vec<Packed>, Fail>, Fail> {
        let mut tar = Self { src, at: 0, next: 0, global: Vec::new() };
        let mut out = Vec::new();
        let mut member = tar.member()?;
        while let Some(m) = member {
            let size = m.size.clamp(i128::from(i64::MIN), i128::from(i64::MAX)) as i64;
            out.push(Packed { dir: m.is_dir(), name: m.name, size });
            if out.len() >= MAX_ENTRIES {
                break;
            }
            member = match tar.member() {
                Ok(m) => m,
                Err(e) => return Ok(Err(e)),
            };
        }
        Ok(Ok(out))
    }

    fn read(&mut self, n: usize) -> Result<Vec<u8>, Fail> {
        let buf = read_up_to(&mut self.src, n as u64).map_err(|e| R::fail(&e))?;
        self.at += buf.len() as i128;
        Ok(buf)
    }

    fn member(&mut self) -> Result<Option<Member>, Fail> {
        if self.next != self.at {
            // 한 바이트 앞까지 가서 읽어 본다 — 자료가 잘린 파일을 여기서 안다.
            let gap = self.next - 1 - self.at;
            if gap > i128::from(i64::MAX) {
                return Err(read_error("unexpected end of data"));
            }
            let gap = u64::try_from(gap).map_err(|_| read_error("invalid header"))?;
            self.src.forward(gap).map_err(|e| R::fail(&e))?;
            self.at += i128::from(gap);
            if self.read(1)?.is_empty() {
                return Err(read_error("unexpected end of data"));
            }
        }
        match self.header(0) {
            Ok(m) => Ok(Some(m)),
            Err(Stop::Header(why)) if self.next == 0 => {
                Err(read_error(if why == "empty header" { "empty file" } else { why }))
            }
            // 도중의 깨진 머리는 끝으로 친다.
            Err(Stop::End | Stop::Header(_)) => Ok(None),
            Err(Stop::Subsequent(why)) => Err(read_error(why)),
            Err(Stop::Fail(e)) => Err(e),
        }
    }

    fn header(&mut self, depth: usize) -> Result<Member, Stop> {
        let buf = self.read(BLOCK).map_err(Stop::Fail)?;
        let mut m = parse(&buf)?;
        if m.size < 0 || depth > 64 {
            return Err(Stop::Fail(read_error("invalid header")));
        }
        match m.kind {
            b'L' | b'K' => {
                let text = self.meta(m.size)?;
                let mut next = self.header(depth + 1).map_err(Stop::follow)?;
                if m.kind == b'L' {
                    next.name = nts(&text);
                }
                if next.is_dir() && next.name.ends_with('/') {
                    next.name.pop();
                }
                Ok(next)
            }
            b'x' | b'g' | b'X' => self.pax(&m, depth),
            b'S' => {
                let mut more = buf[482] != 0;
                while more {
                    let ext = self.read(BLOCK).map_err(Stop::Fail)?;
                    more = *ext.get(504).ok_or(Stop::Fail(read_error("unexpected end of data")))? != 0;
                }
                m.data = self.at;
                self.next = self.at + blocks(m.size);
                m.size = nti(&buf[483..495])?;
                Ok(m)
            }
            _ => {
                m.data = self.at;
                self.next = self.at + if m.has_data() { blocks(m.size) } else { 0 };
                apply(&mut m, &self.global)?;
                m.trim_dir();
                Ok(m)
            }
        }
    }

    /// 머리에 딸린 글(긴 이름·pax).
    fn meta(&mut self, size: i128) -> Result<Vec<u8>, Stop> {
        if size > MAX_META {
            return Err(Stop::Fail(read_error("invalid header")));
        }
        self.read(blocks(size) as usize).map_err(Stop::Fail)
    }

    fn pax(&mut self, m: &Member, depth: usize) -> Result<Member, Stop> {
        let buf = self.meta(m.size)?;
        let mut headers = self.global.clone();
        pax_records(&buf, &mut headers)?;
        if m.kind == b'g' {
            self.global.clone_from(&headers);
        }
        let mut next = self.header(depth + 1).map_err(Stop::follow)?;
        let get = |k: &str| headers.iter().find(|(n, _)| n == k).map(|(_, v)| v.as_str());
        if get("GNU.sparse.map").is_none()
            && get("GNU.sparse.size").is_none()
            && get("GNU.sparse.major") == Some("1")
            && get("GNU.sparse.minor") == Some("0")
        {
            self.skip_sparse_map()?;
            next.data = self.at;
        }
        if m.kind != b'g' {
            apply(&mut next, &headers)?;
            if get("size").is_some() {
                self.next = next.data + if next.has_data() { blocks(next.size.max(0)) } else { 0 };
            }
        }
        Ok(next)
    }

    /// 자료 앞의 구멍 표(`개수\n자리\n길이\n…`) — 블록 단위로 읽어 지나간다.
    fn skip_sparse_map(&mut self) -> Result<(), Stop> {
        let bad = || Stop::Fail(read_error("invalid header"));
        let (mut want, mut seen) = (1i128, 0i128);
        let mut line = Vec::new();
        while seen < want {
            let buf = self.read(BLOCK).map_err(Stop::Fail)?;
            if buf.is_empty() {
                return Err(bad());
            }
            for b in buf {
                if b != b'\n' {
                    line.push(b);
                    continue;
                }
                let n = pytext::int(&String::from_utf8_lossy(&line)).ok_or_else(bad)?;
                line.clear();
                if seen == 0 {
                    want = n.saturating_mul(2).saturating_add(1);
                }
                seen += 1;
                if seen >= want {
                    break;
                }
            }
        }
        Ok(())
    }
}

/// 512 바이트 머리.
fn parse(buf: &[u8]) -> Result<Member, Stop> {
    if buf.is_empty() {
        return Err(Stop::Header("empty header"));
    }
    if buf.len() != BLOCK {
        return Err(Stop::Header("truncated header"));
    }
    if buf.iter().all(|&b| b == 0) {
        return Err(Stop::End);
    }
    // 옛 도구는 부호 있는 바이트로 더했다 — 둘 다 받는다.
    let others = || buf[..148].iter().chain(&buf[156..]);
    let unsigned = 256 + others().map(|&b| i128::from(b)).sum::<i128>();
    let signed = 256 + others().map(|&b| i128::from(b as i8)).sum::<i128>();
    let sum = nti(&buf[148..156])?;
    if sum != unsigned && sum != signed {
        return Err(Stop::Header("bad checksum"));
    }
    for (a, b) in [(100, 108), (108, 116), (116, 124), (136, 148), (329, 337), (337, 345)] {
        nti(&buf[a..b])?;
    }
    let mut m = Member { name: nts(&buf[..100]), kind: buf[156], size: nti(&buf[124..136])?, data: 0 };
    // V7 은 디렉터리를 `/` 로 끝나는 보통 파일로 적었다.
    if m.kind == 0 && m.name.ends_with('/') {
        m.kind = b'5';
    }
    m.trim_dir();
    let prefix = nts(&buf[345..500]);
    if !prefix.is_empty() && !matches!(m.kind, b'L' | b'K' | b'S') {
        m.name = format!("{prefix}/{}", m.name);
    }
    Ok(m)
}

fn nts(b: &[u8]) -> String {
    String::from_utf8_lossy(b.split(|&c| c == 0).next().unwrap_or(&[])).into_owned()
}

/// 수 칸 — 8진수 글자이거나, 첫 바이트가 0x80/0xff 면 빅엔디언 이진수다.
fn nti(b: &[u8]) -> Result<i128, Stop> {
    let bad = Stop::Header("invalid header");
    if let [first @ (0x80 | 0xff), rest @ ..] = b {
        let n = rest.iter().fold(0i128, |n, &x| n << 8 | i128::from(x));
        return Ok(if *first == 0xff { n - (1i128 << (8 * rest.len())) } else { n });
    }
    let text = b.split(|&c| c == 0).next().unwrap_or(&[]);
    let Ok(text) = std::str::from_utf8(text) else { return Err(bad) };
    match pytext::strip(text) {
        "" => Ok(0),
        t => i128::from_str_radix(t, 8).map_err(|_| bad),
    }
}

/// `길이 이름=값\n` 의 줄. 같은 이름은 뒤엣것이 이긴다(자리는 처음 것).
fn pax_records(buf: &[u8], into: &mut Pax) -> Result<(), Stop> {
    let mut pos = 0usize;
    while let Some(rest) = buf.get(pos..) {
        let digits = rest.iter().take_while(|b| b.is_ascii_digit()).count();
        if digits == 0 || rest.get(digits) != Some(&b' ') {
            break;
        }
        let key_at = digits + 1;
        let Some(key_len) = rest[key_at..].iter().position(|&b| b == b'=').filter(|&n| n > 0) else { break };
        let len: usize = std::str::from_utf8(&rest[..digits])
            .ok()
            .and_then(|d| d.parse().ok())
            .filter(|&n| n > 0)
            .ok_or(Stop::Header("invalid header"))?;
        let text = |b: &[u8]| String::from_utf8_lossy(b).into_owned();
        let from = key_at + key_len + 1;
        let key = text(&rest[key_at..key_at + key_len]);
        let value = text(rest.get(from..(len - 1).min(rest.len())).unwrap_or(&[]));
        match into.iter_mut().find(|(k, _)| *k == key) {
            Some((_, v)) => *v = value,
            None => into.push((key, value)),
        }
        pos = pos.saturating_add(len);
    }
    Ok(())
}

/// pax 머리가 이름과 크기를 갈아 끼운다.
fn apply(m: &mut Member, pax: &Pax) -> Result<(), Stop> {
    for (key, value) in pax {
        match key.as_str() {
            "path" => value.trim_end_matches('/').clone_into(&mut m.name),
            "GNU.sparse.name" => m.name.clone_from(value),
            "size" => m.size = pytext::int(value).unwrap_or(0),
            "GNU.sparse.size" | "GNU.sparse.realsize" => {
                m.size = pytext::int(value).ok_or(Stop::Fail(read_error("invalid header")))?;
            }
            _ => {}
        }
    }
    Ok(())
}
