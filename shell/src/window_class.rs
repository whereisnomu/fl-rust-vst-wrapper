//! A window class belongs to the DLL containing its window procedure.
use std::{
    ffi::c_void,
    ptr::{null, null_mut},
    sync::atomic::{AtomicU64, Ordering},
};

pub type Hwnd = *mut c_void;
pub type WindowProc = unsafe extern "system" fn(Hwnd, u32, usize, isize) -> isize;

#[repr(C)]
struct WndClass {
    style: u32,
    proc: Option<WindowProc>,
    class_extra: i32,
    window_extra: i32,
    instance: Hwnd,
    icon: Hwnd,
    cursor: Hwnd,
    background: Hwnd,
    menu: *const u16,
    name: *const u16,
}

#[link(name = "user32")]
unsafe extern "system" {
    fn RegisterClassW(class: *const WndClass) -> u16;
    fn UnregisterClassW(name: *const u16, instance: Hwnd) -> i32;
}
#[link(name = "kernel32")]
unsafe extern "system" {
    fn GetModuleHandleExW(flags: u32, address: *const u16, module: *mut Hwnd) -> i32;
}

static NEXT_CLASS: AtomicU64 = AtomicU64::new(1);

pub struct WindowClass {
    name: Vec<u16>,
    instance: Hwnd,
}

impl WindowClass {
    pub fn register(proc: WindowProc, background: Hwnd) -> Option<Self> {
        let mut instance = null_mut();
        // FROM_ADDRESS | UNCHANGED_REFCOUNT identifies the DLL containing proc.
        if unsafe { GetModuleHandleExW(0x6, proc as *const u16, &mut instance) } == 0 {
            return None;
        }
        let name: Vec<u16> = format!(
            "FlRustVst-{:x}-{}",
            instance as usize,
            NEXT_CLASS.fetch_add(1, Ordering::Relaxed)
        )
        .encode_utf16()
        .chain(Some(0))
        .collect();
        let class = WndClass {
            style: 0,
            proc: Some(proc),
            class_extra: 0,
            window_extra: 0,
            instance,
            icon: null_mut(),
            cursor: null_mut(),
            background,
            menu: null(),
            name: name.as_ptr(),
        };
        if unsafe { RegisterClassW(&class) } == 0 {
            return None;
        }
        Some(Self { name, instance })
    }

    pub fn name(&self) -> *const u16 {
        self.name.as_ptr()
    }

    pub fn instance(&self) -> Hwnd {
        self.instance
    }
}

impl Drop for WindowClass {
    fn drop(&mut self) {
        unsafe {
            UnregisterClassW(self.name.as_ptr(), self.instance);
        }
    }
}
