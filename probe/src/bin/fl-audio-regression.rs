//! All effects share one copy of the engine, just like mixer slots in FL.
use fl_engine::{Preset, WrapperEngine};
use std::{
    collections::HashSet,
    path::PathBuf,
    thread,
    time::{Duration, Instant},
};
use vst_audio::{AudioEvent, EventData, Transport};

const COUNT: usize = 8;
const FRAMES: usize = 16384;

// Instrument this executable only. Other threads may legitimately allocate.
thread_local! {
    static ALLOCATIONS: std::cell::Cell<Option<usize>> = const { std::cell::Cell::new(None) };
}
struct CountingAllocator;
#[global_allocator]
static ALLOCATOR: CountingAllocator = CountingAllocator;
// SAFETY: preserve the system allocator's layout, pointers and deallocation rules.
unsafe impl std::alloc::GlobalAlloc for CountingAllocator {
    unsafe fn alloc(&self, layout: std::alloc::Layout) -> *mut u8 {
        let _ = ALLOCATIONS.try_with(|count| {
            if let Some(n) = count.get() {
                count.set(Some(n.saturating_add(1)));
            }
        });
        unsafe { std::alloc::System.alloc(layout) }
    }
    unsafe fn dealloc(&self, ptr: *mut u8, layout: std::alloc::Layout) {
        unsafe { std::alloc::System.dealloc(ptr, layout) }
    }
}

#[derive(Clone, Copy, PartialEq)]
enum Pass {
    Automate,
    Preserve,
    Reset,
}

fn render(engine: &WrapperEngine, index: usize, pass: Pass) -> Result<(), String> {
    let gain = if pass == Pass::Reset {
        1.
    } else {
        (index + 1) as f32 / COUNT as f32
    };
    let left: Vec<_> = (0..FRAMES)
        .map(|n| ((n * (index + 1)) % 251 + 1) as f32 / 256.)
        .collect();
    let right: Vec<_> = left.iter().rev().map(|x| -x).collect();
    let mut l = vec![f32::NAN; FRAMES];
    let mut r = l.clone();
    let event = AudioEvent {
        sample_offset: 0,
        bus: 0,
        data: EventData::Parameter {
            id: 0,
            value: gain.into(),
        },
    };
    let events = if pass == Pass::Automate {
        std::slice::from_ref(&event)
    } else {
        &[]
    };
    if !engine.process_offline(&[&left, &right], &mut [&mut l, &mut r], events, None) {
        return Err(format!(
            "offline processing failed on slot {index}: {}",
            engine.status()
        ));
    }
    let delay = engine.latency() as usize;
    if delay != 4096 {
        return Err(format!("slot {index} latency {delay}"));
    }
    for (input, output) in [(&left, &l), (&right, &r)] {
        for n in delay..FRAMES {
            let expected = input[n - delay] * gain;
            if output[n] != expected {
                return Err(format!(
                    "slot {index} frame {n}: {} expected {expected}",
                    output[n]
                ));
            }
        }
    }
    Ok(())
}

fn check(engines: &[WrapperEngine], preset: &[u8], pass: Pass) -> Result<(), String> {
    let rate = match pass {
        Pass::Automate => 48000,
        Pass::Preserve => 44100,
        Pass::Reset => 96000,
    };
    let start = Instant::now();
    for e in engines {
        if pass == Pass::Reset {
            // A later restore must beat queued edits and a late snapshot alike.
            e.set_param(0, 0.0625);
        }
        if !e.configure_offline(rate) || (pass != Pass::Preserve && !e.restore(preset)) {
            return Err("setup failed".into());
        }
    }
    loop {
        let pids: HashSet<_> = engines
            .iter()
            .filter(|e| e.status() == "Running")
            .filter_map(|e| e.worker_pid())
            .collect();
        if pids.len() == COUNT {
            println!(
                "rate={rate} live={} ready_ms={}",
                pids.len(),
                start.elapsed().as_millis()
            );
            break;
        }
        if start.elapsed() > Duration::from_secs(10) {
            return Err(format!(
                "only {} distinct workers after 10s: {:?}",
                pids.len(),
                engines
                    .iter()
                    .map(WrapperEngine::status)
                    .collect::<Vec<_>>()
            ));
        }
        thread::sleep(Duration::from_millis(5));
    }
    thread::scope(|s| {
        let jobs: Vec<_> = engines
            .iter()
            .enumerate()
            .map(|(i, e)| s.spawn(move || render(e, i, pass)))
            .collect();
        for job in jobs {
            job.join().map_err(|_| "render panicked")??;
        }
        Ok::<(), String>(())
    })?;
    println!("exact_samples={}", COUNT * 2 * (FRAMES - 4096));
    Ok(())
}

fn masked_failure(preset: &[u8]) -> Result<(), Box<dyn std::error::Error>> {
    let dir = PathBuf::from(std::env::var_os("FL_WRAPPER_REPORT_DIR").ok_or("report folder")?);
    assert!(dir.is_absolute() && !dir.exists());
    assert!(std::env::var_os("FL_WRAPPER_TRACE").is_none());
    let missing = dir.join("missing-lab.vst3");
    let bad_preset = Preset {
        plugin: missing,
        ..Default::default()
    }
    .encode()?;
    let good = WrapperEngine::new();
    let bad = WrapperEngine::new();
    let observers = [good.shutdown_observer(), bad.shutdown_observer()];
    assert!(good.configure_offline(48000) && good.restore(preset));
    assert!(bad.configure_offline(48000) && bad.restore(&bad_preset));
    let block = |engine: &WrapperEngine, value: f32, expected: bool| {
        let input = vec![value; FRAMES];
        let mut left = vec![0.; FRAMES];
        let mut right = left.clone();
        let ok = engine.process_offline(&[&input, &input], &mut [&mut left, &mut right], &[], None);
        assert_eq!(ok, expected, "{}", engine.status());
        if !ok {
            // Same policy as the VST3 shell when a backend fails.
            left.fill(0.);
            right.fill(0.);
        }
        assert_eq!(left, right);
        left
    };
    let masked = block(&bad, 0.5, false);
    let first = bad.export_failure().ok_or("missing first failure")?;
    assert_eq!(first.instance, bad.instance_id());
    assert_ne!(first.instance, good.instance_id());
    assert_eq!(first.error, fl_engine::ExportError::LoadFailed);
    assert!(first.saved && first.attempt == 1 && first.frame == 0);
    block(&bad, 0.5, false);
    assert_eq!(bad.export_failure().as_ref(), Some(&first));
    let audible = block(&good, 0.25, true);
    assert!(good.export_failure().is_none());
    let mix: Vec<_> = audible
        .iter()
        .zip(masked)
        .flat_map(|(a, b)| (((a + b) * 32768.) as i16).to_le_bytes())
        .collect();
    assert!(
        mix[8192..]
            .chunks_exact(2)
            .all(|s| s == 8192i16.to_le_bytes())
    );
    assert!(
        dir.is_dir(),
        "audible mix masked failed slot, no export report"
    );
    assert_eq!(std::fs::read_dir(&dir)?.count(), 1);
    std::io::Write::write_all(&mut std::fs::File::create_new(dir.join("mix.pcm"))?, &mix)?;
    assert!(bad.restore(preset) && bad.configure_offline(48000));
    assert!(block(&bad, 0., true).iter().all(|v| *v == 0.));
    assert!(bad.export_failure().is_none());
    assert!(block(&bad, 0.5, true)[4096..].iter().all(|v| *v == 0.5));
    assert_eq!(std::fs::read_dir(&dir)?.count(), 2);
    println!(
        "pid={} instance={:016x} revision={} recovered=1",
        std::process::id(),
        first.instance,
        first.revision
    );
    drop((good, bad));
    let start = Instant::now();
    while observers.iter().any(|o| !o.is_stopped()) {
        assert!(start.elapsed() < Duration::from_secs(15));
        thread::sleep(Duration::from_millis(5));
    }
    Ok(())
}

fn signal_check(preset: &[u8]) -> Result<(), String> {
    let engine = WrapperEngine::with_stereo_bypass(true);
    let observer = engine.shutdown_observer();
    assert!(engine.configure_offline(48000) && engine.restore(preset));
    let mut left = vec![0.25f32; FRAMES];
    let mut right = vec![-0.125f32; FRAMES];
    left[726] = 0.8125;
    left[727] = 0.75;
    right[726] = -0.75;
    right[728] = 0.8125;
    left[729] = 1.5;
    right[730] = -2.;
    left[731] = -0.;
    let mut l = vec![0.; FRAMES];
    let mut r = l.clone();
    assert!(engine.process_offline(&[&left, &right], &mut [&mut l, &mut r], &[], None));
    assert!(
        l.iter().chain(&r).all(|s| s.is_finite()),
        "nonfinite sample reached host"
    );
    let delay = 4096
        + std::env::var("FL_FIXTURE_LATENCY")
            .unwrap_or_else(|_| "0".into())
            .parse::<usize>()
            .unwrap();
    assert_eq!(engine.latency() as usize, delay);
    let stats = engine.signal_stats();
    assert_eq!(stats.nonfinite, [2, 2]);
    assert_eq!(stats.above_unity, [1, 1]);
    assert_eq!((stats.missed_blocks, stats.missed_frames), (0, 0));
    left[726..728].fill(0.);
    right[726] = 0.;
    right[728] = 0.;
    for (input, output) in [(&left, &l), (&right, &r)] {
        for i in delay..FRAMES {
            assert_eq!(output[i].to_bits(), input[i - delay].to_bits(), "frame {i}");
        }
    }
    // The dry history must already contain the previous block when bypass starts.
    assert!(engine.set_stereo_bypass(true));
    left.fill(0.375);
    right.fill(-0.25);
    left[123] = 1.25;
    right[346] = -1.75;
    let gain = AudioEvent {
        sample_offset: 0,
        bus: 0,
        data: EventData::Parameter { id: 0, value: 0.5 },
    };
    assert!(engine.process_offline(&[&left, &right], &mut [&mut l, &mut r], &[gain], None));
    assert!(l[..delay].iter().all(|&x| x == 0.25));
    assert!(r[..delay].iter().all(|&x| x == -0.125));
    assert_eq!(&l[delay..], &left[..FRAMES - delay]);
    assert_eq!(&r[delay..], &right[..FRAMES - delay]);
    assert!(engine.set_stereo_bypass(false));
    engine.set_hard_clip(true);
    left[234] = 3.;
    right[567] = -3.;
    assert!(engine.process_offline(&[&left, &right], &mut [&mut l, &mut r], &[], None));
    assert!(l[..delay].iter().all(|&x| x == 0.1875));
    assert!(r[..delay].iter().all(|&x| x == -0.125));
    for (input, output) in [(&left, &l), (&right, &r)] {
        for i in delay..FRAMES {
            assert_eq!(
                output[i],
                (input[i - delay] * 0.5).clamp(-1., 1.),
                "wet frame {i}"
            );
        }
    }
    let stats = engine.signal_stats();
    assert_eq!(stats.nonfinite, [2, 2]);
    assert_eq!(stats.above_unity, [3, 3]);
    assert_eq!((stats.missed_blocks, stats.missed_frames), (0, 0));
    println!(
        "delay={delay} exact={} fixed_l={} fixed_r={} over_l={} over_r={} missed_frames={}",
        (FRAMES - delay) * 2,
        stats.nonfinite[0],
        stats.nonfinite[1],
        stats.above_unity[0],
        stats.above_unity[1],
        stats.missed_frames
    );
    assert!(engine.configure(48000, 256));
    engine.set_analysis_enabled(true);
    let start = Instant::now();
    while engine.status() != "Running" {
        assert!(start.elapsed() < Duration::from_secs(10));
        thread::sleep(Duration::from_millis(5));
    }
    let mut heard = false;
    for i in 0..96 {
        assert!(engine.set_stereo_bypass((32..64).contains(&i)));
        ALLOCATIONS.set(Some(0));
        engine.process(
            &[&left[..256], &right[..256]],
            &mut [&mut l[..256], &mut r[..256]],
            &[],
            None,
        );
        let allocations = ALLOCATIONS.replace(None).unwrap();
        assert_eq!(allocations, 0, "live callback {i}");
        if i >= 64 && l[..256].iter().any(|&v| v != 0.) {
            heard = true;
        }
        thread::sleep(Duration::from_micros(5333));
    }
    assert!(heard);
    println!("live_callbacks=96 rust_allocations=0");
    // The right channel is constant and nonzero. Its zeros independently
    // measure the frames replaced with silence when a worker misses deadlines.
    let before = engine.signal_stats();
    let mut silent = 0;
    let mut affected = 0;
    for i in 0..16 {
        left[0] = if i == 0 { 0.9375 } else { 0.375 };
        engine.process(
            &[&left[..256], &right[..256]],
            &mut [&mut l[..256], &mut r[..256]],
            &[],
            None,
        );
        let zeros = r[..256].iter().filter(|&&s| s == 0.).count() as u64;
        silent += zeros;
        affected += u64::from(zeros != 0);
        thread::sleep(Duration::from_micros(5333));
    }
    let after = engine.signal_stats();
    assert!(silent > 0);
    assert_eq!(after.missed_frames - before.missed_frames, silent);
    assert_eq!(after.missed_blocks - before.missed_blocks, affected);
    println!("silent_frames={silent} affected_callbacks={affected}");
    drop(engine);
    let start = Instant::now();
    while !observer.is_stopped() {
        assert!(start.elapsed() < Duration::from_secs(15));
        thread::sleep(Duration::from_millis(5));
    }
    Ok(())
}

// Smoke-test a real effect without assuming its parameter meanings or DSP output.
fn vst2_parameter_smoke(preset: &[u8]) -> Result<(), String> {
    let engine = WrapperEngine::new();
    let observer = engine.shutdown_observer();
    if !engine.configure_offline(48000) || !engine.restore(preset) {
        return Err("failed to configure VST2 effect".into());
    }
    let input: Vec<f32> = (0..FRAMES).map(|i| if i % 127 == 0 { 0.5 } else { 0.0 }).collect();
    let mut left = vec![0.0; FRAMES];
    let mut right = left.clone();
    if !engine.process_offline(&[&input, &input], &mut [&mut left, &mut right], &[], None) {
        return Err(format!("baseline failed: {}", engine.status()));
    }
    let names = engine.names();
    if names.first().is_none_or(|name| name.is_empty()) { return Err("no first parameter".into()); }
    let mut heard = left.iter().chain(&right).any(|x| *x != 0.0);
    for (manual, controller) in [(0.0, 1.0), (1.0, 0.0)] {
        engine.set_param(0, manual);
        engine.set_controller_param(0, controller);
        for _ in 0..4 {
            thread::sleep(Duration::from_millis(10));
            if !engine.process_offline(&[&input, &input], &mut [&mut left, &mut right], &[], None) {
                return Err(format!("parameter smoke failed: {}", engine.status()));
            }
            if left.iter().chain(&right).any(|x| !x.is_finite()) { return Err("non-finite output".into()); }
            heard |= left.iter().chain(&right).any(|x| *x != 0.0);
        }
    }
    if !heard { return Err("no signal observed".into()); }
    let stats = engine.signal_stats();
    if stats.missed_frames != 0 { return Err(format!("missed {} frames", stats.missed_frames)); }
    println!("first_parameter={:?} signal=observed finite=true missed_frames=0", names[0]);
    drop(engine);
    let start = Instant::now();
    while !observer.is_stopped() {
        if start.elapsed() > Duration::from_secs(15) { return Err("worker did not stop".into()); }
        thread::sleep(Duration::from_millis(5));
    }
    Ok(())
}

fn parameter_rejection_check(preset: &[u8]) -> Result<(), String> {
    let engine = WrapperEngine::new();
    let observer = engine.shutdown_observer();
    if !engine.configure_offline(48000) || !engine.restore(preset) {
        return Err("failed to configure rejection fixture".into());
    }
    let input = vec![1.0f32; FRAMES];
    let mut left = vec![0.0; FRAMES];
    let mut right = left.clone();
    let mut process = || {
        if !engine.process_offline(&[&input, &input], &mut [&mut left, &mut right], &[], None) {
            return Err(format!("processing failed: {}", engine.status()));
        }
        Ok((left[FRAMES - 1], right[FRAMES - 1]))
    };
    if process()? != (1.0, 1.0) { return Err("baseline is not unity".into()); }
    engine.set_param(0, 0.25);
    let start = Instant::now();
    let error = loop {
        process()?;
        if let Some(error) = engine.parameter_error() { break error; }
        if start.elapsed() > Duration::from_secs(12) { return Err("rejection was not reported".into()); }
        thread::sleep(Duration::from_millis(5));
    };
    if !error.contains("Parameter 1") { return Err(format!("unexpected error: {error}")); }
    if engine.status() != "Running" { return Err(format!("worker stopped: {}", engine.status())); }
    engine.set_param(0, 0.75);
    let start = Instant::now();
    while process()? != (0.75, 0.75) {
        if start.elapsed() > Duration::from_secs(10) { return Err("subsequent edit did not reach processor".into()); }
        thread::sleep(Duration::from_millis(5));
    }
    if engine.signal_stats().missed_frames != 0 { return Err("missed audio frames".into()); }
    drop(engine);
    let start = Instant::now();
    while !observer.is_stopped() {
        if start.elapsed() > Duration::from_secs(15) { return Err("worker did not stop".into()); }
        thread::sleep(Duration::from_millis(5));
    }
    println!("rejection={error:?} worker_running=true subsequent_edit=ok missed_frames=0");
    Ok(())
}

fn controller_split_check(preset: &[u8]) -> Result<(), String> {
    let engine = WrapperEngine::new();
    let observer = engine.shutdown_observer();
    if !engine.configure_offline(48000) || !engine.restore(preset) {
        return Err("failed to configure test effect".into());
    }
    let input = vec![1.0f32; FRAMES];
    let mut left = vec![0.0; FRAMES];
    let mut right = left.clone();
    let mut process = || {
        if !engine.process_offline(&[&input, &input], &mut [&mut left, &mut right], &[], None) {
            return Err(format!("processing failed: {}", engine.status()));
        }
        Ok((left[FRAMES - 1], right[FRAMES - 1]))
    };
    if process()? != (1.0, 1.0) { return Err("baseline is not unity".into()); }
    engine.set_param(0, 0.0);
    let start = Instant::now();
    while process()? != (0.0, 0.0) {
        if start.elapsed() > Duration::from_secs(10) { return Err("manual zero did not reach processor".into()); }
        thread::sleep(Duration::from_millis(5));
    }
    engine.set_controller_param(0, 1.0);
    for _ in 0..10 {
        thread::sleep(Duration::from_millis(10));
        if process()? != (0.0, 0.0) { return Err("controller sync changed processor audio".into()); }
    }
    engine.set_param(0, 1.0);
    let start = Instant::now();
    while process()? != (1.0, 1.0) {
        if start.elapsed() > Duration::from_secs(10) { return Err("manual unity did not reach processor".into()); }
        thread::sleep(Duration::from_millis(5));
    }
    let stats = engine.signal_stats();
    if stats.missed_frames != 0 { return Err(format!("missed {} frames", stats.missed_frames)); }
    drop(engine);
    let start = Instant::now();
    while !observer.is_stopped() {
        if start.elapsed() > Duration::from_secs(15) { return Err("worker did not stop".into()); }
        thread::sleep(Duration::from_millis(5));
    }
    println!("manual_zero=ok controller_only_preserves_audio=ok manual_unity=ok missed_frames=0");
    Ok(())
}

fn context_check(preset: &[u8], vst2: bool) -> Result<(), String> {
    let engine = WrapperEngine::new();
    let observer = engine.shutdown_observer();
    if !engine.configure_offline(48000) || !engine.restore(preset) {
        return Err("failed to configure context fixture".into());
    }
    let empty = Transport { validity: 0, playing: false, ..Transport::default() };
    let partial = Transport { validity: 512 | 8192, playing: true, cycling: true, ..empty };
    let full = Transport { tempo: 137.0, recording: true, ..Transport::default() };
    let cases = [None, Some(empty), Some(partial), Some(full), None];
    for (case, context) in cases.into_iter().enumerate() {
        let input = vec![0.0f32; FRAMES];
        let mut left = input.clone();
        let mut right = input.clone();
        if !engine.process_offline(&[&input, &input], &mut [&mut left, &mut right], &[], context) {
            return Err(format!("context case {case} failed: {}", engine.status()));
        }
        let (expected_flags, expected_tempo) = match context {
            None => (0.0, -0.5),
            Some(c) => {
                let bits = (if vst2 { c.validity & 0x3e00 } else { c.validity }) | 1 | (u32::from(c.playing) << 1)
                    | (u32::from(c.cycling) << 2) | (u32::from(c.recording) << 3);
                (bits as f32 / 262144.0, if c.validity & 1024 != 0 { c.tempo as f32 / 1000.0 } else { -0.25 })
            }
        };
        let delay = engine.latency() as usize;
        for frame in delay..FRAMES {
            if left[frame] != expected_flags || right[frame] != expected_tempo {
                return Err(format!("context case {case} frame {frame}: got ({}, {}), expected ({expected_flags}, {expected_tempo})", left[frame], right[frame]));
            }
        }
    }
    let stats = engine.signal_stats();
    if stats.missed_frames != 0 { return Err(format!("missed {} frames", stats.missed_frames)); }
    drop(engine);
    let deadline = Instant::now() + Duration::from_secs(15);
    while !observer.is_stopped() {
        if Instant::now() >= deadline { return Err("context worker shutdown timed out".into()); }
        thread::sleep(Duration::from_millis(5));
    }
    println!("contexts=5 null=2 empty=1 partial=1 full=1 missed_frames=0");
    Ok(())
}

fn context_values_check(preset: &[u8]) -> Result<(), String> {
    let engine = WrapperEngine::new();
    let observer = engine.shutdown_observer();
    if !engine.configure_offline(48000) || !engine.restore(preset) {
        return Err("failed to configure numeric context fixture".into());
    }
    let expected = [(12345.0f32 / 100000.0, 48000.0f32 / 100000.0),
        (3.25f32 / 100.0, 2.0f32 / 100.0), (1.5f32 / 100.0, 7.25f32 / 100.0),
        (4.0f32 / 100.0, 8.0f32 / 100.0), (137.0f32 / 1000.0, 0.0)];
    for (index, &(expected_l, expected_r)) in expected.iter().enumerate() {
        let context = Transport { playing: false, sample_position: 12345, ppq_position: 3.25,
            bar_start: 2.0, cycle_start: 1.5, cycle_end: 7.25, numerator: (index + 1) as _,
            denominator: 8, tempo: 137.0, ..Transport::default() };
        let input = vec![0.0f32; FRAMES];
        let mut left = input.clone();
        let mut right = input.clone();
        if !engine.process_offline(&[&input, &input], &mut [&mut left, &mut right], &[], Some(context)) {
            return Err(format!("numeric context case {index}: {}", engine.status()));
        }
        for frame in engine.latency() as usize..FRAMES {
            if left[frame] != expected_l || right[frame] != expected_r {
                return Err(format!("numeric context case {index} frame {frame}: got ({}, {}), expected ({expected_l}, {expected_r})", left[frame], right[frame]));
            }
        }
    }
    let stats = engine.signal_stats();
    if stats.missed_frames != 0 { return Err(format!("missed {} frames", stats.missed_frames)); }
    drop(engine);
    let deadline = Instant::now() + Duration::from_secs(15);
    while !observer.is_stopped() {
        if Instant::now() >= deadline { return Err("context worker shutdown timed out".into()); }
        thread::sleep(Duration::from_millis(5));
    }
    println!("context_values=pass cases=5 missed_frames=0");
    Ok(())
}

fn impulse_check(preset: &[u8]) -> Result<(), String> {
    let engine = WrapperEngine::new();
    let observer = engine.shutdown_observer();
    assert!(engine.configure_offline(48000) && engine.restore(preset));
    let mut left = vec![0.0f32; FRAMES];
    let mut right = left.clone();
    let positions = [0usize, 511, 512, 513, 8191, 8192];
    for (i, &position) in positions.iter().enumerate() {
        left[position] = (i + 1) as f32 / 16.0;
        right[position] = -left[position];
    }
    let mut out_l = vec![0.0; FRAMES];
    let mut out_r = out_l.clone();
    assert!(engine.process_offline(&[&left, &right], &mut [&mut out_l, &mut out_r], &[], None));
    let delay = engine.latency() as usize;
    assert_eq!(delay, 4096 + 512);
    for (input, output) in [(&left, &out_l), (&right, &out_r)] {
        for i in 0..FRAMES {
            let expected = if i < delay { 0.0 } else { input[i - delay] };
            assert_eq!(output[i].to_bits(), expected.to_bits(), "impulse frame {i}");
        }
    }
    let stats = engine.signal_stats();
    assert_eq!((stats.missed_blocks, stats.missed_frames), (0, 0));
    println!(
        "delay={delay} impulses={} exact_samples={} missed_frames={}",
        positions.len(),
        FRAMES * 2,
        stats.missed_frames
    );
    drop(engine);
    let start = Instant::now();
    while !observer.is_stopped() {
        if start.elapsed() > Duration::from_secs(15) {
            return Err("impulse worker shutdown timed out".into());
        }
        thread::sleep(Duration::from_millis(5));
    }
    Ok(())
}

fn tail_check(preset: &[u8]) -> Result<(), String> {
    let expected: u32 = std::env::var("FL_FIXTURE_TAIL")
        .map_err(|e| e.to_string())?
        .parse::<u32>()
        .map_err(|e| e.to_string())?;
    let engine = WrapperEngine::new();
    let observer = engine.shutdown_observer();
    if !engine.configure_offline(48000) || !engine.restore(preset) {
        return Err("failed to configure fixture".into());
    }
    let input = vec![0.0f32; 8192];
    let mut left = input.clone();
    let mut right = input.clone();
    if !engine.process_offline(&[&input, &input], &mut [&mut left, &mut right], &[], None) {
        return Err("fixture did not process".into());
    }
    let start = Instant::now();
    while engine.tail_samples() != expected {
        if start.elapsed() > Duration::from_secs(10) {
            return Err(format!(
                "expected tail {expected}, got {}",
                engine.tail_samples()
            ));
        }
        thread::sleep(Duration::from_millis(5));
    }
    println!("tail_samples={expected}");
    drop(engine);
    let start = Instant::now();
    while !observer.is_stopped() {
        if start.elapsed() > Duration::from_secs(15) {
            return Err("tail worker shutdown timed out".into());
        }
        thread::sleep(Duration::from_millis(5));
    }
    Ok(())
}

// Test a tail that changes in the processor during sample-accurate automation.
fn dynamic_tail_check(preset: &[u8], check_tail: bool) -> Result<(), String> {
    let engine = WrapperEngine::new();
    let observer = engine.shutdown_observer();
    if !engine.configure_offline(48000) || !engine.restore(preset) {
        return Err("failed to configure dynamic-tail fixture".into());
    }
    let input = vec![1.0f32; 8192];
    let mut left = vec![0.0; input.len()];
    let mut right = left.clone();
    let process = |left: &mut Vec<f32>, right: &mut Vec<f32>, events: &[AudioEvent]| {
        engine.process_offline(&[&input, &input], &mut [left, right], events, None)
    };
    if !process(&mut left, &mut right, &[]) || engine.tail_samples() != 8192 {
        return Err(format!(
            "initial tail {} (expected 8192)",
            engine.tail_samples()
        ));
    }
    if left[4096..].iter().chain(&right[4096..]).any(|x| *x != 1.0) {
        return Err("fixture baseline audio is not unity on both channels".into());
    }
    let event = AudioEvent {
        sample_offset: 0,
        bus: 0,
        data: EventData::Parameter { id: 0, value: 0.0 },
    };
    if !process(&mut left, &mut right, &[event]) {
        return Err("automation processing failed".into());
    }
    if !process(&mut left, &mut right, &[]) || left.iter().chain(&right).any(|x| *x != 0.0) {
        return Err("fixture did not apply automation to both channels".into());
    }
    let start = Instant::now();
    while check_tail && engine.tail_samples() != 0 {
        if start.elapsed() > Duration::from_secs(2) {
            return Err(format!(
                "stale tail after processor automation: {} (expected 0)",
                engine.tail_samples()
            ));
        }
        thread::sleep(Duration::from_millis(5));
    }
    let restored = AudioEvent {
        sample_offset: 0,
        bus: 0,
        data: EventData::Parameter { id: 0, value: 1.0 },
    };
    if !process(&mut left, &mut right, &[restored]) {
        return Err("restoring automated parameter failed".into());
    }
    let started = Instant::now();
    while check_tail && engine.tail_samples() != 8192 {
        if started.elapsed() > Duration::from_secs(2) {
            return Err(format!(
                "tail did not increase after automation: {}",
                engine.tail_samples()
            ));
        }
        thread::sleep(Duration::from_millis(5));
    }
    let start_stress = Instant::now();
    let blocks = if check_tail { 40 } else { 1000 };
    for index in 0..blocks {
        let value = if index % 2 == 0 { 1.0 } else { 0.0 };
        let event = AudioEvent {
            sample_offset: 0,
            bus: 0,
            data: EventData::Parameter { id: 0, value },
        };
        if !process(&mut left, &mut right, &[event]) {
            return Err(format!("automation stress processing failed at {index}"));
        }
        if left[4096..]
            .iter()
            .chain(&right[4096..])
            .any(|x| *x != value as f32)
        {
            return Err(format!("automation stress audio mismatch at {index}"));
        }
    }
    let stats = engine.signal_stats();
    if stats.missed_frames != 0 {
        return Err(format!(
            "automation stress missed {} frames",
            stats.missed_frames
        ));
    }
    let started = Instant::now();
    while check_tail && engine.tail_samples() != 0 {
        if started.elapsed() > Duration::from_secs(2) {
            return Err(format!(
                "stale final automation tail: {}",
                engine.tail_samples()
            ));
        }
        thread::sleep(Duration::from_millis(5));
    }
    let stress_ms = start_stress.elapsed().as_millis();
    // Exercise coalesced updates ending at both extremes. Establish the
    // opposite published value first so an old matching value cannot pass.
    if check_tail {
        for final_value in [0.0, 1.0] {
            let baseline = 1.0 - final_value;
            let event_for = |value| AudioEvent {
                sample_offset: 0,
                bus: 0,
                data: EventData::Parameter { id: 0, value },
            };
            if !process(&mut left, &mut right, &[event_for(baseline)]) {
                return Err("failed to establish burst baseline".into());
            }
            let baseline_tail = if baseline == 0.0 { 0 } else { 8192 };
            let deadline = Instant::now();
            while engine.tail_samples() != baseline_tail {
                if deadline.elapsed() > Duration::from_secs(2) {
                    return Err("burst baseline tail was not published".into());
                }
                thread::sleep(Duration::from_millis(5));
            }
            for index in 0..101 {
                let value = if index % 2 == 0 {
                    final_value
                } else {
                    baseline
                };
                if !process(&mut left, &mut right, &[event_for(value)])
                    || left[4096..]
                        .iter()
                        .chain(&right[4096..])
                        .any(|x| *x != value as f32)
                {
                    return Err(format!("burst audio mismatch at {index}"));
                }
            }
            let expected = if final_value == 0.0 { 0 } else { 8192 };
            let deadline = Instant::now();
            while engine.tail_samples() != expected {
                if deadline.elapsed() > Duration::from_secs(2) {
                    return Err(format!(
                        "stale burst tail: {} (expected {expected})",
                        engine.tail_samples()
                    ));
                }
                thread::sleep(Duration::from_millis(5));
            }
        }
        if engine.signal_stats().missed_frames != 0 {
            return Err("burst automation missed frames".into());
        }
    }
    println!(
        "tail_checked={check_tail} automation_audio=verified stress_blocks={blocks} missed_frames=0 stress_ms={stress_ms} burst_rounds={}",
        if check_tail { 2 } else { 0 }
    );
    drop(engine);
    let start = Instant::now();
    while !observer.is_stopped() {
        if start.elapsed() > Duration::from_secs(15) {
            return Err("dynamic-tail worker shutdown timed out".into());
        }
        thread::sleep(Duration::from_millis(5));
    }
    Ok(())
}

fn tail_audio_check(preset: &[u8]) -> Result<(), String> {
    let tail: usize = std::env::var("FL_FIXTURE_ECHO_FRAMES")
        .map_err(|e| e.to_string())?
        .parse::<usize>()
        .map_err(|e| e.to_string())?;
    if tail == 0 || tail > 8192 {
        return Err("invalid test tail".into());
    }
    let engine = WrapperEngine::new();
    let observer = engine.shutdown_observer();
    if !engine.configure_offline(48000) || !engine.restore(preset) {
        return Err("fixture setup failed".into());
    }
    let mut in_l = vec![0.0f32; FRAMES];
    let mut in_r = in_l.clone();
    in_l[0] = 1.0;
    in_r[0] = -1.0;
    let mut out_l = vec![0.0; FRAMES];
    let mut out_r = out_l.clone();
    if !engine.process_offline(&[&in_l, &in_r], &mut [&mut out_l, &mut out_r], &[], None) {
        return Err("fixture processing failed".into());
    }
    let delay = engine.latency() as usize;
    if delay + tail >= FRAMES {
        return Err("test buffer too short".into());
    }
    for (out, sign) in [(&out_l, 1.0f32), (&out_r, -1.0f32)] {
        for (frame, &sample) in out.iter().enumerate() {
            let expected = if frame == delay {
                sign
            } else if frame == delay + tail {
                sign * 0.5
            } else {
                0.0
            };
            if sample != expected {
                return Err(format!("frame {frame}: got {sample}, expected {expected}"));
            }
        }
    }
    let stats = engine.signal_stats();
    if stats.missed_frames != 0 {
        return Err(format!("missed {} frames", stats.missed_frames));
    }
    let start = Instant::now();
    while engine.tail_samples() != tail as u32 {
        if start.elapsed() > Duration::from_secs(10) {
            return Err(format!("tail metadata {} != {tail}", engine.tail_samples()));
        }
        thread::sleep(Duration::from_millis(5));
    }
    println!(
        "delay={delay} tail={tail} exact_samples={} missed_frames=0",
        FRAMES * 2
    );
    drop(engine);
    let start = Instant::now();
    while !observer.is_stopped() {
        if start.elapsed() > Duration::from_secs(15) {
            return Err("tail worker shutdown timed out".into());
        }
        thread::sleep(Duration::from_millis(5));
    }
    Ok(())
}

fn main() -> Result<(), String> {
    let plugin = PathBuf::from(
        std::env::args_os()
            .nth(1)
            .ok_or("expected test effect path")?,
    );
    let preset = Preset {
        plugin,
        class_id: None,
        state: Vec::new(),
    }
    .encode()?;
    if std::env::args_os().nth(2).as_deref() == Some("--signal".as_ref()) {
        return signal_check(&preset);
    }
    if std::env::args_os().nth(2).as_deref() == Some("--vst2-smoke".as_ref()) {
        return vst2_parameter_smoke(&preset);
    }
    if std::env::args_os().nth(2).as_deref() == Some("--controller-split".as_ref()) {
        return controller_split_check(&preset);
    }
    if std::env::args_os().nth(2).as_deref() == Some("--parameter-rejection".as_ref()) {
        return parameter_rejection_check(&preset);
    }
    if std::env::args_os().nth(2).as_deref() == Some("--impulse".as_ref()) {
        return impulse_check(&preset);
    }
    if std::env::args_os().nth(2).as_deref() == Some("--context".as_ref()) {
        return context_check(&preset, false);
    }
    if std::env::args_os().nth(2).as_deref() == Some("--context-vst2".as_ref()) {
        return context_check(&preset, true);
    }
    if std::env::args_os().nth(2).as_deref() == Some("--context-vst2-values".as_ref()) {
        return context_values_check(&preset);
    }
    if std::env::args_os().nth(2).as_deref() == Some("--tail".as_ref()) {
        return tail_check(&preset);
    }
    if std::env::args_os().nth(2).as_deref() == Some("--tail-dynamic".as_ref()) {
        return dynamic_tail_check(&preset, true);
    }
    if std::env::args_os().nth(2).as_deref() == Some("--tail-throughput".as_ref()) {
        return dynamic_tail_check(&preset, false);
    }
    if std::env::args_os().nth(2).as_deref() == Some("--tail-audio".as_ref()) {
        return tail_audio_check(&preset);
    }
    if std::env::args_os().nth(2).as_deref() == Some("--export-fault".as_ref()) {
        return masked_failure(&preset).map_err(|e| e.to_string());
    }
    let engines: Vec<_> = (0..COUNT).map(|_| WrapperEngine::new()).collect();
    let observers: Vec<_> = engines
        .iter()
        .map(WrapperEngine::shutdown_observer)
        .collect();
    let result = [Pass::Automate, Pass::Preserve, Pass::Reset]
        .into_iter()
        .try_for_each(|pass| check(&engines, &preset, pass));
    drop(engines);
    let start = Instant::now();
    while observers.iter().any(|o| !o.is_stopped()) {
        if start.elapsed() > Duration::from_secs(15) {
            return Err("background shutdown timed out".into());
        }
        thread::sleep(Duration::from_millis(5));
    }
    println!(
        "stopped={COUNT} shutdown_ms={}",
        start.elapsed().as_millis()
    );
    result
}
