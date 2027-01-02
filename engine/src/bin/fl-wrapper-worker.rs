#[cfg(windows)]
#[link(name = "ole32")]
unsafe extern "system" {
    fn OleInitialize(reserved: *mut std::ffi::c_void) -> i32;
    fn OleUninitialize();
}

fn main() {
    #[cfg(windows)]
    if std::env::args_os().nth(1).as_deref() == Some(std::ffi::OsStr::new("--menu-session")) {
        if let Some(pid) = std::env::args_os()
            .nth(2)
            .and_then(|v| v.to_str()?.parse().ok())
        {
            fl_engine::menu_session::wait_for_exit(pid);
        }
        return;
    }
    // OLE drag-and-drop requires an STA on the native editor thread.
    #[cfg(windows)]
    let initialized = unsafe { OleInitialize(std::ptr::null_mut()) } >= 0;
    vst_audio_worker_runtime::host::main();
    #[cfg(windows)]
    if initialized {
        unsafe { OleUninitialize() };
    }
}
