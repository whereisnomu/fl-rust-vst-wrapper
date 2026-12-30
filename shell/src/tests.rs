use super::*;
use std::sync::atomic::{AtomicU64, Ordering};

struct TestBackend(AtomicU64);
impl Backend for TestBackend {
    const NAME: &'static str = "Test";
    const IDS: [[u32; 4]; 2] = [[0; 4]; 2];
    const PARAMS: usize = 1;
    const MIDI_MAPPING: bool = true;
    fn new(_: bool) -> Self {
        Self(AtomicU64::new(1.0f64.to_bits()))
    }
    fn configure(&self, _: u32, _: u32) -> bool {
        true
    }
    fn configure_offline(&self, rate: u32, frames: u32) -> bool {
        self.0.store(frames as u64, Ordering::Relaxed);
        rate == 44100
    }
    fn process(&self, _: &[&[f32]], _: &mut [&mut [f32]], _: &[AudioEvent], _: Option<Transport>) {}
    fn set_param(&self, _: u32, value: f64) {
        self.0.store(value.to_bits(), Ordering::Relaxed);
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
    setup.maxSamplesPerBlock = MAX_FRAMES as i32 + 1;
    assert_eq!(
        unsafe { shell.setupProcessing(&mut setup) },
        kInvalidArgument
    );
    setup.maxSamplesPerBlock = 128;
    setup.processMode = ProcessModes_::kRealtime as i32;
    assert_eq!(unsafe { shell.setupProcessing(&mut setup) }, kResultOk);
    assert_eq!(shell.backend.0.load(Ordering::Relaxed), 4096);
}
