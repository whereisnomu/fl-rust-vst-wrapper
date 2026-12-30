use fl_shell::Backend;
use std::sync::{
    Mutex,
    atomic::{AtomicU32, AtomicU64, Ordering},
};
use vst_audio::{AudioEvent, EventData};
#[cfg(feature = "effect")]
mod capture;

struct Fixture {
    instrument: bool,
    gain: AtomicU64,
    voice: AtomicU32,
    fault: u8,
    latency: u32,
    delay: Mutex<(Vec<[f32; 2]>, usize)>,
    #[cfg(feature = "effect")]
    capture: std::sync::OnceLock<Option<capture::Capture>>,
}

// MIDI notes 60 and 61 mark two simultaneous signal paths.
fn fixture_voice(note: u8, velocity: u8) -> f32 {
    let amplitude = velocity as f32 / 127.0 * 0.1;
    if note == 61 {
        -amplitude * 0.5
    } else {
        amplitude
    }
}

#[cfg(test)]
mod tests {
    use super::fixture_voice;

    #[test]
    fn marker_notes_are_distinguishable() {
        assert!(fixture_voice(60, 100) > 0.0);
        assert_eq!(fixture_voice(61, 100), -fixture_voice(60, 100) * 0.5);
    }
}

impl Backend for Fixture {
    const NAME: &'static str = if cfg!(feature = "delayed") {
        "FL Wrapper Test Delayed"
    } else if cfg!(feature = "effect") {
        "FL Wrapper Test Effect"
    } else {
        "FL Wrapper Test"
    };
    const SINGLE_CLASS: Option<bool> = Some(!cfg!(feature = "effect"));
    const IDS: [[u32; 4]; 2] = if cfg!(feature = "delayed") {
        [
            [0x464C5453, 0x54100103, 0xA1748241, 0x01000003],
            [0x464C5453, 0x54100104, 0xA1748241, 0x01000004],
        ]
    } else {
        [
            [0x464C5453, 0x54100101, 0xA1748241, 0x01000001],
            [0x464C5453, 0x54100102, 0xA1748241, 0x01000002],
        ]
    };
    const PARAMS: usize = 1;
    const GAIN_EDITOR: bool = true;
    const MIDI_MAPPING: bool = true;
    fn new(instrument: bool) -> Self {
        let fault = match std::env::var("FL_FIXTURE_FAULT").as_deref() {
            Ok("crash") => 1,
            Ok("hang") => 2,
            Ok("shutdown-hang") => 3,
            _ => 0,
        };
        let latency = std::env::var("FL_FIXTURE_LATENCY")
            .ok()
            .and_then(|v| v.parse::<u32>().ok())
            .filter(|v| *v <= 4096)
            .unwrap_or(if cfg!(feature = "delayed") { 512 } else { 0 });
        Self {
            instrument,
            gain: AtomicU64::new(1.0f64.to_bits()),
            voice: AtomicU32::new(0),
            fault,
            latency,
            delay: Mutex::new((vec![[0.0; 2]; latency as usize], 0)),
            #[cfg(feature = "effect")]
            capture: std::sync::OnceLock::new(),
        }
    }
    fn configure(&self, _rate: u32, _: u32) -> bool {
        #[cfg(feature = "effect")]
        self.capture.get_or_init(|| {
            let capture = capture::Capture::from_env(_rate);
            #[cfg(feature = "live-capture")]
            let capture = capture.or_else(|| capture::Capture::from_control(_rate));
            capture
        });
        true
    }
    fn process(
        &self,
        input: &[&[f32]],
        output: &mut [&mut [f32]],
        events: &[AudioEvent],
        _: Option<vst_audio::Transport>,
    ) {
        if self.fault == 1 {
            std::process::abort();
        }
        if self.fault == 2 {
            loop {
                std::thread::sleep(std::time::Duration::from_secs(1));
            }
        }
        let mut gain = f64::from_bits(self.gain.load(Ordering::Relaxed)) as f32;
        let mut voice = f32::from_bits(self.voice.load(Ordering::Relaxed));
        let mut delay = self.delay.lock().unwrap_or_else(|e| e.into_inner());
        let mut at = 0;
        for frame in 0..output[0].len() {
            while at < events.len() && events[at].sample_offset as usize <= frame {
                match events[at].data {
                    EventData::Midi([status, note, velocity])
                        if status & 0xf0 == 0x90 && velocity > 0 =>
                    {
                        voice = fixture_voice(note, velocity)
                    }
                    EventData::Midi([status, _, _])
                        if status & 0xf0 == 0x80 || status & 0xf0 == 0x90 =>
                    {
                        voice = 0.0
                    }
                    EventData::Midi([status, 7, value]) if status & 0xf0 == 0xb0 => {
                        gain = value as f32 / 127.0;
                    }
                    EventData::Parameter { id: 0, value } => gain = value as f32,
                    _ => {}
                }
                at += 1;
            }
            let mut sample = [0.0; 2];
            for (ch, _) in output.iter().enumerate() {
                let x = if self.instrument {
                    voice
                } else {
                    input
                        .get(ch)
                        .and_then(|p| p.get(frame))
                        .copied()
                        .unwrap_or(0.0)
                };
                sample[ch] = x * gain;
            }
            if self.latency != 0 {
                let at = delay.1;
                std::mem::swap(&mut sample, &mut delay.0[at]);
                delay.1 = (at + 1) % self.latency as usize;
            }
            for (ch, out) in output.iter_mut().enumerate() {
                out[frame] = sample[ch];
            }
        }
        self.gain.store((gain as f64).to_bits(), Ordering::Relaxed);
        self.voice.store(voice.to_bits(), Ordering::Relaxed);
        #[cfg(feature = "effect")]
        if output.len() >= 2 {
            if let Some(Some(capture)) = self.capture.get() {
                capture.push(output[0], output[1]);
            }
        }
    }
    fn set_param(&self, id: u32, value: f64) {
        if id == 0 && value.is_finite() {
            self.gain
                .store(value.clamp(0.0, 1.0).to_bits(), Ordering::Relaxed);
        }
    }
    fn get_param(&self, id: u32) -> f64 {
        if id == 0 {
            f64::from_bits(self.gain.load(Ordering::Relaxed))
        } else {
            0.0
        }
    }
    fn state(&self) -> Vec<u8> {
        self.gain.load(Ordering::Relaxed).to_le_bytes().to_vec()
    }
    fn restore(&self, bytes: &[u8]) -> bool {
        let Ok(raw) = <[u8; 8]>::try_from(bytes) else {
            return false;
        };
        let v = f64::from_bits(u64::from_le_bytes(raw));
        if !v.is_finite() || !(0.0..=1.0).contains(&v) {
            return false;
        }
        self.set_param(0, v);
        true
    }
    fn latency(&self) -> u32 {
        self.latency
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        if self.fault == 3 {
            loop {
                std::thread::sleep(std::time::Duration::from_secs(1));
            }
        }
    }
}
fl_shell::export_vst!(Fixture);
