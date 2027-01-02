use super::*;
use std::sync::atomic::{AtomicU64, Ordering};

#[test]
fn transport_preserves_only_valid_supplied_fields() {
    assert!(transport_from_context(None).is_none());
    // SAFETY: ProcessContext contains only numeric fields and a plain chord structure.
    let mut context: ProcessContext = unsafe { std::mem::zeroed() };
    context.state = 512 | 1024 | 4096 | 8192 | 4;
    context.projectTimeMusic = 3.5;
    context.tempo = f64::NAN;
    context.cycleStartMusic = 2.0;
    context.cycleEndMusic = 1.0;
    context.timeSigNumerator = 3;
    context.timeSigDenominator = 4;
    let result = transport_from_context(Some(&context)).unwrap();
    assert_eq!(result.validity, 512 | 8192);
    assert_eq!(result.ppq_position, 3.5);
    assert_eq!(result.tempo, 120.0);
    assert!(result.cycling);
    assert!(result.present);
}

struct TestBackend(AtomicU64, AtomicU64);
impl Backend for TestBackend {
    const NAME: &'static str = "Test";
    const IDS: [[u32; 4]; 2] = [[0; 4]; 2];
    const PARAMS: usize = 1;
    const MIDI_MAPPING: bool = true;
    fn new(_: bool) -> Self {
        Self(AtomicU64::new(1.0f64.to_bits()), AtomicU64::new(1.0f64.to_bits()))
    }
    fn configure(&self, _: u32, _: u32) -> bool {
        true
    }
    fn configure_offline(&self, rate: u32, frames: u32) -> bool {
        self.0.store(frames as u64, Ordering::Relaxed);
        rate == 44100
    }
    fn start_processing(&self) {
        self.0.fetch_add(1, Ordering::Relaxed);
    }
    fn export_warning(&self) -> Option<String> {
        (self.0.load(Ordering::Relaxed) == 1).then(|| "Export #1 timeout".into())
    }
    fn process(&self, _: &[&[f32]], _: &mut [&mut [f32]], _: &[AudioEvent], _: Option<Transport>) {}
    fn set_param(&self, _: u32, value: f64) {
        self.0.store(value.to_bits(), Ordering::Relaxed);
    }
    fn set_controller_param(&self, _: u32, value: f64) {
        self.1.store(value.to_bits(), Ordering::Relaxed);
    }
    fn state(&self) -> Vec<u8> {
        Vec::new()
    }
    fn restore(&self, _: &[u8]) -> bool {
        true
    }
    fn latency(&self) -> u32 {
        0
    }
    fn tail_samples(&self) -> u32 {
        self.0.load(Ordering::Relaxed) as u32
    }
}

#[test]
fn host_tail_query_preserves_finite_and_infinite_values() {
    let shell = Shell::<TestBackend>::new(false);
    for tail in [0, 4410, u32::MAX] {
        shell.backend.0.store(u64::from(tail), Ordering::Relaxed);
        assert_eq!(unsafe { shell.getTailSamples() }, tail);
    }
}

struct Queue {
    id: u32,
    points: Vec<(i32, f64)>,
}
impl Class for Queue {
    type Interfaces = (IParamValueQueue,);
}
impl IParamValueQueueTrait for Queue {
    unsafe fn getParameterId(&self) -> u32 {
        self.id
    }
    unsafe fn getPointCount(&self) -> i32 {
        self.points.len() as i32
    }
    unsafe fn getPoint(&self, index: i32, offset: *mut i32, value: *mut f64) -> tresult {
        let Some(&(o, v)) = self.points.get(index as usize) else {
            return kInvalidArgument;
        };
        if offset.is_null() || value.is_null() {
            return kInvalidArgument;
        }
        unsafe {
            *offset = o;
            *value = v;
        }
        kResultOk
    }
    unsafe fn addPoint(&self, _: i32, _: f64, _: *mut i32) -> tresult {
        kNotImplemented
    }
}
struct Changes(ComPtr<IParamValueQueue>);
impl Class for Changes {
    type Interfaces = (IParameterChanges,);
}
impl IParameterChangesTrait for Changes {
    unsafe fn getParameterCount(&self) -> i32 {
        1
    }
    unsafe fn getParameterData(&self, index: i32) -> *mut IParamValueQueue {
        if index == 0 {
            self.0.as_ptr()
        } else {
            std::ptr::null_mut()
        }
    }
    unsafe fn addParameterData(&self, _: *const u32, _: *mut i32) -> *mut IParamValueQueue {
        std::ptr::null_mut()
    }
}

#[test]
fn controller_updates_do_not_replace_processor_edits() {
    let shell = Shell::<TestBackend>::new(false);
    assert_eq!(unsafe { shell.setParamNormalized(0, 0.25) }, kResultOk);
    assert_eq!(f64::from_bits(shell.backend.1.load(Ordering::Relaxed)), 0.25);
    assert_eq!(f64::from_bits(shell.backend.0.load(Ordering::Relaxed)), 1.0);
    shell.backend.set_param(0, 0.75);
    assert_eq!(f64::from_bits(shell.backend.0.load(Ordering::Relaxed)), 0.75);
    assert_eq!(f64::from_bits(shell.backend.1.load(Ordering::Relaxed)), 0.25);
    assert_eq!(unsafe { shell.setParamNormalized(0, f64::NAN) }, kInvalidArgument);
}

#[test]
fn zero_sample_flush_applies_last_valid_parameter_without_audio_buffers() {
    let shell = Shell::<TestBackend>::new(true);
    let queue = ComWrapper::new(Queue {
        id: 0,
        points: vec![(0, 0.2), (0, 0.7), (0, f64::NAN)],
    })
    .to_com_ptr::<IParamValueQueue>()
    .unwrap();
    let changes = ComWrapper::new(Changes(queue))
        .to_com_ptr::<IParameterChanges>()
        .unwrap();
    let mut data: ProcessData = unsafe { std::mem::zeroed() };
    data.symbolicSampleSize = SymbolicSampleSizes_::kSample32 as i32;
    data.inputParameterChanges = changes.as_ptr();
    assert_eq!(unsafe { shell.process(&mut data) }, kResultOk);
    assert_eq!(f64::from_bits(shell.backend.0.load(Ordering::Relaxed)), 0.7);
}

#[test]
fn midi_mapping_preserves_channel_controller_and_pitch_bend() {
    let shell = Shell::<TestBackend>::new(true);
    assert_eq!(unsafe { shell.getParameterCount() }, 2081);
    for channel in 0..16i16 {
        for controller in 0..130i16 {
            let mut id = 0;
            assert_eq!(
                unsafe { shell.getMidiControllerAssignment(0, channel, controller, &mut id) },
                kResultOk
            );
            assert_eq!(Some(id), midi_param(channel, controller));
            let mut info: ParameterInfo = unsafe { std::mem::zeroed() };
            let index = 1 + i32::from(channel) * 130 + i32::from(controller);
            assert_eq!(
                unsafe { shell.getParameterInfo(index, &mut info) },
                kResultOk
            );
            assert_eq!(info.id, id);
        }
    }
    assert_eq!(
        midi_from_param(midi_param(3, 7).unwrap(), 1.0, 5),
        Some(AudioEvent::midi(5, 0, [0xb3, 7, 127]))
    );
    assert_eq!(
        midi_from_param(midi_param(15, 128).unwrap(), 0.0, 2),
        Some(AudioEvent::midi(2, 0, [0xdf, 0, 0]))
    );
    assert_eq!(
        midi_from_param(midi_param(0, 129).unwrap(), 8192.0 / 16383.0, 0),
        Some(AudioEvent::midi(0, 0, [0xe0, 0, 64]))
    );
    assert!(midi_from_param(MIDI_PARAM_BASE, f64::NAN, 0).is_none());
    assert!(midi_param(16, 0).is_none());
    assert!(midi_param(0, 130).is_none());
    let mut id = 0;
    assert_eq!(
        unsafe { shell.getMidiControllerAssignment(1, 0, 0, &mut id) },
        kResultFalse
    );
}

#[test]
fn offline_setup_is_routed_separately_and_limits_still_apply() {
    let shell = Shell::<TestBackend>::new(true);
    let mut setup = ProcessSetup {
        processMode: ProcessModes_::kOffline as i32,
        symbolicSampleSize: SymbolicSampleSizes_::kSample32 as i32,
        maxSamplesPerBlock: 4096,
        sampleRate: 44100.0,
    };
    assert_eq!(unsafe { shell.setupProcessing(&mut setup) }, kResultOk);
    assert_eq!(shell.backend.0.load(Ordering::Relaxed), 4096);
    assert_eq!(unsafe { shell.setProcessing(0) }, kResultOk);
    assert_eq!(shell.backend.0.load(Ordering::Relaxed), 4096);
    assert_eq!(unsafe { shell.setProcessing(1) }, kResultOk);
    assert_eq!(shell.backend.0.load(Ordering::Relaxed), 4097);
    setup.maxSamplesPerBlock = MAX_FRAMES as i32 + 1;
    assert_eq!(
        unsafe { shell.setupProcessing(&mut setup) },
        kInvalidArgument
    );
    setup.maxSamplesPerBlock = 128;
    setup.processMode = ProcessModes_::kRealtime as i32;
    assert_eq!(unsafe { shell.setupProcessing(&mut setup) }, kResultOk);
    assert_eq!(shell.backend.0.load(Ordering::Relaxed), 4097);
}

#[cfg(windows)]
#[test]
fn window_lifecycle_regression() {
    use std::ptr::{null, null_mut};
    type Hwnd = *mut c_void;
    #[repr(C)]
    struct Point(i32, i32);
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
            param: Hwnd,
        ) -> Hwnd;
        fn DestroyWindow(hwnd: Hwnd) -> i32;
        fn ShowWindow(hwnd: Hwnd, cmd: i32) -> i32;
        fn ChildWindowFromPointEx(hwnd: Hwnd, point: Point, flags: u32) -> Hwnd;
        fn GetDlgItem(hwnd: Hwnd, id: i32) -> Hwnd;
        fn GetWindowTextW(hwnd: Hwnd, data: *mut u16, count: i32) -> i32;
        fn GetCapture() -> Hwnd;
        fn SetCapture(hwnd: Hwnd) -> Hwnd;
        fn GetFocus() -> Hwnd;
        fn SetFocus(hwnd: Hwnd) -> Hwnd;
        fn MoveWindow(hwnd: Hwnd, x: i32, y: i32, w: i32, h: i32, repaint: i32) -> i32;
        fn IsWindow(hwnd: Hwnd) -> i32;
        fn SendMessageW(hwnd: Hwnd, msg: u32, w: usize, l: isize) -> isize;
    }
    struct Host(Hwnd);
    impl Drop for Host {
        fn drop(&mut self) {
            unsafe {
                DestroyWindow(self.0);
            }
        }
    }
    unsafe {
        // Off-screen popup, no global input or foreground-window queries.
        let class: Vec<_> = "STATIC".encode_utf16().chain(Some(0)).collect();
        let host = Host(CreateWindowExW(
            0x80,
            class.as_ptr(),
            null(),
            0x80000000,
            -16000,
            -16000,
            540,
            260,
            null_mut(),
            null_mut(),
            null_mut(),
            null_mut(),
        ));
        let parent = host.0;
        assert!(!parent.is_null());
        ShowWindow(parent, 4);
        let button: Vec<_> = "BUTTON".encode_utf16().chain(Some(0)).collect();
        let sibling = CreateWindowExW(
            0,
            button.as_ptr(),
            null(),
            0x50000000,
            530,
            10,
            10,
            30,
            parent,
            null_mut(),
            null_mut(),
            null_mut(),
        );
        assert!(!sibling.is_null());
        let hit = |window| ChildWindowFromPointEx(window, Point(75, 50), 7);
        let backend = Arc::new(TestBackend::new(false));
        for (raw, id) in [
            (editor::create_gain(backend.clone(), None), 201),
            (editor::create(backend.clone(), None), 100),
        ] {
            let view = ComPtr::from_raw(raw).unwrap();
            let platform = c"HWND".as_ptr();
            assert_eq!(view.attached(null_mut(), platform), kResultFalse);
            assert_eq!(hit(parent), parent);
            for _ in 0..2 {
                assert_eq!(view.attached(parent, platform), kResultOk);
                let panel = hit(parent);
                assert!(!panel.is_null() && panel != parent);
                let control = GetDlgItem(panel, id);
                assert!(!control.is_null());
                assert_eq!(hit(panel), control);
                if id == 201 {
                    backend.0.store(0, Ordering::Relaxed);
                    SendMessageW(hit(panel), 0x00f5, 0, 0); // BM_CLICK
                    assert!(f64::from_bits(backend.0.load(Ordering::Relaxed)) > 0.0);
                } else {
                    let label = GetDlgItem(panel, 110);
                    assert!(!label.is_null());
                    for (state, expected) in [(1, "Export #1 timeout"), (0, "")] {
                        backend.0.store(state, Ordering::Relaxed);
                        SendMessageW(panel, 0x0113, 1, 0);
                        let mut buf = [0; 128];
                        let n = GetWindowTextW(label, buf.as_mut_ptr(), buf.len() as i32);
                        assert_eq!(String::from_utf16_lossy(&buf[..n as usize]), expected);
                    }
                }
                SetFocus(control);
                SetCapture(control);
                assert_eq!(GetFocus(), control);
                assert_eq!(GetCapture(), control);
                ShowWindow(panel, 0);
                assert_eq!(hit(parent), parent);
                assert!(
                    GetCapture().is_null(),
                    "hidden control still captures mouse"
                );
                assert_eq!(GetFocus(), parent, "focus did not return to host");
                ShowWindow(panel, 4);
                assert_ne!(MoveWindow(parent, -16000, -16000, 560, 280, 0), 0);
                assert_eq!(hit(parent), panel);
                assert_eq!(hit(panel), control);
                assert_eq!(ChildWindowFromPointEx(parent, Point(535, 15), 7), sibling);
                SetFocus(sibling);
                SetCapture(sibling);
                ShowWindow(panel, 0);
                assert_eq!(GetCapture(), sibling);
                assert_eq!(GetFocus(), sibling);
                ShowWindow(panel, 4);
                SetFocus(control);
                SetCapture(control);
                assert_eq!(view.removed(), kResultOk);
                assert_eq!(view.removed(), kResultOk);
                assert_eq!(IsWindow(panel), 0);
                assert_eq!(hit(parent), parent);
                assert!(GetCapture().is_null());
                assert_eq!(GetFocus(), parent);
            }
            assert_eq!(view.attached(parent, platform), kResultOk);
            let panel = hit(parent);
            assert!(!panel.is_null() && panel != parent);
            SendMessageW(panel, 0x0010, 0, 0); // WM_CLOSE before removed
            assert_eq!(IsWindow(panel), 0);
            assert_eq!(hit(parent), parent);
            assert_eq!(
                view.attached(parent, platform),
                kResultOk,
                "reopen after WM_CLOSE"
            );
            assert_eq!(hit(hit(parent)), GetDlgItem(hit(parent), id));
            assert_eq!(view.removed(), kResultOk);
            assert_eq!(view.attached(panel, platform), kResultFalse);
            assert_eq!(view.removed(), kResultOk);
            assert_eq!(hit(parent), parent);
            assert_eq!(view.attached(parent, platform), kResultOk);
            drop(view);
            assert_eq!(hit(parent), parent);
        }
    }
}
