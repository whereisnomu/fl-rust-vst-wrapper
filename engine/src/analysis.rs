//! Lifetime signal counters and optional output metering via a bounded SPSC queue.
use std::sync::{
    Arc, Mutex,
    atomic::{AtomicBool, AtomicU64, Ordering},
};

const CHUNK: usize = 256;
const CAPACITY: usize = 64;

#[derive(Debug, Default, PartialEq, Eq)]
pub struct SignalStats {
    pub nonfinite: [u64; 2],
    pub above_unity: [u64; 2],
    pub missed_blocks: u64,
    pub missed_frames: u64,
}

#[derive(Default)]
pub(crate) struct SignalCounters {
    nonfinite: [AtomicU64; 2],
    above_unity: [AtomicU64; 2],
    missed_blocks: AtomicU64,
    missed_frames: AtomicU64,
}

impl SignalCounters {
    pub(crate) fn add(&self, invalid: [u32; 2], over: [u32; 2], missed: u32) {
        for ch in 0..2 {
            if invalid[ch] != 0 {
                self.nonfinite[ch].fetch_add(invalid[ch] as u64, Ordering::Relaxed);
            }
            if over[ch] != 0 {
                self.above_unity[ch].fetch_add(over[ch] as u64, Ordering::Relaxed);
            }
        }
        if missed != 0 {
            self.missed_blocks.fetch_add(1, Ordering::Relaxed);
            self.missed_frames
                .fetch_add(missed as u64, Ordering::Relaxed);
        }
    }

    pub(crate) fn read(&self) -> SignalStats {
        let load = |n: &AtomicU64| n.load(Ordering::Relaxed);
        SignalStats {
            nonfinite: self.nonfinite.each_ref().map(load),
            above_unity: self.above_unity.each_ref().map(load),
            missed_blocks: load(&self.missed_blocks),
            missed_frames: load(&self.missed_frames),
        }
    }
}

pub(crate) struct Block {
    epoch: u64,
    len: usize,
    samples: [[f32; CHUNK]; 2],
}

#[derive(Default)]
struct Summary {
    epoch: u64,
    frames: u64,
    peak: [f64; 2],
    squares: [f64; 2],
    sum: [f64; 2],
    nonfinite: u64,
}

pub(crate) struct Analyzer {
    enabled: AtomicBool,
    epoch: AtomicU64,
    dropped: AtomicU64,
    summary: Mutex<Summary>,
}

impl Analyzer {
    pub(crate) fn new() -> (Arc<Self>, rtrb::Producer<Block>, rtrb::Consumer<Block>) {
        let (tx, rx) = rtrb::RingBuffer::new(CAPACITY);
        (
            Arc::new(Self {
                enabled: AtomicBool::new(false),
                epoch: AtomicU64::new(0),
                dropped: AtomicU64::new(0),
                summary: Mutex::new(Summary::default()),
            }),
            tx,
            rx,
        )
    }

    pub(crate) fn enabled(&self) -> bool {
        self.enabled.load(Ordering::Acquire)
    }

    pub(crate) fn set_enabled(&self, enabled: bool) {
        self.enabled.store(false, Ordering::Release);
        if enabled {
            let epoch = self.epoch.fetch_add(1, Ordering::AcqRel) + 1;
            *self.summary.lock().unwrap_or_else(|e| e.into_inner()) = Summary {
                epoch,
                ..Summary::default()
            };
            self.enabled.store(true, Ordering::Release);
        }
    }

    // Called only by the serialized VST audio callback. No locks, allocation or I/O.
    pub(crate) fn capture(&self, tx: &mut rtrb::Producer<Block>, output: &[&mut [f32]]) {
        if !self.enabled() || output.len() != 2 || output[0].len() != output[1].len() {
            return;
        }
        let epoch = self.epoch.load(Ordering::Acquire);
        for start in (0..output[0].len()).step_by(CHUNK) {
            let len = CHUNK.min(output[0].len() - start);
            let mut block = Block {
                epoch,
                len,
                samples: [[0.0; CHUNK]; 2],
            };
            for ch in 0..2 {
                block.samples[ch][..len].copy_from_slice(&output[ch][start..start + len]);
            }
            if tx.push(block).is_err() {
                self.dropped.fetch_add(1, Ordering::Relaxed);
            }
        }
    }

    // Called by the control thread, with a bounded amount of work per iteration.
    pub(crate) fn consume(&self, rx: &mut rtrb::Consumer<Block>) {
        let mut summary = self.summary.lock().unwrap_or_else(|e| e.into_inner());
        for _ in 0..CAPACITY {
            let Ok(block) = rx.pop() else { break };
            if !self.enabled() || block.epoch != summary.epoch {
                continue;
            }
            summary.frames = summary.frames.saturating_add(block.len as u64);
            for ch in 0..2 {
                for &sample in &block.samples[ch][..block.len] {
                    if sample.is_finite() {
                        let x = sample as f64;
                        summary.peak[ch] = summary.peak[ch].max(x.abs());
                        summary.squares[ch] += x * x;
                        summary.sum[ch] += x;
                    } else {
                        summary.nonfinite = summary.nonfinite.saturating_add(1);
                    }
                }
            }
        }
    }

    pub(crate) fn status(&self) -> String {
        if !self.enabled() {
            return "Analyzer off".into();
        }
        let s = self.summary.lock().unwrap_or_else(|e| e.into_inner());
        let rms = |ch: usize| (s.squares[ch] / s.frames.max(1) as f64).sqrt();
        let db = |x: f64| if x > 0.0 { 20.0 * x.log10() } else { -120.0 };
        format!(
            "Peak L/R {:.1}/{:.1} dBFS  RMS {:.1}/{:.1}  DC {:+.3}/{:+.3}  Drop {}  Invalid {}",
            db(s.peak[0]),
            db(s.peak[1]),
            db(rms(0)),
            db(rms(1)),
            s.sum[0] / s.frames.max(1) as f64,
            s.sum[1] / s.frames.max(1) as f64,
            self.dropped.load(Ordering::Relaxed),
            s.nonfinite
        )
    }

    /// Called only from the control thread. Values are linear amplitudes.
    pub(crate) fn metrics_line(&self) -> String {
        let s = self.summary.lock().unwrap_or_else(|e| e.into_inner());
        let rms = |ch: usize| (s.squares[ch] / s.frames.max(1) as f64).sqrt();
        format!(
            "enabled={} frames={} peak_l={:.9} peak_r={:.9} rms_l={:.9} rms_r={:.9} dropped_blocks={} invalid_samples={}",
            self.enabled(),
            s.frames,
            s.peak[0],
            s.peak[1],
            rms(0),
            rms(1),
            self.dropped.load(Ordering::Relaxed),
            s.nonfinite
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn signal_counts_separate_frames_from_callbacks() {
        let c = SignalCounters::default();
        c.add([1, 0], [0, 7], 128);
        c.add([0, 3], [4, 0], 0);
        c.add([0, 0], [0, 0], 1);
        assert_eq!(
            c.read(),
            SignalStats {
                nonfinite: [1, 3],
                above_unity: [4, 7],
                missed_blocks: 2,
                missed_frames: 129
            }
        );
    }

    #[test]
    fn meters_stereo_and_resets_without_reusing_old_blocks() {
        let (meter, mut tx, mut rx) = Analyzer::new();
        let mut left = [0.5; 300];
        let mut right = [-0.25; 300];
        meter.capture(&mut tx, &mut [&mut left, &mut right]);
        meter.consume(&mut rx);
        assert_eq!(meter.summary.lock().unwrap().frames, 0);
        meter.set_enabled(true);
        meter.capture(&mut tx, &mut [&mut left, &mut right]);
        meter.consume(&mut rx);
        {
            let s = meter.summary.lock().unwrap();
            assert_eq!(s.frames, 300);
            assert_eq!(s.peak, [0.5, 0.25]);
            assert_eq!(s.squares, [75.0, 18.75]);
            assert_eq!(s.sum, [150.0, -75.0]);
        }
        assert!(meter.status().contains("DC +0.500/-0.250"));
        meter.capture(&mut tx, &mut [&mut left, &mut right]);
        meter.set_enabled(false);
        meter.set_enabled(true);
        meter.consume(&mut rx);
        assert_eq!(meter.summary.lock().unwrap().frames, 0);
    }

    #[test]
    fn overflow_and_nonfinite_samples_are_counted() {
        let (meter, mut tx, mut rx) = Analyzer::new();
        meter.set_enabled(true);
        let mut left = [f32::NAN; CHUNK];
        let mut right = [0.0; CHUNK];
        for _ in 0..CAPACITY + 1 {
            meter.capture(&mut tx, &mut [&mut left, &mut right]);
        }
        meter.consume(&mut rx);
        assert_eq!(meter.dropped.load(Ordering::Relaxed), 1);
        assert_eq!(
            meter.summary.lock().unwrap().nonfinite,
            (CAPACITY * CHUNK) as u64
        );
    }
}
