//! Verify native fixture editor gestures through the isolated wrapper engine.
#[cfg(windows)]
mod windows {
    use fl_engine::WrapperEngine;
    use std::{
        ffi::c_void,
        ptr::{null, null_mut},
        time::{Duration, Instant},
    };
    use vst_audio::{EditPhase, ParentWindow};

    type Hwnd = *mut c_void;
    #[repr(C)]
    struct Message {
        hwnd: Hwnd,
        message: u32,
        wparam: usize,
        lparam: isize,
        time: u32,
        point: [i32; 2],
        private: u32,
    }
    #[link(name = "user32")]
    unsafe extern "system" {
        fn CreateWindowExW(
            ex: u32,
            class: *const u16,
            title: *const u16,
            style: u32,
            x: i32,
            y: i32,
            w: i32,
            h: i32,
            parent: Hwnd,
            menu: Hwnd,
            instance: Hwnd,
            param: *mut c_void,
        ) -> Hwnd;
        fn DestroyWindow(hwnd: Hwnd) -> i32;
        fn EnumChildWindows(
            hwnd: Hwnd,
            callback: unsafe extern "system" fn(Hwnd, isize) -> i32,
            data: isize,
        ) -> i32;
        fn GetDlgCtrlID(hwnd: Hwnd) -> i32;
        fn GetParent(hwnd: Hwnd) -> Hwnd;
        fn PeekMessageW(msg: *mut Message, hwnd: Hwnd, min: u32, max: u32, remove: u32) -> i32;
        fn TranslateMessage(msg: *const Message) -> i32;
        fn DispatchMessageW(msg: *const Message) -> isize;
        fn SendMessageTimeoutW(
            hwnd: Hwnd,
            msg: u32,
            w: usize,
            l: isize,
            flags: u32,
            timeout: u32,
            result: *mut usize,
        ) -> isize;
    }
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn GetModuleHandleW(name: *const u16) -> Hwnd;
    }
    unsafe extern "system" fn find_minus(hwnd: Hwnd, data: isize) -> i32 {
        if unsafe { GetDlgCtrlID(hwnd) } == 202 {
            unsafe {
                *(data as *mut Hwnd) = hwnd;
            }
            0
        } else {
            1
        }
    }
    fn pump() {
        let mut msg: Message = unsafe { std::mem::zeroed() };
        while unsafe { PeekMessageW(&mut msg, null_mut(), 0, 0, 1) } != 0 {
            unsafe {
                TranslateMessage(&msg);
                DispatchMessageW(&msg);
            }
        }
    }
    pub fn run() -> Result<(), String> {
        let plugin = std::env::args().nth(1).ok_or("Pass fixture bundle path")?;
        let class: Vec<u16> = "STATIC".encode_utf16().chain(Some(0)).collect();
        let parent = unsafe {
            CreateWindowExW(
                0,
                class.as_ptr(),
                null(),
                0x00cf0000,
                0,
                0,
                300,
                140,
                null_mut(),
                null_mut(),
                GetModuleHandleW(null()),
                null_mut(),
            )
        };
        if parent.is_null() {
            return Err("Cannot create hidden parent".into());
        }
        let engine = WrapperEngine::new();
        let observer = engine.shutdown_observer();
        if !engine.configure(48000, 128) {
            return Err("Configuration failed".into());
        }
        // A missing module must fail without preventing a later valid load.
        let missing = std::path::Path::new(&plugin).join("missing.vst3");
        engine.select_plugin(&missing.to_string_lossy());
        let failure_deadline = Instant::now() + Duration::from_secs(12);
        while !engine.status().starts_with("Load failed:") && Instant::now() < failure_deadline {
            pump();
            std::thread::sleep(Duration::from_millis(10));
        }
        if !engine.status().starts_with("Load failed:") {
            return Err(format!("Missing module did not fail: {}", engine.status()));
        }
        if !engine.retry_load() {
            return Err("Missing plugin retry rejected".into());
        }
        let deadline = Instant::now() + Duration::from_secs(12);
        while !engine.status().starts_with("Load failed:") && Instant::now() < deadline {
            pump();
            std::thread::sleep(Duration::from_millis(10));
        }
        if !engine.status().starts_with("Load failed:") {
            return Err("Retry did not finish".into());
        }
        println!("missing_module_retry=ok");
        engine.select_plugin(&plugin);
        let deadline = Instant::now() + Duration::from_secs(12);
        while (engine.status() != "Running" || engine.names().first().is_none_or(|n| n.is_empty()))
            && Instant::now() < deadline
        {
            std::thread::sleep(Duration::from_millis(10));
        }
        if engine.status() != "Running" {
            return Err(format!("Load failed: {}", engine.status()));
        }
        if engine.retry_load() {
            return Err("Retry interrupted running instance".into());
        }
        // A rejected editor parent must not poison an otherwise running audio instance.
        if !engine.open_editor_in(ParentWindow::Win32 { hwnd: 0 }) {
            return Err("Invalid-parent request queue full".into());
        }
        while engine.editor_error().is_none() && Instant::now() < deadline {
            pump();
            std::thread::sleep(Duration::from_millis(10));
        }
        if engine.editor_error().is_none() || engine.status() != "Running" {
            return Err(format!(
                "Editor rejection not isolated: {}",
                engine.status()
            ));
        }
        if !engine.open_editor_in(ParentWindow::Win32 {
            hwnd: parent as usize as u64,
        }) {
            return Err("Editor request queue full".into());
        }
        let mut button: Hwnd = null_mut();
        while button.is_null() && Instant::now() < deadline {
            pump();
            unsafe {
                EnumChildWindows(parent, find_minus, (&mut button as *mut Hwnd) as isize);
            }
            std::thread::sleep(Duration::from_millis(10));
        }
        if button.is_null() {
            return Err(format!(
                "Embedded fixture editor not found: {}",
                engine.status()
            ));
        }
        let mut result = 0usize;
        if unsafe {
            SendMessageTimeoutW(
                GetParent(button),
                0x0111,
                202,
                button as isize,
                2,
                2000,
                &mut result,
            )
        } == 0
        {
            return Err("Editor click timed out".into());
        }
        let mut edits = Vec::new();
        while Instant::now() < deadline && edits.len() < 3 {
            pump();
            edits.extend(engine.take_edits());
            std::thread::sleep(Duration::from_millis(10));
        }
        let value = engine.get_param(0);
        if (value - 0.9).abs() > 0.0001
            || edits.len() != 3
            || !matches!(edits[0].1, EditPhase::Begin)
            || !matches!(edits[1].1, EditPhase::Perform)
            || !matches!(edits[2].1, EditPhase::End)
        {
            return Err(format!(
                "Unexpected editor gesture: value={value}, edits={edits:?}"
            ));
        }
        drop(engine);
        let stop_deadline = Instant::now() + Duration::from_secs(8);
        while !observer.is_stopped() && Instant::now() < stop_deadline {
            pump();
            std::thread::sleep(Duration::from_millis(10));
        }
        unsafe {
            DestroyWindow(parent);
        }
        if !observer.is_stopped() {
            return Err("Worker did not stop".into());
        }
        println!("embedded_worker_editor=ok value={value} gesture=begin,perform,end shutdown=ok");
        Ok(())
    }
}
fn main() {
    #[cfg(windows)]
    if let Err(e) = windows::run() {
        eprintln!("engine editor probe failed: {e}");
        std::process::exit(1);
    }
    #[cfg(not(windows))]
    {
        eprintln!("Windows required");
        std::process::exit(1);
    }
}
