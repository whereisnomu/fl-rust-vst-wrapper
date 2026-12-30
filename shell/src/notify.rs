use super::window_class::WindowClass;
use super::{Backend, ComPtr, IComponentHandler};
use std::{
    cell::{Cell, RefCell},
    ffi::c_void,
    ptr::{null, null_mut},
    sync::Arc,
};
use vst_audio::EditPhase;
use vst3::Steinberg::Vst::{IComponentHandlerTrait, RestartFlags_::*};

type Hwnd = *mut c_void;
#[repr(C)]
struct CreateStruct {
    params: *mut c_void,
    instance: Hwnd,
    menu: Hwnd,
    parent: Hwnd,
    cy: i32,
    cx: i32,
    y: i32,
    x: i32,
    style: i32,
    name: *const u16,
    class: *const u16,
    ex_style: u32,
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
    fn DefWindowProcW(hwnd: Hwnd, msg: u32, w: usize, l: isize) -> isize;
    fn DestroyWindow(hwnd: Hwnd) -> i32;
    #[cfg_attr(target_pointer_width = "32", link_name = "SetWindowLongW")]
    fn SetWindowLongPtrW(hwnd: Hwnd, index: i32, value: isize) -> isize;
    #[cfg_attr(target_pointer_width = "32", link_name = "GetWindowLongW")]
    fn GetWindowLongPtrW(hwnd: Hwnd, index: i32) -> isize;
    fn SetTimer(hwnd: Hwnd, id: usize, ms: u32, callback: *const c_void) -> usize;
    fn KillTimer(hwnd: Hwnd, id: usize) -> i32;
}
struct Data<B: Backend> {
    backend: Arc<B>,
    handler: RefCell<Option<ComPtr<IComponentHandler>>>,
    latency: Cell<u32>,
    names: RefCell<Vec<String>>,
}
unsafe extern "system" fn proc<B: Backend>(hwnd: Hwnd, msg: u32, w: usize, l: isize) -> isize {
    if msg == 0x0081 && l != 0 {
        let cs = unsafe { &*(l as *const CreateStruct) };
        unsafe {
            SetWindowLongPtrW(hwnd, -21, cs.params as isize);
        }
    }
    let data = unsafe { GetWindowLongPtrW(hwnd, -21) } as *const Data<B>;
    if !data.is_null() {
        let d = unsafe { &*data };
        if msg == 0x0113 {
            let handler = d.handler.borrow().clone();
            if let Some(handler) = handler {
                let latency = d.backend.latency();
                let names = d.backend.parameter_names();
                let mut flags = 0;
                if d.latency.replace(latency) != latency {
                    flags |= kLatencyChanged;
                }
                if *d.names.borrow() != names {
                    *d.names.borrow_mut() = names;
                    flags |= kParamTitlesChanged | kParamValuesChanged;
                }
                if flags != 0 {
                    unsafe {
                        handler.restartComponent(flags);
                    }
                }
                for (id, phase, value) in d.backend.take_edits() {
                    unsafe {
                        match phase {
                            EditPhase::Begin => {
                                handler.beginEdit(id);
                            }
                            EditPhase::Perform => {
                                handler.performEdit(id, value);
                            }
                            EditPhase::End => {
                                handler.endEdit(id);
                            }
                        }
                    }
                }
            }
            return 0;
        }
        if msg == 0x0002 {
            unsafe {
                KillTimer(hwnd, 1);
                SetWindowLongPtrW(hwnd, -21, 0);
            }
        }
    }
    unsafe { DefWindowProcW(hwnd, msg, w, l) }
}
pub struct Notifier<B: Backend> {
    data: Box<Data<B>>,
    hwnd: Hwnd,
    _class: WindowClass,
}
impl<B: Backend> Notifier<B> {
    pub fn new(backend: Arc<B>) -> Option<Self> {
        let data = Box::new(Data {
            latency: Cell::new(backend.latency()),
            names: RefCell::new(backend.parameter_names()),
            backend,
            handler: RefCell::new(None),
        });
        let class = WindowClass::register(proc::<B>, null_mut())?;
        let hwnd = unsafe {
            CreateWindowExW(
                0,
                class.name(),
                null(),
                0,
                0,
                0,
                0,
                0,
                (-3isize) as Hwnd,
                null_mut(),
                class.instance(),
                (&*data as *const Data<B>).cast_mut().cast(),
            )
        };
        if hwnd.is_null() {
            return None;
        }
        if unsafe { SetTimer(hwnd, 1, 100, null()) } == 0 {
            unsafe {
                DestroyWindow(hwnd);
            }
            return None;
        }
        Some(Self {
            data,
            hwnd,
            _class: class,
        })
    }
    pub fn set_handler(&self, handler: Option<ComPtr<IComponentHandler>>) {
        *self.data.handler.borrow_mut() = handler;
        self.data.latency.set(u32::MAX);
    }
}
impl<B: Backend> Drop for Notifier<B> {
    fn drop(&mut self) {
        unsafe {
            DestroyWindow(self.hwnd);
        }
    }
}
