//! Standalone diagnostic VST2 effect. Build with rustc --crate-type cdylib.
//! The VST2 ABI definitions retain their BSD-3-Clause notice in the source below.
#![allow(dead_code)]
#[path = "../vendor/vst-audio-worker-sys/src/vst2.rs"]
mod vst2;

use std::ffi::c_void;
use vst2::{AEffect, Callback};

#[repr(C)]
struct TimeInfo {
    sample_position: f64, sample_rate: f64, nanos: f64, ppq: f64,
    tempo: f64, bar: f64, cycle_start: f64, cycle_end: f64,
    numerator: i32, denominator: i32, smpte_offset: i32, smpte_rate: i32,
    samples_to_clock: i32, flags: i32,
}

unsafe extern "C" fn dispatch(effect: *mut AEffect, opcode: i32, _: i32, _: isize,
                               ptr: *mut c_void, _: f32) -> isize {
    match opcode {
        vst2::CLOSE => {
            // SAFETY: the host closes exactly once after processing stops.
            unsafe { drop(Box::from_raw((*effect).object.cast::<Callback>())); drop(Box::from_raw(effect)); }
            1
        }
        vst2::GET_EFFECT_NAME | vst2::GET_VENDOR_STRING if !ptr.is_null() => {
            let name = b"Context Fixture\0";
            // SAFETY: VST2 supplies a writable name buffer of at least 32 bytes.
            unsafe { std::ptr::copy_nonoverlapping(name.as_ptr(), ptr.cast(), name.len()) };
            1
        }
        _ => 0,
    }
}

unsafe extern "C" fn process(effect: *mut AEffect, _: *const *const f32,
                              output: *mut *mut f32, frames: i32) {
    // SAFETY: effect and stereo output are supplied by the VST2 host for this call.
    let callback = unsafe { *(*effect).object.cast::<Callback>() };
    let ptr = unsafe { callback(effect, 7, 0, 0x3e00, std::ptr::null_mut(), 0.0) } as *const TimeInfo;
    let (flags, tempo) = if ptr.is_null() { (0.0, -0.5) } else {
        let info = unsafe { &*ptr };
        match info.numerator {
            1 => (info.sample_position as f32 / 100000.0, info.sample_rate as f32 / 100000.0),
            2 => (info.ppq as f32 / 100.0, info.bar as f32 / 100.0),
            3 => (info.cycle_start as f32 / 100.0, info.cycle_end as f32 / 100.0),
            4 => (info.numerator as f32 / 100.0, info.denominator as f32 / 100.0),
            5 => (info.tempo as f32 / 1000.0, 0.0),
            _ => (-0.75, -0.75),
        }
    };
    for (channel, value) in [flags, tempo].into_iter().enumerate() {
        unsafe { std::slice::from_raw_parts_mut(*output.add(channel), frames as usize) }.fill(value);
    }
}

unsafe extern "C" fn get_parameter(_: *mut AEffect, _: u32) -> f32 { 0.0 }
unsafe extern "C" fn set_parameter(_: *mut AEffect, _: u32, _: f32) {}

#[no_mangle]
pub unsafe extern "C" fn VSTPluginMain(host: Callback) -> *mut AEffect {
    let effect = AEffect {
        dispatcher: Some(dispatch), process_replacing: Some(process),
        get_parameter: Some(get_parameter), set_parameter: Some(set_parameter),
        num_inputs: 2, num_outputs: 2, flags: vst2::REPLACING,
        object: Box::into_raw(Box::new(host)).cast(), unique_id: i32::from_be_bytes(*b"FCTX"),
        version: 1, ..AEffect::default()
    };
    Box::into_raw(Box::new(effect))
}
