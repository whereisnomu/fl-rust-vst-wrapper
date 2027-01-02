//! One diagnostic per failed offline pass. No actions in realtime process().
use std::{
    hash::{BuildHasher, RandomState},
    io::{self, Write},
    path::{Path, PathBuf},
    sync::{
        Mutex,
        atomic::{AtomicBool, Ordering},
    },
};

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum ExportError {
    LoadFailed,
    Timeout,
    ProcessFailed,
    Incomplete,
}

impl ExportError {
    pub fn code(self) -> &'static str {
        match self {
            Self::LoadFailed => "load_failed",
            Self::Timeout => "timeout",
            Self::ProcessFailed => "process_failed",
            Self::Incomplete => "incomplete",
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct ExportFailure {
    pub instance: u64,
    pub attempt: u64,
    pub revision: u64,
    pub frame: u64,
    pub error: ExportError,
    pub saved: bool,
}

impl ExportFailure {
    pub fn caption(&self) -> String {
        let reason = match self.error {
            ExportError::LoadFailed => "load failed",
            ExportError::Timeout => "timeout",
            ExportError::ProcessFailed => "processing failed",
            ExportError::Incomplete => "incomplete",
        };
        let suffix = if self.saved { "" } else { " (unsaved)" };
        format!(
            "Export #{0} {reason}{suffix} [{1:04x}]",
            self.attempt,
            self.instance & 0xffff
        )
    }

    fn save(&self, plugin: &Path) -> io::Result<()> {
        let dir = std::env::var_os("FL_WRAPPER_REPORT_DIR")
            .map(PathBuf::from)
            .or_else(|| {
                std::env::var_os("LOCALAPPDATA")
                    .map(|p| PathBuf::from(p).join("FLRustWrapper/export-faults"))
            })
            .filter(|p| p.is_absolute())
            .ok_or_else(|| io::Error::other("no export report directory"))?;
        std::fs::create_dir_all(&dir)?;
        let pid = std::process::id();
        let name = format!("export-{pid}-{:016x}-{}.xml", self.instance, self.attempt);
        let mut file = std::fs::File::create_new(dir.join(name))?;
        let plugin = plugin
            .file_name()
            .unwrap_or_default()
            .to_string_lossy()
            .replace(['\u{fffe}', '\u{ffff}'], "?")
            .replace(|c: char| c.is_control(), "?")
            .replace('&', "&amp;")
            .replace('<', "&lt;")
            .replace('>', "&gt;")
            .replace('"', "&quot;");
        writeln!(
            file,
            "<export_failure pid=\"{pid}\" instance=\"{:016x}\" attempt=\"{}\" revision=\"{}\" frame=\"{}\" error=\"{}\" plugin=\"{plugin}\"/>",
            self.instance,
            self.attempt,
            self.revision,
            self.frame,
            self.error.code()
        )
    }
}

pub(crate) struct Export {
    pub instance: u64,
    next: AtomicBool,
    failure: Mutex<Option<ExportFailure>>,
}

impl Export {
    pub fn new() -> Self {
        Self {
            // Different VST modules can each have their own process-local statics.
            instance: RandomState::new().hash_one(std::process::id()),
            next: AtomicBool::new(true),
            failure: Mutex::new(None),
        }
    }

    pub fn arm(&self) {
        self.next.store(true, Ordering::Release);
    }

    // setupProcessing and setProcessing may both precede the same first block.
    // A return to live playback must leave the preceding warning visible.
    pub fn begin_if_armed(&self) -> bool {
        if !self.next.swap(false, Ordering::AcqRel) {
            return false;
        }
        *self.failure.lock().unwrap_or_else(|e| e.into_inner()) = None;
        true
    }

    pub fn failure(&self) -> Option<ExportFailure> {
        self.failure
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone()
    }

    // Called only by the serialized offline callback, once on the first failure.
    pub fn fail(&self, attempt: u64, revision: u64, frame: u64, error: ExportError, plugin: &Path) {
        let mut report = ExportFailure {
            instance: self.instance,
            attempt,
            revision,
            frame,
            error,
            saved: false,
        };
        report.saved = report.save(plugin).is_ok();
        *self.failure.lock().unwrap_or_else(|e| e.into_inner()) = Some(report);
    }
}
