//! Discover VST3 bundles without loading their code into the host process.
use std::{
    collections::HashSet,
    path::{Path, PathBuf},
};

const MAX_PLUGINS: usize = 4096;
const MAX_ENTRIES: usize = 100_000;
const MAX_DEPTH: usize = 8;

pub fn default_roots() -> Vec<PathBuf> {
    let mut roots = Vec::new();
    if let Some(common) = std::env::var_os("CommonProgramFiles") {
        roots.push(PathBuf::from(common).join("VST3"));
    }
    if let Some(local) = std::env::var_os("LOCALAPPDATA") {
        roots.push(PathBuf::from(local).join("Programs/Common/VST3"));
    }
    if let Some(extra) = std::env::var_os("FL_WRAPPER_VST3_PATHS") {
        roots.extend(std::env::split_paths(&extra));
    }
    roots
}

fn is_bundle(path: &Path) -> bool {
    path.extension()
        .is_some_and(|s| s.eq_ignore_ascii_case("vst3"))
}

fn is_wrapper(path: &Path) -> bool {
    path.file_stem().is_some_and(|s| {
        let name = s.to_string_lossy();
        name.eq_ignore_ascii_case("FL Rust Wrapper")
            || name.eq_ignore_ascii_case("FL Rust Wrapper Effect")
    })
}

/// Return paths only. Plug-in factories are inspected later in the worker.
pub fn discover(roots: &[PathBuf]) -> Vec<PathBuf> {
    let mut pending: Vec<_> = roots.iter().cloned().map(|p| (p, 0usize)).collect();
    let mut seen_dirs = HashSet::new();
    let mut found = Vec::new();
    let mut entries = 0usize;
    while let Some((dir, depth)) = pending.pop() {
        if depth > MAX_DEPTH || entries >= MAX_ENTRIES || found.len() >= MAX_PLUGINS {
            continue;
        }
        let Ok(canonical) = dir.canonicalize() else {
            continue;
        };
        if !seen_dirs.insert(canonical.to_string_lossy().to_lowercase()) {
            continue;
        }
        let Ok(children) = std::fs::read_dir(&dir) else {
            continue;
        };
        for entry in children.flatten() {
            entries += 1;
            if entries > MAX_ENTRIES || found.len() >= MAX_PLUGINS {
                break;
            }
            let Ok(kind) = entry.file_type() else {
                continue;
            };
            if kind.is_symlink() {
                continue;
            }
            let path = entry.path();
            if is_bundle(&path) && (kind.is_dir() || kind.is_file()) {
                if !is_wrapper(&path) {
                    found.push(path);
                }
            } else if kind.is_dir() {
                pending.push((path, depth + 1));
            }
        }
    }
    found.sort_by_key(|p| {
        (
            p.file_name()
                .unwrap_or_default()
                .to_string_lossy()
                .to_lowercase(),
            p.to_string_lossy().to_lowercase(),
        )
    });
    found
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn finds_bundles_without_entering_them() {
        let root = std::env::temp_dir().join(format!("fl-catalog-test-{}", std::process::id()));
        std::fs::create_dir(&root).unwrap();
        let result = std::panic::catch_unwind(|| {
            std::fs::create_dir_all(root.join("Vendor/Instrument.VST3/Contents")).unwrap();
            std::fs::write(root.join("Vendor/Instrument.VST3/Contents/hidden.vst3"), []).unwrap();
            std::fs::write(root.join("Effect.vst3"), []).unwrap();
            std::fs::create_dir(root.join("FL Rust Wrapper.vst3")).unwrap();
            let paths = discover(&[root.clone(), root.clone()]);
            assert_eq!(paths.len(), 2);
            assert!(paths.iter().any(|p| p.ends_with("Effect.vst3")));
            assert!(paths.iter().any(|p| p.ends_with("Instrument.VST3")));
        });
        let resolved = root.canonicalize().unwrap();
        let temp = std::env::temp_dir().canonicalize().unwrap();
        assert_eq!(resolved.parent(), Some(temp.as_path()));
        assert!(
            resolved
                .file_name()
                .unwrap()
                .to_string_lossy()
                .starts_with("fl-catalog-test-")
        );
        std::fs::remove_dir_all(&resolved).unwrap();
        result.unwrap();
    }
}
