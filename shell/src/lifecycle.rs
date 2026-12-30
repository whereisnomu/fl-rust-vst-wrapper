//! Opt-in host lifecycle diagnostics. Never called from the audio callback.
use std::{
    fs::{File, OpenOptions},
    io::Write,
    sync::atomic::{AtomicU64, Ordering},
    time::{SystemTime, UNIX_EPOCH},
};

static NEXT_ID: AtomicU64 = AtomicU64::new(1);

pub(super) struct LifecycleTrace {
    file: File,
    module: &'static str,
    id: u64,
}

impl LifecycleTrace {
    pub(super) fn new(module: &'static str) -> Option<Self> {
        let path = std::env::var_os("FL_WRAPPER_LIFECYCLE_TRACE")?;
        let file = OpenOptions::new()
            .create(true)
            .append(true)
            .open(path)
            .ok()?;
        let trace = Self {
            file,
            module,
            id: NEXT_ID.fetch_add(1, Ordering::Relaxed),
        };
        Some(trace)
    }

    pub(super) fn event(&self, phase: &str) {
        let micros = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_micros();
        let line = format!(
            "unix_us={micros} pid={} module={} instance={} phase={phase}\n",
            std::process::id(),
            self.module,
            self.id
        );
        // A single write keeps short records together across processes.
        let _ = (&self.file).write_all(line.as_bytes());
    }
}

impl Drop for LifecycleTrace {
    fn drop(&mut self) {
        self.event("trace_released");
    }
}
