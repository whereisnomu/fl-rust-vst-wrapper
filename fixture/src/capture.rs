//! Opt-in test-only PCM capture. Never performs file I/O in the audio callback.
use rtrb::{Consumer, Producer, RingBuffer};
use std::{
    fs::{File, OpenOptions},
    io::{Seek, SeekFrom, Write},
    path::{Path, PathBuf},
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, AtomicU64, Ordering},
    },
    thread::{self, JoinHandle},
    time::Duration,
};

const FRAMES: usize = 256;
const SLOTS: usize = 1024;
const MAX_FRAMES: u64 = 16_000_000;

struct Block {
    samples: [i32; FRAMES * 2],
    frames: usize,
}
impl Default for Block {
    fn default() -> Self {
        Self {
            samples: [0; FRAMES * 2],
            frames: 0,
        }
    }
}
struct Sender {
    queue: Producer<Block>,
    block: Block,
    frames: u64,
    armed: bool,
}
pub(crate) struct Capture {
    sender: Mutex<Sender>,
    done: Arc<AtomicBool>,
    dropped: Arc<AtomicU64>,
    limit: u64,
    trigger: bool,
    writer: Option<JoinHandle<std::io::Result<()>>>,
}

impl Capture {
    #[cfg(feature = "live-capture")]
    pub(crate) fn from_control(rate: u32) -> Option<Self> {
        // Only the separately built test effect reads this opt-in control file.
        // Read it during setup, never in the audio callback.
        let control = PathBuf::from(std::env::var_os("LOCALAPPDATA")?)
            .join("FLWrapperTest")
            .join("pdc-capture.txt");
        let metadata = std::fs::metadata(&control).ok()?;
        if !metadata.is_file() || metadata.len() > 32768 {
            return None;
        }
        let contents = std::fs::read_to_string(control).ok()?;
        let path = Path::new(contents.trim());
        Self::start(path, rate, u64::from(rate) * 30, true).ok()
    }

    pub(crate) fn from_env(rate: u32) -> Option<Self> {
        let path = std::env::var_os("FL_FIXTURE_CAPTURE")?;
        let limit = std::env::var("FL_FIXTURE_CAPTURE_FRAMES")
            .ok()
            .and_then(|v| v.parse::<u64>().ok())
            .unwrap_or(u64::from(rate) * 10);
        let trigger = std::env::var("FL_FIXTURE_CAPTURE_TRIGGER").as_deref() == Ok("1");
        Self::start(Path::new(&path), rate, limit, trigger).ok()
    }

    fn start(path: &Path, rate: u32, limit: u64, trigger: bool) -> std::io::Result<Self> {
        if !path.is_absolute()
            || !(8000..=384000).contains(&rate)
            || !(1..=MAX_FRAMES).contains(&limit)
        {
            return Err(std::io::Error::new(
                std::io::ErrorKind::InvalidInput,
                "invalid capture settings",
            ));
        }
        // Triggered captures reserve the file only after signal arrives. A silent
        // scanner instance must not claim the path before the playing instance.
        let file = if trigger {
            None
        } else {
            Some(open_capture(path)?)
        };
        let path = path.to_owned();
        let (producer, consumer) = RingBuffer::new(SLOTS);
        let done = Arc::new(AtomicBool::new(false));
        let dropped = Arc::new(AtomicU64::new(0));
        let writer_done = done.clone();
        let writer_dropped = dropped.clone();
        let writer = thread::spawn(move || {
            write_capture(file, path, consumer, rate, writer_done, writer_dropped)
        });
        Ok(Self {
            sender: Mutex::new(Sender {
                queue: producer,
                block: Block::default(),
                frames: 0,
                armed: !trigger,
            }),
            done,
            dropped,
            limit,
            trigger,
            writer: Some(writer),
        })
    }

    pub(crate) fn push(&self, left: &[f32], right: &[f32]) {
        if self.done.load(Ordering::Acquire) {
            return;
        }
        let Ok(mut sender) = self.sender.try_lock() else {
            self.dropped.fetch_add(left.len() as u64, Ordering::Relaxed);
            return;
        };
        for (&l, &r) in left.iter().zip(right) {
            if sender.frames >= self.limit {
                break;
            }
            if self.trigger && !sender.armed {
                if l.abs() > 0.000001 || r.abs() > 0.000001 {
                    sender.armed = true;
                } else {
                    continue;
                }
            }
            let at = sender.block.frames * 2;
            let pcm = |v: f32| {
                if v.is_finite() {
                    (v.clamp(-1.0, 1.0) as f64 * i32::MAX as f64) as i32
                } else {
                    0
                }
            };
            sender.block.samples[at] = pcm(l);
            sender.block.samples[at + 1] = pcm(r);
            sender.block.frames += 1;
            sender.frames += 1;
            if sender.block.frames == FRAMES || sender.frames == self.limit {
                self.flush(&mut sender);
            }
        }
        if sender.frames == self.limit {
            self.done.store(true, Ordering::Release);
        }
    }

    fn flush(&self, sender: &mut Sender) {
        let block = std::mem::take(&mut sender.block);
        let frames = block.frames;
        if frames != 0 && sender.queue.push(block).is_err() {
            self.dropped.fetch_add(frames as u64, Ordering::Relaxed);
        }
    }
}

impl Drop for Capture {
    fn drop(&mut self) {
        let mut sender = self.sender.lock().unwrap_or_else(|e| e.into_inner());
        self.flush(&mut sender);
        self.done.store(true, Ordering::Release);
        drop(sender);
        if let Some(writer) = self.writer.take() {
            let _ = writer.join();
        }
    }
}

fn open_capture(path: &Path) -> std::io::Result<File> {
    let mut file = OpenOptions::new().write(true).create_new(true).open(path)?;
    // A valid header is written only after the queue has drained successfully.
    file.write_all(&[0; 44])?;
    Ok(file)
}

fn write_capture(
    mut file: Option<File>,
    path: PathBuf,
    mut queue: Consumer<Block>,
    rate: u32,
    done: Arc<AtomicBool>,
    dropped: Arc<AtomicU64>,
) -> std::io::Result<()> {
    let mut frames = 0u64;
    loop {
        // Observe completion before checking the queue so the final push cannot be missed.
        let finished = done.load(Ordering::Acquire);
        match queue.pop() {
            Ok(block) => {
                if file.is_none() {
                    file = Some(open_capture(&path)?);
                }
                let file = file.as_mut().expect("capture file opened");
                let mut bytes = [0u8; FRAMES * 8];
                for (destination, sample) in bytes.chunks_exact_mut(4).zip(&block.samples) {
                    destination.copy_from_slice(&sample.to_le_bytes());
                }
                file.write_all(&bytes[..block.frames * 8])?;
                frames += block.frames as u64;
            }
            Err(_) if finished => break,
            Err(_) => thread::sleep(Duration::from_millis(1)),
        }
    }
    let Some(mut file) = file else { return Ok(()) };
    let bytes = (frames * 8) as u32;
    file.write_all(b"flcp")?;
    file.write_all(&16u32.to_le_bytes())?;
    file.write_all(&dropped.load(Ordering::Acquire).to_le_bytes())?;
    file.write_all(&frames.to_le_bytes())?;
    file.seek(SeekFrom::Start(0))?;
    file.write_all(b"RIFF")?;
    file.write_all(&(36 + bytes + 24).to_le_bytes())?;
    file.write_all(b"WAVEfmt ")?;
    file.write_all(&16u32.to_le_bytes())?;
    file.write_all(&1u16.to_le_bytes())?;
    file.write_all(&2u16.to_le_bytes())?;
    file.write_all(&rate.to_le_bytes())?;
    file.write_all(&(rate * 8).to_le_bytes())?;
    file.write_all(&8u16.to_le_bytes())?;
    file.write_all(&32u16.to_le_bytes())?;
    file.write_all(b"data")?;
    file.write_all(&bytes.to_le_bytes())?;
    file.flush()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn silent_trigger_does_not_claim_a_capture_path() {
        let path =
            std::env::temp_dir().join(format!("fl-fixture-trigger-{}.wav", std::process::id()));
        assert!(!path.exists(), "test path already exists");
        let capture = Capture::start(&path, 48000, 256, true).unwrap();
        capture.push(&[0.0; 512], &[0.0; 512]);
        drop(capture);
        assert!(!path.exists(), "silent instance created a capture");
    }
}
