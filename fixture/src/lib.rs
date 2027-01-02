use fl_shell::Backend;
use std::sync::{
    Mutex,
    atomic::{AtomicU32, AtomicU64, Ordering},
};
use vst_audio::{AudioEvent, EventData};
#[cfg(feature = "effect")]
mod capture;
#[cfg(feature = "gain-interleaving-trace")]
mod trace;

// Model a thread-owned helper window whose lifetime exceeds IPlugView's.
// The built-in STATIC class never calls into the fixture after unload.
#[cfg(windows)]
#[link(name = "user32")]
unsafe extern "system" {
    fn CreateWindowExW(
        ex: u32,
        class: *const u16,
        title: *const u16,
        style: u32,
        x: i32,
        y: i32,
        width: i32,
        height: i32,
        parent: isize,
        menu: isize,
        instance: isize,
        param: isize,
    ) -> isize;
    fn DestroyWindow(window: isize) -> i32;
}
#[cfg(windows)]
fn queue_fixture() -> isize {
    if std::env::var_os("FL_FIXTURE_QUEUE").is_none() {
        return 0;
    }
    let class: Vec<_> = "STATIC\0".encode_utf16().collect();
    let title: Vec<_> = format!("FLQueue-{}\0", std::process::id())
        .encode_utf16()
        .collect();
    // HWND_MESSAGE. No visible surface, owner or input focus.
    unsafe {
        CreateWindowExW(
            0,
            class.as_ptr(),
            title.as_ptr(),
            0,
            0,
            0,
            0,
            0,
            -3,
            0,
            0,
            0,
        )
    }
}

struct Fixture {
    #[cfg(windows)]
    queue_window: isize,
    instrument: bool,
    gain: AtomicU64,
    #[cfg(feature = "separate-controller")]
    processor_gain: AtomicU64,
    #[cfg(feature = "runtime-shared-gain")]
    shared_gain: bool,
    #[cfg(feature = "gain-interleaving-trace")]
    gain_trace: Option<trace::GainTrace>,
    voice: AtomicU32,
    fault: u8,
    latency: u32,
    tail: u32,
    delay: Mutex<(Vec<[f32; 2]>, usize)>,
    echo: Mutex<(Vec<[f32; 2]>, usize)>,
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

    #[cfg(feature = "separate-controller")]
    #[test]
    fn controller_and_processor_are_independent_until_restore() {
        use super::{Backend, Fixture, Ordering};
        let fixture = Fixture::new(false);
        fixture.set_param(0, 0.25);
        assert_eq!(fixture.get_param(0), 0.25);
        assert_eq!(f64::from_bits(fixture.processor_gain.load(Ordering::Relaxed)), 1.0);
        assert!(fixture.restore(&0.5f64.to_bits().to_le_bytes()));
        assert_eq!(f64::from_bits(fixture.processor_gain.load(Ordering::Relaxed)), 0.5);
    }

    #[cfg(all(feature = "dynamic-tail", feature = "separate-controller", not(feature = "controller-tail-observer")))]
    #[test]
    fn dynamic_tail_uses_processor_state() {
        use super::{Backend, Fixture, Ordering};
        let fixture = Fixture::new(false);
        fixture.set_param(0, 0.0);
        assert_eq!(fixture.tail_samples(), 8192);
        fixture.processor_gain.store(0.0f64.to_bits(), Ordering::Relaxed);
        assert_eq!(fixture.tail_samples(), fixture.tail);
    }

    #[cfg(feature = "controller-tail-observer")]
    #[test]
    fn dynamic_tail_can_observe_controller_without_changing_processor() {
        use super::{Backend, Fixture, Ordering};
        let fixture = Fixture::new(false);
        fixture.set_param(0, 0.0);
        assert_eq!(fixture.tail_samples(), fixture.tail);
        assert_eq!(f64::from_bits(fixture.processor_gain.load(Ordering::Relaxed)), 1.0);
        fixture.processor_gain.store(0.0f64.to_bits(), Ordering::Relaxed);
        fixture.set_param(0, 1.0);
        assert_eq!(fixture.tail_samples(), 8192);
    }

    #[cfg(feature = "runtime-shared-gain")]
    #[test]
    fn runtime_switch_selects_only_audio_gain_storage() {
        use super::{Backend, Fixture};
        let mut fixture = Fixture::new(false);
        fixture.latency = 0;
        fixture.echo = std::sync::Mutex::new((Vec::new(), 0));
        fixture.set_param(0, 0.25);
        fixture.shared_gain = false;
        let input = [1.0; 4];
        let mut left = [0.0; 4];
        let mut right = [0.0; 4];
        fixture.process(&[&input, &input], &mut [&mut left, &mut right], &[], None);
        assert_eq!(left, [1.0; 4]);
        fixture.shared_gain = true;
        fixture.process(&[&input, &input], &mut [&mut left, &mut right], &[], None);
        assert_eq!(left, [0.25; 4]);
        assert_eq!(right, left);
    }

    #[cfg(feature = "runtime-shared-gain")]
    #[test]
    fn controller_update_between_automation_blocks_changes_only_shared_processor() {
        use super::{AudioEvent, Backend, EventData, Fixture};

        for shared in [false, true] {
            let mut fixture = Fixture::new(false);
            fixture.latency = 0;
            fixture.echo = std::sync::Mutex::new((Vec::new(), 0));
            fixture.shared_gain = shared;
            let input = [1.0; 4];
            let mut left = [0.0; 4];
            let mut right = [0.0; 4];
            let automation = [AudioEvent {
                sample_offset: 2,
                bus: 0,
                data: EventData::Parameter { id: 0, value: 0.5 },
            }];
            fixture.process(&[&input, &input], &mut [&mut left, &mut right], &automation, None);
            assert_eq!(left, [1.0, 1.0, 0.5, 0.5]);
            fixture.set_param(0, 0.25);
            fixture.process(&[&input, &input], &mut [&mut left, &mut right], &[], None);
            assert_eq!(left, [if shared { 0.25 } else { 0.5 }; 4]);
            assert_eq!(right, left);
        }
    }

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
    fn accepts_controller_param(&self, id: u32, value: f64) -> bool {
        !(cfg!(feature = "reject-parameter") && id == 0
            && (value == 0.25 || (0.49..=0.51).contains(&value)))
    }
    const GAIN_EDITOR: bool = true;
    fn before_gain_editor(&self) {
        if self.fault == 4 {
            std::process::exit(87);
        }
    }
    const MIDI_MAPPING: bool = true;
    fn new(instrument: bool) -> Self {
        let fault = match std::env::var("FL_FIXTURE_FAULT").as_deref() {
            Ok("crash") => 1,
            Ok("hang") => 2,
            Ok("shutdown-hang") => 3,
            Ok("editor-crash") => 4,
            Ok("signal") => 5,
            _ => 0,
        };
        let latency = std::env::var("FL_FIXTURE_LATENCY")
            .ok()
            .and_then(|v| v.parse::<u32>().ok())
            .filter(|v| *v <= 4096)
            .unwrap_or(
                if cfg!(any(feature = "delayed", feature = "effect-delay-only")) {
                    512
                } else {
                    0
                },
            );
        Self {
            #[cfg(windows)]
            queue_window: queue_fixture(),
            instrument,
            gain: AtomicU64::new(1.0f64.to_bits()),
            #[cfg(feature = "separate-controller")]
            processor_gain: AtomicU64::new(1.0f64.to_bits()),
            #[cfg(feature = "runtime-shared-gain")]
            shared_gain: std::env::var("FL_FIXTURE_SHARED_GAIN").as_deref() == Ok("1"),
            #[cfg(feature = "gain-interleaving-trace")]
            gain_trace: trace::GainTrace::from_env(),
            voice: AtomicU32::new(0),
            fault,
            latency,
            tail: std::env::var("FL_FIXTURE_TAIL")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(0),
            delay: Mutex::new((vec![[0.0; 2]; latency as usize], 0)),
            echo: Mutex::new((
                vec![
                    [0.0; 2];
                    std::env::var("FL_FIXTURE_ECHO_FRAMES")
                        .ok()
                        .and_then(|v| v.parse::<usize>().ok())
                        .filter(|v| *v <= 8192)
                        .unwrap_or(0)
                ],
                0,
            )),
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
        context: Option<vst_audio::Transport>,
    ) {
        #[cfg(feature = "context-observer")]
        {
            let _ = (input, events);
            // Dedicated test build only: encode the context seen by the plugin
            // into audio so the host can assert it across the worker boundary.
            let (flags, tempo) = match context {
                None => (0.0, -0.5),
                Some(c) => {
                    let state = c.validity | 1 | (u32::from(c.playing) << 1)
                        | (u32::from(c.cycling) << 2) | (u32::from(c.recording) << 3);
                    (state as f32 / 262144.0, if c.validity & 1024 != 0 { c.tempo as f32 / 1000.0 } else { -0.25 })
                }
            };
            output[0].fill(flags);
            output[1].fill(tempo);
            return;
        }
        #[cfg(not(feature = "context-observer"))]
        let _ = context;
        #[allow(unreachable_code)]
        if self.fault == 1 {
            std::process::abort();
        }
        if self.fault == 2 {
            loop {
                std::thread::sleep(std::time::Duration::from_secs(1));
            }
        }
        if self.fault == 5 && input.first().is_some_and(|ch| ch.contains(&0.9375)) {
            std::thread::sleep(std::time::Duration::from_millis(160));
        }
        #[cfg(not(feature = "separate-controller"))]
        let processor_gain = &self.gain;
        #[cfg(all(feature = "separate-controller", not(feature = "runtime-shared-gain")))]
        let processor_gain = &self.processor_gain;
        #[cfg(feature = "runtime-shared-gain")]
        let processor_gain = if self.shared_gain { &self.gain } else { &self.processor_gain };
        #[cfg(feature = "gain-interleaving-trace")]
        let trace_frame = self.gain_trace.as_ref().map(|trace| trace.begin_block(output[0].len())).unwrap_or(0);
        #[cfg(feature = "gain-interleaving-trace")]
        if let Some(trace) = &self.gain_trace {
            trace.record(1, trace_frame, 0.0);
            if let Some((offset, sample)) = input.first().and_then(|ch| ch.iter().enumerate().find(|(_, sample)| **sample != 0.0)) {
                trace.record(8, trace_frame + offset as u64, *sample as f64);
            }
        }
        let mut gain = f64::from_bits(processor_gain.load(Ordering::Relaxed)) as f32;
        #[cfg(feature = "gain-interleaving-trace")]
        if let Some(trace) = &self.gain_trace { trace.record(2, trace_frame, gain as f64); }
        let mut voice = f32::from_bits(self.voice.load(Ordering::Relaxed));
        let mut delay = self.delay.lock().unwrap_or_else(|e| e.into_inner());
        let mut echo = self.echo.lock().unwrap_or_else(|e| e.into_inner());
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
                    EventData::Parameter { id: 0, value } => {
                        gain = value as f32;
                        #[cfg(feature = "gain-interleaving-trace")]
                        if let Some(trace) = &self.gain_trace { trace.record(3, trace_frame + frame as u64, value); }
                    },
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
            if self.fault == 5 {
                // Exact input markers keep the faults independent of worker block size.
                for x in &mut sample {
                    if *x == 0.8125 {
                        *x = f32::NAN;
                    } else if x.abs() == 0.75 {
                        *x = f32::INFINITY.copysign(*x);
                    }
                }
            }
            if !echo.0.is_empty() {
                let at = echo.1;
                let previous = echo.0[at];
                echo.0[at] = sample;
                echo.1 = (at + 1) % echo.0.len();
                for ch in 0..2 {
                    sample[ch] += previous[ch] * 0.5;
                }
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
        #[cfg(feature = "gain-interleaving-trace")]
        if let Some(trace) = &self.gain_trace { trace.record(4, trace_frame + output[0].len() as u64, gain as f64); }
        processor_gain.store((gain as f64).to_bits(), Ordering::Relaxed);
        #[cfg(feature = "gain-interleaving-trace")]
        if let Some(trace) = &self.gain_trace { trace.record(5, trace_frame + output[0].len() as u64, gain as f64); }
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
            #[cfg(feature = "gain-interleaving-trace")]
            if let Some(trace) = &self.gain_trace { trace.record(6, 0, value); }
            self.gain
                .store(value.clamp(0.0, 1.0).to_bits(), Ordering::Relaxed);
            #[cfg(feature = "gain-interleaving-trace")]
            if let Some(trace) = &self.gain_trace { trace.record(7, 0, value); }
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
        #[cfg(feature = "separate-controller")]
        self.processor_gain.store(v.to_bits(), Ordering::Relaxed);
        true
    }
    fn latency(&self) -> u32 {
        self.latency
    }
    fn tail_samples(&self) -> u32 {
        #[cfg(feature = "dynamic-tail")]
        {
            #[cfg(all(feature = "separate-controller", not(feature = "controller-tail-observer")))]
            let gain = &self.processor_gain;
            #[cfg(any(not(feature = "separate-controller"), feature = "controller-tail-observer"))]
            let gain = &self.gain;
            return if f64::from_bits(gain.load(Ordering::Relaxed)) > 0.5 {
                8192
            } else {
                self.tail
            };
        }
        #[cfg(not(feature = "dynamic-tail"))]
        self.tail
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        #[cfg(windows)]
        if self.queue_window != 0 {
            unsafe { DestroyWindow(self.queue_window) };
        }
        if self.fault == 3 {
            loop {
                std::thread::sleep(std::time::Duration::from_secs(1));
            }
        }
    }
}
fl_shell::export_vst!(Fixture);
