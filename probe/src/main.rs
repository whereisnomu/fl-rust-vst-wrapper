use std::{
    path::PathBuf,
    thread,
    time::{Duration, Instant},
};
use vst_audio::{
    AudioEvent, AudioStatus, BusSelector, Command, Configuration, EventData, HostEvent, Instance,
    PluginDescriptor, PluginFormat, Status, Transport,
};
#[cfg(windows)]
mod metrics;

fn wait_event(
    instance: &Instance,
    id: vst_audio::RequestId,
    timeout: Duration,
) -> Result<HostEvent, String> {
    let end = Instant::now() + timeout;
    while Instant::now() < end {
        while let Some(event) = instance.try_next_event() {
            let matches = match &event {
                HostEvent::State { request, .. } => *request == Some(id),
                HostEvent::Parameters { request, .. }
                | HostEvent::Completed { request }
                | HostEvent::RequestFailed { request, .. } => *request == id,
                _ => false,
            };
            if matches {
                return Ok(event);
            }
            if let HostEvent::Failed { reason } = event {
                return Err(reason);
            }
        }
        thread::sleep(Duration::from_millis(5));
    }
    Err(format!("request {id:?} timed out"))
}
fn request(instance: &Instance, command: Command) -> Result<HostEvent, String> {
    let id = instance
        .controller()
        .request(command)
        .map_err(|e| e.to_string())?;
    wait_event(instance, id, Duration::from_secs(8))
}
fn run() -> Result<(), String> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    if args.is_empty() {
        return Err("usage: fl-probe <plugin> [--wrapped <wrapper>] [--fixture] [--effect]".into());
    }
    let matrix = args.iter().any(|a| a == "--matrix");
    let all_outputs = args.iter().any(|a| a == "--all-outputs");
    if all_outputs
        && (!matrix
            || args
                .iter()
                .any(|a| a == "--wrapped" || a == "--fixture" || a == "--fault-test"))
    {
        return Err("--all-outputs requires a direct matrix run".into());
    }
    let requested = if matrix {
        // Wait until the parent has assigned the probe to a kill-on-close job.
        let mut line = String::new();
        std::io::stdin()
            .read_line(&mut line)
            .map_err(|e| e.to_string())?;
        if line.trim() != "run" {
            return Err("matrix gate closed".into());
        }
        std::env::var("FL_WRAPPER_CLASS_ID")
            .ok()
            .map(|hex| {
                if hex.len() != 32 || !hex.is_ascii() {
                    return Err("bad matrix CID");
                }
                let mut cid = [0u8; 16];
                for (i, b) in cid.iter_mut().enumerate() {
                    *b = u8::from_str_radix(&hex[2 * i..2 * i + 2], 16)
                        .map_err(|_| "bad matrix CID")?;
                }
                Ok(cid)
            })
            .transpose()?
    } else {
        None
    };
    let target = PathBuf::from(&args[0]);
    let wrapped = args
        .iter()
        .position(|a| a == "--wrapped")
        .map(|i| args.get(i + 1).map(PathBuf::from).ok_or("missing wrapper"))
        .transpose()?;
    let fixture = args.iter().any(|a| a == "--fixture");
    let effect = args.iter().any(|a| a == "--effect");
    let fault = args.iter().any(|a| a == "--fault-test");
    let variable_blocks = args.iter().any(|a| a == "--variable-blocks");
    let reopen_test = args.iter().any(|a| a == "--reopen-test");
    let midi_cc_test = args.iter().any(|a| a == "--midi-cc-test");
    if midi_cc_test && !(fixture && effect) {
        return Err("--midi-cc-test requires --fixture --effect".into());
    }
    if variable_blocks && !(fixture && effect) {
        return Err("--variable-blocks requires --fixture --effect".into());
    }
    if reopen_test && !(fixture && effect && wrapped.is_some()) {
        return Err("--reopen-test requires a wrapped fixture effect".into());
    }
    let exe = std::env::current_exe().map_err(|e| e.to_string())?;
    let worker = exe.with_file_name(if cfg!(windows) {
        "fl-wrapper-worker.exe"
    } else {
        "fl-wrapper-worker"
    });
    if args.iter().any(|a| a == "--scan-list") {
        let host = fl_engine::plugin_host(&worker);
        let classes = host
            .scan(&PluginDescriptor::new(&target, PluginFormat::Vst3))
            .map_err(|e| e.to_string())?;
        for class in classes {
            let id: String = class.id.iter().map(|b| format!("{b:02x}")).collect();
            println!("class={} name={}", id, class.name);
        }
        return Ok(());
    }
    if args.iter().any(|a| a == "--scan-bench") {
        for expected in [false, true] {
            let t = Instant::now();
            let (classes, hit) = fl_engine::scan_classes_cached(&worker, &target)?;
            let ms = t.elapsed().as_secs_f64() * 1000.;
            if hit != expected || classes.is_empty() {
                return Err("unexpected cache result".into());
            }
            println!("scan_{}_ms={ms:.6}", if hit { "hit" } else { "miss" });
        }
        return Ok(());
    }
    let vst2 = target
        .extension()
        .is_some_and(|e| e.eq_ignore_ascii_case("dll"));
    if wrapped.is_some() {
        // The probe is single-threaded here, before any worker is started.
        unsafe {
            std::env::set_var("FL_WRAPPER_PLUGIN", &target);
        }
        if effect && !vst2 && requested.is_none() {
            let scan_host = fl_engine::plugin_host(&worker);
            let classes = scan_host
                .scan(&PluginDescriptor::new(&target, PluginFormat::Vst3))
                .map_err(|e| e.to_string())?;
            let class = classes
                .iter()
                .find(|c| c.name.ends_with("Effect") || (!fixture && classes.len() == 1))
                .ok_or("target effect class not found")?;
            let hex: String = class.id.iter().map(|b| format!("{b:02x}")).collect();
            unsafe {
                println!("target_class={hex}");
                std::env::set_var("FL_WRAPPER_CLASS_ID", hex);
            }
        }
    }
    let host = fl_engine::plugin_host(worker);
    let path = wrapped.as_ref().unwrap_or(&target);
    let mut descriptor = PluginDescriptor::new(
        path,
        if vst2 && wrapped.is_none() {
            PluginFormat::Vst2
        } else {
            PluginFormat::Vst3
        },
    );
    if wrapped.is_none() && requested.is_some() {
        descriptor.class_id = requested;
    } else if effect && (!vst2 || wrapped.is_some()) {
        let classes = host.scan(&descriptor).map_err(|e| e.to_string())?;
        let class = classes
            .iter()
            .find(|c| c.name.ends_with("Effect") || (!fixture && classes.len() == 1))
            .ok_or("effect class not found")?;
        descriptor.class_id = Some(class.id);
    }
    let n = if args.iter().any(|a| a == "--block128") {
        128
    } else {
        256
    };
    let config = Configuration {
        sample_rate: 48000,
        quantum: 128,
        max_callback_frames: Some(if variable_blocks { 512 } else { n as u32 }),
        buses: Some(if all_outputs {
            BusSelector::new(|inputs, outputs| {
                println!("outputs={outputs:?}");
                Ok(vst_audio::BusChoice {
                    inputs: inputs.iter().map(|b| b.configuration(false)).collect(),
                    outputs: outputs.iter().map(|b| b.configuration(true)).collect(),
                })
            })
        } else {
            BusSelector::main_only()
        }),
        ..Configuration::default()
    };
    let start = Instant::now();
    let reopen_descriptor = descriptor.clone();
    let reopen_config = config.clone();
    let task = host.spawn_async(descriptor, config, None);
    let mut instance = loop {
        if let Some(i) = task.try_complete().map_err(|e| e.to_string())? {
            break i;
        }
        if start.elapsed() > Duration::from_secs(45) {
            task.cancel();
            return Err("load timed out".into());
        }
        thread::sleep(Duration::from_millis(2));
    };
    let loaded = start.elapsed();
    let ctl = instance.controller();
    #[cfg(windows)]
    let host_metrics = metrics::Process::current();
    #[cfg(windows)]
    let worker_metrics = metrics::Process::open(ctl.worker_pid());
    println!(
        "load_ms={:.3} worker_pid={} status={:?}",
        loaded.as_secs_f64() * 1000.0,
        ctl.worker_pid(),
        ctl.status()
    );
    let mut audio = instance.take_audio().ok_or("no audio endpoint")?;
    let geometry = audio.geometry();
    let outputs = geometry.output_channels as usize;
    let limit = if all_outputs { 64 } else { 4 };
    if geometry.input_channels > 2 || !(outputs == 2 || matrix && (1..=limit).contains(&outputs)) {
        return Err(format!(
            "probe requires stereo output (matrix accepts 1-{limit} outputs) and at most two inputs, got {geometry:?}"
        ));
    }
    println!(
        "latency_frames={} latency_ms={:.3} geometry={:?}",
        audio.latency_frames(),
        audio.latency_frames() as f64 / 48.0,
        audio.geometry()
    );
    if args.iter().any(|a| a == "--context-chain") {
        if wrapped.is_none() || !effect || geometry.input_channels != 2 || outputs != 2 {
            return Err("context chain requires a wrapped stereo effect".into());
        }
        let empty = Transport { validity: 0, playing: false, ..Transport::default() };
        let partial = Transport { validity: 512 | 8192, playing: true, cycling: true, ..empty };
        let full = Transport { tempo: 137.0, recording: true, ..Transport::default() };
        let absent = Transport { present: false, validity: 0, ..empty };
        let cases = [absent, empty, partial, full, absent];
        let input = vec![0.0f32; n];
        let mut left = input.clone();
        let mut right = input.clone();
        for (case, context) in cases.into_iter().enumerate() {
            let expected = if context.present {
                let bits = context.validity | 1 | (u32::from(context.playing) << 1)
                    | (u32::from(context.cycling) << 2) | (u32::from(context.recording) << 3);
                (bits as f32 / 262144.0, if context.validity & 1024 != 0 { context.tempo as f32 / 1000.0 } else { -0.25 })
            } else { (0.0, -0.5) };
            let deadline = Instant::now() + Duration::from_secs(12);
            let mut consecutive = 0;
            while consecutive < 8 {
                let report = audio.process_events(n, &[&input, &input], &mut [&mut left, &mut right], context, &[], &mut []);
                let last = (left[0], right[0]);
                if report.status == AudioStatus::Processed && left.iter().all(|v| *v == expected.0)
                    && right.iter().all(|v| *v == expected.1) {
                    consecutive += 1;
                } else {
                    consecutive = 0;
                }
                if Instant::now() >= deadline {
                    return Err(format!("context chain case {case}: got {last:?}, expected {expected:?}; status {:?}", ctl.status()));
                }
                thread::sleep(Duration::from_millis(6));
            }
        }
        println!("context_chain=pass cases=5 null=2 empty=1 partial=1 full=1");
        return Ok(());
    }
    #[cfg(windows)]
    {
        host_metrics.sample("host_loaded");
        if let Some(p) = &worker_metrics {
            p.sample("worker_loaded");
        }
    }
    if matrix && wrapped.is_some() {
        let path = std::env::var_os("FL_WRAPPER_TRACE").ok_or("missing matrix trace")?;
        loop {
            let trace = std::fs::read_to_string(&path).unwrap_or_default();
            if trace.contains("load_failed") || trace.contains("worker_failed") {
                return Err("inner load failed".into());
            }
            if trace.contains("load_ready pid=") {
                break;
            }
            if start.elapsed() > Duration::from_secs(45) {
                return Err("inner load timed out".into());
            }
            thread::sleep(Duration::from_millis(5));
        }
        println!(
            "inner_ready_ms={:.3}",
            start.elapsed().as_secs_f64() * 1000.
        );
    }
    let mut in_l = vec![0.25f32; n];
    if matrix {
        for (i, x) in in_l.iter_mut().enumerate() {
            *x *= (i as f32 * std::f32::consts::TAU / n as f32).sin();
        }
    }
    let in_r = if matrix {
        in_l.iter().map(|v| v * 0.5).collect()
    } else {
        vec![-0.125f32; n]
    };
    let mut left = vec![0.0f32; n];
    let mut right = vec![0.0f32; n];
    let mut extra = vec![vec![0.0f32; n]; outputs.saturating_sub(2)];
    let mut peaks = vec![0f32; outputs];
    let mut first = None;
    let mut first_wall_ms = None;
    let mut peak = 0.0f32;
    let mut misses = 0usize;
    let channels = audio.geometry().input_channels as usize;
    let inputs = [&in_l[..], &in_r[..]];
    let signal_start = Instant::now();
    if fault && wrapped.is_some() {
        let start = Instant::now();
        let mut tail_peak = 0.0f32;
        for _ in 0..400 {
            audio.process_events(
                n,
                &inputs[..channels.min(2)],
                &mut [&mut left, &mut right],
                Transport::default(),
                &[],
                &mut [],
            );
            if start.elapsed() > Duration::from_secs(1) {
                tail_peak = left
                    .iter()
                    .chain(right.iter())
                    .fold(tail_peak, |p, x| p.max(x.abs()));
            }
            thread::sleep(Duration::from_millis(5));
        }
        println!(
            "wrapped_fault_outer_status={:?} tail_peak={tail_peak:.6}",
            ctl.status()
        );
        if ctl.status() != Status::Running || tail_peak > 0.001 {
            return Err("wrapped fault did not leave a silent, live outer wrapper".into());
        }
    } else if fault {
        let start = Instant::now();
        while ctl.status() == Status::Running && start.elapsed() < Duration::from_secs(12) {
            audio.process_events(
                n,
                &inputs[..channels.min(2)],
                &mut [&mut left, &mut right],
                Transport::default(),
                &[],
                &mut [],
            );
            thread::sleep(Duration::from_millis(5));
        }
        println!(
            "fault_status={:?} detection_ms={:.3}",
            ctl.status(),
            start.elapsed().as_secs_f64() * 1000.0
        );
        if ctl.status() != Status::Failed {
            return Err("fault was not detected within 12s".into());
        }
    }
    let mut first_block = None;
    let mut buffers = vec![left.as_mut_slice(), right.as_mut_slice()];
    buffers.extend(extra.iter_mut().map(Vec::as_mut_slice));
    for block in 0..(48000 / n * 3) {
        // Include common drum notes when the initial middle C is silent.
        let key = if matrix && !effect && first.is_none() {
            match block {
                16 => 36,
                32 => 38,
                48 => 42,
                _ => 60,
            }
        } else {
            60
        };
        // Some drum machines only listen on MIDI channel 10. Keep the
        // original signal test first and never remap the user's live MIDI.
        let drums = matrix && !effect && first.is_none() && matches!(block, 96 | 112 | 128);
        let event = if drums {
            AudioEvent::midi(0, 0, [0x99, [36, 38, 42][(block - 96) / 16], 100])
        } else {
            AudioEvent::midi(0, 0, [0x90, key, 100])
        };
        let events = if drums
            || block == 0
            || ((!matrix || block <= 48) && (matrix || wrapped.is_some()) && block % 16 == 0)
        {
            std::slice::from_ref(&event)
        } else {
            &[]
        };
        // Distinguish idle note tests from instruments that only run while
        // the host transport is moving. Start at the beginning of a bar.
        let mut transport = Transport::default();
        if matrix && !effect {
            transport.playing = block >= 256;
            transport = transport.advanced(block.saturating_sub(256) * n, 48000);
        }
        let sweep;
        let events = if matrix && !effect && first.is_none() && (320..832).contains(&block) {
            let i = (block - 320) / 2;
            let channel = if i < 128 { 0 } else { 9 };
            let status = if block % 2 == 0 { 0x90 } else { 0x80 };
            sweep = AudioEvent::midi(0, 0, [status | channel, (i % 128) as u8, 90]);
            std::slice::from_ref(&sweep)
        } else {
            events
        };
        let report = audio.process_events(
            n,
            &inputs[..channels.min(2)],
            &mut buffers[..outputs],
            transport,
            events,
            &mut [],
        );
        if report.status != AudioStatus::Processed {
            misses += 1;
        }
        if all_outputs {
            for (peak, buf) in peaks.iter_mut().zip(&buffers) {
                for sample in buf.iter() {
                    if !sample.is_finite() {
                        return Err("nonfinite audio".into());
                    }
                    *peak = peak.max(sample.abs());
                }
            }
        }
        let left = &*buffers[0];
        let right = &*buffers[1];
        if matrix && left.iter().chain(right).any(|x| !x.is_finite()) {
            return Err("nonfinite audio".into());
        }
        let p = left
            .iter()
            .chain(right.iter())
            .fold(0.0f32, |a, x| a.max(x.abs()));
        peak = peak.max(p);
        if p > 0.001 && first.is_none() {
            let offset = left
                .iter()
                .zip(right)
                .position(|(l, r)| l.abs().max(r.abs()) > 0.001)
                .unwrap_or(0);
            first = Some(block * n + offset);
            first_wall_ms = Some(start.elapsed().as_secs_f64() * 1000.0);
            first_block = Some(block);
        }
        let next = signal_start + Duration::from_secs_f64((block + 1) as f64 * n as f64 / 48000.0);
        if let Some(delay) = next.checked_duration_since(Instant::now()) {
            thread::sleep(delay);
        }
        if first_block.is_some_and(|b| block >= b + 30) {
            break;
        }
    }
    println!(
        "first_signal_frame={first:?} first_signal_wall_ms={:.3} peak={peak:.6} non_processed_callbacks={misses}",
        first_wall_ms.unwrap_or(-1.0)
    );
    if all_outputs {
        println!("output_peaks={peaks:?}");
    }
    if fixture && first.is_none() {
        return Err("fixture produced no signal".into());
    }
    if fixture {
        let mut measured = None;
        let mut pulse_l = vec![0.0f32; n];
        let pulse_r = vec![0.0f32; n];
        let phase = Instant::now();
        for block in 0..80 {
            pulse_l.fill(0.0);
            if effect && (20..24).contains(&block) {
                pulse_l.fill(0.5);
            }
            let off = AudioEvent::midi(0, 0, [0x80, 60, 0]);
            let on = AudioEvent::midi(0, 0, [0x90, 60, 100]);
            let events = if !effect && block == 0 {
                std::slice::from_ref(&off)
            } else if !effect && block == 20 {
                std::slice::from_ref(&on)
            } else {
                &[]
            };
            let inputs = [&pulse_l[..], &pulse_r[..]];
            audio.process_events(
                n,
                &inputs[..channels.min(2)],
                &mut [&mut left, &mut right],
                Transport::default(),
                events,
                &mut [],
            );
            if block >= 20 && measured.is_none() {
                if let Some(i) = left.iter().position(|v| v.abs() > 0.001) {
                    measured = Some((block - 20) * n + i);
                }
            }
            let next = phase + Duration::from_secs_f64((block + 1) as f64 * n as f64 / 48000.0);
            if let Some(delay) = next.checked_duration_since(Instant::now()) {
                thread::sleep(delay);
            }
        }
        println!(
            "warm_measured_signal_delay_frames={measured:?} reported_frames={}",
            audio.latency_frames()
        );
        let reported = audio.latency_frames();
        // The pinned nested host does not pump the wrapper's Windows UI
        // messages when no editor is open. Verify the signal independently;
        // the native UI probe separately checks restartComponent delivery.
        let fixture_latency = std::env::var("FL_FIXTURE_LATENCY")
            .ok()
            .and_then(|v| v.parse::<usize>().ok())
            .unwrap_or(if args.iter().any(|a| a == "--fixture-delay512") {
                512
            } else {
                0
            });
        let nested_stale = wrapped.is_some()
            && fixture_latency > 0
            && measured == reported.checked_add(fixture_latency);
        if nested_stale {
            println!("nested_host_latency_notification_pending=true");
        } else if measured != Some(reported) {
            return Err(format!(
                "fixture delay {measured:?} differs from reported {}",
                reported
            ));
        }
        let phase = Instant::now();
        let mut automated_peak = 0.0f32;
        for block in 0..50 {
            let change = AudioEvent {
                sample_offset: 0,
                bus: 0,
                data: EventData::Parameter { id: 0, value: 0.25 },
            };
            let events = if block == 0 {
                std::slice::from_ref(&change)
            } else {
                &[]
            };
            audio.process_events(
                n,
                &inputs[..channels.min(2)],
                &mut [&mut left, &mut right],
                Transport::default(),
                events,
                &mut [],
            );
            if block > 25 {
                automated_peak = left.iter().fold(automated_peak, |p, x| p.max(x.abs()));
            }
            let next = phase + Duration::from_secs_f64((block + 1) as f64 * n as f64 / 48000.0);
            if let Some(delay) = next.checked_duration_since(Instant::now()) {
                thread::sleep(delay);
            }
        }
        let expected = if effect {
            0.0625
        } else {
            100.0 / 127.0 * 0.1 * 0.25
        };
        println!("automated_peak={automated_peak:.6} expected={expected:.6}");
        if (automated_peak - expected).abs() > 0.002 {
            return Err("sample automation mismatch".into());
        }
        if midi_cc_test {
            let mut peaks = [0.0f32; 2];
            for (phase_index, value) in [0u8, 127].into_iter().enumerate() {
                let phase = Instant::now();
                for block in 0..60 {
                    // CC7 on channel 4 checks channel-preserving MIDI mapping.
                    let cc = AudioEvent::midi(0, 0, [0xb3, 7, value]);
                    let events = if block == 0 {
                        std::slice::from_ref(&cc)
                    } else {
                        &[]
                    };
                    audio.process_events(
                        n,
                        &inputs[..channels.min(2)],
                        &mut [&mut left, &mut right],
                        Transport::default(),
                        events,
                        &mut [],
                    );
                    if block > 35 {
                        peaks[phase_index] =
                            left.iter().fold(peaks[phase_index], |p, x| p.max(x.abs()));
                    }
                    let next =
                        phase + Duration::from_secs_f64((block + 1) as f64 * n as f64 / 48000.0);
                    if let Some(delay) = next.checked_duration_since(Instant::now()) {
                        thread::sleep(delay);
                    }
                }
            }
            println!("midi_cc7_channel4_peaks={peaks:?}");
            if peaks[0] > 0.001 || (peaks[1] - 0.25).abs() > 0.002 {
                return Err("MIDI CC mapping mismatch".into());
            }
        }
        let event = request(
            &instance,
            Command::ListParameters {
                start: 0,
                count: 16,
            },
        )?;
        let id = match event {
            HostEvent::Parameters { entries, .. } => entries.first().ok_or("no parameters")?.id,
            other => return Err(format!("unexpected {other:?}")),
        };
        let _ = request(&instance, Command::SetParameter { id, value: 0.25 })?;
        thread::sleep(Duration::from_millis(100));
        let state = match request(&instance, Command::SaveState)? {
            HostEvent::State { bytes, .. } => bytes,
            other => return Err(format!("unexpected {other:?}")),
        };
        let _ = request(&instance, Command::SetParameter { id, value: 0.75 })?;
        thread::sleep(Duration::from_millis(100));
        let _ = request(&instance, Command::RestoreState(state.clone()))?;
        thread::sleep(Duration::from_millis(150));
        let event = request(
            &instance,
            Command::ListParameters {
                start: 0,
                count: 16,
            },
        )?;
        let value = match event {
            HostEvent::Parameters { entries, .. } => {
                entries.first().ok_or("no parameter after restore")?.value
            }
            other => return Err(format!("unexpected {other:?}")),
        };
        println!("state_bytes={} restored_parameter={value:.6}", state.len());
        if (value - 0.25).abs() > 0.001 {
            return Err(format!("state restore mismatch {value}"));
        }
    }
    if let Some(i) = args.iter().position(|a| a == "--save-state") {
        use std::io::Write;
        let path = args.get(i + 1).ok_or("missing state output")?;
        let HostEvent::State { bytes, .. } = request(&instance, Command::SaveState)? else {
            return Err("expected plugin state".into());
        };
        std::fs::File::create_new(path)
            .and_then(|mut file| file.write_all(&bytes))
            .map_err(|e| e.to_string())?;
    }
    let reopen_state = if reopen_test {
        match request(&instance, Command::SaveState)? {
            HostEvent::State { bytes, .. } => {
                // vst-audio wraps the component and controller streams in SSV3.
                if bytes.len() < 9 || &bytes[..5] != b"SSV3\x01" {
                    return Err("invalid VST3 state envelope".into());
                }
                let size = u32::from_le_bytes(bytes[5..9].try_into().unwrap()) as usize;
                let component = bytes.get(9..9 + size).ok_or("truncated component state")?;
                let preset = fl_engine::Preset::decode(component).map_err(str::to_owned)?;
                if preset.plugin != target || preset.state.is_empty() {
                    return Err("wrapper state lacks the selected plugin or its state".into());
                }
                Some(bytes)
            }
            other => return Err(format!("unexpected wrapper state: {other:?}")),
        }
    } else {
        None
    };
    let mut variable_failed = false;
    if variable_blocks {
        // Check the effect's restored 0.25 gain against a sample-indexed signal.
        // Callbacks deliberately cross the transport quantum at irregular offsets.
        let sizes = [1usize, 17, 64, 127, 128, 255, 256, 511, 512];
        let latency = audio.latency_frames();
        let mut history = Vec::<f32>::new();
        let mut recorded = Vec::<f32>::new();
        let mut l = [0.0f32; 512];
        let mut r = [0.0f32; 512];
        let mut out_l = [0.0f32; 512];
        let mut out_r = [0.0f32; 512];
        let mut checked = 0usize;
        let mut mismatches = 0usize;
        let mut invalid = 0usize;
        let phase = Instant::now();
        for block in 0..900 {
            let count = sizes[block % sizes.len()];
            let start = history.len();
            for i in 0..count {
                let mut bits = (start + i) as u32;
                bits ^= bits >> 16;
                bits = bits.wrapping_mul(0x7feb352d);
                bits ^= bits >> 15;
                bits = bits.wrapping_mul(0x846ca68b);
                bits ^= bits >> 16;
                let sample = (bits & 0xffff) as f32 / 65535.0 - 0.5;
                l[i] = sample;
                r[i] = -sample;
                history.push(sample);
            }
            let mut transport = Transport::default().advanced(start, 48000);
            transport.playing = true;
            let report = audio.process_events(
                count,
                &[&l[..count], &r[..count]],
                &mut [&mut out_l[..count], &mut out_r[..count]],
                transport,
                &[],
                &mut [],
            );
            if report.status == AudioStatus::InvalidBuffer
                || report.status == AudioStatus::InvalidEvents
            {
                invalid += 1;
            }
            for i in 0..count {
                let position = start + i;
                recorded.push(out_l[i]);
                if position >= latency + 4096 {
                    let expected = history[position - latency] * 0.25;
                    checked += 1;
                    if (out_l[i] - expected).abs() > 0.001 || (out_r[i] + expected).abs() > 0.001 {
                        mismatches += 1;
                        if mismatches <= 8 {
                            println!(
                                "variable_mismatch position={position} actual={} expected={expected}",
                                out_l[i]
                            );
                        }
                    }
                }
            }
            let next = phase + Duration::from_secs_f64(history.len() as f64 / 48000.0);
            if let Some(delay) = next.checked_duration_since(Instant::now()) {
                thread::sleep(delay);
            }
        }
        println!(
            "variable_blocks latency={latency} checked={checked} mismatches={mismatches} invalid={invalid}"
        );
        if mismatches > checked / 100 {
            let mut candidates: Vec<_> = (0..4096usize)
                .map(|lag| {
                    let error: f64 = (8192..recorded.len())
                        .step_by(101)
                        .map(|p| (recorded[p] - history[p - lag] * 0.25).abs() as f64)
                        .sum();
                    (lag, error)
                })
                .collect();
            candidates.sort_by(|a, b| a.1.total_cmp(&b.1));
            println!("variable_blocks_best_lags={:?}", &candidates[..5]);
        }
        if invalid != 0 || checked == 0 || mismatches != 0 {
            variable_failed = true;
        }
    }
    let stop = Instant::now();
    #[cfg(windows)]
    {
        host_metrics.sample("host_before_stop");
        if let Some(p) = &worker_metrics {
            p.sample("worker_before_stop");
        }
    }
    drop(audio);
    drop(instance);
    let returned = stop.elapsed();
    while ctl.status() != Status::Stopped && stop.elapsed() < Duration::from_secs(15) {
        thread::sleep(Duration::from_millis(5));
    }
    println!(
        "drop_return_ms={:.3} stopped_ms={:.3} final_status={:?}",
        returned.as_secs_f64() * 1000.0,
        stop.elapsed().as_secs_f64() * 1000.0,
        ctl.status()
    );
    #[cfg(windows)]
    {
        host_metrics.sample("host_stopped");
        if let Some(p) = &worker_metrics {
            p.sample("worker_stopped");
        }
    }
    if ctl.status() != Status::Stopped {
        return Err("worker did not stop in 15s".into());
    }
    if variable_failed {
        return Err("variable-block signal mismatch".into());
    }
    if let Some(state) = reopen_state {
        let task = host.spawn_async(reopen_descriptor, reopen_config, None);
        let start = Instant::now();
        let mut fresh = loop {
            if let Some(i) = task.try_complete().map_err(|e| e.to_string())? {
                break i;
            }
            if start.elapsed() > Duration::from_secs(30) {
                task.cancel();
                return Err("fresh wrapper load timed out".into());
            }
            thread::sleep(Duration::from_millis(5));
        };
        match request(&fresh, Command::RestoreState(state))? {
            HostEvent::Completed { .. } => {}
            other => return Err(format!("fresh wrapper restore failed: {other:?}")),
        }
        let mut audio = fresh.take_audio().ok_or("no fresh audio endpoint")?;
        let phase = Instant::now();
        let mut peak = 0.0f32;
        for block in 0..750 {
            audio.process_events(
                n,
                &inputs[..2],
                &mut [&mut left, &mut right],
                Transport::default(),
                &[],
                &mut [],
            );
            if block >= 600 {
                peak = left.iter().fold(peak, |p, x| p.max(x.abs()));
            }
            let next = phase + Duration::from_secs_f64((block + 1) as f64 * n as f64 / 48000.0);
            if let Some(delay) = next.checked_duration_since(Instant::now()) {
                thread::sleep(delay);
            }
        }
        println!("fresh_wrapper_restored_peak={peak:.6} expected=0.062500");
        if (peak - 0.0625).abs() > 0.002 {
            return Err("fresh wrapper did not restore the fixture gain".into());
        }
        let controller = fresh.controller();
        drop(audio);
        drop(fresh);
        let stopped = Instant::now();
        while controller.status() != Status::Stopped && stopped.elapsed() < Duration::from_secs(15)
        {
            thread::sleep(Duration::from_millis(5));
        }
        if controller.status() != Status::Stopped {
            return Err("fresh wrapper did not stop".into());
        }
    }
    Ok(())
}
fn main() {
    if let Err(e) = run() {
        eprintln!("probe_error={e}");
        std::process::exit(1);
    }
}
