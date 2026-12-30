//! Exercise the packaged wrapper's editor in a hidden native host window.
#[cfg(windows)]
mod windows {
    use libloading::Library;
    use std::{
        ffi::c_void,
        ptr::{null, null_mut},
        sync::{
            Arc,
            atomic::{AtomicI32, Ordering},
        },
        time::{Duration, Instant},
    };
    use vst3::{Class, ComPtr, ComWrapper, Interface, Steinberg::Vst::*, Steinberg::*};

    struct Handler(Arc<AtomicI32>);
    impl Class for Handler {
        type Interfaces = (IComponentHandler,);
    }
    impl IComponentHandlerTrait for Handler {
        unsafe fn beginEdit(&self, _: u32) -> tresult {
            kResultOk
        }
        unsafe fn performEdit(&self, _: u32, _: f64) -> tresult {
            kResultOk
        }
        unsafe fn endEdit(&self, _: u32) -> tresult {
            kResultOk
        }
        unsafe fn restartComponent(&self, flags: i32) -> tresult {
            self.0.fetch_or(flags, Ordering::Relaxed);
            kResultOk
        }
    }

    type Hwnd = *mut c_void;
    #[repr(C)]
    #[derive(Default)]
    struct Point {
        x: i32,
        y: i32,
    }
    #[repr(C)]
    struct Message {
        hwnd: Hwnd,
        message: u32,
        wparam: usize,
        lparam: isize,
        time: u32,
        point: Point,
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
        fn IsWindow(hwnd: Hwnd) -> i32;
        fn GetWindow(hwnd: Hwnd, command: u32) -> Hwnd;
        fn GetDlgItem(hwnd: Hwnd, id: i32) -> Hwnd;
        fn GetClassNameW(hwnd: Hwnd, name: *mut u16, max: i32) -> i32;
        fn SetWindowTextW(hwnd: Hwnd, text: *const u16) -> i32;
        fn GetWindowTextW(hwnd: Hwnd, text: *mut u16, max: i32) -> i32;
        fn SendMessageW(hwnd: Hwnd, msg: u32, wparam: usize, lparam: isize) -> isize;
        fn PeekMessageW(msg: *mut Message, hwnd: Hwnd, min: u32, max: u32, remove: u32) -> i32;
        fn TranslateMessage(msg: *const Message) -> i32;
        fn DispatchMessageW(msg: *const Message) -> isize;
    }
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn GetModuleHandleW(name: *const u16) -> Hwnd;
    }

    fn pump(duration: Duration) {
        let end = Instant::now() + duration;
        while Instant::now() < end {
            let mut msg: Message = unsafe { std::mem::zeroed() };
            while unsafe { PeekMessageW(&mut msg, null_mut(), 0, 0, 1) } != 0 {
                unsafe {
                    TranslateMessage(&msg);
                    DispatchMessageW(&msg);
                }
            }
            std::thread::sleep(Duration::from_millis(5));
        }
    }

    fn control_with_text(mut child: Hwnd, expected: &str) -> bool {
        while !child.is_null() {
            let mut text = [0u16; 256];
            let n = unsafe { GetWindowTextW(child, text.as_mut_ptr(), text.len() as i32) };
            if n > 0 && String::from_utf16_lossy(&text[..n as usize]) == expected {
                return true;
            }
            child = unsafe { GetWindow(child, 2) };
        }
        false
    }

    fn wait_for_running(editor: Hwnd) -> bool {
        let deadline = Instant::now() + Duration::from_secs(10);
        while Instant::now() < deadline {
            pump(Duration::from_millis(100));
            if control_with_text(unsafe { GetWindow(editor, 5) }, "Running") {
                return true;
            }
        }
        let mut child = unsafe { GetWindow(editor, 5) };
        while !child.is_null() {
            let mut text = [0u16; 512];
            let n = unsafe { GetWindowTextW(child, text.as_mut_ptr(), text.len() as i32) };
            if n > 0 {
                eprintln!(
                    "control_text={:?}",
                    String::from_utf16_lossy(&text[..n as usize])
                );
            }
            child = unsafe { GetWindow(child, 2) };
        }
        false
    }

    fn select_catalog_fixture(editor: Hwnd) -> Result<(), String> {
        let combo = unsafe { GetDlgItem(editor, 104) };
        if combo.is_null() {
            return Err("No catalog control".into());
        }
        let deadline = Instant::now() + Duration::from_secs(10);
        while Instant::now() < deadline {
            pump(Duration::from_millis(100));
            let count = unsafe { SendMessageW(combo, 0x0146, 0, 0) };
            for index in 0..count {
                let len = unsafe { SendMessageW(combo, 0x0149, index as usize, 0) };
                if !(1..=32767).contains(&len) {
                    continue;
                }
                let mut buf = vec![0u16; len as usize + 1];
                let copied = unsafe {
                    SendMessageW(combo, 0x0148, index as usize, buf.as_mut_ptr() as isize)
                };
                if copied > 0
                    && String::from_utf16_lossy(&buf[..copied as usize])
                        .starts_with("FL Wrapper Test  (")
                {
                    unsafe {
                        SendMessageW(combo, 0x014e, index as usize, 0);
                        SendMessageW(editor, 0x0111, 104 | (1 << 16), combo as isize);
                    }
                    return Ok(());
                }
            }
        }
        Err("Fixture not found in catalog".into())
    }

    fn window_class(hwnd: Hwnd) -> Result<Vec<u16>, String> {
        let mut name = [0u16; 256];
        let n = unsafe { GetClassNameW(hwnd, name.as_mut_ptr(), name.len() as i32) };
        if n <= 0 {
            return Err("Could not read window class".into());
        }
        Ok(name[..n as usize].to_vec())
    }

    // Keep two independently built VST3 DLLs and their editors alive together.
    fn check_other_module(path: &std::ffi::OsStr, first: Hwnd) -> Result<(), String> {
        let lib = unsafe { Library::new(path) }.map_err(|e| e.to_string())?;
        let init = unsafe { lib.get::<unsafe extern "system" fn() -> bool>(b"InitDll\0") }
            .map_err(|e| e.to_string())?;
        let exit = unsafe { lib.get::<unsafe extern "system" fn() -> bool>(b"ExitDll\0") }
            .map_err(|e| e.to_string())?;
        let get_factory = unsafe {
            lib.get::<unsafe extern "system" fn() -> *mut IPluginFactory>(b"GetPluginFactory\0")
        }
        .map_err(|e| e.to_string())?;
        if !unsafe { init() } {
            return Err("Second InitDll failed".into());
        }
        let factory = unsafe { ComPtr::from_raw(get_factory()) }.ok_or("No second factory")?;
        let mut info: PClassInfo = unsafe { std::mem::zeroed() };
        if unsafe { factory.getClassInfo(0, &mut info) } != kResultOk {
            return Err("Second class info failed".into());
        }
        let mut raw = null_mut();
        if unsafe {
            factory.createInstance(
                info.cid.as_ptr().cast(),
                IComponent::IID.as_ptr().cast(),
                &mut raw,
            )
        } != kResultOk
        {
            return Err("Second createInstance failed".into());
        }
        let component =
            unsafe { ComPtr::<IComponent>::from_raw(raw.cast()) }.ok_or("No second component")?;
        if unsafe { component.initialize(null_mut()) } != kResultOk {
            return Err("Second initialize failed".into());
        }
        let controller = component
            .cast::<IEditController>()
            .ok_or("No second controller")?;
        let view =
            unsafe { ComPtr::<IPlugView>::from_raw(controller.createView(c"editor".as_ptr())) }
                .ok_or("No second view")?;
        let static_class: Vec<u16> = "STATIC".encode_utf16().chain(Some(0)).collect();
        let parent = unsafe {
            CreateWindowExW(
                0,
                static_class.as_ptr(),
                null(),
                0x00cf0000,
                0,
                0,
                540,
                220,
                null_mut(),
                null_mut(),
                GetModuleHandleW(null()),
                null_mut(),
            )
        };
        if parent.is_null() || unsafe { view.attached(parent, c"HWND".as_ptr()) } != kResultOk {
            return Err("Second editor attach failed".into());
        }
        let second = unsafe { GetWindow(parent, 5) };
        if second.is_null() || window_class(first)? == window_class(second)? {
            return Err("Editors share a window class".into());
        }
        pump(Duration::from_millis(150));
        if unsafe { view.removed() } != kResultOk
            || unsafe { IsWindow(second) } != 0
            || unsafe { IsWindow(first) } == 0
        {
            return Err("Second editor removal affected the first".into());
        }
        drop(view);
        drop(controller);
        if unsafe { component.terminate() } != kResultOk {
            return Err("Second terminate failed".into());
        }
        drop(component);
        drop(factory);
        unsafe {
            DestroyWindow(parent);
        }
        if !unsafe { exit() } {
            return Err("Second ExitDll failed".into());
        }
        println!("simultaneous_modules=ok");
        Ok(())
    }

    pub fn run() -> Result<(), String> {
        let path = std::env::args_os()
            .nth(1)
            .ok_or("Pass the packaged VST3 binary path")?;
        let fixture = std::env::args_os().nth(2);
        let other_module = std::env::args_os().nth(3);
        let expected_delta = std::env::var("FL_PROBE_EXPECT_LATENCY")
            .ok()
            .and_then(|v| v.parse::<u32>().ok())
            .or_else(|| (std::env::var("FL_FIXTURE_LATENCY").as_deref() == Ok("64")).then_some(64));
        // The module remains alive until all its COM references have been released.
        let lib = unsafe { Library::new(path) }.map_err(|e| e.to_string())?;
        let init = unsafe { lib.get::<unsafe extern "system" fn() -> bool>(b"InitDll\0") }
            .map_err(|e| e.to_string())?;
        let exit = unsafe { lib.get::<unsafe extern "system" fn() -> bool>(b"ExitDll\0") }
            .map_err(|e| e.to_string())?;
        let factory_fn = unsafe {
            lib.get::<unsafe extern "system" fn() -> *mut IPluginFactory>(b"GetPluginFactory\0")
        }
        .map_err(|e| e.to_string())?;
        if !unsafe { init() } {
            return Err("InitDll failed".into());
        }
        let factory = unsafe { ComPtr::from_raw(factory_fn()) }.ok_or("Null factory")?;
        let count = unsafe { factory.countClasses() };
        if count != 1 {
            return Err(format!("Expected one exported class, got {count}"));
        }
        let static_class: Vec<u16> = "STATIC".encode_utf16().chain(Some(0)).collect();
        let parent = unsafe {
            CreateWindowExW(
                0,
                static_class.as_ptr(),
                null(),
                0x00cf0000,
                0,
                0,
                540,
                220,
                null_mut(),
                null_mut(),
                GetModuleHandleW(null()),
                null_mut(),
            )
        };
        if parent.is_null() {
            return Err("Could not create hidden host window".into());
        }
        for index in 0..count {
            let mut info: PClassInfo = unsafe { std::mem::zeroed() };
            if unsafe { factory.getClassInfo(index, &mut info) } != kResultOk {
                return Err("getClassInfo failed".into());
            }
            let mut raw = null_mut();
            if unsafe {
                factory.createInstance(
                    info.cid.as_ptr().cast(),
                    IComponent::IID.as_ptr().cast(),
                    &mut raw,
                )
            } != kResultOk
            {
                return Err("createInstance failed".into());
            }
            let component =
                unsafe { ComPtr::<IComponent>::from_raw(raw.cast()) }.ok_or("Null component")?;
            if unsafe { component.initialize(null_mut()) } != kResultOk {
                return Err("initialize failed".into());
            }
            let processor = component.cast::<IAudioProcessor>().ok_or("No processor")?;
            let mut setup = ProcessSetup {
                processMode: ProcessModes_::kRealtime as i32,
                symbolicSampleSize: SymbolicSampleSizes_::kSample32 as i32,
                maxSamplesPerBlock: 128,
                sampleRate: 48000.0,
            };
            if unsafe { processor.setupProcessing(&mut setup) } != kResultOk {
                return Err("setupProcessing failed".into());
            }
            let controller = component.cast::<IEditController>().ok_or("No controller")?;
            let flags = Arc::new(AtomicI32::new(0));
            let handler = ComWrapper::new(Handler(flags.clone()))
                .to_com_ptr::<IComponentHandler>()
                .ok_or("No handler")?;
            if unsafe { controller.setComponentHandler(handler.as_ptr()) } != kResultOk {
                return Err("setComponentHandler failed".into());
            }
            let initial_latency = unsafe { processor.getLatencySamples() };
            let view =
                unsafe { ComPtr::<IPlugView>::from_raw(controller.createView(c"editor".as_ptr())) }
                    .ok_or("No editor view")?;
            if unsafe { view.isPlatformTypeSupported(c"HWND".as_ptr()) } != kResultOk {
                return Err("HWND not supported".into());
            }
            let mut rect: ViewRect = unsafe { std::mem::zeroed() };
            if unsafe { view.getSize(&mut rect) } != kResultOk
                || rect.right != 520
                || rect.bottom != 230
            {
                return Err("Unexpected editor size".into());
            }
            let mut selected_index = 0;
            for cycle in 0..2 {
                if unsafe { view.attached(parent, c"HWND".as_ptr()) } != kResultOk {
                    return Err("attached failed".into());
                }
                let child = unsafe { GetWindow(parent, 5) };
                if child.is_null() {
                    return Err("No editor window".into());
                }
                let mut control = unsafe { GetWindow(child, 5) };
                let mut controls = 0;
                while !control.is_null() {
                    controls += 1;
                    control = unsafe { GetWindow(control, 2) };
                    if controls > 32 {
                        return Err("Invalid control tree".into());
                    }
                }
                if controls != 12 {
                    return Err(format!("Expected twelve controls, got {controls}"));
                }
                pump(Duration::from_millis(150));
                if cycle == 0 {
                    let button = unsafe { GetDlgItem(child, 106) };
                    if button.is_null()
                        || !control_with_text(unsafe { GetWindow(child, 5) }, "Analyze: Off")
                    {
                        return Err("Missing analyzer control".into());
                    }
                    unsafe {
                        SendMessageW(child, 0x0111, 106, button as isize);
                    }
                    pump(Duration::from_millis(600));
                    if !control_with_text(unsafe { GetWindow(child, 5) }, "Analyze: On") {
                        return Err("Analyzer did not enable".into());
                    }
                    unsafe {
                        SendMessageW(child, 0x0111, 106, button as isize);
                    }
                    pump(Duration::from_millis(600));
                }
                if cycle == 0 {
                    if let Some(ref other) = other_module {
                        check_other_module(other, child)?;
                    }
                }
                if index == 0 {
                    if let Some(ref path) = fixture {
                        if cycle == 0 {
                            use std::os::windows::ffi::OsStrExt;
                            let wide: Vec<u16> = path.encode_wide().chain(Some(0)).collect();
                            let edit = unsafe { GetDlgItem(child, 100) };
                            let load = unsafe { GetDlgItem(child, 101) };
                            if edit.is_null()
                                || load.is_null()
                                || unsafe { SetWindowTextW(edit, wide.as_ptr()) } == 0
                            {
                                return Err("Could not set fixture path".into());
                            }
                            // Ignore the initial handler notification.
                            flags.store(0, Ordering::Relaxed);
                            if std::env::var_os("FL_PROBE_CATALOG").is_some() {
                                select_catalog_fixture(child)?;
                            } else {
                                unsafe {
                                    SendMessageW(child, 0x0111, 101, load as isize);
                                }
                            }
                            if !wait_for_running(child) {
                                return Err("Fixture did not load from editor".into());
                            }
                            if let Some(delta) = expected_delta {
                                pump(Duration::from_millis(400));
                                let latency = unsafe { processor.getLatencySamples() };
                                let notified = flags.load(Ordering::Relaxed);
                                println!(
                                    "latency_initial={initial_latency} latency_loaded={latency} restart_flags={notified}"
                                );
                                if latency != initial_latency + delta
                                    || notified & RestartFlags_::kLatencyChanged == 0
                                {
                                    return Err(
                                        "Missing latency update or restart notification".into()
                                    );
                                }
                            }
                            let combo = unsafe { GetDlgItem(child, 103) };
                            // Loading and factory scanning complete independently. The editor
                            // refreshes the class list on its timer after the scan finishes.
                            let deadline = Instant::now() + Duration::from_secs(10);
                            let mut count = 0;
                            while Instant::now() < deadline {
                                count = unsafe { SendMessageW(combo, 0x0146, 0, 0) };
                                if count >= 2 {
                                    break;
                                }
                                pump(Duration::from_millis(50));
                            }
                            if count < 2 {
                                return Err(format!("Expected class options, got {count}"));
                            }
                            if count > 1 {
                                selected_index = 1;
                                unsafe {
                                    SendMessageW(combo, 0x014e, 1, 0);
                                    SendMessageW(child, 0x0111, 103 | (1 << 16), combo as isize);
                                }
                                pump(Duration::from_millis(800));
                                if !wait_for_running(child) {
                                    return Err("Selected class did not load".into());
                                }
                            }
                        } else {
                            pump(Duration::from_millis(700));
                            let combo = unsafe { GetDlgItem(child, 103) };
                            if unsafe { SendMessageW(combo, 0x0147, 0, 0) } != selected_index {
                                return Err("Class selection was not restored on reattach".into());
                            }
                        }
                    }
                }
                if unsafe { view.removed() } != kResultOk || unsafe { IsWindow(child) } != 0 {
                    return Err("removed did not destroy the editor".into());
                }
                println!("class={index} cycle={cycle} controls={controls} attached_removed=ok");
            }
            drop(view);
            unsafe {
                controller.setComponentHandler(null_mut());
            }
            drop(controller);
            drop(processor);
            if unsafe { component.terminate() } != kResultOk {
                return Err("terminate failed".into());
            }
        }
        unsafe {
            DestroyWindow(parent);
        }
        drop(factory);
        if !unsafe { exit() } {
            return Err("ExitDll failed".into());
        }
        println!("packaged_editor_probe=ok");
        Ok(())
    }
}

fn main() {
    #[cfg(windows)]
    if let Err(e) = windows::run() {
        eprintln!("editor probe failed: {e}");
        std::process::exit(1);
    }
    #[cfg(not(windows))]
    {
        eprintln!("Windows required");
        std::process::exit(1);
    }
}
