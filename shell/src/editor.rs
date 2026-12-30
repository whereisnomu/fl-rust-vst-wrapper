use super::window_class::WindowClass;
use super::{
    Backend, Class, ComWrapper, FIDString, IPlugFrame, IPlugView, IPlugViewTrait, TBool, ViewRect,
    kInvalidArgument, kResultFalse, kResultOk, kResultTrue, tresult,
};
use std::{
    cell::Cell,
    ffi::{CStr, c_void},
    ptr::{null, null_mut},
    sync::Arc,
};
use vst3::Steinberg::IPlugFrameTrait;

type Hwnd = *mut c_void;
type Wparam = usize;
type Lparam = isize;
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
    fn DefWindowProcW(hwnd: Hwnd, msg: u32, w: Wparam, l: Lparam) -> isize;
    fn DestroyWindow(hwnd: Hwnd) -> i32;
    #[cfg_attr(target_pointer_width = "32", link_name = "SetWindowLongW")]
    fn SetWindowLongPtrW(hwnd: Hwnd, index: i32, value: isize) -> isize;
    #[cfg_attr(target_pointer_width = "32", link_name = "GetWindowLongW")]
    fn GetWindowLongPtrW(hwnd: Hwnd, index: i32) -> isize;
    fn GetWindowTextLengthW(hwnd: Hwnd) -> i32;
    fn GetWindowTextW(hwnd: Hwnd, buf: *mut u16, len: i32) -> i32;
    fn SetWindowTextW(hwnd: Hwnd, text: *const u16) -> i32;
    fn SendMessageW(hwnd: Hwnd, msg: u32, w: Wparam, l: Lparam) -> isize;
    fn SetTimer(hwnd: Hwnd, id: usize, ms: u32, callback: *const c_void) -> usize;
    fn FindWindowExW(parent: Hwnd, after: Hwnd, class: *const u16, title: *const u16) -> Hwnd;
    fn GetClientRect(hwnd: Hwnd, rect: *mut [i32; 4]) -> i32;
    fn MoveWindow(hwnd: Hwnd, x: i32, y: i32, w: i32, h: i32, repaint: i32) -> i32;
    fn KillTimer(hwnd: Hwnd, id: usize) -> i32;
}
#[link(name = "kernel32")]
unsafe extern "system" {
    fn GetModuleHandleW(name: *const u16) -> Hwnd;
}
fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(Some(0)).collect()
}
const USERDATA: i32 = -21;

struct Data<B: Backend> {
    backend: Arc<B>,
    edit: Cell<Hwnd>,
    label: Cell<Hwnd>,
    analysis_button: Cell<Hwnd>,
    analysis_label: Cell<Hwnd>,
    combo: Cell<Hwnd>,
    catalog_combo: Cell<Hwnd>,
    compact: bool,
    opening_ticks: Cell<u8>,
    size: Cell<(i32, i32)>,
    view: Cell<*mut IPlugView>,
    frame: std::cell::RefCell<Option<super::ComPtr<IPlugFrame>>>,
    auto_open: Cell<bool>,
    catalog_revision: Cell<u64>,
    catalog: std::cell::RefCell<Vec<String>>,
    classes: std::cell::RefCell<Vec<([u8; 16], String)>>,
}
unsafe fn child(
    parent: Hwnd,
    class: &str,
    title: &str,
    style: u32,
    id: usize,
    x: i32,
    y: i32,
    w: i32,
    h: i32,
) -> Hwnd {
    let c = wide(class);
    let t = wide(title);
    unsafe {
        CreateWindowExW(
            0,
            c.as_ptr(),
            t.as_ptr(),
            0x50000000 | style,
            x,
            y,
            w,
            h,
            parent,
            id as Hwnd,
            GetModuleHandleW(null()),
            null_mut(),
        )
    }
}
unsafe extern "system" fn wndproc<B: Backend>(hwnd: Hwnd, msg: u32, w: Wparam, l: Lparam) -> isize {
    if msg == 0x0081 && l != 0 {
        let cs = unsafe { &*(l as *const CreateStruct) };
        unsafe {
            SetWindowLongPtrW(hwnd, USERDATA, cs.params as isize);
        }
    }
    let data = unsafe { GetWindowLongPtrW(hwnd, USERDATA) } as *const Data<B>;
    if !data.is_null() {
        let d = unsafe { &*data };
        if msg == 0x0111 {
            match w & 0xffff {
                101 => {
                    let edit = d.edit.get();
                    let n = (unsafe { GetWindowTextLengthW(edit) }).clamp(0, 32767) as usize;
                    let mut buf = vec![0u16; n + 1];
                    let count = unsafe { GetWindowTextW(edit, buf.as_mut_ptr(), buf.len() as i32) }
                        .max(0) as usize;
                    d.backend
                        .select_plugin(&String::from_utf16_lossy(&buf[..count.min(n)]));
                }
                102 => {
                    d.auto_open.set(false);
                    d.backend.open_editor();
                }
                104 if (w >> 16) & 0xffff == 1 => {
                    let index = unsafe { SendMessageW(d.catalog_combo.get(), 0x0147, 0, 0) };
                    if let Some(path) = usize::try_from(index)
                        .ok()
                        .and_then(|i| d.catalog.borrow().get(i).cloned())
                    {
                        let text = wide(&path);
                        unsafe {
                            SetWindowTextW(d.edit.get(), text.as_ptr());
                        }
                        d.backend.select_plugin(&path);
                    }
                }
                105 => d.backend.scan_catalog(),
                106 if B::ANALYZER => d
                    .backend
                    .set_analysis_enabled(!d.backend.analysis_enabled()),
                103 if (w >> 16) & 0xffff == 1 => {
                    let index = unsafe { SendMessageW(d.combo.get(), 0x0147, 0, 0) };
                    let classes = d.classes.borrow();
                    let id = if index > 0 {
                        classes.get(index as usize - 1).map(|c| c.0)
                    } else {
                        None
                    };
                    d.backend.select_class(id);
                }
                _ => {}
            }
            return 0;
        }
        if msg == 0x0113 {
            let status = d.backend.status();
            if d.compact {
                if status == "Running" && d.auto_open.get() && d.backend.embed(hwnd as usize as u64)
                {
                    d.auto_open.set(false);
                }
                // The worker owns this child. Resize the VST view on FL's UI thread.
                let class = wide("PluginHostEditor");
                let embedded = unsafe { FindWindowExW(hwnd, null_mut(), class.as_ptr(), null()) };
                let ticks = d.opening_ticks.get();
                if ticks > 0 {
                    let remain = if embedded.is_null() { ticks - 1 } else { 0 };
                    d.opening_ticks.set(remain);
                    if remain == 0 {
                        unsafe {
                            SetTimer(hwnd, 1, 200, null());
                        }
                    }
                }
                let mut rect = [0; 4];
                if !embedded.is_null()
                    && unsafe { GetClientRect(embedded, &mut rect) } != 0
                    && (1..=8192).contains(&rect[2])
                    && (1..=8192).contains(&rect[3])
                {
                    let (w, h) = (rect[2], rect[3] + 22);
                    if d.size.get() != (w, h) {
                        let frame = d.frame.borrow().clone();
                        if let Some(frame) = frame {
                            let old = d.size.replace((w, h));
                            let mut bounds = ViewRect {
                                left: 0,
                                top: 0,
                                right: w,
                                bottom: h,
                            };
                            let view = d.view.get();
                            // Retain the view during a potentially reentrant host callback.
                            let _keep =
                                unsafe { super::ComRef::from_raw(view) }.map(|v| v.to_com_ptr());
                            if unsafe { frame.resizeView(view, &mut bounds) } != kResultOk {
                                d.size.set(old);
                            } else if unsafe { GetWindowLongPtrW(hwnd, USERDATA) } == data as isize
                            {
                                unsafe {
                                    MoveWindow(hwnd, 0, 0, w, h, 1);
                                    MoveWindow(d.label.get(), 0, h - 22, w, 22, 1);
                                }
                            }
                        }
                    }
                }
                let caption = wide(if status == "Running" {
                    "(Rust)"
                } else {
                    &status
                });
                unsafe {
                    SetWindowTextW(d.label.get(), caption.as_ptr());
                }
                return 0;
            }
            if status == "Running" && d.auto_open.replace(false) {
                d.backend.open_editor();
            }
            let text = wide(&status);
            unsafe {
                SetWindowTextW(d.label.get(), text.as_ptr());
            }
            if B::ANALYZER {
                let button = wide(if d.backend.analysis_enabled() {
                    "Analyze: On"
                } else {
                    "Analyze: Off"
                });
                let status = wide(&d.backend.analysis_status());
                unsafe {
                    SetWindowTextW(d.analysis_button.get(), button.as_ptr());
                    SetWindowTextW(d.analysis_label.get(), status.as_ptr());
                }
            }
            let revision = d.backend.catalog_revision();
            if revision != d.catalog_revision.get() {
                let paths = d.backend.catalog();
                let combo = d.catalog_combo.get();
                unsafe {
                    SendMessageW(combo, 0x014b, 0, 0);
                }
                for path in &paths {
                    let file = std::path::Path::new(path);
                    let name = file.file_stem().and_then(|s| s.to_str()).unwrap_or(path);
                    let parent = file.parent().and_then(|s| s.to_str()).unwrap_or("");
                    let text = wide(&format!("{name}  ({parent})"));
                    unsafe {
                        SendMessageW(combo, 0x0143, 0, text.as_ptr() as isize);
                    }
                }
                let current = d.backend.plugin_path();
                if let Some(index) = paths.iter().position(|p| p.eq_ignore_ascii_case(&current)) {
                    unsafe {
                        SendMessageW(combo, 0x014e, index, 0);
                    }
                }
                *d.catalog.borrow_mut() = paths;
                d.catalog_revision.set(revision);
            }
            let classes = d.backend.classes();
            if *d.classes.borrow() != classes {
                let combo = d.combo.get();
                unsafe {
                    SendMessageW(combo, 0x014b, 0, 0);
                }
                for name in
                    std::iter::once("Default class").chain(classes.iter().map(|c| c.1.as_str()))
                {
                    let text = wide(name);
                    unsafe {
                        SendMessageW(combo, 0x0143, 0, text.as_ptr() as isize);
                    }
                }
                let selected = d.backend.selected_class();
                let index = classes
                    .iter()
                    .position(|c| Some(c.0) == selected)
                    .map(|i| i + 1)
                    .unwrap_or(0);
                unsafe {
                    SendMessageW(combo, 0x014e, index, 0);
                }
                *d.classes.borrow_mut() = classes;
            }
            return 0;
        }
        if msg == 0x0002 {
            if d.compact {
                d.backend.close_editor();
            }
            unsafe {
                KillTimer(hwnd, 1);
                SetWindowLongPtrW(hwnd, USERDATA, 0);
            }
        }
    }
    unsafe { DefWindowProcW(hwnd, msg, w, l) }
}
struct Editor<B: Backend> {
    data: Box<Data<B>>,
    window: Cell<Hwnd>,
    class: std::cell::RefCell<Option<WindowClass>>,
}
impl<B: Backend> Editor<B> {
    fn size(&self) -> (i32, i32) {
        if self.data.compact {
            self.data.size.get()
        } else {
            (520, 230)
        }
    }
}
impl<B: Backend> Class for Editor<B> {
    type Interfaces = (IPlugView,);
}
impl<B: Backend> Drop for Editor<B> {
    fn drop(&mut self) {
        let hwnd = self.window.get();
        if !hwnd.is_null() {
            unsafe {
                DestroyWindow(hwnd);
            }
        }
    }
}
impl<B: Backend> IPlugViewTrait for Editor<B> {
    unsafe fn isPlatformTypeSupported(&self, p: FIDString) -> tresult {
        if p.is_null() {
            return kInvalidArgument;
        }
        if unsafe { CStr::from_ptr(p) } == c"HWND" {
            kResultTrue
        } else {
            kResultFalse
        }
    }
    unsafe fn attached(&self, parent: *mut c_void, p: FIDString) -> tresult {
        if parent.is_null()
            || unsafe { self.isPlatformTypeSupported(p) } != kResultTrue
            || !self.window.get().is_null()
        {
            return kResultFalse;
        }
        let Some(class) = WindowClass::register(wndproc::<B>, 6usize as Hwnd) else {
            return kResultFalse;
        };
        let hwnd = unsafe {
            CreateWindowExW(
                0,
                class.name(),
                null(),
                0x52000000,
                0,
                0,
                self.size().0,
                self.size().1,
                parent,
                null_mut(),
                class.instance(),
                (&*self.data as *const Data<B>).cast_mut().cast(),
            )
        };
        if hwnd.is_null() {
            return kResultFalse;
        }
        self.window.set(hwnd);
        *self.class.borrow_mut() = Some(class);
        if self.data.compact {
            self.data.auto_open.set(true);
            unsafe {
                self.data.label.set(child(
                    hwnd,
                    "STATIC",
                    "(Rust)",
                    1,
                    0,
                    0,
                    self.size().1 - 22,
                    self.size().0,
                    22,
                ));
                // Poll quickly while attaching, then return to the idle resize cadence.
                self.data.opening_ticks.set(125);
                SetTimer(hwnd, 1, 16, null());
            }
            // FL may defer WM_TIMER until the rest of the project is loaded.
            // Queue the editor as soon as both the parent HWND and worker exist.
            if self.data.backend.status() == "Running"
                && self.data.backend.embed(hwnd as usize as u64)
            {
                self.data.auto_open.set(false);
            }
            return kResultOk;
        }
        unsafe {
            child(hwnd, "STATIC", "VST3 path", 0, 0, 12, 10, 110, 20);
            self.data.edit.set(child(
                hwnd,
                "EDIT",
                &self.data.backend.plugin_path(),
                0x00810080,
                100,
                12,
                32,
                494,
                24,
            ));
            child(hwnd, "STATIC", "Installed VST3", 0, 0, 12, 66, 100, 20);
            self.data.catalog_combo.set(child(
                hwnd, "COMBOBOX", "", 0x00210003, 104, 112, 62, 308, 250,
            ));
            SendMessageW(self.data.catalog_combo.get(), 0x0160, 494, 0);
            child(hwnd, "BUTTON", "Refresh", 0, 105, 426, 62, 80, 24);
            child(hwnd, "STATIC", "Class", 0, 0, 12, 104, 100, 20);
            self.data.combo.set(child(
                hwnd, "COMBOBOX", "", 0x00210003, 103, 112, 100, 394, 120,
            ));
            child(hwnd, "BUTTON", "Load", 0, 101, 12, 138, 100, 26);
            child(
                hwnd,
                "BUTTON",
                "Open plugin editor",
                0,
                102,
                120,
                138,
                150,
                26,
            );
            if B::ANALYZER {
                self.data.analysis_button.set(child(
                    hwnd,
                    "BUTTON",
                    "Analyze: Off",
                    0,
                    106,
                    280,
                    138,
                    110,
                    26,
                ));
                self.data.analysis_label.set(child(
                    hwnd,
                    "STATIC",
                    "Analyzer off",
                    0,
                    0,
                    12,
                    204,
                    494,
                    22,
                ));
            }
            self.data.label.set(child(
                hwnd,
                "STATIC",
                &self.data.backend.status(),
                0,
                0,
                12,
                if B::ANALYZER { 176 } else { 184 },
                494,
                30,
            ));
            SetTimer(hwnd, 1, 500, null());
        }
        self.data.backend.scan_classes();
        self.data.auto_open.set(true);
        self.data.catalog_revision.set(0);
        self.data.backend.scan_catalog();
        kResultOk
    }
    unsafe fn removed(&self) -> tresult {
        let hwnd = self.window.replace(null_mut());
        if !hwnd.is_null() {
            unsafe {
                DestroyWindow(hwnd);
            }
        }
        self.class.borrow_mut().take();
        self.data.classes.borrow_mut().clear();
        kResultOk
    }
    unsafe fn onWheel(&self, _: f32) -> tresult {
        kResultFalse
    }
    unsafe fn onKeyDown(&self, _: u16, _: i16, _: i16) -> tresult {
        kResultFalse
    }
    unsafe fn onKeyUp(&self, _: u16, _: i16, _: i16) -> tresult {
        kResultFalse
    }
    unsafe fn getSize(&self, r: *mut ViewRect) -> tresult {
        if r.is_null() {
            return kInvalidArgument;
        }
        unsafe {
            *r = ViewRect {
                left: 0,
                top: 0,
                right: self.size().0,
                bottom: self.size().1,
            };
        }
        kResultOk
    }
    unsafe fn onSize(&self, _: *mut ViewRect) -> tresult {
        kResultOk
    }
    unsafe fn onFocus(&self, _: TBool) -> tresult {
        kResultOk
    }
    unsafe fn setFrame(&self, frame: *mut IPlugFrame) -> tresult {
        *self.data.frame.borrow_mut() =
            unsafe { super::ComRef::from_raw(frame) }.map(|f| f.to_com_ptr());
        kResultOk
    }
    unsafe fn canResize(&self) -> tresult {
        kResultFalse
    }
    unsafe fn checkSizeConstraint(&self, r: *mut ViewRect) -> tresult {
        if r.is_null() {
            return kInvalidArgument;
        }
        unsafe {
            (*r).right = (*r).left + self.size().0;
            (*r).bottom = (*r).top + self.size().1;
        }
        kResultOk
    }
}
pub fn create<B: Backend>(backend: Arc<B>) -> *mut IPlugView {
    let editor = ComWrapper::new(Editor {
        data: Box::new(Data {
            size: Cell::new((360, 44)),
            view: Cell::new(null_mut()),
            frame: std::cell::RefCell::new(None),
            opening_ticks: Cell::new(0),
            compact: backend.selected_class().is_some(),
            backend,
            edit: Cell::new(null_mut()),
            label: Cell::new(null_mut()),
            analysis_button: Cell::new(null_mut()),
            analysis_label: Cell::new(null_mut()),
            combo: Cell::new(null_mut()),
            catalog_combo: Cell::new(null_mut()),
            auto_open: Cell::new(true),
            catalog_revision: Cell::new(0),
            catalog: std::cell::RefCell::new(Vec::new()),
            classes: std::cell::RefCell::new(Vec::new()),
        }),
        window: Cell::new(null_mut()),
        class: std::cell::RefCell::new(None),
    });
    let ptr = editor.to_com_ptr::<IPlugView>().unwrap().into_raw();
    editor.data.view.set(ptr);
    ptr
}

struct GainData<B: Backend> {
    backend: Arc<B>,
    handler: Option<super::ComPtr<super::IComponentHandler>>,
    label: Cell<Hwnd>,
}

unsafe extern "system" fn gain_proc<B: Backend>(
    hwnd: Hwnd,
    msg: u32,
    w: Wparam,
    l: Lparam,
) -> isize {
    if msg == 0x0081 && l != 0 {
        let cs = unsafe { &*(l as *const CreateStruct) };
        unsafe {
            SetWindowLongPtrW(hwnd, USERDATA, cs.params as isize);
        }
    }
    let data = unsafe { GetWindowLongPtrW(hwnd, USERDATA) } as *const GainData<B>;
    if !data.is_null() {
        let d = unsafe { &*data };
        if msg == 0x0111 {
            let delta = match w & 0xffff {
                201 => 0.1,
                202 => -0.1,
                _ => return 0,
            };
            let value = (d.backend.get_param(0) + delta).clamp(0.0, 1.0);
            d.backend.set_param(0, value);
            if let Some(handler) = &d.handler {
                use vst3::Steinberg::Vst::IComponentHandlerTrait;
                unsafe {
                    handler.beginEdit(0);
                    handler.performEdit(0, value);
                    handler.endEdit(0);
                }
            }
            let text = wide(&format!("Gain {:.2}", value));
            unsafe {
                SetWindowTextW(d.label.get(), text.as_ptr());
            }
            return 0;
        }
        if msg == 0x0113 {
            let text = wide(&format!("Gain {:.2}", d.backend.get_param(0)));
            unsafe {
                SetWindowTextW(d.label.get(), text.as_ptr());
            }
            return 0;
        }
        if msg == 0x0002 {
            unsafe {
                KillTimer(hwnd, 1);
                SetWindowLongPtrW(hwnd, USERDATA, 0);
            }
        }
    }
    unsafe { DefWindowProcW(hwnd, msg, w, l) }
}

struct GainEditor<B: Backend> {
    data: Box<GainData<B>>,
    window: Cell<Hwnd>,
    class: std::cell::RefCell<Option<WindowClass>>,
}
impl<B: Backend> Class for GainEditor<B> {
    type Interfaces = (IPlugView,);
}
impl<B: Backend> Drop for GainEditor<B> {
    fn drop(&mut self) {
        let hwnd = self.window.get();
        if !hwnd.is_null() {
            unsafe {
                DestroyWindow(hwnd);
            }
        }
    }
}
impl<B: Backend> IPlugViewTrait for GainEditor<B> {
    unsafe fn isPlatformTypeSupported(&self, p: FIDString) -> tresult {
        if p.is_null() {
            return kInvalidArgument;
        }
        if unsafe { CStr::from_ptr(p) } == c"HWND" {
            kResultTrue
        } else {
            kResultFalse
        }
    }
    unsafe fn attached(&self, parent: *mut c_void, p: FIDString) -> tresult {
        if parent.is_null()
            || !self.window.get().is_null()
            || unsafe { self.isPlatformTypeSupported(p) } != kResultTrue
        {
            return kResultFalse;
        }
        let Some(class) = WindowClass::register(gain_proc::<B>, 6usize as Hwnd) else {
            return kResultFalse;
        };
        let hwnd = unsafe {
            CreateWindowExW(
                0,
                class.name(),
                null(),
                0x50000000,
                0,
                0,
                250,
                90,
                parent,
                null_mut(),
                class.instance(),
                (&*self.data as *const GainData<B>).cast_mut().cast(),
            )
        };
        if hwnd.is_null() {
            return kResultFalse;
        }
        self.window.set(hwnd);
        *self.class.borrow_mut() = Some(class);
        unsafe {
            self.data
                .label
                .set(child(hwnd, "STATIC", "Gain", 0, 0, 12, 12, 120, 22));
            child(hwnd, "BUTTON", "-", 0, 202, 12, 42, 48, 26);
            child(hwnd, "BUTTON", "+", 0, 201, 66, 42, 48, 26);
            SetTimer(hwnd, 1, 200, null());
        }
        kResultOk
    }
    unsafe fn removed(&self) -> tresult {
        let hwnd = self.window.replace(null_mut());
        if !hwnd.is_null() {
            unsafe {
                DestroyWindow(hwnd);
            }
        }
        self.class.borrow_mut().take();
        kResultOk
    }
    unsafe fn onWheel(&self, _: f32) -> tresult {
        kResultFalse
    }
    unsafe fn onKeyDown(&self, _: u16, _: i16, _: i16) -> tresult {
        kResultFalse
    }
    unsafe fn onKeyUp(&self, _: u16, _: i16, _: i16) -> tresult {
        kResultFalse
    }
    unsafe fn getSize(&self, r: *mut ViewRect) -> tresult {
        if r.is_null() {
            return kInvalidArgument;
        }
        unsafe {
            *r = ViewRect {
                left: 0,
                top: 0,
                right: 250,
                bottom: 90,
            };
        }
        kResultOk
    }
    unsafe fn onSize(&self, _: *mut ViewRect) -> tresult {
        kResultOk
    }
    unsafe fn onFocus(&self, _: TBool) -> tresult {
        kResultOk
    }
    unsafe fn setFrame(&self, _: *mut IPlugFrame) -> tresult {
        kResultOk
    }
    unsafe fn canResize(&self) -> tresult {
        kResultFalse
    }
    unsafe fn checkSizeConstraint(&self, r: *mut ViewRect) -> tresult {
        if r.is_null() {
            return kInvalidArgument;
        }
        unsafe {
            (*r).right = (*r).left + 250;
            (*r).bottom = (*r).top + 90;
        }
        kResultOk
    }
}

pub fn create_gain<B: Backend>(
    backend: Arc<B>,
    handler: Option<super::ComPtr<super::IComponentHandler>>,
) -> *mut IPlugView {
    ComWrapper::new(GainEditor {
        data: Box::new(GainData {
            backend,
            handler,
            label: Cell::new(null_mut()),
        }),
        window: Cell::new(null_mut()),
        class: std::cell::RefCell::new(None),
    })
    .to_com_ptr::<IPlugView>()
    .unwrap()
    .into_raw()
}
