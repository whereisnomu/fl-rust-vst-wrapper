//! Worker-side discovery metadata only. Never called by the audio callback.
use std::{
    path::{Path, PathBuf},
    sync::Mutex,
    time::{Duration, Instant, SystemTime},
};
use vst_audio::{PluginDescriptor, PluginFormat};

pub type Classes = Vec<([u8; 16], String)>;
#[derive(PartialEq)]
pub(crate) struct Key(PathBuf, u64, SystemTime);
pub(crate) fn key(path: &Path) -> Option<Key> {
    let file = if path.is_dir() {
        path.join("Contents/x86_64-win").join(path.file_name()?)
    } else {
        path.to_owned()
    };
    let file = file.canonicalize().ok()?;
    let m = file.metadata().ok()?;
    Some(Key(file, m.len(), m.modified().ok()?))
}
struct Entry(Key, Instant, Classes);
static CACHE: Mutex<Vec<Entry>> = Mutex::new(Vec::new());

fn lookup(
    path: &Path,
    scan: impl FnOnce() -> Result<Classes, String>,
) -> Result<(Classes, bool), String> {
    let Some(k) = key(path) else {
        return scan().map(|v| (v, false));
    };
    {
        let mut entries = CACHE.lock().unwrap_or_else(|e| e.into_inner());
        entries.retain(|e| e.1.elapsed() < Duration::from_secs(300));
        if let Some(e) = entries.iter().find(|e| e.0 == k) {
            return Ok((e.2.clone(), true));
        }
    }
    let classes = scan()?;
    if !classes.is_empty() && key(path).as_ref() == Some(&k) {
        let mut entries = CACHE.lock().unwrap_or_else(|e| e.into_inner());
        entries.retain(|e| e.0.0 != k.0);
        if entries.len() >= 64 {
            entries.remove(0);
        }
        entries.push(Entry(k, Instant::now(), classes.clone()));
    }
    Ok((classes, false))
}
pub fn scan_classes_cached(worker: &Path, path: &Path) -> Result<(Classes, bool), String> {
    lookup(path, || {
        crate::plugin_host(worker.to_owned())
            .scan(&PluginDescriptor::new(path.to_owned(), PluginFormat::Vst3))
            .map(|v| v.into_iter().map(|c| (c.id, c.name)).collect())
            .map_err(|e| e.to_string())
    })
}
#[test]
fn retry_errors_then_reuse() {
    let path = std::env::current_exe().unwrap();
    assert!(lookup(&path, || Err("failed".into())).is_err());
    let v = vec![([3; 16], "class".to_string())];
    assert_eq!(lookup(&path, || Ok(v.clone())).unwrap(), (v.clone(), false));
    assert_eq!(
        lookup(&path, || panic!("duplicate scan")).unwrap(),
        (v, true)
    );
}
