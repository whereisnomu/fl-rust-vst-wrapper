//! Persistent wrapper state and isolated host integration.
use std::path::PathBuf;

pub fn plugin_host(worker: impl Into<PathBuf>) -> vst_audio::Host {
    let worker = worker.into();
    let host = vst_audio::Host::new(worker.clone());
    #[cfg(all(windows, target_arch = "x86_64"))]
    {
        let x86 = worker.with_file_name("fl-wrapper-worker-x86.exe");
        if x86.is_file() {
            return host.with_worker(vst_audio::Architecture::X86, x86);
        }
    }
    host
}
mod analysis;
pub use analysis::SignalStats;
mod catalog;
mod class_cache;
mod export;
pub use class_cache::scan_classes_cached;
pub use export::{ExportError, ExportFailure};
mod host;
#[cfg(windows)]
pub mod menu_session;
pub use host::{MAX_PARAMS, ShutdownObserver, WrapperEngine};

const MAGIC: &[u8; 5] = b"FLRW\x02";
const MAX_PATH: usize = 32768;
pub const MAX_STATE: usize = 64 * 1024 * 1024;

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Preset {
    pub plugin: PathBuf,
    pub class_id: Option<[u8; 16]>,
    pub state: Vec<u8>,
}
impl Preset {
    pub fn encode(&self) -> Result<Vec<u8>, &'static str> {
        let path = self.plugin.to_str().ok_or("path is not UTF-8")?.as_bytes();
        if path.len() > MAX_PATH || self.state.len() > MAX_STATE {
            return Err("preset exceeds size limit");
        }
        let mut bytes = Vec::with_capacity(30 + path.len() + self.state.len());
        bytes.extend_from_slice(MAGIC);
        bytes.extend_from_slice(&(path.len() as u32).to_le_bytes());
        bytes.extend_from_slice(&(self.state.len() as u32).to_le_bytes());
        bytes.push(u8::from(self.class_id.is_some()));
        bytes.extend_from_slice(&self.class_id.unwrap_or([0; 16]));
        bytes.extend_from_slice(path);
        bytes.extend_from_slice(&self.state);
        Ok(bytes)
    }
    pub fn decode(bytes: &[u8]) -> Result<Self, &'static str> {
        if bytes.len() < 13 || &bytes[..4] != b"FLRW" || !matches!(bytes[4], 1 | 2) {
            return Err("invalid preset header");
        }
        let path_len = u32::from_le_bytes(bytes[5..9].try_into().unwrap()) as usize;
        let state_len = u32::from_le_bytes(bytes[9..13].try_into().unwrap()) as usize;
        let (header, class_id) = if bytes[4] == 1 {
            (13, None)
        } else {
            if bytes.len() < 30 || bytes[13] > 1 {
                return Err("invalid class identifier");
            }
            (
                30,
                if bytes[13] == 1 {
                    Some(bytes[14..30].try_into().unwrap())
                } else {
                    None
                },
            )
        };
        if path_len > MAX_PATH
            || state_len > MAX_STATE
            || bytes.len() != header + path_len + state_len
        {
            return Err("invalid preset length");
        }
        let path =
            std::str::from_utf8(&bytes[header..header + path_len]).map_err(|_| "invalid path")?;
        if path.contains('\0') {
            return Err("invalid path");
        }
        Ok(Self {
            plugin: PathBuf::from(path),
            class_id,
            state: bytes[header + path_len..].to_vec(),
        })
    }
}
