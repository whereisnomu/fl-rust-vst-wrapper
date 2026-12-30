use fl_engine::{Preset, WrapperEngine};
use std::{
    path::PathBuf,
    thread,
    time::{Duration, Instant},
};
use vst_audio::{AudioEvent, Transport};
#[cfg(windows)]
#[path = "../metrics.rs"]
mod metrics;

fn run(index: usize) -> Result<(), String> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let stage_test = index == 0 && args.iter().any(|a| a == "--stage-test");
    let analysis_test = args.iter().any(|a| a == "--analysis-test");
    let headless_test = args.iter().any(|a| a == "--headless-analysis-test");
    let path = args
        .first()
        .cloned()
        .map(PathBuf::from)
        .ok_or("usage: fl-lifecycle <plugin>")?;
    let start = Instant::now();
    let engine = WrapperEngine::new();
    let observer = engine.shutdown_observer();
    if !engine.configure(48000, 128) {
        return Err("configuration rejected".into());
    }
    let preset = Preset {
        plugin: path,
        class_id: None,
        state: Vec::new(),
    }
    .encode()
    .map_err(str::to_owned)?;
    if !engine.restore(&preset) {
        return Err("preset rejected".into());
    }
    if stage_test {
        engine.set_param(0, 0.25);
    }
    loop {
        let status = engine.status();
        if status == "Running" {
            break;
        }
        if status.starts_with("Load failed") || status.starts_with("Worker failed") {
            return Err(status);
        }
        if start.elapsed() > Duration::from_secs(45) {
            return Err(format!("load timeout: {status}"));
        }
        thread::sleep(Duration::from_millis(5));
    }
    let loaded = start.elapsed();
    if analysis_test {
        if engine.analysis_enabled() {
            return Err("analyzer unexpectedly enabled".into());
        }
        engine.set_analysis_enabled(true);
    }
    if headless_test && !engine.analysis_enabled() {
        return Err("headless analyzer did not start".into());
    }
    let pid = engine.worker_pid().ok_or("missing worker pid")?;
    println!(
        "engine_load_ms={:.3} worker_pid={pid} latency_frames={}",
        loaded.as_secs_f64() * 1000.0,
        engine.latency()
    );
    #[cfg(windows)]
    let worker = metrics::Process::open(pid);
    #[cfg(windows)]
    let host = metrics::Process::current();
    #[cfg(windows)]
    host.sample("engine_host_loaded");
    #[cfg(windows)]
    if let Some(p) = &worker {
        p.sample("inner_loaded");
    }
    let mut left = [0.0; 128];
    let mut right = [0.0; 128];
    let input = [0.25; 128];
    let zero = [0.0; 128];
    let phase = Instant::now();
    let mut first = None;
    let mut peak = 0.0f32;
    let mut steady_peak = 0.0f32;
    for block in 0..375 {
        let note = AudioEvent::midi(0, 0, [0x90, 60, 100]);
        let events = if block % 32 == 0 {
            std::slice::from_ref(&note)
        } else {
            &[]
        };
        engine.process(
            &[&input, &zero],
            &mut [&mut left, &mut right],
            events,
            Some(Transport::default()),
        );
        let p = left
            .iter()
            .chain(right.iter())
            .fold(0.0f32, |a, x| a.max(x.abs()));
        peak = peak.max(p);
        if block >= 128 {
            steady_peak = steady_peak.max(p);
        }
        if p > 0.001 && first.is_none() {
            first = Some(start.elapsed().as_secs_f64() * 1000.0);
        }
        let next = phase + Duration::from_secs_f64((block + 1) as f64 * 128.0 / 48000.0);
        if let Some(delay) = next.checked_duration_since(Instant::now()) {
            thread::sleep(delay);
        }
    }
    println!(
        "first_signal_wall_ms={first:?} peak={peak:.6} status={}",
        engine.status()
    );
    if stage_test {
        println!("staged_steady_peak={steady_peak:.6}");
    }
    if stage_test && (steady_peak - (100.0 / 127.0 * 0.1 * 0.25)).abs() > 0.002 {
        return Err(format!(
            "staged parameter was not applied: peak={steady_peak}"
        ));
    }
    if stage_test && peak > (100.0 / 127.0 * 0.1 * 0.25) + 0.002 {
        return Err(format!("initial staged parameter overshoot: peak={peak}"));
    }
    if analysis_test {
        thread::sleep(Duration::from_millis(50));
        let report = engine.analysis_status();
        println!("analysis_report={report}");
        if !report.contains("Peak L/R -22.1/-22.1 dBFS") {
            return Err(format!("unexpected fixture analysis: {report}"));
        }
        engine.set_analysis_enabled(false);
        if engine.analysis_status() != "Analyzer off" {
            return Err("analyzer did not stop".into());
        }
    }
    if headless_test {
        // Allow the control thread to publish its periodic trace line.
        thread::sleep(Duration::from_millis(650));
        let report = engine.analysis_status();
        println!("headless_analysis_report={report}");
        if !report.contains("Peak L/R -22.1/-22.1 dBFS") {
            return Err(format!("unexpected headless analysis: {report}"));
        }
    }
    #[cfg(windows)]
    if let Some(p) = &worker {
        p.sample("inner_before_stop");
    }
    let stop = Instant::now();
    drop(engine);
    let returned = stop.elapsed();
    while !observer.is_stopped() && stop.elapsed() < Duration::from_secs(15) {
        thread::sleep(Duration::from_millis(5));
    }
    println!(
        "drop_return_ms={:.3} background_stop_ms={:.3} stopped={}",
        returned.as_secs_f64() * 1000.0,
        stop.elapsed().as_secs_f64() * 1000.0,
        observer.is_stopped()
    );
    #[cfg(windows)]
    if let Some(p) = &worker {
        p.sample("inner_stopped");
    }
    #[cfg(windows)]
    host.sample("engine_host_stopped");
    if !observer.is_stopped() {
        return Err("background shutdown timed out".into());
    }
    Ok(())
}
fn main() {
    let count = if std::env::args_os().any(|a| a == "--repeat") {
        4
    } else {
        1
    };
    for index in 0..count {
        if let Err(e) = run(index) {
            eprintln!("lifecycle_error={e}");
            std::process::exit(1);
        }
    }
}
