//! A single wait per FL process, without a Windows login task or menu polling.
use std::ffi::c_void;
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::OnceLock;

type Handle = *mut c_void;

#[link(name = "kernel32")]
unsafe extern "system" {
    fn OpenProcess(access: u32, inherit: i32, pid: u32) -> isize;
    fn QueryFullProcessImageNameW(
        process: Handle,
        flags: u32,
        buffer: *mut u16,
        len: *mut u32,
    ) -> i32;
    fn WaitForSingleObject(handle: Handle, timeout: u32) -> u32;
    fn CreateMutexW(attributes: Handle, owner: i32, name: *const u16) -> Handle;
    fn GetLastError() -> u32;
}

fn is_fl(exe: &Path) -> bool {
    exe.file_name().is_some_and(|name| {
        name.eq_ignore_ascii_case("FL64.exe") || name.eq_ignore_ascii_case("FL.exe")
    })
}

fn selected_runtime(app: &Path, marker: &str) -> Option<PathBuf> {
    let exe = Path::new(marker);
    let id = exe
        .parent()?
        .file_name()?
        .to_str()?
        .strip_prefix("runtime-")?;
    if id.len() != 16 || !id.bytes().all(|b| b.is_ascii_hexdigit()) {
        return None;
    }
    let expected = app
        .join(format!("runtime-{id}"))
        .join("FL-Rust-Wrapper-Setup.exe");
    (expected == exe).then_some(expected)
}

fn runtime() -> Option<PathBuf> {
    let root = PathBuf::from(std::env::var_os("LOCALAPPDATA")?).join("FLRustWrapper");
    let marker = std::fs::read_to_string(root.join("active-runtime.txt")).ok()?;
    selected_runtime(&root, &marker).filter(|exe| exe.is_absolute() && exe.is_file())
}

pub(crate) fn start(worker: &Path) {
    static SESSION: OnceLock<()> = OnceLock::new();
    SESSION.get_or_init(|| {
        if std::env::current_exe().is_ok_and(|exe| is_fl(&exe)) && runtime().is_some() {
            let _ = Command::new(worker)
                .arg("--menu-session")
                .arg(std::process::id().to_string())
                .creation_flags(0x08000000)
                .spawn();
        }
    });
}

fn host_process(pid: u32) -> Option<OwnedHandle> {
    use std::os::windows::ffi::OsStringExt;
    // SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION. Retain the handle, never poll a PID.
    let raw = unsafe { OpenProcess(0x101000, 0, pid) } as Handle;
    if raw.is_null() {
        return None;
    }
    let handle = unsafe { OwnedHandle::from_raw_handle(raw) };
    let mut name = vec![0u16; 32768];
    let mut len = name.len() as u32;
    if unsafe { QueryFullProcessImageNameW(raw, 0, name.as_mut_ptr(), &mut len) } == 0 {
        return None;
    }
    let exe = std::ffi::OsString::from_wide(&name[..len as usize]);
    is_fl(Path::new(&exe)).then_some(handle)
}

fn exclusive(pid: u32) -> Option<OwnedHandle> {
    let name: Vec<_> = format!("Local\\FLRustMenuSession-{pid}\0")
        .encode_utf16()
        .collect();
    let raw = unsafe { CreateMutexW(std::ptr::null_mut(), 0, name.as_ptr()) };
    let already_exists = unsafe { GetLastError() } == 183;
    if raw.is_null() {
        return None;
    }
    let mutex = unsafe { OwnedHandle::from_raw_handle(raw) };
    (!already_exists).then_some(mutex)
}

pub fn wait_for_exit(pid: u32) {
    let Some(process) = host_process(pid) else {
        return;
    };
    let Some(_mutex) = exclusive(pid) else { return };
    let Some(exe) = runtime() else { return };
    if unsafe { WaitForSingleObject(process.as_raw_handle(), u32::MAX) } == 0
        && runtime().as_ref() == Some(&exe)
    {
        let _ = Command::new(exe)
            .arg("--sync-once")
            .creation_flags(0x08000000)
            .spawn();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_fl_and_our_installed_runtime() {
        assert!(is_fl(Path::new(r"C:\FL\fl64.EXE")));
        assert!(!is_fl(Path::new("FLPluginScanner.exe")));
        assert!(host_process(std::process::id()).is_none());
        let root = Path::new(r"C:\Test\FLRustWrapper");
        let valid = root.join("runtime-0123456789abcdef/FL-Rust-Wrapper-Setup.exe");
        assert!(selected_runtime(root, valid.to_str().unwrap()).is_some());
        assert!(
            selected_runtime(
                root,
                r"C:\Other\runtime-0123456789abcdef\FL-Rust-Wrapper-Setup.exe"
            )
            .is_none()
        );
        assert!(
            selected_runtime(
                root,
                r"C:\Test\FLRustWrapper\runtime-0123456789abcdef\other.exe"
            )
            .is_none()
        );
    }

    #[test]
    fn instrument_and_effect_share_one_session() {
        let pid = std::process::id();
        let first = exclusive(pid).unwrap();
        assert!(exclusive(pid).is_none());
        drop(first);
        assert!(exclusive(pid).is_some());
    }
}
