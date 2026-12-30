use fl_engine::Preset;
use std::path::PathBuf;

#[test]
fn preset_round_trip_preserves_path_and_opaque_state() {
    let preset = Preset {
        plugin: PathBuf::from("C:/VST/Синт.vst3"),
        class_id: Some([17; 16]),
        state: vec![0, 255, 17],
    };
    let bytes = preset.encode().unwrap();
    assert_eq!(Preset::decode(&bytes).unwrap(), preset);
}

#[test]
fn malformed_or_trailing_state_is_rejected() {
    let preset = Preset {
        plugin: PathBuf::from("test.vst3"),
        class_id: None,
        state: vec![42],
    };
    let mut bytes = preset.encode().unwrap();
    assert!(Preset::decode(&bytes[..bytes.len() - 1]).is_err());
    bytes.push(0);
    assert!(Preset::decode(&bytes).is_err());
    assert!(Preset::decode(b"wrong").is_err());
}
