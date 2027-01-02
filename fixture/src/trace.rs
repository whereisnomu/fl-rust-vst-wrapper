//! Opt-in lab instrumentation. No allocation, locks or file I/O in record().
use std::io::Write;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};

const LIMIT: usize = 32768;
static NEXT_ID: AtomicUsize = AtomicUsize::new(0);

struct Entry {
    kind: AtomicU64,
    frame: AtomicU64,
    value: AtomicU64,
}

pub struct GainTrace {
    directory: PathBuf,
    id: usize,
    next: AtomicUsize,
    audio_frame: AtomicU64,
    entries: Box<[Entry]>,
}

impl GainTrace {
    pub fn from_env() -> Option<Self> {
        let directory = PathBuf::from(std::env::var_os("FL_FIXTURE_GAIN_TRACE_DIR")?);
        if !directory.is_dir() { return None; }
        let entries = (0..LIMIT).map(|_| Entry {
            kind: AtomicU64::new(0), frame: AtomicU64::new(0), value: AtomicU64::new(0),
        }).collect();
        Some(Self { directory, id: NEXT_ID.fetch_add(1, Ordering::Relaxed), next: AtomicUsize::new(0), audio_frame: AtomicU64::new(0), entries })
    }

    pub fn begin_block(&self, frames: usize) -> u64 {
        self.audio_frame.fetch_add(frames as u64, Ordering::Relaxed)
    }

    pub fn record(&self, kind: u64, frame: u64, value: f64) {
        let index = self.next.fetch_add(1, Ordering::SeqCst);
        if let Some(entry) = self.entries.get(index) {
            entry.frame.store(frame, Ordering::Relaxed);
            entry.value.store(value.to_bits(), Ordering::Relaxed);
            entry.kind.store(kind, Ordering::Release);
        }
    }
}

impl Drop for GainTrace {
    fn drop(&mut self) {
        let path = self.directory.join(format!("fixture-gain-{}-{}.log", std::process::id(), self.id));
        let Ok(file) = std::fs::OpenOptions::new().write(true).create_new(true).open(path) else { return; };
        let mut out = std::io::BufWriter::new(file);
        let count = self.next.load(Ordering::Acquire);
        let _ = writeln!(out, "version=2 count={count} dropped={}", count.saturating_sub(LIMIT));
        for (index, entry) in self.entries.iter().take(count).enumerate() {
            let kind = entry.kind.load(Ordering::Acquire);
            let _ = writeln!(out, "{index} {kind} {} {:.17}", entry.frame.load(Ordering::Relaxed), f64::from_bits(entry.value.load(Ordering::Relaxed)));
        }
    }
}
