//! Minimal stereo VST3 component and controller shared by the wrapper and fixture.
#![allow(non_snake_case)]
use std::{
    cell::{RefCell, UnsafeCell},
    ffi::{c_char, c_void},
    marker::PhantomData,
    sync::Arc,
};
#[cfg(windows)]
mod editor;
mod lifecycle;
#[cfg(windows)]
mod notify;
#[cfg(windows)]
mod window_class;
use vst_audio::{AudioEvent, EventData, MAX_EVENTS, Transport};
use vst3::{Class, ComPtr, ComRef, ComWrapper, Steinberg::Vst::*, Steinberg::*, uid};

pub const MAX_FRAMES: usize = 8192;
#[cfg(test)]
mod tests;
pub trait Backend: Send + Sync + 'static {
    const NAME: &'static str;
    const IDS: [[u32; 4]; 2];
    /// A single exported audio class, when set. `true` selects the instrument.
    const SINGLE_CLASS: Option<bool> = None;
    const PARAMS: usize;
    const EDITOR: bool = false;
    const ANALYZER: bool = false;
    /// Native gain controls for the test plugin.
    const GAIN_EDITOR: bool = false;
    fn before_gain_editor(&self) {}
    /// Expose MIDI 1 controller assignments through VST3's parameter mapping.
    const MIDI_MAPPING: bool = false;
    fn new(instrument: bool) -> Self;
    fn configure(&self, rate: u32, max_frames: u32) -> bool;
    fn start_processing(&self) {}
    fn export_warning(&self) -> Option<String> {
        None
    }
    fn configure_offline(&self, rate: u32, frames: u32) -> bool {
        self.configure(rate, frames)
    }
    fn process_offline(
        &self,
        input: &[&[f32]],
        output: &mut [&mut [f32]],
        events: &[AudioEvent],
        transport: Option<Transport>,
    ) -> bool {
        self.process(input, output, events, transport);
        true
    }
    fn process(
        &self,
        input: &[&[f32]],
        output: &mut [&mut [f32]],
        events: &[AudioEvent],
        transport: Option<Transport>,
    );
    fn set_param(&self, id: u32, value: f64);
    fn set_controller_param(&self, id: u32, value: f64) {
        self.set_param(id, value);
    }
    fn accepts_controller_param(&self, _id: u32, _value: f64) -> bool {
        true
    }
    fn get_param(&self, _id: u32) -> f64 {
        1.0
    }
    fn state(&self) -> Vec<u8>;
    fn restore(&self, bytes: &[u8]) -> bool;
    fn latency(&self) -> u32;
    /// VST3 tail length in samples, including the format's infinite-tail value.
    fn tail_samples(&self) -> u32 {
        0
    }
    fn select_plugin(&self, _path: &str) {}
    fn open_editor(&self) {}
    fn retry_load(&self) -> bool {
        false
    }
    fn editor_worker(&self) -> Option<u32> {
        None
    }
    fn embed(&self, _hwnd: u64) -> bool {
        false
    }
    fn close_editor(&self) {}
    fn status(&self) -> String {
        String::new()
    }
    fn editor_error(&self) -> Option<String> {
        None
    }
    fn parameter_error(&self) -> Option<String> {
        None
    }
    fn analysis_enabled(&self) -> bool {
        false
    }
    fn set_analysis_enabled(&self, _enabled: bool) {}
    fn analysis_status(&self) -> String {
        String::new()
    }
    fn plugin_path(&self) -> String {
        String::new()
    }
    fn scan_classes(&self) {}
    fn scan_catalog(&self) {}
    fn catalog_revision(&self) -> u64 {
        0
    }
    fn catalog(&self) -> Vec<String> {
        Vec::new()
    }
    fn classes(&self) -> Vec<([u8; 16], String)> {
        Vec::new()
    }
    fn select_class(&self, _id: Option<[u8; 16]>) {}
    fn selected_class(&self) -> Option<[u8; 16]> {
        None
    }
    fn parameter_editor(&self) -> bool {
        false
    }
    fn parameter_names(&self) -> Vec<String> {
        Vec::new()
    }
    fn take_edits(&self) -> Vec<(u32, vst_audio::EditPhase, f64)> {
        Vec::new()
    }
}
fn wide(s: &str, out: &mut [u16]) {
    out.fill(0);
    let len = out.len().saturating_sub(1);
    for (a, b) in out.iter_mut().take(len).zip(s.encode_utf16()) {
        *a = b;
    }
}
fn narrow(s: &str, out: &mut [c_char]) {
    out.fill(0);
    let len = out.len().saturating_sub(1);
    for (a, b) in out.iter_mut().take(len).zip(s.bytes()) {
        *a = b as c_char;
    }
}
// VST3 delivers CC, channel pressure and pitch bend as parameter changes.
// Keep their IDs separate from the backend's automatable parameter slots.
const MIDI_PARAM_BASE: u32 = 0x10000;
const MIDI_CONTROLLERS: u32 = 130;
const MIDI_PARAMS: u32 = 16 * MIDI_CONTROLLERS;
fn midi_param(channel: i16, controller: i16) -> Option<u32> {
    if !(0..16).contains(&channel) || !(0..MIDI_CONTROLLERS as i16).contains(&controller) {
        return None;
    }
    Some(MIDI_PARAM_BASE + channel as u32 * MIDI_CONTROLLERS + controller as u32)
}
fn midi_from_param(id: u32, value: f64, offset: u32) -> Option<AudioEvent> {
    let index = id.checked_sub(MIDI_PARAM_BASE)?;
    if index >= MIDI_PARAMS || !value.is_finite() {
        return None;
    }
    let channel = (index / MIDI_CONTROLLERS) as u8;
    let controller = (index % MIDI_CONTROLLERS) as u8;
    let value = value.clamp(0.0, 1.0);
    let seven = (value * 127.0).round() as u8;
    let bytes = match controller {
        0..=127 => [0xb0 | channel, controller, seven],
        128 => [0xd0 | channel, seven, 0],
        129 => {
            let bend = (value * 16383.0).round() as u16;
            [0xe0 | channel, (bend & 127) as u8, (bend >> 7) as u8]
        }
        _ => return None,
    };
    Some(AudioEvent::midi(offset, 0, bytes))
}
#[cfg(all(feature = "latency-trace", windows))]
struct HostNote {
    frame: u64,
    offset: i32,
    bus: i32,
    kind: u16,
    flags: u16,
    ppq: f64,
    channel: i16,
    pitch: i16,
    velocity: f32,
    tuning: f32,
    length: i32,
    id: i32,
}

struct Scratch {
    input: [Vec<f32>; 2],
    output: [Vec<f32>; 2],
    events: Vec<AudioEvent>,
    max_frames: usize,
    #[cfg(feature = "latency-trace")]
    trace_frames: u64,
    #[cfg(feature = "latency-trace")]
    trace_parameters: Vec<(u64, u32, f64)>,
    #[cfg(feature = "latency-trace")]
    trace_dropped: u64,
    #[cfg(all(feature = "latency-trace", windows))]
    trace_notes: Vec<HostNote>,
    #[cfg(all(feature = "latency-trace", windows))]
    trace_notes_dropped: u64,
}
impl Scratch {
    fn new() -> Self {
        Self {
            input: std::array::from_fn(|_| vec![0.0; MAX_FRAMES]),
            output: std::array::from_fn(|_| vec![0.0; MAX_FRAMES]),
            events: Vec::with_capacity(MAX_EVENTS),
            max_frames: MAX_FRAMES,
            #[cfg(feature = "latency-trace")]
            trace_frames: 0,
            #[cfg(feature = "latency-trace")]
            trace_parameters: Vec::with_capacity(16384),
            #[cfg(feature = "latency-trace")]
            trace_dropped: 0,
            #[cfg(all(feature = "latency-trace", windows))]
            trace_notes: Vec::with_capacity(MAX_EVENTS),
            #[cfg(all(feature = "latency-trace", windows))]
            trace_notes_dropped: 0,
        }
    }

    #[cfg(all(feature = "latency-trace", windows))]
    fn trace_note(&mut self, event: &Event) {
        let (channel, pitch, velocity, tuning, length, id) = match i32::from(event.r#type) {
            Event_::EventTypes_::kNoteOnEvent => {
                // SAFETY: the event tag determines the initialized union member.
                let note = unsafe { event.__field0.noteOn };
                (note.channel, note.pitch, note.velocity, note.tuning, note.length, note.noteId)
            }
            Event_::EventTypes_::kNoteOffEvent => {
                // SAFETY: the event tag determines the initialized union member.
                let note = unsafe { event.__field0.noteOff };
                (note.channel, note.pitch, note.velocity, note.tuning, 0, note.noteId)
            }
            _ => return,
        };
        if self.trace_notes.len() == self.trace_notes.capacity() {
            self.trace_notes_dropped += 1;
            return;
        }
        self.trace_notes.push(HostNote {
            frame: self.trace_frames.saturating_add(event.sampleOffset as u64),
            offset: event.sampleOffset,
            bus: event.busIndex,
            kind: event.r#type,
            flags: event.flags,
            ppq: event.ppqPosition,
            channel,
            pitch,
            velocity,
            tuning,
            length,
            id,
        });
    }
}
pub struct Shell<B: Backend> {
    backend: Arc<B>,
    instrument: bool,
    scratch: UnsafeCell<Scratch>,
    handler: RefCell<Option<ComPtr<IComponentHandler>>>,
    #[cfg(windows)]
    notifier: RefCell<Option<notify::Notifier<B>>>,
    // Fields are dropped in declaration order. This trace outlives the backend.
    #[cfg(windows)]
    lifecycle: Option<lifecycle::LifecycleTrace>,
}
// VST3 serializes process calls for each component. Only process accesses scratch;
// setup updates its bound while processing is stopped by the host.
impl<B: Backend> Class for Shell<B> {
    type Interfaces = (IComponent, IAudioProcessor, IEditController, IMidiMapping);
}
impl<B: Backend> Shell<B> {
    fn parameter_count() -> i32 {
        (B::PARAMS as u32 + if B::MIDI_MAPPING { MIDI_PARAMS } else { 0 }) as i32
    }
    fn mapped_parameter(id: u32) -> bool {
        B::MIDI_MAPPING && (MIDI_PARAM_BASE..MIDI_PARAM_BASE + MIDI_PARAMS).contains(&id)
    }
    fn new(instrument: bool) -> Self {
        #[cfg(windows)]
        let lifecycle = lifecycle::LifecycleTrace::new(B::NAME);
        #[cfg(windows)]
        if let Some(trace) = &lifecycle {
            trace.event("new_enter");
        }
        let shell = Self {
            backend: Arc::new(B::new(instrument)),
            instrument,
            scratch: UnsafeCell::new(Scratch::new()),
            handler: RefCell::new(None),
            #[cfg(windows)]
            notifier: RefCell::new(None),
            #[cfg(windows)]
            lifecycle,
        };
        shell.trace_lifecycle("new_ready");
        shell
    }
    fn trace_lifecycle(&self, phase: &str) {
        #[cfg(windows)]
        if let Some(trace) = &self.lifecycle {
            trace.event(phase);
        }
        #[cfg(not(windows))]
        let _ = phase;
    }
    unsafe fn read_state(&self, stream: *mut IBStream) -> tresult {
        let Some(stream) = (unsafe { ComRef::from_raw(stream) }) else {
            return kInvalidArgument;
        };
        let mut bytes = Vec::new();
        let mut chunk = [0u8; 8192];
        loop {
            let mut n = 0;
            let result =
                unsafe { stream.read(chunk.as_mut_ptr().cast(), chunk.len() as i32, &mut n) };
            if n < 0 || n as usize > chunk.len() || bytes.len() + n as usize > 65 * 1024 * 1024 {
                return kInvalidArgument;
            }
            bytes.extend_from_slice(&chunk[..n as usize]);
            if n == 0 || result != kResultOk {
                break;
            }
        }
        if self.backend.restore(&bytes) {
            kResultOk
        } else {
            kResultFalse
        }
    }
    unsafe fn write_state(&self, stream: *mut IBStream) -> tresult {
        let Some(stream) = (unsafe { ComRef::from_raw(stream) }) else {
            return kInvalidArgument;
        };
        let bytes = self.backend.state();
        let mut n = 0;
        let result =
            unsafe { stream.write(bytes.as_ptr() as *mut c_void, bytes.len() as i32, &mut n) };
        if result == kResultOk && n as usize == bytes.len() {
            kResultOk
        } else {
            kResultFalse
        }
    }
}
impl<B: Backend> Drop for Shell<B> {
    fn drop(&mut self) {
        #[cfg(all(feature = "latency-trace", windows))]
        if self.lifecycle.is_some() {
            // Only diagnostic builds record bounded, preallocated data in process;
            // all formatting and file writes happen after processing has stopped.
            let scratch = unsafe { &*self.scratch.get() };
            for &(frame, id, value) in &scratch.trace_parameters {
                self.trace_lifecycle(&format!("process_parameter frame={frame} id={id} value={value:.17}"));
            }
            self.trace_lifecycle(&format!("process_parameter_dropped count={}", scratch.trace_dropped));
            for note in &scratch.trace_notes {
                self.trace_lifecycle(&format!(
                    "process_note frame={} offset={} bus={} type={} flags={} ppq={:.17} channel={} pitch={} velocity={:.9} tuning={:.9} length={} id={}",
                    note.frame, note.offset, note.bus, note.kind, note.flags, note.ppq,
                    note.channel, note.pitch, note.velocity, note.tuning, note.length, note.id
                ));
            }
            self.trace_lifecycle(&format!("process_note_dropped count={}", scratch.trace_notes_dropped));
        }
        self.trace_lifecycle("drop_enter");
    }
}
impl<B: Backend> IPluginBaseTrait for Shell<B> {
    unsafe fn initialize(&self, _: *mut FUnknown) -> tresult {
        self.trace_lifecycle("initialize_enter");
        #[cfg(windows)]
        if B::EDITOR {
            *self.notifier.borrow_mut() = notify::Notifier::new(self.backend.clone());
        }
        self.trace_lifecycle("initialize_return");
        kResultOk
    }
    unsafe fn terminate(&self) -> tresult {
        self.trace_lifecycle("terminate_enter");
        #[cfg(windows)]
        self.notifier.borrow_mut().take();
        self.handler.borrow_mut().take();
        self.trace_lifecycle("terminate_return");
        kResultOk
    }
}
impl<B: Backend> IComponentTrait for Shell<B> {
    unsafe fn getControllerClassId(&self, _: *mut TUID) -> tresult {
        kResultFalse
    }
    unsafe fn setIoMode(&self, _: i32) -> tresult {
        kResultOk
    }
    unsafe fn getBusCount(&self, media: i32, direction: i32) -> i32 {
        if media == MediaTypes_::kAudio as i32 {
            if direction == BusDirections_::kOutput as i32 {
                1
            } else if direction == BusDirections_::kInput as i32 && !self.instrument {
                1
            } else {
                0
            }
        } else if media == MediaTypes_::kEvent as i32 && direction == BusDirections_::kInput as i32
        {
            1
        } else {
            0
        }
    }
    unsafe fn getBusInfo(
        &self,
        media: i32,
        direction: i32,
        index: i32,
        info: *mut BusInfo,
    ) -> tresult {
        if index != 0 || info.is_null() || unsafe { self.getBusCount(media, direction) } == 0 {
            return kInvalidArgument;
        }
        let info = unsafe { &mut *info };
        info.mediaType = media;
        info.direction = direction;
        info.channelCount = if media == MediaTypes_::kAudio as i32 {
            2
        } else {
            16
        };
        info.busType = BusTypes_::kMain as i32;
        info.flags = BusInfo_::BusFlags_::kDefaultActive as u32;
        wide(
            if media == MediaTypes_::kEvent as i32 {
                "MIDI"
            } else if direction == 0 {
                "Stereo In"
            } else {
                "Stereo Out"
            },
            &mut info.name,
        );
        kResultOk
    }
    unsafe fn getRoutingInfo(&self, _: *mut RoutingInfo, _: *mut RoutingInfo) -> tresult {
        kNotImplemented
    }
    unsafe fn activateBus(&self, media: i32, direction: i32, index: i32, _: TBool) -> tresult {
        if index == 0 && unsafe { self.getBusCount(media, direction) } > 0 {
            kResultOk
        } else {
            kInvalidArgument
        }
    }
    unsafe fn setActive(&self, _: TBool) -> tresult {
        kResultOk
    }
    unsafe fn setState(&self, s: *mut IBStream) -> tresult {
        unsafe { self.read_state(s) }
    }
    unsafe fn getState(&self, s: *mut IBStream) -> tresult {
        unsafe { self.write_state(s) }
    }
}
fn transport_from_context(c: Option<&ProcessContext>) -> Option<Transport> {
    let c = c?;
    let flag = |bit: u32| c.state & bit != 0;
    let mut t = Transport::default();
    t.validity = 0;
    t.sample_position = c.projectTimeSamples;
    t.continuous_position = if flag(131072) {
        t.validity |= 131072;
        c.continousTimeSamples
    } else {
        c.projectTimeSamples
    };
    t.playing = flag(2);
    t.recording = flag(8);
    t.cycling = flag(4);
    if flag(512) && c.projectTimeMusic.is_finite() {
        t.validity |= 512;
        t.ppq_position = c.projectTimeMusic;
    }
    if flag(1024) && c.tempo.is_finite() && c.tempo > 0.0 && c.tempo <= 1_000_000.0 {
        t.validity |= 1024;
        t.tempo = c.tempo;
    }
    if flag(2048) && c.barPositionMusic.is_finite() {
        t.validity |= 2048;
        t.bar_start = c.barPositionMusic;
    }
    if flag(8192)
        && (1..=1024).contains(&c.timeSigNumerator)
        && c.timeSigDenominator > 0
        && (c.timeSigDenominator as u32).is_power_of_two()
        && c.timeSigDenominator <= 1024
    {
        t.validity |= 8192;
        t.numerator = c.timeSigNumerator as u16;
        t.denominator = c.timeSigDenominator as u16;
    }
    if flag(4096)
        && c.cycleStartMusic.is_finite()
        && c.cycleEndMusic.is_finite()
        && c.cycleEndMusic > c.cycleStartMusic
    {
        t.validity |= 4096;
        t.cycle_start = c.cycleStartMusic;
        t.cycle_end = c.cycleEndMusic;
    }
    Some(t)
}

impl<B: Backend> IAudioProcessorTrait for Shell<B> {
    unsafe fn setBusArrangements(
        &self,
        inputs: *mut u64,
        ni: i32,
        outputs: *mut u64,
        no: i32,
    ) -> tresult {
        let expected = if self.instrument { 0 } else { 1 };
        if ni != expected || no != 1 || outputs.is_null() || (ni == 1 && inputs.is_null()) {
            return kResultFalse;
        }
        if unsafe { *outputs } != SpeakerArr::kStereo
            || (ni == 1 && unsafe { *inputs } != SpeakerArr::kStereo)
        {
            kResultFalse
        } else {
            kResultOk
        }
    }
    unsafe fn getBusArrangement(&self, direction: i32, index: i32, out: *mut u64) -> tresult {
        if out.is_null()
            || index != 0
            || unsafe { self.getBusCount(MediaTypes_::kAudio as i32, direction) } == 0
        {
            return kInvalidArgument;
        }
        unsafe {
            *out = SpeakerArr::kStereo;
        }
        kResultOk
    }
    unsafe fn canProcessSampleSize(&self, size: i32) -> tresult {
        if size == SymbolicSampleSizes_::kSample32 as i32 {
            kResultOk
        } else {
            kResultFalse
        }
    }
    unsafe fn getLatencySamples(&self) -> u32 {
        let latency = self.backend.latency();
        #[cfg(all(windows, feature = "latency-trace"))]
        if let Some(trace) = &self.lifecycle {
            trace.event(&format!("latency_samples_{latency}"));
        }
        latency
    }
    unsafe fn setupProcessing(&self, setup: *mut ProcessSetup) -> tresult {
        if setup.is_null() {
            return kInvalidArgument;
        }
        let setup = unsafe { &*setup };
        if setup.symbolicSampleSize != SymbolicSampleSizes_::kSample32 as i32
            || setup.maxSamplesPerBlock <= 0
            || setup.maxSamplesPerBlock as usize > MAX_FRAMES
            || !setup.sampleRate.is_finite()
            || !(8000.0..=384000.0).contains(&setup.sampleRate)
        {
            return kInvalidArgument;
        }
        unsafe {
            (*self.scratch.get()).max_frames = setup.maxSamplesPerBlock as usize;
        }
        let rate = setup.sampleRate as u32;
        let frames = setup.maxSamplesPerBlock as u32;
        let configured = if setup.processMode == ProcessModes_::kOffline as i32 {
            self.backend.configure_offline(rate, frames)
        } else {
            self.backend.configure(rate, frames)
        };
        if configured { kResultOk } else { kResultFalse }
    }
    unsafe fn setProcessing(&self, active: TBool) -> tresult {
        if active != 0 {
            self.backend.start_processing();
        }
        kResultOk
    }
    unsafe fn getTailSamples(&self) -> u32 {
        let tail = self.backend.tail_samples();
        #[cfg(windows)]
        if let Some(trace) = &self.lifecycle {
            trace.event(&format!("tail_samples_{tail}"));
        }
        tail
    }
    unsafe fn process(&self, data: *mut ProcessData) -> tresult {
        if data.is_null() {
            return kInvalidArgument;
        }
        let d = unsafe { &*data };
        if d.numSamples < 0 || d.symbolicSampleSize != SymbolicSampleSizes_::kSample32 as i32 {
            return kInvalidArgument;
        }
        let n = d.numSamples as usize;
        if n == 0 {
            // Hosts may flush parameter changes without supplying audio buffers.
            if let Some(changes) = unsafe { ComRef::from_raw(d.inputParameterChanges) } {
                let count = unsafe { changes.getParameterCount() }.clamp(0, B::PARAMS as i32);
                for i in 0..count {
                    let Some(queue) = (unsafe { ComRef::from_raw(changes.getParameterData(i)) })
                    else {
                        continue;
                    };
                    let id = unsafe { queue.getParameterId() };
                    if id as usize >= B::PARAMS {
                        continue;
                    }
                    let points = unsafe { queue.getPointCount() }.clamp(0, MAX_EVENTS as i32);
                    for j in (0..points).rev() {
                        let (mut offset, mut value) = (0, 0.0);
                        if unsafe { queue.getPoint(j, &mut offset, &mut value) } == kResultOk
                            && offset >= 0
                            && value.is_finite()
                        {
                            self.backend.set_param(id, value.clamp(0.0, 1.0));
                            break;
                        }
                    }
                }
            }
            return kResultOk;
        }
        let scratch = unsafe { &mut *self.scratch.get() };
        if n > scratch.max_frames || d.numOutputs != 1 || d.outputs.is_null() {
            return kInvalidArgument;
        }
        for ch in &mut scratch.input {
            ch[..n].fill(0.0);
        }
        for ch in &mut scratch.output {
            ch[..n].fill(0.0);
        }
        if !self.instrument && d.numInputs > 0 && !d.inputs.is_null() {
            let bus = unsafe { &*d.inputs };
            let ptrs = unsafe { bus.__field0.channelBuffers32 };
            if !ptrs.is_null() {
                for ch in 0..(bus.numChannels.clamp(0, 2) as usize) {
                    let p = unsafe { *ptrs.add(ch) };
                    if !p.is_null() {
                        unsafe {
                            std::ptr::copy_nonoverlapping(p, scratch.input[ch].as_mut_ptr(), n);
                        }
                    }
                }
            }
        }
        scratch.events.clear();
        if let Some(list) = unsafe { ComRef::from_raw(d.inputEvents) } {
            let count = unsafe { list.getEventCount() }.clamp(0, MAX_EVENTS as i32);
            for i in 0..count {
                let mut e: vst3::Steinberg::Vst::Event = unsafe { std::mem::zeroed() };
                if unsafe { list.getEvent(i, &mut e) } != kResultOk
                    || e.busIndex != 0
                    || e.sampleOffset < 0
                    || e.sampleOffset as usize >= n
                {
                    continue;
                }
                #[cfg(all(feature = "latency-trace", windows))]
                if self.lifecycle.is_some() {
                    scratch.trace_note(&e);
                }
                if e.r#type as u32 == Event_::EventTypes_::kPolyPressureEvent as u32 {
                    let v = unsafe { e.__field0.polyPressure };
                    if (0..16).contains(&v.channel)
                        && (0..128).contains(&v.pitch)
                        && v.pressure.is_finite()
                    {
                        scratch.events.push(AudioEvent::midi(
                            e.sampleOffset as u32,
                            0,
                            [
                                0xa0 | v.channel as u8,
                                v.pitch as u8,
                                (v.pressure.clamp(0.0, 1.0) * 127.0).round() as u8,
                            ],
                        ));
                    }
                    continue;
                }
                if e.r#type as u32 == Event_::EventTypes_::kDataEvent as u32 {
                    let v = unsafe { e.__field0.data };
                    if v.r#type == 0
                        && !v.bytes.is_null()
                        && (1..=vst_audio::MAX_SYSEX_BYTES as u32).contains(&v.size)
                    {
                        let mut bytes = [0; vst_audio::MAX_SYSEX_BYTES];
                        // The host owns the event memory only for this process call.
                        bytes[..v.size as usize].copy_from_slice(unsafe {
                            std::slice::from_raw_parts(v.bytes, v.size as usize)
                        });
                        scratch.events.push(AudioEvent {
                            sample_offset: e.sampleOffset as u32,
                            bus: 0,
                            data: EventData::SysEx {
                                len: v.size as u16,
                                bytes,
                            },
                        });
                    }
                    continue;
                }
                let (status, channel, pitch, velocity) = match e.r#type as u32 {
                    x if x == Event_::EventTypes_::kNoteOnEvent as u32 => {
                        let v = unsafe { e.__field0.noteOn };
                        (0x90, v.channel, v.pitch, v.velocity)
                    }
                    x if x == Event_::EventTypes_::kNoteOffEvent as u32 => {
                        let v = unsafe { e.__field0.noteOff };
                        (0x80, v.channel, v.pitch, v.velocity)
                    }
                    _ => continue,
                };
                if (0..16).contains(&channel) && (0..128).contains(&pitch) && velocity.is_finite() {
                    scratch.events.push(AudioEvent::midi(
                        e.sampleOffset as u32,
                        0,
                        [
                            status | channel as u8,
                            pitch as u8,
                            (velocity.clamp(0.0, 1.0) * 127.0).round() as u8,
                        ],
                    ));
                }
            }
        }
        if let Some(changes) = unsafe { ComRef::from_raw(d.inputParameterChanges) } {
            let count = unsafe { changes.getParameterCount() }.clamp(0, Self::parameter_count());
            for i in 0..count {
                let Some(q) = (unsafe { ComRef::from_raw(changes.getParameterData(i)) }) else {
                    continue;
                };
                let id = unsafe { q.getParameterId() };
                if id as usize >= B::PARAMS
                    && !(B::MIDI_MAPPING
                        && (MIDI_PARAM_BASE..MIDI_PARAM_BASE + MIDI_PARAMS).contains(&id))
                {
                    continue;
                }
                for j in 0..unsafe { q.getPointCount() }.clamp(0, MAX_EVENTS as i32) {
                    if scratch.events.len() >= MAX_EVENTS {
                        break;
                    }
                    let (mut offset, mut value) = (0, 0.0);
                    if unsafe { q.getPoint(j, &mut offset, &mut value) } == kResultOk
                        && offset >= 0
                        && (offset as usize) < n
                        && value.is_finite()
                    {
                        if let Some(event) = midi_from_param(id, value, offset as u32) {
                            scratch.events.push(event);
                        } else {
                            scratch.events.push(AudioEvent {
                                sample_offset: offset as u32,
                                bus: 0,
                                data: EventData::Parameter {
                                    id,
                                    value: value.clamp(0.0, 1.0),
                                },
                            });
                        }
                    }
                }
            }
        }
        scratch.events.sort_unstable_by_key(|e| e.sample_offset);
        #[cfg(all(feature = "latency-trace", windows))]
        if self.lifecycle.is_some() {
            for event in &scratch.events {
                if let EventData::Parameter { id, value } = event.data {
                    if scratch.trace_parameters.len() < scratch.trace_parameters.capacity() {
                        scratch.trace_parameters.push((scratch.trace_frames + u64::from(event.sample_offset), id, value));
                    } else {
                        scratch.trace_dropped += 1;
                    }
                }
            }
            scratch.trace_frames = scratch.trace_frames.saturating_add(n as u64);
        }
        let inputs = [&scratch.input[0][..n], &scratch.input[1][..n]];
        let (left, right) = scratch.output.split_at_mut(1);
        let mut outputs = [&mut left[0][..n], &mut right[0][..n]];
        // SAFETY: the host owns a valid context for the duration of this process call.
        let transport = transport_from_context(unsafe { d.processContext.as_ref() });
        let source: &[&[f32]] = if self.instrument { &[] } else { &inputs };
        let success = if d.processMode == ProcessModes_::kOffline as i32 {
            self.backend
                .process_offline(source, &mut outputs, &scratch.events, transport)
        } else {
            self.backend
                .process(source, &mut outputs, &scratch.events, transport);
            true
        };
        if !success {
            for ch in outputs {
                ch.fill(0.0);
            }
        }
        let bus = unsafe { &mut *d.outputs };
        let ptrs = unsafe { bus.__field0.channelBuffers32 };
        if !ptrs.is_null() {
            for ch in 0..(bus.numChannels.clamp(0, 2) as usize) {
                let p = unsafe { *ptrs.add(ch) };
                if !p.is_null() {
                    unsafe {
                        std::ptr::copy_nonoverlapping(scratch.output[ch].as_ptr(), p, n);
                    }
                }
            }
        }
        bus.silenceFlags = 0;
        if success { kResultOk } else { kResultFalse }
    }
}
impl<B: Backend> IEditControllerTrait for Shell<B> {
    unsafe fn setComponentState(&self, _: *mut IBStream) -> tresult {
        kResultOk
    }
    unsafe fn setState(&self, _: *mut IBStream) -> tresult {
        kResultOk
    }
    unsafe fn getState(&self, _: *mut IBStream) -> tresult {
        kResultOk
    }
    unsafe fn getParameterCount(&self) -> i32 {
        Self::parameter_count()
    }
    unsafe fn getParameterInfo(&self, index: i32, info: *mut ParameterInfo) -> tresult {
        if index < 0 || index >= Self::parameter_count() || info.is_null() {
            return kInvalidArgument;
        }
        let p = unsafe { &mut *info };
        if index as usize >= B::PARAMS {
            let mapped = index as u32 - B::PARAMS as u32;
            let channel = mapped / MIDI_CONTROLLERS;
            let controller = mapped % MIDI_CONTROLLERS;
            p.id = MIDI_PARAM_BASE + mapped;
            p.stepCount = if controller == 129 { 16383 } else { 127 };
            p.defaultNormalizedValue = if controller == 129 {
                8192.0 / 16383.0
            } else {
                0.0
            };
            p.unitId = 0;
            p.flags = ParameterInfo_::ParameterFlags_::kIsHidden;
            let name = format!("MIDI {} {}", channel + 1, controller);
            wide(&name, &mut p.title);
            wide(&name, &mut p.shortTitle);
            wide("", &mut p.units);
            return kResultOk;
        }
        p.id = index as u32;
        p.stepCount = 0;
        p.defaultNormalizedValue = 1.0;
        p.unitId = 0;
        p.flags = ParameterInfo_::ParameterFlags_::kCanAutomate;
        let names = self.backend.parameter_names();
        let name = names
            .get(index as usize)
            .filter(|s| !s.is_empty())
            .cloned()
            .unwrap_or_else(|| {
                if B::PARAMS == 1 {
                    "Gain".to_owned()
                } else {
                    format!("Remote {}", index + 1)
                }
            });
        wide(&name, &mut p.title);
        wide(&name, &mut p.shortTitle);
        wide("", &mut p.units);
        kResultOk
    }
    unsafe fn getParamStringByValue(&self, id: u32, value: f64, out: *mut String128) -> tresult {
        if (id as usize >= B::PARAMS && !Self::mapped_parameter(id)) || out.is_null() {
            return kInvalidArgument;
        }
        wide(&format!("{:.3}", value), unsafe { &mut *out });
        kResultOk
    }
    unsafe fn getParamValueByString(&self, _: u32, _: *mut TChar, _: *mut f64) -> tresult {
        kNotImplemented
    }
    unsafe fn normalizedParamToPlain(&self, _: u32, value: f64) -> f64 {
        value
    }
    unsafe fn plainParamToNormalized(&self, _: u32, value: f64) -> f64 {
        value
    }
    unsafe fn getParamNormalized(&self, id: u32) -> f64 {
        let value = if Self::mapped_parameter(id) {
            if (id - MIDI_PARAM_BASE) % MIDI_CONTROLLERS == 129 {
                8192.0 / 16383.0
            } else {
                0.0
            }
        } else {
            self.backend.get_param(id)
        };
        #[cfg(feature = "latency-trace")]
        self.trace_lifecycle(&format!("get_param_normalized id={id} value={value:.17}"));
        value
    }
    unsafe fn setParamNormalized(&self, id: u32, value: f64) -> tresult {
        #[cfg(feature = "latency-trace")]
        self.trace_lifecycle(&format!("set_param_normalized id={id} value={value:.17}"));
        // MIDI values reach the processor through inputParameterChanges.
        if Self::mapped_parameter(id) && value.is_finite() {
            return kResultOk;
        }
        if id as usize >= B::PARAMS || !value.is_finite()
            || !self.backend.accepts_controller_param(id, value.clamp(0.0, 1.0)) {
            return kInvalidArgument;
        }
        self.backend.set_controller_param(id, value.clamp(0.0, 1.0));
        kResultOk
    }
    unsafe fn setComponentHandler(&self, handler: *mut IComponentHandler) -> tresult {
        let handler = unsafe { ComRef::from_raw(handler) }.map(|h| h.to_com_ptr());
        #[cfg(windows)]
        if let Some(notifier) = self.notifier.borrow().as_ref() {
            notifier.set_handler(handler.clone());
        }
        *self.handler.borrow_mut() = handler;
        kResultOk
    }
    unsafe fn createView(&self, name: *const c_char) -> *mut IPlugView {
        #[cfg(windows)]
        if B::GAIN_EDITOR
            && !name.is_null()
            && unsafe { std::ffi::CStr::from_ptr(name) } == c"editor"
        {
            self.backend.before_gain_editor();
            return editor::create_gain(self.backend.clone(), self.handler.borrow().clone());
        }
        #[cfg(windows)]
        if B::EDITOR && !name.is_null() && unsafe { std::ffi::CStr::from_ptr(name) } == c"editor" {
            return editor::create(self.backend.clone(), self.handler.borrow().clone());
        }
        let _ = name;
        std::ptr::null_mut()
    }
}
impl<B: Backend> IMidiMappingTrait for Shell<B> {
    unsafe fn getMidiControllerAssignment(
        &self,
        bus: i32,
        channel: i16,
        controller: i16,
        id: *mut ParamID,
    ) -> tresult {
        if !B::MIDI_MAPPING || bus != 0 || id.is_null() {
            return kResultFalse;
        }
        let Some(mapped) = midi_param(channel, controller) else {
            return kResultFalse;
        };
        unsafe {
            *id = mapped;
        }
        kResultOk
    }
}
struct Factory<B: Backend>(PhantomData<B>);
impl<B: Backend> Class for Factory<B> {
    type Interfaces = (IPluginFactory2,);
}
fn id<B: Backend>(index: usize) -> TUID {
    let a = B::IDS[index];
    uid(a[0], a[1], a[2], a[3])
}
fn class_index<B: Backend>(index: i32) -> Option<usize> {
    match (B::SINGLE_CLASS, index) {
        (Some(true), 0) => Some(0),
        (Some(false), 0) => Some(1),
        (None, 0 | 1) => Some(index as usize),
        _ => None,
    }
}
fn class_name<B: Backend>(index: usize) -> String {
    if B::SINGLE_CLASS.is_some() {
        B::NAME.to_owned()
    } else {
        format!(
            "{} {}",
            B::NAME,
            if index == 0 { "Instrument" } else { "Effect" }
        )
    }
}
impl<B: Backend> IPluginFactoryTrait for Factory<B> {
    unsafe fn getFactoryInfo(&self, info: *mut PFactoryInfo) -> tresult {
        if info.is_null() {
            return kInvalidArgument;
        }
        let info = unsafe { &mut *info };
        narrow("FL Rust Wrapper", &mut info.vendor);
        narrow("", &mut info.url);
        narrow("", &mut info.email);
        info.flags = 0;
        kResultOk
    }
    unsafe fn countClasses(&self) -> i32 {
        if B::SINGLE_CLASS.is_some() { 1 } else { 2 }
    }
    unsafe fn getClassInfo(&self, index: i32, info: *mut PClassInfo) -> tresult {
        let Some(index) = class_index::<B>(index) else {
            return kInvalidArgument;
        };
        if info.is_null() {
            return kInvalidArgument;
        }
        let p = unsafe { &mut *info };
        p.cid = id::<B>(index);
        p.cardinality = PClassInfo_::ClassCardinality_::kManyInstances as i32;
        narrow("Audio Module Class", &mut p.category);
        narrow(&class_name::<B>(index), &mut p.name);
        kResultOk
    }
    unsafe fn createInstance(
        &self,
        cid: FIDString,
        iid: FIDString,
        out: *mut *mut c_void,
    ) -> tresult {
        if cid.is_null() || iid.is_null() || out.is_null() {
            return kInvalidArgument;
        }
        unsafe {
            *out = std::ptr::null_mut();
        }
        let cid = unsafe { cid.cast::<TUID>().read_unaligned() };
        let instrument = if B::SINGLE_CLASS != Some(false) && cid == id::<B>(0) {
            true
        } else if B::SINGLE_CLASS != Some(true) && cid == id::<B>(1) {
            false
        } else {
            return kInvalidArgument;
        };
        let object = ComWrapper::new(Shell::<B>::new(instrument))
            .to_com_ptr::<FUnknown>()
            .unwrap();
        let ptr = object.as_ptr();
        unsafe { ((*(*ptr).vtbl).queryInterface)(ptr, iid as *const TUID, out) }
    }
}
impl<B: Backend> IPluginFactory2Trait for Factory<B> {
    unsafe fn getClassInfo2(&self, index: i32, info: *mut PClassInfo2) -> tresult {
        let Some(index) = class_index::<B>(index) else {
            return kInvalidArgument;
        };
        if info.is_null() {
            return kInvalidArgument;
        }
        let p = unsafe { &mut *info };
        p.cid = id::<B>(index);
        p.cardinality = PClassInfo_::ClassCardinality_::kManyInstances as i32;
        p.classFlags = 0;
        narrow("Audio Module Class", &mut p.category);
        narrow(&class_name::<B>(index), &mut p.name);
        narrow(
            if index == 0 { "Instrument|Synth" } else { "Fx" },
            &mut p.subCategories,
        );
        narrow("FL Rust Wrapper", &mut p.vendor);
        narrow("0.1.0", &mut p.version);
        narrow("VST 3", &mut p.sdkVersion);
        kResultOk
    }
}
pub fn factory<B: Backend>() -> *mut IPluginFactory {
    ComWrapper::new(Factory::<B>(PhantomData))
        .to_com_ptr::<IPluginFactory>()
        .unwrap()
        .into_raw()
}
pub type FactoryPtr = *mut IPluginFactory;
#[macro_export]
macro_rules! export_vst {
    ($backend:ty) => {
        #[unsafe(no_mangle)]
        pub extern "system" fn InitDll() -> bool {
            true
        }
        #[unsafe(no_mangle)]
        pub extern "system" fn ExitDll() -> bool {
            true
        }
        #[unsafe(no_mangle)]
        pub extern "system" fn GetPluginFactory() -> $crate::FactoryPtr {
            $crate::factory::<$backend>()
        }
    };
}
