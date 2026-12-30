use crate::{
    MAX_STATE, Preset,
    analysis::{Analyzer, Block},
    catalog,
};
use std::{
    cell::UnsafeCell,
    path::PathBuf,
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, AtomicU32, AtomicU64, AtomicUsize, Ordering},
        mpsc,
    },
    thread,
    time::{Duration, Instant},
};
use vst_audio::{
    AudioEndpoint, AudioEvent, BusSelector, Command, Configuration, Controller, EditPhase,
    EventData, HostEvent, Instance, LoadTask, MAX_EVENTS, PluginDescriptor, PluginFormat, Status,
};
use vst_audio_ring::Transport;

pub const MAX_PARAMS: usize = 16;
const MAX_WORKERS: usize = 4;
static WORKERS: AtomicUsize = AtomicUsize::new(0);
static NEXT_TRACE_ID: AtomicU64 = AtomicU64::new(1);
const NONE: u32 = u32::MAX;
// Seven 512-frame quanta plus one reblocking quantum. FL aligned the
// resulting 4096-frame delay in the Kontakt CLI comparison.
const OFFLINE_WINDOW: u32 = 3584;
const QUANTUM_MIN: u32 = 128;
const PARAMETER_PAGE: u16 = 32;

struct Permit;
impl Permit {
    fn acquire() -> Option<Self> {
        let mut count = WORKERS.load(Ordering::Acquire);
        loop {
            if count >= MAX_WORKERS {
                return None;
            }
            match WORKERS.compare_exchange_weak(
                count,
                count + 1,
                Ordering::AcqRel,
                Ordering::Acquire,
            ) {
                Ok(_) => return Some(Self),
                Err(actual) => count = actual,
            }
        }
    }
}
impl Drop for Permit {
    fn drop(&mut self) {
        WORKERS.fetch_sub(1, Ordering::AcqRel);
    }
}

#[derive(Clone)]
struct Desired {
    preset: Preset,
    rate: u32,
    frames: u32,
    offline: bool,
    configured: bool,
}
#[derive(PartialEq)]
struct WarmKey(
    crate::class_cache::Key,
    crate::class_cache::Key,
    Option<[u8; 16]>,
    u32,
    u32,
);
static SPARE: Mutex<Option<(WarmKey, Instance, Permit)>> = Mutex::new(None);
static WARMING: AtomicBool = AtomicBool::new(false);

fn plugin_format(path: &std::path::Path) -> PluginFormat {
    if path
        .extension()
        .is_some_and(|ext| ext.eq_ignore_ascii_case("dll"))
    {
        PluginFormat::Vst2
    } else {
        PluginFormat::Vst3
    }
}

fn warm_key(d: &Desired, worker: &std::path::Path) -> Option<WarmKey> {
    if d.offline
        || !d.preset.state.is_empty()
        || std::env::var_os("FL_WRAPPER_PREWARM").as_deref() != Some(d.preset.plugin.as_os_str())
    {
        return None;
    }
    Some(WarmKey(
        crate::class_cache::key(&d.preset.plugin)?,
        crate::class_cache::key(worker)?,
        d.preset.class_id,
        d.rate,
        d.frames,
    ))
}

fn checkout(key: Option<&WarmKey>) -> Option<(LoadTask, Permit)> {
    let key = key?;
    let mut slot = SPARE.lock().ok()?;
    let (k, i, _) = slot.as_ref()?;
    if k != key || i.status() != Status::Running {
        return None;
    }
    let (_, instance, permit) = slot.take()?;
    Some((LoadTask::completed(instance), permit))
}

// Only pristine workers enter the slot. The pinned background thread owns eviction.
fn prime(key: WarmKey, worker: PathBuf, d: Desired) {
    if WORKERS.load(Ordering::Acquire) >= MAX_WORKERS - 1 || WARMING.swap(true, Ordering::AcqRel) {
        return;
    }
    struct Guard;
    impl Drop for Guard {
        fn drop(&mut self) {
            WARMING.store(false, Ordering::Release);
        }
    }
    let guard = Guard;
    let _ = thread::Builder::new()
        .name("fl-spare".into())
        .spawn(move || {
            let _guard = guard;
            let Some(permit) = Permit::acquire() else {
                return;
            };
            let mut plugin =
                PluginDescriptor::new(d.preset.plugin.clone(), plugin_format(&d.preset.plugin));
            plugin.class_id = d.preset.class_id;
            let mut trace = Trace::new();
            trace.event("prime_started");
            let Ok(instance) = crate::plugin_host(worker).spawn(&plugin, &config(&d), None) else {
                trace.event("prime_failed");
                return;
            };
            let ctl = instance.controller();
            trace.event(format_args!("prime_ready pid={}", ctl.worker_pid()));
            *SPARE.lock().unwrap() = Some((key, instance, permit));
            let start = Instant::now();
            loop {
                thread::sleep(Duration::from_millis(25));
                let mut slot = SPARE.lock().unwrap();
                if slot.is_none() {
                    return;
                }
                if start.elapsed() >= Duration::from_secs(8)
                    || WORKERS.load(Ordering::Acquire) >= MAX_WORKERS
                    || ctl.status() != Status::Running
                {
                    let (_, i, _permit) = slot.take().unwrap();
                    drop(slot);
                    drop(i);
                    while ctl.status() != Status::Stopped {
                        thread::sleep(Duration::from_millis(25));
                    }
                    trace.event("prime_evicted");
                    return;
                }
            }
        });
}
struct Shared {
    analyzer: Arc<Analyzer>,
    desired: Mutex<Desired>,
    revision: AtomicU64,
    closing: AtomicBool,
    stopped: AtomicBool,
    ready: AtomicBool,
    parameters_ready: AtomicBool,
    worker_pid: AtomicU32,
    latency: AtomicU32,
    ids: [AtomicU32; MAX_PARAMS],
    values: [AtomicU64; MAX_PARAMS],
    pending: [AtomicBool; MAX_PARAMS],
    staged: [AtomicBool; MAX_PARAMS],
    status: Mutex<String>,
    dirty: AtomicBool,
    classes: Mutex<Vec<([u8; 16], String)>>,
    catalog: Mutex<Vec<String>>,
    catalog_scanning: AtomicBool,
    catalog_revision: AtomicU64,
    names: Mutex<Vec<String>>,
    edits: Mutex<Vec<(u32, EditPhase, f64)>>,
    processed_blocks: AtomicU64,
    fallback_blocks: AtomicU64,
    invalid_blocks: AtomicU64,
}
enum UiCommand {
    Editor,
    EditorIn(vst_audio::ParentWindow),
    CloseEditor,
    Snapshot(mpsc::SyncSender<Vec<u8>>),
    Scan,
}
struct Ready {
    revision: u64,
    endpoint: AudioEndpoint,
}
struct AudioState {
    analysis_tx: rtrb::Producer<Block>,
    incoming: rtrb::Consumer<Ready>,
    retired: rtrb::Producer<Ready>,
    active: Option<Ready>,
    events: Vec<AudioEvent>,
    zero: Vec<f32>,
    aux: [Vec<f32>; 2],
    offline_revision: Option<u64>,
    offline_failed: bool,
    position: i64,
}

/// Audio calls for one instance must be serialized by the host, as required by VST3.
/// Control and worker ownership stay on the control thread.
pub struct WrapperEngine {
    shared: Arc<Shared>,
    commands: mpsc::SyncSender<UiCommand>,
    audio: UnsafeCell<AudioState>,
}
/// Observes background shutdown without holding the audio endpoint alive.
#[derive(Clone)]
pub struct ShutdownObserver(Arc<Shared>);
impl ShutdownObserver {
    pub fn is_stopped(&self) -> bool {
        self.0.stopped.load(Ordering::Acquire)
    }
}
// The audio cell is touched only by the serialized VST3 process callback.
unsafe impl Sync for WrapperEngine {}

fn quantum(frames: u32) -> u32 {
    let mut q = QUANTUM_MIN;
    while frames.div_ceil(q) > 8 {
        q *= 2;
    }
    q
}
fn pipeline(frames: u32) -> u32 {
    let q = quantum(frames);
    (callback_window(frames).div_ceil(q) + 1) * q
}
// Some hosts deliver several small callbacks in a burst. Reserve space for
// 512 frames even when the advertised callback size is smaller.
fn callback_window(frames: u32) -> u32 {
    frames.max(512)
}
fn status(shared: &Shared, text: impl Into<String>) {
    *shared.status.lock().unwrap_or_else(|e| e.into_inner()) = text.into();
}
fn change(shared: &Shared, update: impl FnOnce(&mut Desired)) {
    let mut desired = shared.desired.lock().unwrap_or_else(|e| e.into_inner());
    update(&mut desired);
    shared.ready.store(false, Ordering::Release);
    shared.parameters_ready.store(false, Ordering::Release);
    shared.worker_pid.store(0, Ordering::Release);
    for id in &shared.ids {
        id.store(NONE, Ordering::Release);
    }
    shared
        .names
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .clear();
    shared.revision.fetch_add(1, Ordering::AcqRel);
}

impl WrapperEngine {
    pub fn new() -> Self {
        let plugin = std::env::var_os("FL_WRAPPER_PLUGIN")
            .map(PathBuf::from)
            .unwrap_or_default();
        let class_id = std::env::var("FL_WRAPPER_CLASS_ID").ok().and_then(|s| {
            if s.len() != 32 || !s.is_ascii() {
                return None;
            }
            let mut id = [0; 16];
            for (i, b) in id.iter_mut().enumerate() {
                *b = u8::from_str_radix(&s[i * 2..i * 2 + 2], 16).ok()?;
            }
            Some(id)
        });
        let (analyzer, analysis_tx, analysis_rx) = Analyzer::new();
        let shared = Arc::new(Shared {
            analyzer,
            desired: Mutex::new(Desired {
                preset: Preset {
                    plugin,
                    class_id,
                    state: Vec::new(),
                },
                rate: 48000,
                frames: 512,
                offline: false,
                configured: false,
            }),
            revision: AtomicU64::new(1),
            closing: AtomicBool::new(false),
            stopped: AtomicBool::new(false),
            ready: AtomicBool::new(false),
            parameters_ready: AtomicBool::new(false),
            worker_pid: AtomicU32::new(0),
            latency: AtomicU32::new(pipeline(512)),
            ids: std::array::from_fn(|_| AtomicU32::new(NONE)),
            values: std::array::from_fn(|_| AtomicU64::new(1.0f64.to_bits())),
            pending: std::array::from_fn(|_| AtomicBool::new(false)),
            staged: std::array::from_fn(|_| AtomicBool::new(false)),
            status: Mutex::new("Select a VST plugin".into()),
            dirty: AtomicBool::new(false),
            classes: Mutex::new(Vec::new()),
            catalog: Mutex::new(Vec::new()),
            catalog_scanning: AtomicBool::new(false),
            catalog_revision: AtomicU64::new(0),
            names: Mutex::new(Vec::new()),
            edits: Mutex::new(Vec::new()),
            processed_blocks: AtomicU64::new(0),
            fallback_blocks: AtomicU64::new(0),
            invalid_blocks: AtomicU64::new(0),
        });
        let (ready_tx, ready_rx) = rtrb::RingBuffer::new(4);
        let (retired_tx, retired_rx) = rtrb::RingBuffer::new(8);
        let (commands, rx) = mpsc::sync_channel(16);
        let thread_shared = shared.clone();
        if pin_module() {
            if let Err(e) = thread::Builder::new()
                .name("fl-wrapper-control".into())
                .spawn(move || supervise(thread_shared, rx, ready_tx, retired_rx, analysis_rx))
            {
                status(&shared, format!("Control thread: {e}"));
                shared.stopped.store(true, Ordering::Release);
            }
        } else {
            status(&shared, "Could not retain wrapper module");
            shared.stopped.store(true, Ordering::Release);
        }
        Self {
            shared,
            commands,
            audio: UnsafeCell::new(AudioState {
                analysis_tx,
                incoming: ready_rx,
                retired: retired_tx,
                active: None,
                events: Vec::with_capacity(MAX_EVENTS),
                zero: vec![0.0; 8192],
                aux: std::array::from_fn(|_| vec![0.0; 8192]),
                offline_revision: None,
                offline_failed: false,
                position: 0,
            }),
        }
    }
    pub fn configure(&self, rate: u32, frames: u32) -> bool {
        // Dedicated export experiments may prepare Kontakt for offline processing
        // during FL's preliminary realtime setup. Never enable this for live use.
        if std::env::var_os("FL_WRAPPER_PREPARE_OFFLINE").as_deref() == Some("1".as_ref()) {
            let d = self
                .shared
                .desired
                .lock()
                .unwrap_or_else(|e| e.into_inner());
            let kontakt = prepare_offline(&d.preset);
            drop(d);
            if kontakt {
                return self.configure_mode(rate, OFFLINE_WINDOW, true);
            }
        }
        self.configure_mode(rate, frames, false)
    }
    pub fn configure_offline(&self, rate: u32) -> bool {
        self.configure_mode(rate, OFFLINE_WINDOW, true)
    }
    fn configure_mode(&self, rate: u32, frames: u32, offline: bool) -> bool {
        if !(8000..=384000).contains(&rate) || frames == 0 || frames > 8192 {
            return false;
        }
        {
            let d = self
                .shared
                .desired
                .lock()
                .unwrap_or_else(|e| e.into_inner());
            if d.configured && (d.rate, d.frames, d.offline) == (rate, frames, offline) {
                return true;
            }
        }
        self.shared
            .latency
            .store(pipeline(frames), Ordering::Release);
        change(&self.shared, |d| {
            d.rate = rate;
            d.frames = frames;
            d.configured = true;
            d.offline = offline;
        });
        true
    }
    pub fn shutdown_observer(&self) -> ShutdownObserver {
        ShutdownObserver(self.shared.clone())
    }
    pub fn worker_pid(&self) -> Option<u32> {
        let pid = self.shared.worker_pid.load(Ordering::Acquire);
        (pid != 0).then_some(pid)
    }
    pub fn latency(&self) -> u32 {
        self.shared.latency.load(Ordering::Acquire)
    }
    pub fn analysis_enabled(&self) -> bool {
        self.shared.analyzer.enabled()
    }
    pub fn set_analysis_enabled(&self, enabled: bool) {
        self.shared.analyzer.set_enabled(enabled);
    }
    pub fn analysis_status(&self) -> String {
        self.shared.analyzer.status()
    }
    pub fn status(&self) -> String {
        self.shared
            .status
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone()
    }
    pub fn select_plugin(&self, path: &str) {
        if path.is_empty() || path.contains('\0') {
            return;
        }
        change(&self.shared, |d| {
            d.preset = Preset {
                plugin: PathBuf::from(path),
                class_id: None,
                state: Vec::new(),
            }
        });
        self.shared
            .classes
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clear();
        self.scan_classes();
    }
    pub fn scan_classes(&self) {
        let _ = self.commands.try_send(UiCommand::Scan);
    }
    /// Scan filenames on a background thread. No plug-in code is loaded.
    pub fn scan_catalog(&self) {
        if self.shared.closing.load(Ordering::Acquire)
            || self.shared.stopped.load(Ordering::Acquire)
        {
            return;
        }
        if self.shared.catalog_scanning.swap(true, Ordering::AcqRel) {
            return;
        }
        let shared = self.shared.clone();
        if thread::Builder::new()
            .name("fl-wrapper-catalog".into())
            .spawn(move || {
                let paths = catalog::discover(&catalog::default_roots())
                    .into_iter()
                    .map(|p| p.to_string_lossy().into_owned())
                    .collect();
                *shared.catalog.lock().unwrap_or_else(|e| e.into_inner()) = paths;
                shared.catalog_revision.fetch_add(1, Ordering::Release);
                shared.catalog_scanning.store(false, Ordering::Release);
            })
            .is_err()
        {
            self.shared.catalog_scanning.store(false, Ordering::Release);
        }
    }
    pub fn catalog_revision(&self) -> u64 {
        self.shared.catalog_revision.load(Ordering::Acquire)
    }
    pub fn catalog(&self) -> Vec<String> {
        self.shared
            .catalog
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone()
    }
    pub fn classes(&self) -> Vec<([u8; 16], String)> {
        self.shared
            .classes
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone()
    }
    pub fn names(&self) -> Vec<String> {
        self.shared
            .names
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone()
    }
    pub fn take_edits(&self) -> Vec<(u32, EditPhase, f64)> {
        std::mem::take(&mut *self.shared.edits.lock().unwrap_or_else(|e| e.into_inner()))
    }
    pub fn selected_class(&self) -> Option<[u8; 16]> {
        self.shared
            .desired
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .preset
            .class_id
    }
    pub fn select_class(&self, id: Option<[u8; 16]>) {
        change(&self.shared, |d| {
            d.preset.class_id = id;
            d.preset.state.clear();
        });
    }
    pub fn plugin_path(&self) -> String {
        self.shared
            .desired
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .preset
            .plugin
            .to_string_lossy()
            .into_owned()
    }
    pub fn close_editor(&self) {
        let _ = self.commands.try_send(UiCommand::CloseEditor);
    }
    pub fn open_editor(&self) {
        let _ = self.commands.try_send(UiCommand::Editor);
    }
    /// Ask the worker to attach its editor to a host-owned native window.
    /// The caller must keep the parent alive until the worker has stopped.
    pub fn open_editor_in(&self, parent: vst_audio::ParentWindow) -> bool {
        self.commands.try_send(UiCommand::EditorIn(parent)).is_ok()
    }
    pub fn set_param(&self, id: u32, value: f64) {
        if id as usize >= MAX_PARAMS || !value.is_finite() {
            return;
        }
        let value = value.clamp(0.0, 1.0);
        self.shared.values[id as usize].store(value.to_bits(), Ordering::Release);
        if !self.shared.parameters_ready.load(Ordering::Acquire) {
            self.shared.staged[id as usize].store(true, Ordering::Release);
        }
        self.shared.pending[id as usize].store(true, Ordering::Release);
        self.shared.dirty.store(true, Ordering::Release);
    }
    pub fn get_param(&self, id: u32) -> f64 {
        self.shared
            .values
            .get(id as usize)
            .map(|v| f64::from_bits(v.load(Ordering::Acquire)))
            .unwrap_or(0.0)
    }
    pub fn state(&self) -> Vec<u8> {
        let revision = self.shared.revision.load(Ordering::Acquire);
        if self.shared.ready.load(Ordering::Acquire) {
            let (tx, rx) = mpsc::sync_channel(1);
            if self.commands.try_send(UiCommand::Snapshot(tx)).is_ok() {
                if let Ok(bytes) = rx.recv_timeout(Duration::from_millis(1500)) {
                    let mut desired = self
                        .shared
                        .desired
                        .lock()
                        .unwrap_or_else(|e| e.into_inner());
                    if self.shared.revision.load(Ordering::Acquire) == revision
                        && bytes.len() <= MAX_STATE
                    {
                        desired.preset.state = bytes;
                    }
                }
            }
        }
        self.shared
            .desired
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .preset
            .encode()
            .unwrap_or_default()
    }
    pub fn restore(&self, bytes: &[u8]) -> bool {
        let Ok(preset) = Preset::decode(bytes) else {
            return false;
        };
        let prepare = prepare_offline(&preset);
        if prepare {
            self.shared
                .latency
                .store(pipeline(OFFLINE_WINDOW), Ordering::Release);
        }
        change(&self.shared, |d| {
            d.preset = preset;
            if prepare && d.configured {
                d.frames = OFFLINE_WINDOW;
                d.offline = true;
            }
        });
        true
    }
    // Called exclusively for kOffline. Never wait for a worker on the realtime path.
    // Kontakt can keep loading samples after setState returns. I/O quiet is
    // a bounded heuristic, not a vendor readiness notification.
    #[cfg(windows)]
    fn settle_samples(&self, revision: u64, quiet_ms: u64) -> bool {
        #[link(name = "kernel32")]
        unsafe extern "system" {
            fn OpenProcess(access: u32, inherit: i32, pid: u32) -> isize;
            fn GetProcessIoCounters(h: isize, counters: *mut u64) -> i32;
            fn CloseHandle(h: isize) -> i32;
        }
        let Some(pid) = self.worker_pid() else {
            return false;
        };
        let h = unsafe { OpenProcess(0x1000, 0, pid) };
        if h == 0 {
            return false;
        }
        let start = Instant::now();
        let mut quiet = start;
        let mut last = None;
        let mut bytes = 0u64;
        let ok = loop {
            if self.shared.closing.load(Ordering::Acquire)
                || self.shared.revision.load(Ordering::Acquire) != revision
                || !self.shared.ready.load(Ordering::Acquire)
                || self.worker_pid() != Some(pid)
            {
                break false;
            }
            let mut io = [0u64; 6];
            if unsafe { GetProcessIoCounters(h, io.as_mut_ptr()) } == 0 {
                break false;
            }
            let delta = io[3].saturating_sub(last.replace(io[3]).unwrap_or(io[3]));
            bytes += delta;
            if delta >= 4096 {
                quiet = Instant::now()
            }
            if quiet.elapsed() >= Duration::from_millis(quiet_ms) {
                break true;
            }
            if start.elapsed() >= Duration::from_secs(4) {
                break false;
            }
            std::thread::sleep(Duration::from_millis(15));
        };
        unsafe { CloseHandle(h) };
        Trace::new().event(format_args!(
            "offline_stream ms={} bytes={bytes} settled={ok}",
            start.elapsed().as_millis()
        ));
        ok
    }
    fn offline_ready(&self, revision: u64, fast: bool, streaming: bool) -> bool {
        let a = unsafe { &mut *self.audio.get() };
        if a.offline_revision == Some(revision) {
            return !a.offline_failed
                && a.active.as_ref().is_some_and(|r| r.revision == revision)
                && self.shared.ready.load(Ordering::Acquire);
        }
        a.position = 0;
        a.offline_revision = Some(revision);
        // Keep timeout and processing errors sticky until a new setup revision.
        a.offline_failed = true;
        let start = Instant::now();
        while start.elapsed() < Duration::from_secs(20)
            && !self.shared.closing.load(Ordering::Acquire)
            && self.shared.revision.load(Ordering::Acquire) == revision
        {
            if a.active.is_none() {
                a.active = a.incoming.pop().ok();
            }
            if let Some(mut item) = a.active.take() {
                if item.revision == revision {
                    if fast {
                        if std::env::var_os("FL_WRAPPER_OFFLINE_WAIT_POLLING").as_deref()
                            == Some("1".as_ref())
                        {
                            item.endpoint.enable_offline_wait_with_strategy(
                                vst_audio::OfflineWaitStrategy::Polling,
                            );
                        } else {
                            item.endpoint.enable_offline_wait();
                        }
                    }
                    a.active = Some(item);
                    if self.shared.ready.load(Ordering::Acquire)
                        && self.shared.parameters_ready.load(Ordering::Acquire)
                    {
                        #[cfg(windows)]
                        if streaming && !self.settle_samples(revision, settle_quiet_ms()) {
                            return false;
                        }
                        Trace::new().event(format_args!(
                            "offline_ready wait_ms={} fast={fast}",
                            start.elapsed().as_millis()
                        ));
                        a.offline_failed = false;
                        return true;
                    }
                } else if let Err(rtrb::PushError::Full(item)) = a.retired.push(item) {
                    a.active = Some(item);
                }
            }
            std::thread::sleep(Duration::from_millis(2));
        }
        Trace::new().event(format_args!("offline_failed status={}", self.status()));
        false
    }
    pub fn process_offline(
        &self,
        input: &[&[f32]],
        output: &mut [&mut [f32]],
        events: &[AudioEvent],
        context: Option<Transport>,
    ) -> bool {
        let revision = self.shared.revision.load(Ordering::Acquire);
        let (rate, fast, streaming) = {
            let d = self
                .shared
                .desired
                .lock()
                .unwrap_or_else(|e| e.into_inner());
            if !d.offline || d.preset.plugin.as_os_str().is_empty() {
                return false;
            }
            let mode = std::env::var("FL_WRAPPER_FAST_OFFLINE").ok();
            let streaming = is_kontakt(&d.preset);
            let stream_fast = std::env::var("FL_WRAPPER_STREAM_FAST").ok();
            (
                d.rate,
                fast_export(&d.preset.plugin, d.preset.class_id, mode.as_deref())
                    || stream_fast_enabled(streaming, mode.as_deref(), stream_fast.as_deref()),
                streaming,
            )
        };
        if output.len() != 2 || !self.offline_ready(revision, fast, streaming) {
            return false;
        }
        let total = output[0].len();
        let (left, right) = output.split_at_mut(1);
        for start in (0..total).step_by(OFFLINE_WINDOW as usize) {
            let end = total.min(start + OFFLINE_WINDOW as usize);
            let inputs: Vec<_> = input.iter().map(|ch| &ch[start..end]).collect();
            let block = offline_events(events, start, end);
            let fallback = self.shared.fallback_blocks.load(Ordering::Relaxed);
            let invalid = self.shared.invalid_blocks.load(Ordering::Relaxed);
            if unsafe {
                (*self.audio.get())
                    .active
                    .as_ref()
                    .is_some_and(|r| !r.endpoint.offline_wait_enabled())
            } {
                std::thread::sleep(Duration::from_secs_f64((end - start) as f64 / rate as f64));
            }
            self.process(
                &inputs,
                &mut [&mut left[0][start..end], &mut right[0][start..end]],
                &block,
                context.map(|t| t.advanced(start, rate)),
            );
            let pos = unsafe { (*self.audio.get()).position } - (end - start) as i64;
            if unsafe {
                (*self.audio.get())
                    .active
                    .as_ref()
                    .is_none_or(|r| r.endpoint.wait_failed())
            } || self.shared.revision.load(Ordering::Acquire) != revision
                || !self.shared.ready.load(Ordering::Acquire)
                || invalid != self.shared.invalid_blocks.load(Ordering::Relaxed)
                || (pos >= pipeline(OFFLINE_WINDOW) as i64
                    && fallback != self.shared.fallback_blocks.load(Ordering::Relaxed))
            {
                unsafe {
                    (*self.audio.get()).offline_failed = true;
                }
                Trace::new().event(format_args!("offline_failed frame={pos}"));
                return false;
            }
        }
        true
    }
    pub fn process(
        &self,
        input: &[&[f32]],
        output: &mut [&mut [f32]],
        events: &[AudioEvent],
        context: Option<Transport>,
    ) {
        for channel in output.iter_mut() {
            channel.fill(0.0);
        }
        if output.len() != 2 || output[0].len() > 8192 {
            return;
        }
        let n = output[0].len();
        let a = unsafe { &mut *self.audio.get() };
        let revision = self.shared.revision.load(Ordering::Acquire);
        let is_ready = self.shared.ready.load(Ordering::Acquire)
            && self.shared.parameters_ready.load(Ordering::Acquire);
        if !is_ready {
            // Preserve the most recent automation value while the worker is loading.
            for event in events.iter().take(MAX_EVENTS) {
                if let EventData::Parameter { id, value } = event.data {
                    if value.is_finite() {
                        self.set_param(id, value);
                    }
                }
            }
        }
        if a.active
            .as_ref()
            .is_some_and(|r| r.revision != revision || !is_ready)
        {
            let old = a.active.take().unwrap();
            if let Err(rtrb::PushError::Full(old)) = a.retired.push(old) {
                a.active = Some(old);
                return;
            }
        }
        if !is_ready {
            return;
        }
        if a.active.is_none() {
            if let Ok(ready) = a.incoming.pop() {
                a.active = Some(ready);
            }
        }
        let Some(ready) = a.active.as_mut() else {
            return;
        };
        if ready.revision != revision {
            return;
        }
        let g = ready.endpoint.geometry();
        let ic = g.input_channels as usize;
        let oc = g.output_channels as usize;
        if ic > 2 || !(1..=4).contains(&oc) {
            return;
        }
        a.events.clear();
        // Apply values received during loading before the first audible block.
        for slot in 0..MAX_PARAMS {
            let id = self.shared.ids[slot].load(Ordering::Acquire);
            if id != NONE && self.shared.staged[slot].swap(false, Ordering::AcqRel) {
                a.events.push(AudioEvent {
                    sample_offset: 0,
                    bus: 0,
                    data: EventData::Parameter {
                        id,
                        value: f64::from_bits(self.shared.values[slot].load(Ordering::Acquire)),
                    },
                });
            }
        }
        let midi = ready.endpoint.capabilities().input_event_buses > 0;
        for event in events.iter().take(MAX_EVENTS) {
            if a.events.len() >= MAX_EVENTS {
                break;
            }
            let mut e = *event;
            match e.data {
                EventData::Parameter { id, value } => {
                    let Some(slot) = self.shared.ids.get(id as usize) else {
                        continue;
                    };
                    let remote = slot.load(Ordering::Acquire);
                    if remote == NONE {
                        self.set_param(id, value);
                        continue;
                    }
                    self.shared.values[id as usize].store(value.to_bits(), Ordering::Release);
                    self.shared.dirty.store(true, Ordering::Release);
                    e.data = EventData::Parameter { id: remote, value };
                }
                EventData::Midi(_) | EventData::SysEx { .. } if !midi => continue,
                _ => {}
            }
            a.events.push(e);
        }
        let ins = [
            input.first().copied().unwrap_or(&a.zero[..n]),
            input.get(1).copied().unwrap_or(&a.zero[..n]),
        ];
        let (left, right) = output.split_at_mut(1);
        // FL exposes one stereo pair. Keep auxiliary outputs in separate preallocated buffers.
        let [third, fourth] = &mut a.aux;
        let mut outs = [
            &mut *left[0],
            &mut *right[0],
            &mut third[..n],
            &mut fourth[..n],
        ];
        let transport = context.unwrap_or_else(|| {
            let mut t = Transport::default();
            t.sample_position = a.position;
            t.continuous_position = a.position;
            t
        });
        a.position = a.position.saturating_add(n as i64);
        let report = ready.endpoint.process_events(
            n,
            &ins[..ic],
            &mut outs[..oc],
            transport,
            &a.events,
            &mut [],
        );
        match report.status {
            vst_audio::AudioStatus::Processed => &self.shared.processed_blocks,
            vst_audio::AudioStatus::Fallback => &self.shared.fallback_blocks,
            _ => &self.shared.invalid_blocks,
        }
        .fetch_add(1, Ordering::Relaxed);
        if report.status == vst_audio::AudioStatus::InvalidBuffer
            || report.status == vst_audio::AudioStatus::InvalidEvents
        {
            for out in outs.iter_mut() {
                out.fill(0.0);
            }
        } else if oc == 1 {
            let (l, r) = outs.split_at_mut(1);
            r[0].copy_from_slice(l[0]);
        }
        self.shared.analyzer.capture(&mut a.analysis_tx, &outs[..2]);
    }
}
impl Default for WrapperEngine {
    fn default() -> Self {
        Self::new()
    }
}
impl Drop for WrapperEngine {
    fn drop(&mut self) {
        self.shared.closing.store(true, Ordering::Release);
    }
}

fn offline_events(events: &[AudioEvent], start: usize, end: usize) -> Vec<AudioEvent> {
    events
        .iter()
        .copied()
        .filter(|e| (start..end).contains(&(e.sample_offset as usize)))
        .map(|mut e| {
            e.sample_offset -= start as u32;
            e
        })
        .collect()
}

// Permit deadline-driven export only for validated, non-streaming plugins.
// Older FL presets may omit the class ID entirely.
fn fast_export(plugin: &std::path::Path, cid: Option<[u8; 16]>, mode: Option<&str>) -> bool {
    if !matches!(mode, None | Some("1")) {
        return false;
    }
    let Some(name) = plugin.file_name().and_then(|n| n.to_str()) else {
        return false;
    };
    let gain = [
        0x51, 0x16, 0xab, 0xa7, 0x72, 0, 0xcc, 0x44, 0, 0xe3, 0x5a, 0x8d, 0, 0x74, 0x83, 0x79,
    ];
    (name.eq_ignore_ascii_case("kHs Gain.vst3") && cid == Some(gain))
        || (cid.is_none() && name.eq_ignore_ascii_case("FL Wrapper Test.vst3"))
}

// Streaming instruments remain conservative unless the experiment is explicitly enabled.
fn is_kontakt(preset: &Preset) -> bool {
    preset
        .plugin
        .file_name()
        .is_some_and(|n| n.eq_ignore_ascii_case("Kontakt 8.vst3"))
        || preset.class_id == Some(*b"NTSVKik8ontakt 8")
}
fn prepare_offline(preset: &Preset) -> bool {
    let mode = std::env::var("FL_WRAPPER_FAST_OFFLINE").ok();
    let fast = std::env::var("FL_WRAPPER_STREAM_FAST").ok();
    is_kontakt(preset)
        && std::env::var_os("FL_WRAPPER_PREPARE_OFFLINE").as_deref() == Some("1".as_ref())
        && stream_fast_enabled(true, mode.as_deref(), fast.as_deref())
}
fn stream_fast_enabled(streaming: bool, mode: Option<&str>, opt_in: Option<&str>) -> bool {
    streaming && mode != Some("0") && opt_in == Some("1")
}

// Shorter quiet periods are experimental and only affect the opt-in fast path.
fn quiet_ms(fast: bool, value: Option<&str>) -> u64 {
    if fast {
        value
            .and_then(|v| v.parse::<u64>().ok())
            .filter(|v| (15..=300).contains(v))
            .unwrap_or(300)
    } else {
        300
    }
}
#[cfg(windows)]
fn settle_quiet_ms() -> u64 {
    let fast = std::env::var("FL_WRAPPER_STREAM_FAST").ok();
    let mode = std::env::var("FL_WRAPPER_FAST_OFFLINE").ok();
    let quiet = std::env::var("FL_WRAPPER_SETTLE_MS").ok();
    quiet_ms(
        stream_fast_enabled(true, mode.as_deref(), fast.as_deref()),
        quiet.as_deref(),
    )
}

#[cfg(test)]
mod offline_tests {
    use super::*;
    #[test]
    fn streaming_fast_path_requires_explicit_opt_in() {
        assert!(!stream_fast_enabled(true, None, None));
        assert!(!stream_fast_enabled(true, Some("0"), Some("1")));
        assert!(!stream_fast_enabled(false, None, Some("1")));
        assert!(stream_fast_enabled(true, None, Some("1")));
        assert_eq!(quiet_ms(false, Some("15")), 300);
        assert_eq!(quiet_ms(true, Some("25")), 25);
        assert_eq!(quiet_ms(true, Some("0")), 300);
    }
    #[test]
    fn fast_export_requires_verified_identity() {
        let path = std::path::Path::new("FL Wrapper Test.vst3");
        assert!(fast_export(path, None, None));
        assert!(!fast_export(path, None, Some("0")));
        assert!(!fast_export(path, Some(*b"NTSVKik8ontakt 8"), Some("1")));
        for name in ["Kontakt 8.vst3", "kHs Gain.vst3", "Other.vst3"] {
            assert!(!fast_export(std::path::Path::new(name), None, Some("1")));
        }
    }
    #[test]
    fn split_preserves_boundary_notes_and_latency() {
        let n = OFFLINE_WINDOW;
        assert_eq!(pipeline(n), 4096);
        let events = [n - 1, n, n + 1].map(|i| AudioEvent::midi(i, 0, [144, 61, 100]));
        assert_eq!(offline_events(&events, 0, n as usize).len(), 1);
        let next = offline_events(&events, n as usize, 8192);
        assert_eq!(
            next.iter().map(|e| e.sample_offset).collect::<Vec<_>>(),
            [0, 1]
        );
    }
}
fn config(d: &Desired) -> Configuration {
    Configuration {
        offline: d.offline,
        sample_rate: d.rate,
        quantum: quantum(d.frames),
        max_callback_frames: Some(callback_window(d.frames)),
        buses: Some(BusSelector::main_only()),
        ..Configuration::default()
    }
}
fn stop(instance: Instance, permit: Permit, stopping: &mut Vec<(Controller, Permit)>) {
    let ctl = instance.controller();
    drop(instance); // Signals the upstream supervisor without waiting on the host thread.
    stopping.push((ctl, permit));
}
struct Trace {
    file: Option<std::fs::File>,
    start: Instant,
    id: u64,
}
impl Trace {
    fn new() -> Self {
        let file = std::env::var_os("FL_WRAPPER_TRACE").and_then(|path| {
            std::fs::OpenOptions::new()
                .create(true)
                .append(true)
                .open(path)
                .ok()
        });
        Self {
            file,
            start: Instant::now(),
            id: NEXT_TRACE_ID.fetch_add(1, Ordering::Relaxed),
        }
    }
    fn event(&mut self, message: impl std::fmt::Display) {
        if let Some(file) = &mut self.file {
            use std::io::Write;
            let unix_us = std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap_or_default()
                .as_micros();
            let line = format!(
                "unix_us={unix_us} pid={} trace={} elapsed_ms={:.3} {message}\n",
                std::process::id(),
                self.id,
                self.start.elapsed().as_secs_f64() * 1000.0
            );
            let _ = file.write_all(line.as_bytes());
        }
    }
}
fn supervise(
    shared: Arc<Shared>,
    rx: mpsc::Receiver<UiCommand>,
    mut ready: rtrb::Producer<Ready>,
    mut retired: rtrb::Consumer<Ready>,
    mut analysis_rx: rtrb::Consumer<Block>,
) {
    let mut trace = Trace::new();
    // Explicit opt-in. Never enable headless capture without an open trace sink.
    let headless_analysis = trace.file.is_some()
        && std::env::var_os("FL_WRAPPER_HEADLESS_ANALYSIS").is_some_and(|v| v == "1");
    if headless_analysis {
        shared.analyzer.set_enabled(true);
    }
    let analysis_module = if headless_analysis {
        #[cfg(windows)]
        {
            match module_file(false).and_then(|p| p.file_stem().map(|s| s.to_owned())) {
                Some(name) if name.eq_ignore_ascii_case("FL Rust Wrapper Effect") => "effect",
                Some(name) if name.eq_ignore_ascii_case("FL Rust Wrapper") => "instrument",
                _ => "host",
            }
        }
        #[cfg(not(windows))]
        {
            "host"
        }
    } else {
        "disabled"
    };
    trace.event("control_started");
    let mut last_audio_trace = Instant::now();
    let worker = worker_path();
    let mut loading: Option<(u64, LoadTask, Permit)> = None;
    let mut live: Option<(u64, Instance, Permit)> = None;
    let mut stopping: Vec<(Controller, Permit)> = Vec::new();
    let mut revision = 0;
    let mut attempted = 0;
    let mut prime_request = None;
    let mut prime_after = Instant::now();
    let mut pending_ready: Option<Ready> = None;
    let mut parameter_request: Option<vst_audio::RequestId> = None;
    let mut parameter_page = 0u32;
    let mut visible_parameters: Vec<(u32, String, f64)> = Vec::new();
    let mut published_parameters = 0usize;
    let mut editor_request: Option<vst_audio::RequestId> = None;
    let mut parameter_started = Instant::now();
    let mut snapshots: Vec<(u64, vst_audio::RequestId, Option<mpsc::SyncSender<Vec<u8>>>)> =
        Vec::new();
    let mut last_snapshot = Instant::now();
    let mut scan: Option<mpsc::Receiver<(PathBuf, Result<crate::class_cache::Classes, String>)>> =
        None;
    let mut scan_pending = false;
    loop {
        shared.analyzer.consume(&mut analysis_rx);
        if last_audio_trace.elapsed() >= Duration::from_millis(500) {
            if headless_analysis {
                trace.event(format_args!(
                    "analysis_v1 module={analysis_module} {}",
                    shared.analyzer.metrics_line()
                ));
            }
            trace.event(format_args!(
                "audio_blocks processed={} fallback={} invalid={}",
                shared.processed_blocks.load(Ordering::Relaxed),
                shared.fallback_blocks.load(Ordering::Relaxed),
                shared.invalid_blocks.load(Ordering::Relaxed),
            ));
            last_audio_trace = Instant::now();
        }
        while let Ok(old) = retired.pop() {
            drop(old);
        }
        stopping.retain(|(ctl, _)| {
            if ctl.status() == Status::Stopped {
                trace.event(format_args!("worker_stopped pid={}", ctl.worker_pid()));
                false
            } else {
                true
            }
        });
        let current = shared.revision.load(Ordering::Acquire);
        let closing = shared.closing.load(Ordering::Acquire);
        if let Some(rx) = &scan {
            if let Ok((path, result)) = rx.try_recv() {
                if shared
                    .desired
                    .lock()
                    .unwrap_or_else(|e| e.into_inner())
                    .preset
                    .plugin
                    == path
                {
                    if let Ok(classes) = result {
                        *shared.classes.lock().unwrap_or_else(|e| e.into_inner()) = classes;
                    }
                }
                scan = None;
            }
        }
        if scan_pending && scan.is_none() && !closing {
            let path = shared
                .desired
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .preset
                .plugin
                .clone();
            if path.as_os_str().is_empty() {
                scan_pending = false;
            } else if let Some(permit) = Permit::acquire() {
                let (tx, rx) = mpsc::sync_channel(1);
                let worker = worker.clone();
                thread::spawn(move || {
                    let result = crate::scan_classes_cached(&worker, &path).map(|p| p.0);
                    let _ = tx.send((path, result));
                    drop(permit);
                });
                scan = Some(rx);
                scan_pending = false;
            }
        }
        if current != revision || closing {
            revision = current;
            shared.ready.store(false, Ordering::Release);
            shared.parameters_ready.store(false, Ordering::Release);
            parameter_request = None;
            parameter_page = 0;
            visible_parameters.clear();
            published_parameters = 0;
            if let Some((_, task, _)) = &loading {
                task.cancel();
            }
            if let Some((_, instance, permit)) = live.take() {
                trace.event(format_args!(
                    "stop_requested pid={}",
                    instance.controller().worker_pid()
                ));
                stop(instance, permit, &mut stopping);
            }
            pending_ready = None;
            snapshots.clear();
        }
        if let Some((r, task, _)) = &loading {
            let result = task.try_complete();
            if !matches!(result, Ok(None)) {
                let (r, _, permit) = loading.take().unwrap();
                match result {
                    Ok(Some(mut instance)) if !closing && r == revision => {
                        prime_after = Instant::now() + Duration::from_millis(350);
                        let Some(endpoint) = instance.take_audio() else {
                            stop(instance, permit, &mut stopping);
                            continue;
                        };
                        let g = endpoint.geometry();
                        if g.input_channels > 2 || !(1..=4).contains(&g.output_channels) {
                            status(&shared, "Expected up to two inputs and one to four outputs");
                            stop(instance, permit, &mut stopping);
                        } else {
                            trace.event(format_args!(
                                "endpoint frames={} latency={}",
                                g.max_frames,
                                endpoint.latency_frames()
                            ));
                            shared.latency.store(
                                endpoint.latency_frames().min(u32::MAX as usize) as u32,
                                Ordering::Release,
                            );
                            pending_ready = Some(Ready {
                                revision: r,
                                endpoint,
                            });
                            parameter_request = instance
                                .controller()
                                .request(Command::ListParameters {
                                    start: 0,
                                    count: PARAMETER_PAGE,
                                })
                                .ok();
                            parameter_started = Instant::now();
                            if parameter_request.is_none() {
                                shared.parameters_ready.store(true, Ordering::Release);
                            }
                            live = Some((r, instance, permit));
                            if let Some((_, instance, _)) = &live {
                                shared
                                    .worker_pid
                                    .store(instance.controller().worker_pid(), Ordering::Release);
                                trace.event(format_args!(
                                    "load_ready pid={}",
                                    instance.controller().worker_pid()
                                ));
                            }
                            shared.ready.store(true, Ordering::Release);
                            status(&shared, "Running");
                        }
                    }
                    Ok(Some(instance)) => stop(instance, permit, &mut stopping),
                    Err(e) if r == revision && !closing => {
                        trace.event(format_args!("load_failed {e}"));
                        status(&shared, format!("Load failed: {e}"));
                        drop(permit);
                    }
                    _ => {
                        drop(permit);
                    }
                }
            } else if *r != revision {
                task.cancel();
            }
        }
        if let Some(item) = pending_ready.take() {
            if let Err(rtrb::PushError::Full(item)) = ready.push(item) {
                pending_ready = Some(item);
            }
        }
        if !closing && loading.is_none() && live.is_none() && attempted != revision {
            let mut d = shared
                .desired
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .clone();
            if d.configured && !d.preset.plugin.as_os_str().is_empty() {
                if is_wrapper_module(&d.preset.plugin) {
                    attempted = revision;
                    status(&shared, "The wrapper cannot host its own module");
                    continue;
                }
                let key = warm_key(&d, &worker);
                let cached = checkout(key.as_ref());
                let task = cached
                    .map(|t| {
                        trace.event("prime_hit");
                        t
                    })
                    .or_else(|| {
                        let permit = Permit::acquire()?;
                        let mut descriptor = PluginDescriptor::new(
                            d.preset.plugin.clone(),
                            plugin_format(&d.preset.plugin),
                        );
                        descriptor.class_id = d.preset.class_id;
                        let state = (!d.preset.state.is_empty())
                            .then(|| std::mem::take(&mut d.preset.state));
                        trace.event("load_started");
                        Some((
                            crate::plugin_host(worker.clone()).spawn_async(
                                descriptor,
                                config(&d),
                                state,
                            ),
                            permit,
                        ))
                    });
                if let Some((task, permit)) = task {
                    prime_request = key.map(|k| (revision, k, d));
                    attempted = revision;
                    loading = Some((revision, task, permit));
                    status(&shared, "Loading");
                } else {
                    status(&shared, "Waiting for worker capacity");
                }
            } else if d.configured {
                attempted = revision;
                status(&shared, "Select a VST plugin");
            }
        }
        if !closing && live.is_some() && prime_request.is_some() && Instant::now() >= prime_after {
            let (r, key, d) = prime_request.take().unwrap();
            if r == revision {
                prime(key, worker.clone(), d);
            }
        }
        while let Ok(command) = rx.try_recv() {
            match command {
                UiCommand::Editor => {
                    if let Some((_, instance, _)) = &live {
                        editor_request = instance.controller().request(Command::OpenEditor).ok();
                    }
                }
                UiCommand::CloseEditor => {
                    editor_request = None;
                    if let Some((_, instance, _)) = &live {
                        let _ = instance.controller().request(Command::CloseEditor);
                    }
                }
                UiCommand::EditorIn(parent) => {
                    trace.event("embed_requested");
                    if let Some((_, instance, _)) = &live {
                        editor_request = instance
                            .controller()
                            .request(Command::OpenEditorIn(parent))
                            .ok();
                    }
                }
                UiCommand::Scan => {
                    scan_pending = true;
                }
                UiCommand::Snapshot(reply) => {
                    if let Some((r, instance, _)) = &live {
                        if let Ok(id) = instance.controller().request(Command::SaveState) {
                            snapshots.push((*r, id, Some(reply)));
                        }
                    }
                }
            }
        }
        let mut failed = false;
        if let Some((r, instance, _)) = &live {
            for slot in 0..MAX_PARAMS {
                let id = shared.ids[slot].load(Ordering::Acquire);
                if id != NONE && shared.pending[slot].swap(false, Ordering::AcqRel) {
                    let value = f64::from_bits(shared.values[slot].load(Ordering::Acquire));
                    if instance
                        .controller()
                        .request(Command::SetParameter { id, value })
                        .is_err()
                    {
                        shared.pending[slot].store(true, Ordering::Release);
                    }
                }
            }
            while let Some(event) = instance.try_next_event() {
                match event {
                    HostEvent::Parameters {
                        request,
                        total,
                        entries,
                    } => {
                        if parameter_request != Some(request)
                            || shared.revision.load(Ordering::Acquire) != *r
                        {
                            continue;
                        }
                        let page_length = entries.len() as u32;
                        parameter_page = parameter_page.saturating_add(page_length);
                        visible_parameters.extend(
                            entries
                                .into_iter()
                                .filter(|p| !p.read_only && !p.hidden)
                                .map(|p| (p.id, p.name, p.value))
                                .take(MAX_PARAMS - visible_parameters.len()),
                        );
                        // Publish each page immediately so audio and state restoration
                        // do not wait for a long tail of hidden MIDI parameters.
                        let mut names = shared.names.lock().unwrap_or_else(|e| e.into_inner());
                        names.resize(MAX_PARAMS, String::new());
                        for slot in published_parameters..visible_parameters.len() {
                            if let Some((id, name, value)) = visible_parameters.get(slot) {
                                names[slot] = name.clone();
                                shared.ids[slot].store(*id, Ordering::Release);
                                if !shared.pending[slot].load(Ordering::Acquire) {
                                    shared.values[slot].store(value.to_bits(), Ordering::Release);
                                }
                            }
                        }
                        published_parameters = visible_parameters.len();
                        shared.parameters_ready.store(true, Ordering::Release);
                        if published_parameters < MAX_PARAMS
                            && parameter_page < total.min(16384)
                            && page_length > 0
                        {
                            if let Ok(id) = instance.controller().request(Command::ListParameters {
                                start: parameter_page,
                                count: PARAMETER_PAGE,
                            }) {
                                parameter_request = Some(id);
                                continue;
                            }
                        }
                        for slot in published_parameters..MAX_PARAMS {
                            names[slot].clear();
                            shared.ids[slot].store(NONE, Ordering::Release);
                        }
                        parameter_request = None;
                        parameter_page = 0;
                        visible_parameters.clear();
                        published_parameters = 0;
                    }
                    HostEvent::State { request, bytes } => {
                        if *r == revision && bytes.len() <= MAX_STATE {
                            let mut desired =
                                shared.desired.lock().unwrap_or_else(|e| e.into_inner());
                            if shared.revision.load(Ordering::Acquire) == *r {
                                desired.preset.state = bytes.clone();
                            }
                        }
                        if let Some(id) = request {
                            if let Some(i) = snapshots
                                .iter()
                                .position(|(generation, req, _)| *generation == *r && *req == id)
                            {
                                let (_, _, reply) = snapshots.swap_remove(i);
                                if let Some(reply) = reply {
                                    let _ = reply.try_send(bytes);
                                }
                            }
                        }
                    }
                    HostEvent::ParameterEdited { id, value, phase } => {
                        for slot in 0..MAX_PARAMS {
                            if shared.ids[slot].load(Ordering::Acquire) == id {
                                // Begin and End carry no value in VST3. Only
                                // Perform updates the normalized parameter.
                                if phase == EditPhase::Perform && value.is_finite() {
                                    shared.values[slot]
                                        .store(value.clamp(0.0, 1.0).to_bits(), Ordering::Release);
                                }
                                let mut edits =
                                    shared.edits.lock().unwrap_or_else(|e| e.into_inner());
                                if edits.len() < 256 {
                                    edits.push((slot as u32, phase, value));
                                }
                            }
                        }
                        shared.dirty.store(true, Ordering::Release);
                    }
                    HostEvent::LatencyChanged(frames) => {
                        trace.event(format_args!("latency_changed {frames}"));
                        let d = shared.desired.lock().unwrap_or_else(|e| e.into_inner());
                        shared
                            .latency
                            .store(pipeline(d.frames).saturating_add(frames), Ordering::Release);
                    }
                    HostEvent::ParametersChanged => {
                        if parameter_request.is_none() {
                            parameter_page = 0;
                            visible_parameters.clear();
                            published_parameters = 0;
                            parameter_started = Instant::now();
                            parameter_request = instance
                                .controller()
                                .request(Command::ListParameters {
                                    start: 0,
                                    count: PARAMETER_PAGE,
                                })
                                .ok();
                        }
                    }
                    HostEvent::Failed { reason } => {
                        shared.ready.store(false, Ordering::Release);
                        status(&shared, format!("Worker failed: {reason}"));
                        failed = true;
                    }
                    HostEvent::Completed { request } if editor_request == Some(request) => {
                        editor_request = None;
                        trace.event("editor_opened");
                    }
                    HostEvent::RequestFailed { request, reason } => {
                        if editor_request == Some(request) {
                            editor_request = None;
                            status(&shared, format!("Editor failed: {reason}"));
                            trace.event(format_args!("editor_failed {reason}"));
                        }
                        snapshots.retain(|(_, id, _)| *id != request);
                        if parameter_request == Some(request) {
                            parameter_request = None;
                            shared.parameters_ready.store(true, Ordering::Release);
                        }
                    }
                    _ => {}
                }
            }
            if parameter_request.is_some() && parameter_started.elapsed() > Duration::from_secs(10)
            {
                parameter_request = None;
                parameter_page = 0;
                visible_parameters.clear();
                published_parameters = 0;
                if !shared.parameters_ready.load(Ordering::Acquire) {
                    shared.ready.store(false, Ordering::Release);
                    status(&shared, "Worker failed: parameter enumeration timed out");
                    failed = true;
                } else {
                    trace.event("parameter_enumeration_timed_out");
                }
            }
            if shared.dirty.load(Ordering::Acquire)
                && last_snapshot.elapsed() > Duration::from_secs(2)
            {
                if let Ok(id) = instance.controller().request(Command::SaveState) {
                    snapshots.push((*r, id, None));
                    shared.dirty.store(false, Ordering::Release);
                    last_snapshot = Instant::now();
                }
            }
            if instance.status() == Status::Failed {
                shared.ready.store(false, Ordering::Release);
                if !failed {
                    status(&shared, "Worker failed");
                }
                failed = true;
            }
        }
        if failed {
            shared.worker_pid.store(0, Ordering::Release);
            trace.event("worker_failed");
            if let Some((_, instance, permit)) = live.take() {
                stop(instance, permit, &mut stopping);
            }
            snapshots.clear();
        }
        // Replies are bounded even if a worker fails to answer.
        if snapshots.len() > 8 {
            snapshots.drain(..snapshots.len() - 8);
        }
        if closing && loading.is_none() && live.is_none() && stopping.is_empty() {
            trace.event(format_args!(
                "audio_blocks processed={} fallback={} invalid={}",
                shared.processed_blocks.load(Ordering::Relaxed),
                shared.fallback_blocks.load(Ordering::Relaxed),
                shared.invalid_blocks.load(Ordering::Relaxed),
            ));
            trace.event("control_stopped");
            shared.stopped.store(true, Ordering::Release);
            break;
        }
        thread::sleep(Duration::from_millis(5));
    }
}

#[cfg(windows)]
fn module_file(pin: bool) -> Option<PathBuf> {
    use std::ffi::c_void;
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn GetModuleHandleExW(flags: u32, name: *const u16, handle: *mut *mut c_void) -> i32;
        fn GetModuleFileNameW(handle: *mut c_void, name: *mut u16, size: u32) -> u32;
    }
    let mut handle = std::ptr::null_mut();
    let flags = 0x4 | if pin { 0x1 } else { 0x2 };
    let address = module_file as *const () as *const u16;
    if unsafe { GetModuleHandleExW(flags, address, &mut handle) } == 0 {
        return None;
    }
    let mut buf = vec![0u16; 32768];
    let len = unsafe { GetModuleFileNameW(handle, buf.as_mut_ptr(), buf.len() as u32) } as usize;
    if len == 0 || len >= buf.len() {
        return None;
    }
    Some(PathBuf::from(String::from_utf16_lossy(&buf[..len])))
}
#[cfg(windows)]
fn pin_module() -> bool {
    module_file(true).is_some()
}
#[cfg(not(windows))]
fn pin_module() -> bool {
    true
}
fn is_wrapper_module(path: &std::path::Path) -> bool {
    #[cfg(windows)]
    if let (Ok(target), Some(module)) = (
        path.canonicalize(),
        module_file(false).and_then(|p| p.canonicalize().ok()),
    ) {
        return module == target || (target.is_dir() && module.starts_with(&target));
    }
    let _ = path;
    false
}
fn worker_path() -> PathBuf {
    if let Some(path) = std::env::var_os("FL_WRAPPER_WORKER") {
        return path.into();
    }
    #[cfg(windows)]
    let module = module_file(false);
    #[cfg(not(windows))]
    let module = std::env::current_exe().ok();
    module
        .and_then(|p| {
            p.parent().map(|p| {
                p.join(if cfg!(windows) {
                    "fl-wrapper-worker.exe"
                } else {
                    "fl-wrapper-worker"
                })
            })
        })
        .unwrap_or_else(|| PathBuf::from("fl-wrapper-worker.exe"))
}
