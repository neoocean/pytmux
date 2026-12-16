//! Persist the GUI's IME exceptions in the same UTF-8 file as the canonical client.
use std::collections::HashSet;
use std::fs::{self, OpenOptions, TryLockError};
use std::io;
use std::path::Path;
use std::time::Duration;

pub(super) const FILENAME: &str = "ime-keep.txt";

fn entries(text: &str) -> HashSet<String> {
    text.strip_prefix('\u{feff}').unwrap_or(text)
        .lines()
        .map(str::trim)
        .filter(|line| !line.is_empty())
        .map(str::to_lowercase)
        .collect()
}

fn read(path: &Path) -> io::Result<String> {
    match fs::read_to_string(path) {
        Err(err) if err.kind() == io::ErrorKind::NotFound => Ok(String::new()),
        result => result,
    }
}

pub(super) fn load(path: &Path) -> io::Result<HashSet<String>> {
    fs::read_to_string(path).map(|text| entries(&text))
}

pub(super) fn add(path: &Path, word: &str) -> io::Result<HashSet<String>> {
    if let Some(parent) = path.parent().filter(|p| !p.as_os_str().is_empty()) {
        fs::create_dir_all(parent)?;
    }
    // The sibling lock stays in place so both clients always lock the same file.
    let lock = OpenOptions::new().read(true).write(true).create(true).truncate(false)
        .open(path.with_extension("lock"))?;
    // Covers the writer's 250 ms replace retries, plus time to release the lock.
    const LOCK_RETRIES: u32 = 30;
    for attempt in 0..=LOCK_RETRIES {
        match lock.try_lock() {
            Ok(()) => break,
            Err(TryLockError::WouldBlock) if attempt < LOCK_RETRIES => {
                std::thread::sleep(Duration::from_millis(10));
            }
            Err(err) => return Err(err.into()),
        }
    }

    let mut text = read(path)?;
    let mut words = entries(&text);
    if words.insert(word.to_owned()) {
        let newline = if text.contains("\r\n") || (!text.contains('\n') && cfg!(windows)) {
            "\r\n"
        } else {
            "\n"
        };
        if !text.strip_prefix('\u{feff}').unwrap_or(&text).is_empty() && !text.ends_with('\n') {
            text.push_str(newline);
        }
        text.push_str(word);
        text.push_str(newline);
        for attempt in 0..6 {
            match crate::atomicfile::write(path, &text) {
                Ok(()) => break,
                Err(err) if err.kind() == io::ErrorKind::PermissionDenied && attempt < 5 => {
                    std::thread::sleep(Duration::from_millis(50));
                }
                Err(err) => return Err(err),
            }
        }
    }
    Ok(words)
}
