//! 설치 키와 증명. 정본 `issue_pane_context.load_install_key`·`device_id`·`local_proof`.

use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};

use sha2::{Digest, Sha256};

use crate::ipc::StateEnv;
use crate::ipc::acl::ensure_private_dir;
use crate::ipc::wire::constant_time_eq;

const SIZE: usize = 32;
const FILE: &str = "issue-context.key";

/// 이 설치의 비밀. 디버그 출력에 안 나온다.
pub struct Key([u8; SIZE]);

pub fn same(a: &str, b: &str) -> bool {
    a.is_ascii() && constant_time_eq(a, b)
}

/// HMAC-SHA256(16진). 크레이트를 더 들이지 않으려고 `sha2` 로 짓는다.
fn hmac(key: &[u8; SIZE], message: &[u8]) -> String {
    let pad = |x: u8| {
        let mut block = [x; 64];
        block.iter_mut().zip(key).for_each(|(b, k)| *b ^= k);
        block
    };
    let inner = Sha256::new()
        .chain_update(pad(0x36))
        .chain_update(message)
        .finalize();
    let outer = Sha256::new()
        .chain_update(pad(0x5c))
        .chain_update(inner)
        .finalize();
    outer.iter().map(|b| format!("{b:02x}")).collect()
}

impl Key {
    #[doc(hidden)]
    pub fn from_bytes(b: [u8; SIZE]) -> Self {
        Self(b)
    }

    pub fn device_id(&self) -> String {
        hmac(&self.0, b"pytmux-device-id-v1")
    }

    /// 이번 기동의 토큰과 그 패널에 묶인 증명.
    pub fn local_proof(&self, token: &str, pane_ref: &str) -> String {
        hmac(
            &self.0,
            format!("pytmux-issue-pane-context-v1:{token}:{pane_ref}").as_bytes(),
        )
    }

    /// `body` 는 목표의 정렬된 JSON 이다.
    pub fn focus_proof(&self, token: &str, body: &str) -> String {
        hmac(
            &self.0,
            format!("pytmux-issue-focus-v1:{token}:{body}").as_bytes(),
        )
    }

    /// 읽는다. 없으면 만들어 게시한다 — 두 서버가 함께 만들어도 하나만 남고 둘 다 그것을 읽는다.
    pub fn load(env: &StateEnv) -> io::Result<Self> {
        let path = directory(env)?.join(FILE);
        match read(&path) {
            Err(e) if e.kind() == io::ErrorKind::NotFound => create(&path)?,
            r => return r,
        }
        read(&path)
    }
}

fn directory(env: &StateEnv) -> io::Result<PathBuf> {
    if env.windows || env.pytmux_home.is_some() {
        let dir = env.prepare_state_dir()?;
        ensure_private_dir(&dir).map_err(io::Error::other)?;
        return Ok(dir);
    }
    // 소켓 자리(`/tmp`·`XDG_RUNTIME_DIR`)는 재부팅에 지워진다. 키는 남는 자리에 둔다.
    let none = || io::Error::new(io::ErrorKind::NotFound, "홈 디렉터리를 모른다");
    let base = match &env.xdg_state_home {
        Some(d) => d.clone(),
        None => env.home.as_ref().ok_or_else(none)?.join(".local/state"),
    };
    let dir = base.join("pytmux");
    private_dir(&dir)?;
    Ok(dir)
}

#[cfg(unix)]
fn private_dir(dir: &Path) -> io::Result<()> {
    use std::os::unix::fs::{MetadataExt, PermissionsExt};
    std::fs::create_dir_all(dir)?;
    let m = std::fs::symlink_metadata(dir)?;
    if !m.is_dir() || m.uid() != crate::ipc::env::current_uid() {
        return Err(io::Error::other(format!(
            "{}: 내 디렉터리가 아니다",
            dir.display()
        )));
    }
    std::fs::set_permissions(dir, std::fs::Permissions::from_mode(0o700))
}

#[cfg(not(unix))]
fn private_dir(dir: &Path) -> io::Result<()> {
    std::fs::create_dir_all(dir)
}

#[cfg(unix)]
fn mine_alone(m: &std::fs::Metadata) -> bool {
    use std::os::unix::fs::MetadataExt;
    m.uid() == crate::ipc::env::current_uid() && m.mode() & 0o077 == 0
}

/// Windows 는 디렉터리의 DACL 이 지킨다.
#[cfg(not(unix))]
fn mine_alone(_: &std::fs::Metadata) -> bool {
    true
}

fn read(path: &Path) -> io::Result<Key> {
    let m = std::fs::symlink_metadata(path)?;
    let bad = |why: &str| io::Error::other(format!("{why}: {}", path.display()));
    if !m.is_file() || !mine_alone(&m) {
        return Err(bad("이슈 키 파일의 권한이 틀렸다"));
    }
    let mut got = Vec::with_capacity(SIZE + 1);
    std::fs::File::open(path)?
        .take(SIZE as u64 + 1)
        .read_to_end(&mut got)?;
    Ok(Key(got
        .try_into()
        .map_err(|_| bad("이슈 키 파일의 길이가 틀렸다"))?))
}

fn create(path: &Path) -> io::Result<()> {
    let mut b = [0u8; SIZE + 8];
    getrandom::getrandom(&mut b).map_err(|e| io::Error::other(e.to_string()))?;
    let (secret, tag) = b.split_at(SIZE);
    let tag: String = tag.iter().map(|x| format!("{x:02x}")).collect();
    let temp = path.with_file_name(format!(".issue-context-{tag}"));
    let made = (|| {
        let mut open = std::fs::OpenOptions::new();
        open.write(true).create_new(true);
        #[cfg(unix)]
        std::os::unix::fs::OpenOptionsExt::mode(&mut open, 0o600);
        let mut f = open.open(&temp)?;
        f.write_all(secret)?;
        f.sync_all()?;
        // 이미 있으면 실패하는 게시다. `rename` 은 남의 키를 덮는다.
        match std::fs::hard_link(&temp, path) {
            Err(e) if e.kind() != io::ErrorKind::AlreadyExists => Err(e),
            _ => Ok(()),
        }
    })();
    let _ = std::fs::remove_file(&temp);
    made
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_key_is_made_once_and_a_damaged_one_is_refused() {
        let home = std::env::temp_dir().join(format!("pissue-key-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&home);
        std::fs::create_dir_all(&home).unwrap();
        let env = StateEnv {
            windows: cfg!(windows),
            uid: crate::ipc::env::current_uid(),
            pytmux_home: Some(home.clone()),
            ..StateEnv::default()
        };
        let first = Key::load(&env).unwrap().device_id();
        assert_eq!(first, Key::load(&env).unwrap().device_id());
        let dir = home.join("state");
        assert_eq!(
            std::fs::read_dir(&dir).unwrap().count(),
            1,
            "임시 파일이 남았다"
        );
        std::fs::write(dir.join(FILE), b"short").unwrap();
        assert!(Key::load(&env).is_err());
        let _ = std::fs::remove_dir_all(&home);
    }
}
