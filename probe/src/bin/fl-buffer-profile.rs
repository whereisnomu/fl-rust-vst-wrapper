use std::{hint::black_box, time::Instant};

fn main() {
    let mut line = String::new();
    if std::io::stdin().read_line(&mut line).is_err() || line.trim() != "run" {
        std::process::exit(1);
    }
    // Two 64 MiB arrays exceed the cache of many desktop CPUs. This is a
    // streaming working set, not a guarantee of cold hardware caches.
    let size = 64 * 1024 * 1024 / std::mem::size_of::<f32>();
    let mut a = vec![0.25f32; size];
    let mut b = vec![0.0f32; size];
    for frames in [128usize, 512, 1024, 4096] {
        let samples = frames * 2;
        for pattern in ["reused", "streaming"] {
            for passes in [1usize, 2, 4] {
                let iterations = (256 * 1024 * 1024 / (samples * 4 * passes)).max(1);
                let start = Instant::now();
                for i in 0..iterations {
                    let offset = if pattern == "streaming" {
                        (i * samples) % size
                    } else {
                        0
                    };
                    let end = offset + samples;
                    for pass in 0..passes {
                        if pass % 2 == 0 {
                            black_box(&mut b[offset..end])
                                .copy_from_slice(black_box(&a[offset..end]));
                        } else {
                            black_box(&mut a[offset..end])
                                .copy_from_slice(black_box(&b[offset..end]));
                        }
                    }
                }
                let ns = start.elapsed().as_nanos() as f64;
                let bytes = (iterations * samples * 4 * passes) as f64;
                println!(
                    "frames={frames} channels=2 pattern={pattern} passes={passes} iterations={iterations} ns_per_block={:.3} gib_per_s={:.3}",
                    ns / iterations as f64,
                    bytes / (1024.0 * 1024.0 * 1024.0) / (ns / 1e9)
                );
            }
        }
    }
    black_box((a, b));
}
