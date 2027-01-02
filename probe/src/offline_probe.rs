//! Exercise the actual VST3 interfaces, including state read, MIDI and failed blocks.
use std::{ffi::c_void, io::Read, sync::Mutex};
use vst3::{Class, ComPtr, ComWrapper, Steinberg::Vst::*, Steinberg::*};

struct State(Mutex<std::vec::IntoIter<u8>>);
impl Class for State {
    type Interfaces = (IBStream,);
}
impl IBStreamTrait for State {
    unsafe fn read(&self, dest: *mut c_void, count: i32, actual: *mut i32) -> tresult {
        if count < 0 || dest.is_null() {
            return kInvalidArgument;
        }
        let Ok(mut bytes) = self.0.lock() else {
            return kResultFalse;
        };
        let n = bytes.len().min(count as usize);
        unsafe {
            std::ptr::copy_nonoverlapping(bytes.as_slice().as_ptr(), dest.cast(), n);
            if !actual.is_null() {
                *actual = n as i32;
            }
        }
        if n > 0 {
            bytes.nth(n - 1);
        }
        kResultOk
    }
    unsafe fn write(&self, _: *mut c_void, _: i32, _: *mut i32) -> tresult {
        kNotImplemented
    }
    unsafe fn seek(&self, _: i64, _: i32, _: *mut i64) -> tresult {
        kNotImplemented
    }
    unsafe fn tell(&self, _: *mut i64) -> tresult {
        kNotImplemented
    }
}

struct Note(bool);
impl Class for Note {
    type Interfaces = (IEventList,);
}
impl IEventListTrait for Note {
    unsafe fn getEventCount(&self) -> i32 {
        1
    }
    unsafe fn getEvent(&self, i: i32, dest: *mut Event) -> tresult {
        if i != 0 || dest.is_null() {
            return kInvalidArgument;
        }
        let mut event: Event = unsafe { std::mem::zeroed() };
        if self.0 {
            event.r#type = Event_::EventTypes_::kNoteOnEvent as u16;
            event.__field0.noteOn.pitch = 60;
            event.__field0.noteOn.velocity = 0.8;
        } else {
            event.r#type = Event_::EventTypes_::kNoteOffEvent as u16;
            event.__field0.noteOff.pitch = 60;
        }
        unsafe { *dest = event };
        kResultOk
    }
    unsafe fn addEvent(&self, _: *mut Event) -> tresult {
        kNotImplemented
    }
}

pub fn render(
    component: &ComPtr<IComponent>,
    processor: &ComPtr<IAudioProcessor>,
) -> Result<bool, String> {
    let mut bytes = vec![];
    std::io::stdin()
        .lock()
        .take(65 * 1024 * 1024)
        .read_to_end(&mut bytes)
        .map_err(|e| e.to_string())?;
    fl_engine::Preset::decode(&bytes)?;
    let stream = ComWrapper::new(State(Mutex::new(bytes.into_iter())))
        .to_com_ptr::<IBStream>()
        .ok_or("state stream")?;
    let mut setup = ProcessSetup {
        processMode: ProcessModes_::kOffline as i32,
        symbolicSampleSize: SymbolicSampleSizes_::kSample32 as i32,
        maxSamplesPerBlock: 4096,
        sampleRate: 44100.,
    };
    if unsafe { component.setState(stream.as_ptr()) } != kResultOk
        || unsafe { processor.setupProcessing(&mut setup) } != kResultOk
        || unsafe { component.setActive(1) } != kResultOk
        || unsafe { processor.setProcessing(1) } != kResultOk
    {
        return Err("Offline setup failed".into());
    }
    let on = ComWrapper::new(Note(true))
        .to_com_ptr::<IEventList>()
        .ok_or("note on")?;
    let off = ComWrapper::new(Note(false))
        .to_com_ptr::<IEventList>()
        .ok_or("note off")?;
    let mut peak = 0f32;
    let mut failures = 0;
    for block in 0..12 {
        let mut samples = [[f32::NAN; 4096]; 2];
        let mut ptrs = samples.each_mut().map(|ch| ch.as_mut_ptr());
        let mut output = AudioBusBuffers {
            numChannels: 2,
            silenceFlags: 0,
            __field0: AudioBusBuffers__type0 {
                channelBuffers32: ptrs.as_mut_ptr(),
            },
        };
        let mut data: ProcessData = unsafe { std::mem::zeroed() };
        data.processMode = setup.processMode;
        data.symbolicSampleSize = setup.symbolicSampleSize;
        data.numSamples = 4096;
        data.numOutputs = 1;
        data.outputs = &mut output;
        data.inputEvents = match block {
            0 => on.as_ptr(),
            6 => off.as_ptr(),
            _ => std::ptr::null_mut(),
        };
        let result = unsafe { processor.process(&mut data) };
        if result == kResultFalse {
            failures += 1;
        } else if result != kResultOk {
            return Err(format!("Bad VST result {result}"));
        }
        for &sample in samples.iter().flatten() {
            if !sample.is_finite() || (result != kResultOk && sample != 0.) {
                return Err("Invalid samples".into());
            }
            peak = peak.max(sample.abs());
        }
    }
    unsafe {
        processor.setProcessing(0);
        component.setActive(0);
    }
    println!(
        "offline pid={} failed_blocks={failures} peak={peak}",
        std::process::id()
    );
    Ok(failures > 0)
}
