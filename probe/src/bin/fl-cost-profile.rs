use std::{
    path::PathBuf,
    thread,
    time::{Duration, Instant},
};
use vst_audio::{
    AudioEvent, AudioStatus, BusSelector, Command, Configuration, HostEvent, Instance,
    PluginDescriptor, PluginFormat, Transport,
};
#[cfg(windows)]
#[allow(dead_code)]
#[path = "../metrics.rs"]
mod metrics;

fn request(instance: &Instance, command: Command) -> Result<HostEvent, String> {
    let id = instance
        .controller()
        .request(command)
        .map_err(|e| e.to_string())?;
    let deadline = Instant::now() + Duration::from_secs(30);
    while Instant::now() < deadline {
        while let Some(event) = instance.try_next_event() {
            let matched = match &event {
                HostEvent::State { request, .. } => *request == Some(id),
                HostEvent::Parameters { request, .. }
                | HostEvent::Completed { request }
                | HostEvent::RequestFailed { request, .. } => *request == id,
                _ => false,
            };
            if matched {
                return Ok(event);
            }
            if let HostEvent::Failed { reason } = event {
                return Err(reason);
            }
        }
        thread::sleep(Duration::from_millis(1));
    }
    Err("request timeout".into())
}

fn run() -> Result<(), String> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    if args.iter().any(|v| v == "--job-gate") {
        let mut line = String::new();
        std::io::stdin()
            .read_line(&mut line)
            .map_err(|e| e.to_string())?;
        if line.trim() != "run" {
            return Err("job gate closed".into());
        }
    }
    let target = args.first().map(PathBuf::from).ok_or("missing target")?;
    let block: usize = args
        .get(1)
        .and_then(|v| v.to_str())
        .and_then(|v| v.parse().ok())
        .filter(|v| matches!(v, 128 | 512 | 1024))
        .ok_or("block must be 128, 512 or 1024")?;
    let wrapped = args
        .iter()
        .position(|v| v == "--wrapped")
        .map(|i| args.get(i + 1).map(PathBuf::from).ok_or("missing wrapper"))
        .transpose()?;
    let offline = args.iter().any(|v| v == "--offline");
    let polling = args.iter().any(|v| v == "--wait-polling");
    let hash_audio = args.iter().any(|v| v == "--audio-hash");
    let seconds = args
        .iter()
        .position(|v| v == "--seconds")
        .map(|i| {
            args.get(i + 1)
                .and_then(|v| v.to_str())
                .and_then(|v| v.parse::<usize>().ok())
                .filter(|v| (1..=300).contains(v))
                .ok_or("seconds must be 1..300")
        })
        .transpose()?
        .unwrap_or(30);
    if (polling || hash_audio) && !offline {
        return Err("wait strategy and audio hash require offline mode".into());
    }
    let lifecycle = args.iter().any(|v| v == "--lifecycle");
    if offline && lifecycle {
        return Err("lifecycle and offline modes are mutually exclusive".into());
    }
    let plugin_offline = args.iter().any(|v| v == "--plugin-offline-mode");
    if plugin_offline && !offline {
        return Err("plugin offline mode requires an unpaced endpoint".into());
    }
    let effect = args.iter().any(|v| v == "--effect");
    let state = args
        .iter()
        .position(|v| v == "--state")
        .map(|i| {
            let path = args.get(i + 1).ok_or("missing state path")?;
            std::fs::read(path).map_err(|e| e.to_string())
        })
        .transpose()?;
    let preset_test = state.is_some();
    let vst2 = target
        .extension()
        .is_some_and(|e| e.eq_ignore_ascii_case("dll"));
    let exe = std::env::current_exe().map_err(|e| e.to_string())?;
    let worker = exe.with_file_name("fl-wrapper-worker.exe");
    let host = fl_engine::plugin_host(&worker);
    let scan_start = Instant::now();
    let mut target_desc = PluginDescriptor::new(
        &target,
        if vst2 {
            PluginFormat::Vst2
        } else {
            PluginFormat::Vst3
        },
    );
    if effect && !vst2 {
        let classes = host.scan(&target_desc).map_err(|e| e.to_string())?;
        let class = classes
            .iter()
            .find(|c| c.name.ends_with("Effect") || classes.len() == 1)
            .ok_or("effect class not found")?;
        target_desc.class_id = Some(class.id);
    }
    let scan_ms = scan_start.elapsed().as_secs_f64() * 1000.0;
    let descriptor = if let Some(path) = &wrapped {
        // Set before starting any child process. The wrapper reads these at load time.
        unsafe {
            std::env::set_var("FL_WRAPPER_WORKER", &worker);
            if preset_test {
                std::env::remove_var("FL_WRAPPER_PLUGIN");
                std::env::remove_var("FL_WRAPPER_CLASS_ID");
            } else if let Some(id) = target_desc.class_id {
                std::env::set_var("FL_WRAPPER_PLUGIN", &target);
                std::env::set_var(
                    "FL_WRAPPER_CLASS_ID",
                    id.iter().map(|b| format!("{b:02x}")).collect::<String>(),
                );
            } else {
                std::env::set_var("FL_WRAPPER_PLUGIN", &target);
                std::env::remove_var("FL_WRAPPER_CLASS_ID");
            }
        }
        let mut desc = PluginDescriptor::new(path, PluginFormat::Vst3);
        if effect {
            let classes = host.scan(&desc).map_err(|e| e.to_string())?;
            desc.class_id = Some(
                classes
                    .iter()
                    .find(|c| c.name.ends_with("Effect") || classes.len() == 1)
                    .ok_or("wrapper effect class not found")?
                    .id,
            );
        }
        desc
    } else {
        target_desc
    };
    let config = Configuration {
        sample_rate: 48000,
        quantum: 128,
        max_callback_frames: Some(block as u32),
        offline: plugin_offline,
        buses: Some(BusSelector::main_only()),
        ..Configuration::default()
    };
    let started = Instant::now();
    let task = host.spawn_async(descriptor, config, state);
    let mut instance = loop {
        if let Some(i) = task.try_complete().map_err(|e| e.to_string())? {
            break i;
        }
        if started.elapsed() > Duration::from_secs(60) {
            task.cancel();
            return Err("load timeout".into());
        }
        thread::sleep(Duration::from_millis(1));
    };
    let outer_ms = started.elapsed().as_secs_f64() * 1000.0;
    let pid = instance.controller().worker_pid();
    let mut inner_pid = pid;
    if wrapped.is_some() {
        let trace = std::env::var_os("FL_WRAPPER_TRACE").ok_or("missing trace path")?;
        loop {
            let text = std::fs::read_to_string(&trace).unwrap_or_default();
            if text.contains("load_failed") || text.contains("worker_failed") {
                return Err("inner load failed".into());
            }
            if let Some(rest) = text.split("load_ready pid=").nth(1) {
                inner_pid = rest
                    .split_whitespace()
                    .next()
                    .and_then(|v| v.parse().ok())
                    .ok_or("bad worker pid")?;
                break;
            }
            if started.elapsed() > Duration::from_secs(60) {
                return Err("inner load timeout".into());
            }
            thread::sleep(Duration::from_millis(2));
        }
    }
    let ready_ms = started.elapsed().as_secs_f64() * 1000.0;
    let mut audio = instance.take_audio().ok_or("no audio endpoint")?;
    let geometry = audio.geometry();
    let inputs = geometry.input_channels as usize;
    let outputs = geometry.output_channels as usize;
    if inputs > 2 || !(1..=4).contains(&outputs) {
        return Err(format!("unsupported geometry {geometry:?}"));
    }
    let input_l: Vec<f32> = (0..block)
        .map(|i| (i as f32 * std::f32::consts::TAU * 440.0 / 48000.0).sin() * 0.25)
        .collect();
    let input_r: Vec<f32> = input_l.iter().map(|v| v * 0.5).collect();
    let mut out: [Vec<f32>; 4] = std::array::from_fn(|_| vec![0.0; block]);
    let input = [&input_l[..], &input_r[..]];
    #[cfg(not(windows))]
    if offline {
        return Err("offline CPU metrics require Windows".into());
    }
    #[cfg(windows)]
    if offline {
        // Dedicated endpoint only. Waiting here is forbidden on a live audio thread.
        audio.enable_offline_wait_with_strategy(if polling {
            vst_audio::OfflineWaitStrategy::Polling
        } else {
            vst_audio::OfflineWaitStrategy::Event
        });
        let host_process = metrics::Process::current();
        let worker_process = metrics::Process::open(pid).ok_or("worker metrics unavailable")?;
        let inner_process = if inner_pid != pid {
            Some(metrics::Process::open(inner_pid).ok_or("inner worker metrics unavailable")?)
        } else {
            None
        };
        let inner_cpu = || -> Result<f64, String> {
            match &inner_process {
                Some(process) => Ok(process
                    .snapshot()
                    .ok_or("inner metrics unavailable")?
                    .cpu_ms),
                None => Ok(0.0),
            }
        };
        let cpu_before = host_process
            .snapshot()
            .ok_or("host metrics unavailable")?
            .cpu_ms
            + worker_process
                .snapshot()
                .ok_or("worker metrics unavailable")?
                .cpu_ms
            + inner_cpu()?;
        let frames = 48000 * seconds;
        let blocks = frames / block;
        let t = Instant::now();
        let mut bad = 0usize;
        let mut peak = 0.0f32;
        let mut hash = 0xcbf29ce484222325u64;
        let notes: [AudioEvent; 32] =
            std::array::from_fn(|key| AudioEvent::midi(0, 0, [0x90, 40 + key as u8, 100]));
        for i in 0..blocks {
            let events = if i == 0 && !effect { &notes[..] } else { &[] };
            let [a, b, c, d] = &mut out;
            let report = audio.process_events(
                block,
                &input[..inputs],
                &mut [&mut a[..], &mut b[..], &mut c[..], &mut d[..]][..outputs],
                Transport::default(),
                events,
                &mut [],
            );
            if i > audio.latency_frames() / block + 2 && report.status != AudioStatus::Processed {
                bad += 1;
            }
            if hash_audio {
                for sample in out.iter().take(outputs).flatten() {
                    hash ^= u64::from(sample.to_bits());
                    hash = hash.wrapping_mul(0x100000001b3);
                }
            }
            if i % 32 == 0 {
                for x in out.iter().take(outputs).flatten() {
                    if !x.is_finite() {
                        return Err("nonfinite audio".into());
                    }
                    peak = peak.max(x.abs());
                }
            }
        }
        let elapsed = t.elapsed().as_secs_f64() * 1000.0;
        let cpu = host_process
            .snapshot()
            .ok_or("host metrics unavailable")?
            .cpu_ms
            + worker_process
                .snapshot()
                .ok_or("worker metrics unavailable")?
                .cpu_ms
            + inner_cpu()?
            - cpu_before;
        println!(
            "scan_ms={scan_ms:.3} outer_ms={outer_ms:.3} ready_ms={ready_ms:.3} offline_wall_ms={elapsed:.3} offline_cpu_ms={cpu:.3} offline_audio_s={:.3} offline_misses={bad} offline_peak={peak:.6} offline_wait_failed={}",
            (blocks * block) as f64 / 48000.0,
            audio.wait_failed()
        );
        if hash_audio {
            println!("audio_hash={hash:016x}");
        }
        return Ok(());
    }
    let warmup = (12000 / block).max(1);
    let count = (144000 / block).max(1);
    let mut durations = Vec::with_capacity(count);
    #[cfg(windows)]
    let processes = [
        Some(metrics::Process::current()),
        metrics::Process::open(pid),
        if inner_pid != pid {
            metrics::Process::open(inner_pid)
        } else {
            None
        },
    ];
    #[cfg(windows)]
    if lifecycle {
        let before = processes
            .each_ref()
            .map(|p| p.as_ref().and_then(|p| p.snapshot()));
        thread::sleep(Duration::from_secs(2));
        let after = processes
            .each_ref()
            .map(|p| p.as_ref().and_then(|p| p.snapshot()));
        println!("scan_ms={scan_ms:.3} outer_ms={outer_ms:.3} ready_ms={ready_ms:.3} idle_s=2");
        for (i, label) in ["host", "outer", "inner"].iter().enumerate() {
            if let (Some(a), Some(b)) = (before[i], after[i]) {
                println!(
                    "{label}_idle_cpu_ms={:.3} {label}_idle_ws_mib={:.3}",
                    b.cpu_ms - a.cpu_ms,
                    b.working_set_bytes as f64 / 1048576.0
                );
            }
        }
        drop(audio);
        let stop = Instant::now();
        drop(instance);
        println!(
            "drop_return_ms={:.3}",
            stop.elapsed().as_secs_f64() * 1000.0
        );
        for (i, label) in ["host", "outer", "inner"].iter().enumerate().skip(1) {
            if let Some(process) = &processes[i] {
                let exited = process.wait_exit(5000);
                println!(
                    "{label}_exited={exited} {label}_exit_after_drop_ms={:.3}",
                    stop.elapsed().as_secs_f64() * 1000.0
                );
            }
        }
        return Ok(());
    }
    #[cfg(not(windows))]
    if lifecycle {
        return Err("lifecycle metrics require Windows".into());
    }
    #[cfg(windows)]
    let mut before = [None; 3];
    #[cfg(windows)]
    let mut after = [None; 3];
    let mut misses = 0usize;
    let mut over_budget = 0usize;
    let mut peak = 0.0f32;
    let mut first_signal_ms = None;
    let mut phase = Instant::now();
    for i in 0..(warmup + count) {
        if i == warmup {
            #[cfg(windows)]
            for j in 0..3 {
                before[j] = processes[j].as_ref().and_then(|p| p.snapshot());
            }
            phase = Instant::now();
        }
        // Let asynchronous endpoints adopt their ready generation before MIDI.
        let period = (12000 / block).max(4);
        let note_phase = i.saturating_sub(warmup);
        let key = [60, 36, 38, 42][(note_phase / period) % 4];
        let note = AudioEvent::midi(
            0,
            0,
            [
                if note_phase % period == period / 2 {
                    0x80
                } else {
                    0x90
                },
                key,
                100,
            ],
        );
        let events = if !effect
            && i >= warmup
            && (note_phase % period == 0 || note_phase % period == period / 2)
        {
            std::slice::from_ref(&note)
        } else {
            &[]
        };
        let [a, b, c, d] = &mut out;
        let t = Instant::now();
        let report = audio.process_events(
            block,
            &input[..inputs],
            &mut [&mut a[..], &mut b[..], &mut c[..], &mut d[..]][..outputs],
            Transport::default(),
            events,
            &mut [],
        );
        let ns = t.elapsed().as_nanos() as u64;
        if preset_test
            && first_signal_ms.is_none()
            && out.iter().take(outputs).flatten().any(|x| x.abs() > 0.001)
        {
            first_signal_ms = Some(started.elapsed().as_secs_f64() * 1000.0);
        }
        if i >= warmup {
            durations.push(ns);
            if report.status != AudioStatus::Processed {
                misses += 1;
            }
            if ns as f64 > block as f64 / 48000.0 * 1e9 {
                over_budget += 1;
            }
            for x in out.iter().take(outputs).flatten() {
                if !x.is_finite() {
                    return Err("nonfinite audio".into());
                }
                peak = peak.max(x.abs());
            }
        }
        let n = if i < warmup { i + 1 } else { i - warmup + 1 };
        let deadline = phase + Duration::from_secs_f64(n as f64 * block as f64 / 48000.0);
        if let Some(delay) = deadline.checked_duration_since(Instant::now()) {
            thread::sleep(delay);
        }
    }
    #[cfg(windows)]
    for j in 0..3 {
        after[j] = processes[j].as_ref().and_then(|p| p.snapshot());
    }
    durations.sort_unstable();
    if preset_test {
        println!(
            "first_signal_ms={}",
            first_signal_ms.map_or_else(|| "none".into(), |v| format!("{v:.3}"))
        );
    }
    let percentile =
        |p: f64| durations[((durations.len() - 1) as f64 * p).round() as usize] as f64 / 1000.0;
    println!(
        "scan_ms={scan_ms:.3} outer_ms={outer_ms:.3} ready_ms={ready_ms:.3} block={block} blocks={count} latency_frames={} p50_us={:.3} p95_us={:.3} p99_us={:.3} max_us={:.3} misses={misses} over_budget={over_budget} peak={peak:.6}",
        audio.latency_frames(),
        percentile(0.5),
        percentile(0.95),
        percentile(0.99),
        percentile(1.0)
    );
    #[cfg(windows)]
    for (j, label) in ["host", "outer", "inner"].iter().enumerate() {
        if let (Some(a), Some(b)) = (before[j], after[j]) {
            println!(
                "{label}_cpu_ms={:.3} {label}_ws_mib={:.3}",
                b.cpu_ms - a.cpu_ms,
                b.working_set_bytes as f64 / 1048576.0
            );
        }
    }
    drop(audio);
    let t = Instant::now();
    let state = match request(&instance, Command::SaveState) {
        Ok(HostEvent::State { bytes, .. }) => Some(bytes),
        _ => None,
    };
    let save_ms = t.elapsed().as_secs_f64() * 1000.0;
    if let Some(bytes) = state {
        let size = bytes.len();
        let t = Instant::now();
        let result = request(&instance, Command::RestoreState(bytes));
        let restore_ms = t.elapsed().as_secs_f64() * 1000.0;
        println!(
            "state_bytes={size} save_ms={save_ms:.3} restore_ack_ms={restore_ms:.3} restore_ok={}",
            matches!(result, Ok(HostEvent::Completed { .. }))
        );
    } else {
        println!("state_unavailable=true save_ms={save_ms:.3}");
    }
    let t = Instant::now();
    drop(instance);
    println!("drop_ms={:.3}", t.elapsed().as_secs_f64() * 1000.0);
    Ok(())
}
fn main() {
    if let Err(e) = run() {
        eprintln!("profile_error={e}");
        std::process::exit(1);
    }
}
