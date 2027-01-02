use fl_engine::{MAX_PARAMS, WrapperEngine};
use fl_shell::Backend;
use vst_audio::{AudioEvent, Transport};

struct Wrapper(WrapperEngine);
impl Backend for Wrapper {
    const NAME: &'static str = if cfg!(all(feature = "lab", feature = "effect")) {
        "FL Rust Wrapper Lab Effect"
    } else if cfg!(feature = "lab") {
        "FL Rust Wrapper Lab"
    } else if cfg!(feature = "effect") {
        "FL Rust Wrapper Effect"
    } else {
        "FL Rust Wrapper"
    };
    const SINGLE_CLASS: Option<bool> = Some(!cfg!(feature = "effect"));
    const IDS: [[u32; 4]; 2] = if cfg!(feature = "lab") {
        [
            [0x464C5257, 0x54100901, 0xA1748241, 0x01000091],
            [0x464C5257, 0x54100902, 0xA1748241, 0x01000092],
        ]
    } else {
        [
            [0x464C5257, 0x54100101, 0xA1748241, 0x01000001],
            [0x464C5257, 0x54100102, 0xA1748241, 0x01000002],
        ]
    };
    const PARAMS: usize = MAX_PARAMS;
    const EDITOR: bool = true;
    const ANALYZER: bool = true;
    const MIDI_MAPPING: bool = true;
    fn new(_: bool) -> Self {
        Self(WrapperEngine::new())
    }
    fn configure(&self, rate: u32, frames: u32) -> bool {
        self.0.configure(rate, frames)
    }
    fn configure_offline(&self, rate: u32, _frames: u32) -> bool {
        self.0.configure_offline(rate)
    }
    fn start_processing(&self) {
        self.0.start_processing();
    }
    fn export_warning(&self) -> Option<String> {
        self.0.export_failure().map(|failure| failure.caption())
    }
    fn process_offline(
        &self,
        input: &[&[f32]],
        output: &mut [&mut [f32]],
        events: &[AudioEvent],
        transport: Option<Transport>,
    ) -> bool {
        self.0.process_offline(input, output, events, transport)
    }
    fn process(
        &self,
        input: &[&[f32]],
        output: &mut [&mut [f32]],
        events: &[AudioEvent],
        transport: Option<Transport>,
    ) {
        self.0.process(input, output, events, transport);
    }
    fn set_param(&self, id: u32, value: f64) {
        self.0.set_param(id, value);
    }
    fn set_controller_param(&self, id: u32, value: f64) {
        self.0.set_controller_param(id, value);
    }
    fn get_param(&self, id: u32) -> f64 {
        self.0.get_param(id)
    }
    fn state(&self) -> Vec<u8> {
        self.0.state()
    }
    fn restore(&self, bytes: &[u8]) -> bool {
        self.0.restore(bytes)
    }
    fn latency(&self) -> u32 {
        self.0.latency()
    }
    fn tail_samples(&self) -> u32 {
        self.0.tail_samples()
    }
    fn select_plugin(&self, path: &str) {
        self.0.select_plugin(path);
    }
    fn retry_load(&self) -> bool {
        self.0.retry_load()
    }
    fn editor_worker(&self) -> Option<u32> {
        self.0.worker_pid()
    }
    fn embed(&self, hwnd: u64) -> bool {
        !self.parameter_editor()
            && self
                .0
                .open_editor_in(vst_audio::ParentWindow::Win32 { hwnd })
    }
    fn close_editor(&self) {
        self.0.close_editor();
    }
    fn open_editor(&self) {
        if !self.parameter_editor() {
            self.0.open_editor();
        }
    }
    fn parameter_editor(&self) -> bool {
        // FL-007: these Audiority builds terminate the worker in createView.
        self.0.failed_view()
            || matches!(
                self.selected_class().as_ref(),
                Some(b"DTSVPrdsr phase\0" | b"fTSV1Lf7langer 1")
            )
    }
    fn status(&self) -> String {
        self.0.status()
    }
    fn editor_error(&self) -> Option<String> {
        self.0.editor_error()
    }
    fn parameter_error(&self) -> Option<String> {
        self.0.parameter_error()
    }
    fn analysis_enabled(&self) -> bool {
        self.0.analysis_enabled()
    }
    fn set_analysis_enabled(&self, enabled: bool) {
        self.0.set_analysis_enabled(enabled);
    }
    fn analysis_status(&self) -> String {
        self.0.analysis_status()
    }
    fn plugin_path(&self) -> String {
        self.0.plugin_path()
    }
    fn scan_classes(&self) {
        self.0.scan_classes();
    }
    fn scan_catalog(&self) {
        self.0.scan_catalog();
    }
    fn catalog_revision(&self) -> u64 {
        self.0.catalog_revision()
    }
    fn catalog(&self) -> Vec<String> {
        self.0.catalog()
    }
    fn classes(&self) -> Vec<([u8; 16], String)> {
        self.0.classes()
    }
    fn select_class(&self, id: Option<[u8; 16]>) {
        self.0.select_class(id);
    }
    fn selected_class(&self) -> Option<[u8; 16]> {
        self.0.selected_class()
    }
    fn parameter_names(&self) -> Vec<String> {
        self.0.names()
    }
    fn take_edits(&self) -> Vec<(u32, vst_audio::EditPhase, f64)> {
        self.0.take_edits()
    }
}
fl_shell::export_vst!(Wrapper);
