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
    fn GetCapture() -> Hwnd;
    fn ReleaseCapture() -> i32;
    fn GetFocus() -> Hwnd;
    fn SetFocus(hwnd: Hwnd) -> Hwnd;
    fn GetParent(hwnd: Hwnd) -> Hwnd;
    fn IsChild(parent: Hwnd, child: Hwnd) -> i32;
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
    fn IsWindowVisible(hwnd: Hwnd) -> i32;
    fn ShowWindow(hwnd: Hwnd, cmd: i32) -> i32;
    fn SetScrollRange(hwnd: Hwnd, bar: i32, min: i32, max: i32, redraw: i32) -> i32;
    fn SetScrollPos(hwnd: Hwnd, bar: i32, pos: i32, redraw: i32) -> i32;
    fn EnableWindow(hwnd: Hwnd, enable: i32) -> i32;
}
#[link(name = "kernel32")]
unsafe extern "system" {
    fn GetModuleHandleW(name: *const u16) -> Hwnd;
}
fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(Some(0)).collect()
}
fn parameter_caption<'a>(warning: Option<&'a str>, error: Option<&'a str>, fallback: &'a str) -> &'a str {
    warning.or(error).unwrap_or(fallback)
}
fn compact_parameter_error(error: &str) -> String {
    let number = error.strip_prefix("Parameter ").and_then(|s| s.split_once(':')).map(|(n, _)| n);
    match number.filter(|n| !n.is_empty() && n.bytes().all(|c| c.is_ascii_digit())) {
        Some(n) => format!("Param {n} failed"),
        None => "Parameter failed".into(),
    }
}
const USERDATA: i32 = -21;

// Hiding a panel removes it from hit testing but can leave a descendant
// holding mouse capture. Only touch input owned by this view on this queue.
unsafe fn relinquish_input(hwnd: Hwnd, msg: u32, w: Wparam) {
    const WM_SHOWWINDOW: u32 = 0x18;
    const WM_DESTROY: u32 = 2;
    if msg == WM_DESTROY || (msg == WM_SHOWWINDOW && w == 0) {
        unsafe {
            let inside = |target| target == hwnd || IsChild(hwnd, target) != 0;
            if inside(GetCapture()) {
                ReleaseCapture();
            }
            if inside(GetFocus()) {
                SetFocus(GetParent(hwnd));
            }
        }
    }
}

struct Data<B: Backend> {
    window: Cell<Hwnd>,
    backend: Arc<B>,
    edit: Cell<Hwnd>,
    label: Cell<Hwnd>,
    retry: Cell<Hwnd>,
    analysis_button: Cell<Hwnd>,
    analysis_label: Cell<Hwnd>,
    combo: Cell<Hwnd>,
    catalog_combo: Cell<Hwnd>,
    compact: bool,
    parameters: Cell<bool>,
    handler: Option<super::ComPtr<super::IComponentHandler>>,
    slider: Cell<Hwnd>,
    slots: std::cell::RefCell<Vec<(u32, String)>>,
    opening_ticks: Cell<u8>,
    size: Cell<(i32, i32)>,
    view: Cell<*mut IPlugView>,
    frame: std::cell::RefCell<Option<super::ComPtr<IPlugFrame>>>,
    editor_worker: Cell<Option<u32>>,
    footer_width: Cell<i32>,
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
impl<B: Backend> Data<B> {
    // Keep FL's current view rectangle when recovering a failed native
    // editor. The original loading panel may be only 360 x 44.
    unsafe fn show_parameters(&self, hwnd: Hwnd, reuse_footer: bool) {
        self.parameters.set(true);
        self.auto_open.set(false);
        let small = self.size.get().0 < 460 || self.size.get().1 < 122;
        let (x, y, width, sx, sy, sw, sh, footer) = if small {
            (0, 0, 178, 182, 0, 178, 22, 22)
        } else {
            (12, 12, 436, 12, 52, 436, 24, 90)
        };
        unsafe {
            self.combo.set(child(
                hwnd, "COMBOBOX", "", 0x00210003, 108, x, y, width, 270,
            ));
            self.slider
                .set(child(hwnd, "SCROLLBAR", "", 0x10000, 109, sx, sy, sw, sh));
            SetScrollRange(self.slider.get(), 2, 0, 1000, 0);
            if reuse_footer {
                SetWindowTextW(self.retry.get(), wide("Retry").as_ptr());
                MoveWindow(
                    self.label.get(),
                    x,
                    footer,
                    if small { 284 } else { 352 },
                    22,
                    1,
                );
                MoveWindow(
                    self.retry.get(),
                    if small { 284 } else { 370 },
                    footer,
                    76,
                    22,
                    1,
                );
            } else {
                self.label.set(child(
                    hwnd,
                    "STATIC",
                    "",
                    0,
                    110,
                    x,
                    footer,
                    if small { 284 } else { 352 },
                    22,
                ));
                self.retry.set(child(
                    hwnd,
                    "BUTTON",
                    "Retry",
                    0,
                    107,
                    if small { 284 } else { 370 },
                    footer,
                    76,
                    22,
                ));
            }
            self.slots.borrow_mut().clear();
            self.refresh_parameters();
            SetTimer(hwnd, 1, 200, null());
        }
    }

    fn selected_slot(&self) -> Option<u32> {
        let index = unsafe { SendMessageW(self.combo.get(), 0x0147, 0, 0) };
        self.slots.borrow().get(index as usize).map(|entry| entry.0)
    }

    unsafe fn refresh_parameters(&self) {
        let status = self.backend.status();
        let running = status == "Running";
        let slots: Vec<_> = self
            .backend
            .parameter_names()
            .into_iter()
            .take(B::PARAMS)
            .enumerate()
            .filter(|(_, name)| !name.is_empty())
            .map(|(id, name)| (id as u32, name))
            .collect();
        let combo = self.combo.get();
        unsafe {
            if slots != *self.slots.borrow() {
                let previous = self.selected_slot();
                SendMessageW(combo, 0x014b, 0, 0);
                for (_, name) in &slots {
                    SendMessageW(combo, 0x0143, 0, wide(name).as_ptr() as isize);
                }
                let selected = slots
                    .iter()
                    .position(|s| Some(s.0) == previous)
                    .unwrap_or(0);
                SendMessageW(combo, 0x014e, selected, 0);
                *self.slots.borrow_mut() = slots;
            }
            let slot = self.selected_slot().filter(|_| running);
            EnableWindow(self.slider.get(), slot.is_some() as i32);
            let caption = if let Some(id) = slot {
                let value = self.backend.get_param(id);
                SetScrollPos(self.slider.get(), 2, (1000.0 * value).round() as i32, 1);
                format!("(Rust)   Parameters     {:.1} %", 100.0 * value)
            } else if running {
                "(Rust)   Waiting for parameters".into()
            } else {
                status
            };
            let warning = self.backend.export_warning();
            let error = self.backend.parameter_error();
            SetWindowTextW(
                self.label.get(),
                wide(parameter_caption(warning.as_deref(), error.as_deref(), &caption)).as_ptr(),
            );
            ShowWindow(
                self.retry.get(),
                if caption.starts_with("Load failed") || caption.starts_with("Worker failed") {
                    4
                } else {
                    0
                },
            );
        }
    }

    unsafe fn scroll(&self, w: usize) {
        use vst3::Steinberg::Vst::IComponentHandlerTrait;
        let Some(id) = self.selected_slot() else {
            return;
        };
        if self.backend.status() != "Running" {
            return;
        }
        let old = self.backend.get_param(id);
        let value = match w & 0xffff {
            0 => old - 0.01,
            1 => old + 0.01,
            2 => old - 0.1,
            3 => old + 0.1,
            4 | 5 => ((w >> 16) & 0xffff) as f64 / 1000.0,
            6 => 0.0,
            7 => 1.0,
            _ => return,
        }
        .clamp(0.0, 1.0);
        if old == value {
            return;
        }
        self.backend.set_param(id, value);
        unsafe { self.refresh_parameters() };
        if let Some(handler) = self.handler.clone() {
            unsafe {
                handler.beginEdit(id);
                handler.performEdit(id, value);
                handler.endEdit(id);
            }
        }
    }
}

#[cfg(test)]
mod caption_tests {
    use super::{compact_parameter_error, parameter_caption};

    #[test]
    fn parameter_editor_shows_error_without_hiding_export_warning() {
        assert_eq!(parameter_caption(None, Some("Parameter 1: rejected"), "Running"), "Parameter 1: rejected");
        assert_eq!(parameter_caption(Some("Export warning"), Some("Parameter 1: rejected"), "Running"), "Export warning");
        assert_eq!(parameter_caption(None, None, "Running"), "Running");
    }
    #[test]
    fn compact_parameter_failure_is_readable() {
        assert_eq!(compact_parameter_error("Parameter 1: VST 3 setParamNormalized: -2147024809"), "Param 1 failed");
        assert_eq!(compact_parameter_error("unexpected"), "Parameter failed");
    }
}
unsafe extern "system" fn wndproc<B: Backend>(hwnd: Hwnd, msg: u32, w: Wparam, l: Lparam) -> isize {
    if msg == 0x0081 && l != 0 {
        let cs = unsafe { &*(l as *const CreateStruct) };
        unsafe {
            SetWindowLongPtrW(hwnd, USERDATA, cs.params as isize);
        }
    }
    unsafe { relinquish_input(hwnd, msg, w) };
    let data = unsafe { GetWindowLongPtrW(hwnd, USERDATA) } as *const Data<B>;
    if !data.is_null() {
        let d = unsafe { &*data };
        if d.parameters.get() {
            match msg {
                0x0113 => {
                    unsafe { d.refresh_parameters() };
                    return 0;
                }
                0x0114 if l as Hwnd == d.slider.get() => {
                    unsafe { d.scroll(w) };
                    return 0;
                }
                0x0111 => {
                    match w & 0xffff {
                        107 => {
                            d.backend.retry_load();
                        }
                        108 if w >> 16 == 1 => unsafe { d.refresh_parameters() },
                        _ => {}
                    }
                    return 0;
                }
                _ => {}
            }
        }
        if d.compact && msg == 0x0018 && w == 0 && !d.auto_open.replace(true) {
            d.backend.close_editor();
        }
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
                107 if d.compact => {
                    if d.backend.retry_load() {
                        if d.backend.parameter_editor() {
                            unsafe { d.show_parameters(hwnd, true) };
                        } else {
                            d.auto_open.set(true);
                        }
                    } else if d.backend.status() == "Running"
                        && d.backend.embed(hwnd as usize as u64)
                    {
                        d.auto_open.set(false);
                    }
                }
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
            let warning = d.backend.export_warning();
            if d.compact {
                if d.backend.parameter_editor() {
                    if status.starts_with("Worker failed") {
                        unsafe {
                            SetWindowTextW(
                                d.label.get(),
                                wide(
                                    warning
                                        .as_deref()
                                        .unwrap_or("Editor failed. Use parameters"),
                                )
                                .as_ptr(),
                            );
                            SetWindowTextW(d.retry.get(), wide("Recover").as_ptr());
                            ShowWindow(d.retry.get(), 4);
                        }
                    } else if status == "Running" || status.starts_with("Load failed:") {
                        unsafe { d.show_parameters(hwnd, true) };
                    }
                    return 0;
                }
                let visible = unsafe { IsWindowVisible(hwnd) } != 0;
                // setupProcessing or state restore can replace the worker while the view stays attached.
                let worker = d.backend.editor_worker();
                if worker.is_some() && worker != d.editor_worker.get() {
                    d.auto_open.set(true);
                }
                if !visible && !d.auto_open.replace(true) {
                    d.backend.close_editor();
                }
                if visible
                    && status == "Running"
                    && worker.is_some()
                    && d.auto_open.get()
                    && d.backend.embed(hwnd as usize as u64)
                {
                    d.editor_worker.set(worker);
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
                                    MoveWindow(d.label.get(), 0, h - 22, (w - 76).max(1), 22, 1);
                                    MoveWindow(d.retry.get(), (w - 76).max(0), h - 22, 76, 22, 1);
                                    d.footer_width.set(0);
                                }
                            }
                        }
                    }
                }
                let error = d.backend.editor_error();
                let parameter_error = d.backend.parameter_error();
                let short_parameter_error = parameter_error.as_deref().map(compact_parameter_error);
                let fallback = if status == "Running" {
                    error.as_deref().or(short_parameter_error.as_deref()).unwrap_or("(Rust)")
                } else {
                    &status
                };
                let caption = wide(warning.as_deref().unwrap_or(fallback));
                let show_retry = (error.is_some() && status == "Running")
                    || status.starts_with("Load failed:") || status.starts_with("Worker failed");
                let (w, h) = d.size.get();
                let label_width = if show_retry { (w - 76).max(1) } else { w.max(1) };
                unsafe {
                    if d.footer_width.replace(label_width) != label_width {
                        MoveWindow(d.label.get(), 0, h - 22, label_width, 22, 1);
                    }
                    SetWindowTextW(d.label.get(), caption.as_ptr());
                    ShowWindow(
                        d.retry.get(),
                        if show_retry { 4 } else { 0 },
                    );
                }
                return 0;
            }
            if status == "Running" && d.auto_open.replace(false) {
                d.backend.open_editor();
            }
            let error = d.backend.editor_error();
            let parameter_error = d.backend.parameter_error();
            let text = wide(warning.as_deref().or(error.as_deref()).or(parameter_error.as_deref()).unwrap_or(&status));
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
            d.window.set(null_mut());
            if d.compact && !d.parameters.get() {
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
        let hwnd = self.data.window.get();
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
            || !self.data.window.get().is_null()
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
        self.data.window.set(hwnd);
        *self.class.borrow_mut() = Some(class);
        if self.data.parameters.get() {
            unsafe { self.data.show_parameters(hwnd, false) };
            return kResultOk;
        }
        if self.data.compact {
            self.data.auto_open.set(true);
            unsafe {
                self.data.label.set(child(
                    hwnd,
                    "STATIC",
                    "(Rust)",
                    1,
                    110,
                    0,
                    self.size().1 - 22,
                    (self.size().0 - 76).max(1),
                    22,
                ));
                self.data.retry.set(child(
                    hwnd,
                    "BUTTON",
                    "Retry",
                    0,
                    107,
                    self.size().0 - 76,
                    self.size().1 - 22,
                    76,
                    22,
                ));
                ShowWindow(self.data.retry.get(), 0);
                // Poll quickly while attaching, then return to the idle resize cadence.
                self.data.opening_ticks.set(125);
                SetTimer(hwnd, 1, 16, null());
            }
            // FL may defer WM_TIMER until the rest of the project is loaded.
            // Queue the editor as soon as both the parent HWND and worker exist.
            let worker = self.data.backend.editor_worker();
            if worker.is_some()
                && unsafe { IsWindowVisible(hwnd) } != 0
                && self.data.backend.status() == "Running"
                && self.data.backend.embed(hwnd as usize as u64)
            {
                self.data.editor_worker.set(worker);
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
                110,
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
        let hwnd = self.data.window.replace(null_mut());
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
pub fn create<B: Backend>(
    backend: Arc<B>,
    handler: Option<super::ComPtr<super::IComponentHandler>>,
) -> *mut IPlugView {
    let parameters = backend.parameter_editor();
    let editor = ComWrapper::new(Editor {
        data: Box::new(Data {
            window: Cell::new(null_mut()),
            size: Cell::new(if parameters { (460, 122) } else { (360, 44) }),
            parameters: Cell::new(parameters),
            handler,
            slider: Cell::new(null_mut()),
            slots: std::cell::RefCell::new(Vec::new()),
            view: Cell::new(null_mut()),
            frame: std::cell::RefCell::new(None),
            opening_ticks: Cell::new(0),
            // VST2 presets have a module path but no VST3 class ID.
            compact: backend.selected_class().is_some()
                || std::path::Path::new(&backend.plugin_path())
                    .extension()
                    .is_some_and(|ext| ext.eq_ignore_ascii_case("dll")),
            backend,
            edit: Cell::new(null_mut()),
            label: Cell::new(null_mut()),
            retry: Cell::new(null_mut()),
            analysis_button: Cell::new(null_mut()),
            analysis_label: Cell::new(null_mut()),
            combo: Cell::new(null_mut()),
            catalog_combo: Cell::new(null_mut()),
            editor_worker: Cell::new(None),
            footer_width: Cell::new(0),
            auto_open: Cell::new(true),
            catalog_revision: Cell::new(0),
            catalog: std::cell::RefCell::new(Vec::new()),
            classes: std::cell::RefCell::new(Vec::new()),
        }),
        class: std::cell::RefCell::new(None),
    });
    let ptr = editor.to_com_ptr::<IPlugView>().unwrap().into_raw();
    editor.data.view.set(ptr);
    ptr
}

struct GainData<B: Backend> {
    window: Cell<Hwnd>,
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
    unsafe { relinquish_input(hwnd, msg, w) };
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
            d.window.set(null_mut());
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
    class: std::cell::RefCell<Option<WindowClass>>,
}
impl<B: Backend> Class for GainEditor<B> {
    type Interfaces = (IPlugView,);
}
impl<B: Backend> Drop for GainEditor<B> {
    fn drop(&mut self) {
        let hwnd = self.data.window.get();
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
            || !self.data.window.get().is_null()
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
        self.data.window.set(hwnd);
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
        let hwnd = self.data.window.replace(null_mut());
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
            window: Cell::new(null_mut()),
            backend,
            handler,
            label: Cell::new(null_mut()),
        }),
        class: std::cell::RefCell::new(None),
    })
    .to_com_ptr::<IPlugView>()
    .unwrap()
    .into_raw()
}
