#[cfg(windows)]
mod win {
    use std::{ffi::c_void, ptr::null_mut};
    type Handle = *mut c_void;
    #[repr(C)]
    #[derive(Default)]
    struct FileTime {
        low: u32,
        high: u32,
    }
    impl FileTime {
        fn ticks(&self) -> u64 {
            (u64::from(self.high) << 32) | u64::from(self.low)
        }
    }
    #[repr(C)]
    #[derive(Default)]
    struct Counters {
        cb: u32,
        faults: u32,
        peak_ws: usize,
        ws: usize,
        peak_paged: usize,
        paged: usize,
        peak_nonpaged: usize,
        nonpaged: usize,
        pagefile: usize,
        peak_pagefile: usize,
    }
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn OpenProcess(access: u32, inherit: i32, pid: u32) -> Handle;
        fn GetCurrentProcess() -> Handle;
        fn CloseHandle(handle: Handle) -> i32;
        #[allow(dead_code)]
        fn WaitForSingleObject(handle: Handle, milliseconds: u32) -> u32;
        fn GetProcessTimes(
            handle: Handle,
            creation: *mut FileTime,
            exit: *mut FileTime,
            kernel: *mut FileTime,
            user: *mut FileTime,
        ) -> i32;
    }
    #[link(name = "psapi")]
    unsafe extern "system" {
        fn GetProcessMemoryInfo(handle: Handle, counters: *mut Counters, size: u32) -> i32;
    }
    pub struct Process {
        handle: Handle,
        owned: bool,
    }
    #[derive(Clone, Copy)]
    pub struct Snapshot {
        pub cpu_ms: f64,
        pub working_set_bytes: usize,
    }
    impl Process {
        pub fn current() -> Self {
            Self {
                handle: unsafe { GetCurrentProcess() },
                owned: false,
            }
        }
        pub fn open(pid: u32) -> Option<Self> {
            // SYNCHRONIZE also permits observing the actual process exit.
            let handle = unsafe { OpenProcess(0x0010_0410, 0, pid) };
            (!handle.is_null()).then_some(Self {
                handle,
                owned: true,
            })
        }
        #[allow(dead_code)]
        pub fn wait_exit(&self, milliseconds: u32) -> bool {
            unsafe { WaitForSingleObject(self.handle, milliseconds) == 0 }
        }
        pub fn snapshot(&self) -> Option<Snapshot> {
            let (mut c, mut e, mut k, mut u) = (
                FileTime::default(),
                FileTime::default(),
                FileTime::default(),
                FileTime::default(),
            );
            let times =
                unsafe { GetProcessTimes(self.handle, &mut c, &mut e, &mut k, &mut u) } != 0;
            let mut m = Counters {
                cb: std::mem::size_of::<Counters>() as u32,
                ..Counters::default()
            };
            let mem = unsafe {
                GetProcessMemoryInfo(self.handle, &mut m, std::mem::size_of::<Counters>() as u32)
            } != 0;
            (times && mem).then_some(Snapshot {
                cpu_ms: (k.ticks() + u.ticks()) as f64 / 10000.0,
                working_set_bytes: m.ws,
            })
        }
        pub fn sample(&self, label: &str) {
            let Some(s) = self.snapshot() else {
                println!("metrics={label} unavailable=true");
                return;
            };
            println!(
                "metrics={label} cpu_ms={:.3} times_ok=true working_set_bytes={} memory_ok=true",
                s.cpu_ms, s.working_set_bytes
            );
        }
    }
    impl Drop for Process {
        fn drop(&mut self) {
            if self.owned && self.handle != null_mut() {
                unsafe {
                    CloseHandle(self.handle);
                }
            }
        }
    }
}
#[cfg(windows)]
pub use win::Process;
