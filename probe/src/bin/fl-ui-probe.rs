//! Exercise the packaged wrapper's editor in a hidden native host window.
#[cfg(windows)]
#[path = "../offline_probe.rs"]
mod offline_probe;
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
        fn GetGuiResources(process: Hwnd, kind: u32) -> u32;
        fn EnumThreadWindows(
            thread: u32,
            callback: unsafe extern "system" fn(Hwnd, isize) -> i32,
            data: isize,
        ) -> i32;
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
        fn FindWindowExW(parent: Hwnd, after: Hwnd, class: *const u16, title: *const u16) -> Hwnd;
        fn IsWindowVisible(hwnd: Hwnd) -> i32;
        fn GetClientRect(hwnd: Hwnd, rect: *mut i32) -> i32;
        fn SendMessageTimeoutW(
            hwnd: Hwnd,
            msg: u32,
            w: usize,
            l: isize,
            flags: u32,
            ms: u32,
            result: *mut usize,
        ) -> isize;
        fn IsWindow(hwnd: Hwnd) -> i32;
        fn SetThreadDpiAwarenessContext(value: isize) -> isize;
        fn GetWindowRect(hwnd: Hwnd, rect: *mut i32) -> i32;
        fn GetWindowThreadProcessId(hwnd: Hwnd, pid: *mut u32) -> u32;
        fn GetGUIThreadInfo(thread: u32, info: *mut GuiInfo) -> i32;
        fn ShowWindow(hwnd: Hwnd, command: i32) -> i32;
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
        fn GetCurrentProcess() -> Hwnd;
        fn GetCurrentThreadId() -> u32;
        fn OpenProcess(access: u32, inherit: i32, pid: u32) -> Hwnd;
        fn GetExitCodeProcess(handle: Hwnd, status: *mut u32) -> i32;
        fn CloseHandle(handle: Hwnd) -> i32;
        fn GetProcessHandleCount(process: Hwnd, count: *mut u32) -> i32;
        fn K32GetProcessMemoryInfo(process: Hwnd, data: *mut Memory, size: u32) -> i32;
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

    fn wait_for_embedded_editor(panel: Hwnd, expected: bool, exclude: u32) -> Result<u32, String> {
        let seconds = if expected && std::env::var_os("FL_PROBE_SLOW_GUI").is_some() {
            48
        } else {
            12
        };
        let deadline = Instant::now() + Duration::from_secs(seconds);
        while Instant::now() < deadline {
            pump(Duration::from_millis(50));
            let mut child = unsafe { GetWindow(panel, 5) };
            let mut pid = 0;
            while !child.is_null() {
                if String::from_utf16_lossy(&window_class(child)?) == "PluginHostEditor" {
                    unsafe { GetWindowThreadProcessId(child, &mut pid) };
                    break;
                }
                child = unsafe { GetWindow(child, 2) };
            }
            if (pid != 0) == expected && (exclude == 0 || pid != exclude) {
                return Ok(pid);
            }
        }
        Err(format!(
            "Embedded editor presence did not become {expected}"
        ))
    }

    #[repr(C)]
    struct GuiInfo {
        size: u32,
        flags: u32,
        active: Hwnd,
        focus: Hwnd,
        capture: Hwnd,
        owner: Hwnd,
        moving: Hwnd,
        caret: Hwnd,
        rect: [i32; 4],
    }
    fn capture(thread: u32) -> Result<Hwnd, String> {
        let mut info: GuiInfo = unsafe { std::mem::zeroed() };
        info.size = std::mem::size_of::<GuiInfo>() as u32;
        if thread == 0 || unsafe { GetGUIThreadInfo(thread, &mut info) } == 0 {
            return Err("Cannot inspect editor input".into());
        }
        Ok(info.capture)
    }
    fn check_hidden_input(thread: u32, pid: u32) -> Result<(), String> {
        if !capture(thread)?.is_null() {
            return Err("Hidden worker still captures mouse".into());
        }
        println!("worker_capture_released=ok");
        // A surviving IME window can stall input in FL without owning capture.
        // Probe from a thread outside the host's attached input queue.
        if std::env::var_os("FL_FIXTURE_QUEUE").is_none() {
            return Ok(());
        }
        let title: Vec<_> = format!("FLQueue-{pid}\0").encode_utf16().collect();
        let helper = unsafe { FindWindowExW(-3isize as Hwnd, null_mut(), null(), title.as_ptr()) };
        let mut owner = 0;
        if helper.is_null()
            || unsafe { GetWindowThreadProcessId(helper, &mut owner) } != thread
            || owner != pid
        {
            return Err("Missing worker queue fixture".into());
        }
        ping_queue(helper)?;
        println!("hidden_queue_responsive=ok");
        Ok(())
    }

    fn ping_queue(helper: Hwnd) -> Result<(), String> {
        let hwnd = helper as usize;
        let ping = std::thread::spawn(move || {
            let mut result = 0;
            unsafe { SendMessageTimeoutW(hwnd as Hwnd, 0, 0, 0, 3, 1000, &mut result) }
        });
        while !ping.is_finished() {
            pump(Duration::from_millis(5));
        }
        if ping.join().map_err(|_| "Queue ping failed")? == 0 {
            return Err("Worker input queue stalled after hiding editor".into());
        }
        Ok(())
    }

    fn thread_windows(thread: u32) -> Vec<Hwnd> {
        unsafe extern "system" fn collect(hwnd: Hwnd, data: isize) -> i32 {
            // EnumThreadWindows only calls us synchronously while the Vec is alive.
            unsafe { &mut *(data as *mut Vec<Hwnd>) }.push(hwnd);
            1
        }
        let mut windows = Vec::new();
        unsafe { EnumThreadWindows(thread, collect, std::ptr::addr_of_mut!(windows) as isize) };
        windows
    }

    fn check_native_idle(thread: u32, pid: u32, stage: &str) -> Result<(), String> {
        // The panel disappears before the asynchronous editor teardown finishes.
        pump(Duration::from_millis(150));
        if !capture(thread)?.is_null() {
            return Err(format!("Native worker still captures mouse after {stage}"));
        }
        // Only address a surviving window of the worker's own editor thread.
        // No HWND is a coverage gap, not evidence that the thread responded.
        let mut checked = 0;
        let mut candidates = thread_windows(thread);
        // COM may leave only message-only windows, outside EnumThreadWindows.
        let mut after = null_mut();
        for _ in 0..4096 {
            after = unsafe { FindWindowExW(-3isize as Hwnd, after, null(), null()) };
            if after.is_null() {
                break;
            }
            if unsafe { GetWindowThreadProcessId(after, null_mut()) } == thread {
                candidates.push(after);
            }
        }
        for hwnd in candidates {
            let mut owner = 0;
            if unsafe { GetWindowThreadProcessId(hwnd, &mut owner) } == thread
                && owner == pid
                && unsafe { IsWindowVisible(hwnd) } == 0
            {
                if let Err(error) = ping_queue(hwnd) {
                    if unsafe { GetWindowThreadProcessId(hwnd, &mut owner) } != thread
                        || owner != pid
                    {
                        continue;
                    }
                    return Err(error);
                }
                checked += 1;
            }
        }
        println!("idle_stage={stage} capture=free responsive_windows={checked}");
        Ok(())
    }
    fn capture_fixture(panel: Hwnd) -> Result<u32, String> {
        pump(Duration::from_millis(100));
        let mut host = unsafe { GetWindow(panel, 5) };
        while !host.is_null() {
            if String::from_utf16_lossy(&window_class(host)?) == "PluginHostEditor" {
                let gain = unsafe { GetWindow(host, 5) };
                if gain.is_null() {
                    break;
                }
                let button = unsafe { GetDlgItem(gain, 201) };
                if button.is_null() {
                    break;
                }
                let mut pid = 0;
                let thread = unsafe { GetWindowThreadProcessId(button, &mut pid) };
                if pid == std::process::id() || thread == 0 {
                    break;
                }
                // Target only the test Gain button, without moving the system cursor.
                unsafe { SendMessageW(button, 0x0201, 1, 0x00050005) };
                if capture(thread)? != button {
                    return Err("Fixture did not capture mouse".into());
                }
                return Ok(thread);
            }
            host = unsafe { GetWindow(host, 2) };
        }
        Err("Missing fixture button".into())
    }
    fn check_native(panel: Hwnd, pid: u32) -> Result<u32, String> {
        let slow = std::env::var_os("FL_PROBE_SLOW_GUI").is_some();
        let until = Instant::now() + Duration::from_secs(if slow { 15 } else { 4 });
        let mut unresponsive = false;
        while Instant::now() < until {
            pump(Duration::from_millis(100));
            unsafe {
                let mut host = GetWindow(panel, 5);
                while !host.is_null() {
                    let mut owner = 0;
                    let editor_thread = GetWindowThreadProcessId(host, &mut owner);
                    if owner == pid
                        && String::from_utf16_lossy(&window_class(host)?) == "PluginHostEditor"
                    {
                        let mut child = GetWindow(host, 5);
                        while !child.is_null() {
                            let mut rect = [0; 4];
                            let mut result = 0;
                            let thread = GetWindowThreadProcessId(child, &mut owner);
                            if thread != 0
                                && owner == pid
                                && IsWindowVisible(child) != 0
                                && GetClientRect(child, rect.as_mut_ptr()) != 0
                                && rect[2] > 1
                                && rect[3] > 1
                            {
                                if SendMessageTimeoutW(child, 0, 0, 0, 3, 750, &mut result) == 0 {
                                    unresponsive = true;
                                    child = GetWindow(child, 2);
                                    continue;
                                }
                                let mut bounds = [0; 4];
                                let mut container = [0; 4];
                                if GetWindowRect(child, bounds.as_mut_ptr()) == 0
                                    || GetClientRect(host, container.as_mut_ptr()) == 0
                                {
                                    return Err("Could not measure editor bounds".into());
                                }
                                println!(
                                    "visible_child={}x{} pid={pid} outer={}x{} container={}x{}",
                                    rect[2],
                                    rect[3],
                                    bounds[2] - bounds[0],
                                    bounds[3] - bounds[1],
                                    container[2],
                                    container[3]
                                );
                                return Ok(editor_thread);
                            }
                            child = GetWindow(child, 2);
                        }
                    }
                    host = GetWindow(host, 2);
                }
            }
        }
        Err(if unresponsive {
            "Editor unresponsive".into()
        } else {
            "No visible plugin child".into()
        })
    }

    // PROCESS_MEMORY_COUNTERS_EX from psapi.h.
    #[repr(C)]
    #[derive(Default)]
    struct Memory {
        size: u32,
        faults: u32,
        counters: [usize; 8],
        private_bytes: usize,
    }

    fn sample_resources(cycle: u32, pid: Option<u32>) -> Result<(), String> {
        let process = unsafe {
            match pid {
                Some(id) => OpenProcess(0x0400 | 0x0010, 0, id),
                None => GetCurrentProcess(),
            }
        };
        if process.is_null() {
            return Err("Cannot sample editor worker".into());
        }
        let mut handles = 0;
        let size = std::mem::size_of::<Memory>() as u32;
        let mut data = Memory {
            size,
            ..Default::default()
        };
        let (gdi, user, ok) = unsafe {
            let gdi = GetGuiResources(process, 0);
            let user = GetGuiResources(process, 1);
            let ok = GetProcessHandleCount(process, &mut handles) != 0
                && K32GetProcessMemoryInfo(process, &mut data, size) != 0;
            if pid.is_some() {
                CloseHandle(process);
            }
            (gdi, user, ok)
        };
        if !ok {
            return Err("Cannot measure editor resources".into());
        }
        println!(
            "sample={cycle} pid={} gdi={gdi} user={user} handles={handles} private={}",
            pid.unwrap_or(0),
            data.private_bytes
        );
        if pid.is_none() {
            let thread = unsafe { GetCurrentThreadId() };
            let windows = thread_windows(thread);
            let mut modules = Vec::new();
            for name in [
                "ole32",
                "oleacc",
                "uiautomationcore",
                "comctl32",
                "shell32",
                "textinputframework",
                "coremessaging",
                "msctf",
                "imm32",
            ] {
                let dll: Vec<_> = format!("{name}.dll\0").encode_utf16().collect();
                if !unsafe { GetModuleHandleW(dll.as_ptr()) }.is_null() {
                    modules.push(name);
                }
            }
            println!(
                "host_ui={cycle} windows={} modules={}",
                windows.len(),
                modules.join(",")
            );
        }
        Ok(())
    }

    // A changed control value alone does not demonstrate recovered DSP.
    fn check_recovered_audio(processor: &ComPtr<IAudioProcessor>, gain: f32) -> Result<(), String> {
        let component = processor.cast::<IComponent>().ok_or("Missing component")?;
        if unsafe { component.setActive(1) } != kResultOk
            || unsafe { processor.setProcessing(1) } != kResultOk
        {
            return Err("Cannot activate recovered processor".into());
        }
        let mut inputs = [[0.5f32; 128], [-0.25f32; 128]];
        let mut outputs = [[0f32; 128]; 2];
        let mut src = inputs.each_mut().map(|ch| ch.as_mut_ptr());
        let bus = |channels| AudioBusBuffers {
            numChannels: 2,
            silenceFlags: 0,
            __field0: AudioBusBuffers__type0 {
                channelBuffers32: channels,
            },
        };
        let mut input = bus(src.as_mut_ptr());
        let mut data: ProcessData = unsafe { std::mem::zeroed() };
        data.processMode = ProcessModes_::kRealtime as i32;
        data.symbolicSampleSize = SymbolicSampleSizes_::kSample32 as i32;
        data.numSamples = 128;
        data.numInputs = 1;
        data.numOutputs = 1;
        data.inputs = &mut input;
        let mut streak = 0;
        let until = Instant::now() + Duration::from_secs(3);
        while Instant::now() < until && streak < 8 {
            outputs.fill([f32::NAN; 128]);
            let mut dst = outputs.each_mut().map(|ch| ch.as_mut_ptr());
            let mut output = bus(dst.as_mut_ptr());
            data.outputs = &mut output;
            if unsafe { processor.process(&mut data) } != kResultOk {
                return Err("Recovered DSP refused audio".into());
            }
            if outputs[0] == [gain * 0.5; 128] && outputs[1] == [gain * -0.25; 128] {
                streak += 1;
            } else {
                streak = 0;
            }
            pump(Duration::from_millis(3));
        }
        unsafe {
            processor.setProcessing(0);
            component.setActive(0);
        }
        if streak != 8 {
            return Err(format!(
                "Missing recovered stereo gain {gain}, last sample {}",
                outputs[0][127]
            ));
        }
        println!("recovered_audio gain={gain} frames=1024");
        Ok(())
    }

    fn compact_cycles(
        controller: &ComPtr<IEditController>,
        processor: &ComPtr<IAudioProcessor>,
        setup: &mut ProcessSetup,
        view: &ComPtr<IPlugView>,
        parent: Hwnd,
        stress: Option<u32>,
    ) -> Result<(), String> {
        // The host window is offscreen. No global input or foreground activation is used.
        unsafe { ShowWindow(parent, 4) };
        let mut worker = None;
        for cycle in 0..stress.unwrap_or(2) {
            if unsafe { view.attached(parent, c"HWND".as_ptr()) } != kResultOk {
                return Err("Compact attach failed".into());
            }
            let panel = unsafe { GetWindow(parent, 5) };
            if panel.is_null() {
                return Err("No compact panel".into());
            }
            if std::env::var_os("FL_PROBE_RECOVERY").is_some() {
                if cycle == 0 {
                    let button = unsafe { GetDlgItem(panel, 107) };
                    let until = Instant::now() + Duration::from_secs(8);
                    while unsafe { IsWindowVisible(button) } == 0 && Instant::now() < until {
                        pump(Duration::from_millis(50));
                    }
                    pump(Duration::from_millis(300));
                    if button.is_null()
                        || unsafe { IsWindowVisible(button) } == 0
                        || !control_with_text(unsafe { GetWindow(panel, 5) }, "Recover")
                    {
                        return Err("Missing explicit recovery after editor crash".into());
                    }
                    unsafe {
                        SendMessageW(button, 0x00f5, 0, 0);
                    }
                }
                if unsafe { GetDlgItem(panel, 108) }.is_null() {
                    return Err("Recovery did not switch to parameters".into());
                }
            }
            let combo = unsafe { GetDlgItem(panel, 108) };
            if !combo.is_null() {
                let until = Instant::now() + Duration::from_secs(15);
                while unsafe { SendMessageW(combo, 0x0146, 0, 0) } < 1 && Instant::now() < until {
                    pump(Duration::from_millis(100));
                }
                let slider = unsafe { GetDlgItem(panel, 109) };
                let count = unsafe { SendMessageW(combo, 0x0146, 0, 0) };
                if count < 1 || slider.is_null() || unsafe { IsWindowVisible(slider) } == 0 {
                    return Err("Missing parameter controls".into());
                }
                wait_for_embedded_editor(panel, false, 0)?;
                unsafe {
                    let old = controller.getParamNormalized(0);
                    let target = if old < 0.5 { 750 } else { 250 };
                    SendMessageW(panel, 0x114, 4 | (target << 16), slider as isize);
                    let value = controller.getParamNormalized(0);
                    if (value - target as f64 / 1000.0).abs() > 0.001 {
                        return Err("Parameter edit missing".into());
                    }
                    if std::env::var_os("FL_PROBE_RECOVERY").is_some() {
                        check_recovered_audio(processor, value as f32)?;
                    }
                    ShowWindow(panel, 0);
                    ShowWindow(panel, 4);
                    pump(Duration::from_millis(250));
                    if IsWindowVisible(slider) == 0
                        || view.removed() != kResultOk
                        || IsWindow(panel) != 0
                    {
                        return Err("Parameter view lifecycle failed".into());
                    }
                    println!("parameter_cycle={cycle} count={count} value={value}");
                }
                if stress.is_some() {
                    pump(Duration::from_millis(150));
                    sample_resources(cycle, None)?;
                }
                continue;
            }
            let first = wait_for_embedded_editor(panel, true, 0)?;
            let native = std::env::var_os("FL_PROBE_NATIVE_GUI").is_some();
            let first_thread = if native {
                Some(check_native(panel, first)?)
            } else {
                None
            };
            let target = if cycle % 2 == 0 { panel } else { parent };
            let thread = if native {
                None
            } else {
                Some(capture_fixture(panel)?)
            };
            unsafe { ShowWindow(target, 0) };
            wait_for_embedded_editor(panel, false, 0)?;
            if let Some(thread) = thread {
                check_hidden_input(thread, first)?;
            }
            if let Some(thread) = first_thread {
                check_native_idle(thread, first, "hide")?;
            }
            unsafe { ShowWindow(target, 4) };
            let old = wait_for_embedded_editor(panel, true, 0)?;
            let removing = if native {
                let thread = check_native(panel, old)?;
                if stress.is_some() && (first != old || *worker.get_or_insert(old) != old) {
                    return Err("Worker changed during editor stress test".into());
                }
                thread
            } else {
                setup.sampleRate = if cycle % 2 == 0 { 44100.0 } else { 48000.0 };
                if unsafe { processor.setupProcessing(setup) } != kResultOk {
                    return Err("Reconfigure failed".into());
                }
                let new = wait_for_embedded_editor(panel, true, old)?;
                println!("worker_changed={old}->{new}");
                capture_fixture(panel)?
            };
            if unsafe { view.removed() } != kResultOk || unsafe { IsWindow(panel) } != 0 {
                return Err("Compact removal failed".into());
            }
            if native {
                check_native_idle(removing, old, "remove")?;
            } else {
                pump(Duration::from_millis(150));
                if !capture(removing)?.is_null() {
                    return Err("Removed worker editor still captures mouse".into());
                }
                println!("removed_capture_released=ok");
            }
            println!("compact_cycle={cycle} hide_show_remove=ok");
            if stress.is_some() {
                pump(Duration::from_millis(150));
                sample_resources(cycle, None)?;
                if worker.is_some() {
                    sample_resources(cycle, worker)?;
                }
            }
        }
        unsafe { ShowWindow(parent, 0) };
        Ok(())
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

    // Test a vendor view in a disposable engine, without changing the editor
    // policy in the installed shell. Only callable in the job-controlled probe.
    fn vendor_view() -> Result<(), String> {
        use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
        if std::env::var_os("FL_PROBE_WAIT_JOB").is_none()
            || std::env::var_os("FL_WRAPPER_PLUGIN").is_none()
            || std::env::var_os("FL_WRAPPER_WORKER").is_none()
        {
            return Err("Missing job or explicit plugin and worker".into());
        }
        let engine = fl_engine::WrapperEngine::new();
        let observer = engine.shutdown_observer();
        if engine.selected_class().is_none() || !engine.configure(48000, 128) {
            return Err("Expected a VST3 class and usable configuration".into());
        }
        let deadline = Instant::now() + Duration::from_secs(12);
        while engine.status() != "Running" && Instant::now() < deadline {
            pump(Duration::from_millis(10));
        }
        if engine.status() != "Running" {
            return Err(engine.status());
        }
        let pid = engine.worker_pid().ok_or("Worker not running")?;
        let raw = unsafe { OpenProcess(0x1000, 0, pid) };
        if raw.is_null() {
            return Err("Cannot observe worker".into());
        }
        let process = unsafe { OwnedHandle::from_raw_handle(raw) };
        let class: Vec<_> = "STATIC\0".encode_utf16().collect();
        let hwnd = unsafe {
            CreateWindowExW(
                0,
                class.as_ptr(),
                null(),
                0x00cf0000,
                -16000,
                -16000,
                960,
                540,
                null_mut(),
                null_mut(),
                GetModuleHandleW(null()),
                null_mut(),
            )
        };
        if hwnd.is_null() {
            return Err("Cannot create probe parent".into());
        }
        unsafe { ShowWindow(hwnd, 4) };
        let result = (|| {
            for cycle in 0..2 {
                if !engine.open_editor_in(vst_audio::ParentWindow::Win32 {
                    hwnd: hwnd as usize as u64,
                }) {
                    return Err("Open request rejected".to_string());
                }
                let thread = check_native(hwnd, pid)?;
                engine.close_editor();
                wait_for_embedded_editor(hwnd, false, 0)?;
                check_native_idle(thread, pid, "remove")?;
                if engine.worker_pid() != Some(pid) || engine.status() != "Running" {
                    return Err("Worker changed during test".into());
                }
                println!("vendor_cycle={cycle} ok");
            }
            Ok(())
        })();
        if result.is_err() {
            let mut code = 0;
            if unsafe { GetExitCodeProcess(process.as_raw_handle(), &mut code) } != 0 {
                println!("worker_status=0x{code:08X}");
            }
            println!(
                "engine_status={} editor_error={:?}",
                engine.status(),
                engine.editor_error()
            );
        }
        drop(engine);
        let until = Instant::now() + Duration::from_secs(8);
        while !observer.is_stopped() && Instant::now() < until {
            pump(Duration::from_millis(10));
        }
        unsafe { DestroyWindow(hwnd) };
        if !observer.is_stopped() {
            return Err("Vendor test shutdown timeout".into());
        }
        result
    }

    pub fn run() -> Result<(), String> {
        if std::env::var_os("FL_PROBE_DPI").is_some() {
            // Match a per-monitor-aware DAW instead of the default console process.
            if unsafe { SetThreadDpiAwarenessContext(-4) } == 0 {
                return Err("Cannot enable per-monitor DPI".into());
            }
        }
        let path = std::env::args_os()
            .nth(1)
            .ok_or("Pass the packaged VST3 binary path")?;
        if path == "--vendor-view" {
            return vendor_view();
        }
        let mut fixture = std::env::args_os().nth(2);
        let mut other_module = std::env::args_os().nth(3);
        let stress = if fixture.as_deref() == Some(std::ffi::OsStr::new("--stress-cycles")) {
            if std::env::var_os("FL_PROBE_COMPACT").is_none() {
                return Err("Stress mode requires compact editor".into());
            }
            fixture = None;
            Some(
                other_module
                    .take()
                    .and_then(|v| v.to_str()?.parse::<u32>().ok())
                    .filter(|n| (12..=1000).contains(n))
                    .ok_or("Expected 12..1000 cycles")?,
            )
        } else {
            None
        };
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
                -16000,
                -16000,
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
            if fixture.as_deref() == Some("--offline-state".as_ref()) {
                let failed = super::offline_probe::render(&component, &processor)?;
                let controller = component.cast::<IEditController>().ok_or("No controller")?;
                let view = unsafe {
                    ComPtr::<IPlugView>::from_raw(controller.createView(c"editor".as_ptr()))
                }
                .ok_or("No view after render")?;
                if unsafe { view.attached(parent, c"HWND".as_ptr()) } != kResultOk {
                    return Err("Cannot attach after render".into());
                }
                let panel = unsafe { GetWindow(parent, 5) };
                let label = unsafe { GetDlgItem(panel, 110) };
                if panel.is_null() || label.is_null() {
                    return Err("Missing footer".into());
                }
                let mut buf = [0; 128];
                unsafe { SendMessageW(panel, 0x0113, 1, 0) };
                let n = unsafe { GetWindowTextW(label, buf.as_mut_ptr(), buf.len() as i32) };
                let text = String::from_utf16_lossy(&buf[..n as usize]);
                if failed != text.starts_with("Export #") || (!failed && text != "(Rust)") {
                    return Err(format!("Wrong footer after export {text:?}"));
                }
                println!("footer={text}");
                if unsafe { view.removed() } != kResultOk {
                    return Err("Cannot remove view".into());
                }
                drop((view, controller, processor));
                if unsafe { component.terminate() } != kResultOk {
                    return Err("terminate failed".into());
                }
                continue;
            }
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
            if std::env::var_os("FL_PROBE_COMPACT").is_some() {
                if unsafe { view.getSize(&mut rect) } != kResultOk
                    || !matches!((rect.right, rect.bottom), (360, 44) | (460, 122))
                {
                    return Err("Unexpected compact editor size".into());
                }
                compact_cycles(&controller, &processor, &mut setup, &view, parent, stress)?;
                drop(view);
                unsafe { controller.setComponentHandler(null_mut()) };
                drop(controller);
                drop(processor);
                if unsafe { component.terminate() } != kResultOk {
                    return Err("terminate failed".into());
                }
                continue;
            }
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
    // gui_batch assigns this process to its kill-on-close job before loading any DLL.
    if std::env::var_os("FL_PROBE_WAIT_JOB").is_some() {
        let mut command = String::new();
        if std::io::stdin().read_line(&mut command).is_err() || command.trim() != "run" {
            std::process::exit(2);
        }
    }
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
