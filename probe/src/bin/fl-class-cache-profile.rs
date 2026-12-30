use std::{path::PathBuf, time::Instant};

fn run() -> Result<(), String> {
    let mut line = String::new();
    std::io::stdin()
        .read_line(&mut line)
        .map_err(|e| e.to_string())?;
    if line.trim() != "run" {
        return Err("job gate closed".into());
    }
    let path = std::env::args_os()
        .nth(1)
        .map(PathBuf::from)
        .ok_or("missing plugin")?;
    let worker = std::env::current_exe()
        .map_err(|e| e.to_string())?
        .with_file_name("fl-wrapper-worker.exe");
    let start = Instant::now();
    let (classes, hit) = fl_engine::scan_classes_cached(&worker, &path)?;
    let scan_ms = start.elapsed().as_secs_f64() * 1000.0;
    if hit || classes.is_empty() {
        return Err("expected a fresh nonempty class scan".into());
    }
    let mut times = Vec::with_capacity(1000);
    for _ in 0..1000 {
        let start = Instant::now();
        let (found, hit) = fl_engine::scan_classes_cached(&worker, &path)?;
        times.push(start.elapsed().as_nanos() as u64);
        if !hit || found != classes {
            return Err("class cache mismatch".into());
        }
    }
    times.sort_unstable();
    println!(
        "scan_ms={scan_ms:.3} classes={} hits=1000 cache_p50_us={:.3} cache_p95_us={:.3}",
        classes.len(),
        times[499] as f64 / 1000.0,
        times[949] as f64 / 1000.0
    );
    Ok(())
}

fn main() {
    if let Err(e) = run() {
        eprintln!("profile_error={e}");
        std::process::exit(1);
    }
}
