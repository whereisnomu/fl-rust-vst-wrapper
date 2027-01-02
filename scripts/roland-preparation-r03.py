"""Compare D-50 in FL with one diagnostic worker and a disposable profile."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import winreg
import xml.etree.ElementTree as ET

import tail_effect_fl as helper
from check_fl_session import running
from drum_pair import DB, LAB, ROOT, make_project, samples
from menu_bridge import parse
from preset_import import encode
from roland_pair import attack, digest, last_signal, presets
from roland_single import single_note


def validated_midi(lines):
    events = [dict(part.split('=', 1) for part in line.split()) for line in lines]
    expected = ((144, 36, 100, 4725), (128, 36, 64, 9450))
    if len(events) != len(expected):
        raise ValueError(f'Expected two note events, got {len(events)}')
    for event, (status, note, velocity, frame) in zip(events, expected, strict=True):
        if (int(event['status']), int(event['note']), int(event['velocity']),
            int(event['position']) + int(event['offset'])) != (status, note, velocity, frame):
            raise ValueError(f'Unexpected MIDI event: {event!r}')
        if int(event['offset']) < 0 or event['present'] != 'true' or event['playing'] != 'true':
            raise ValueError(f'Invalid MIDI event context: {event!r}')
    return events


def validated_vst3_midi(lines):
    events = [dict(part.split('=', 1) for part in line.split()) for line in lines]
    expected = ((0, 100 / 127, 4725), (1, 64 / 127, 9450))
    if len(events) != len(expected):
        raise ValueError(f'Expected two VST3 note events, got {len(events)}')
    for event, (kind, velocity, frame) in zip(events, expected, strict=True):
        if (int(event['type']), int(event['bus']), int(event['channel']), int(event['pitch']),
            int(event['position']) + int(event['offset'])) != (kind, 0, 0, 36, frame):
            raise ValueError(f'Unexpected VST3 event: {event!r}')
        if int(event['offset']) < 0 or abs(float(event['velocity']) - velocity) > 1e-6:
            raise ValueError(f'Invalid VST3 event velocity or offset: {event!r}')
    return events


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='New directory inside target')
    parser.add_argument('--stock-repeats', type=int, choices=range(5), default=0,
                        help='Additional stock exports interleaved with bridge runs (0–4)')
    args = parser.parse_args()
    out = args.output.resolve()
    if not out.is_relative_to((ROOT / 'target').resolve()) or out == (ROOT / 'target').resolve():
        raise ValueError('Output must be a new directory inside target')
    if out.exists() or running():
        raise RuntimeError('Output already exists or FL/worker is running')
    lab = helper.load_script('tail_lab', 'scripts/tail-fl-lab.py')
    control = helper.load_script('tail_control', 'scripts/tail-fl-control.py')
    worker = ROOT / 'target/roland-preparation-r03-build/release/fl-wrapper-worker.exe'
    wrapper = ROOT / 'target/context-instrument-build/release/fl_wrapper.dll'
    worker.resolve(strict=True)
    wrapper.resolve(strict=True)
    raw, routes = presets((DB / 'Installed/Generators/VST3/D-50.fst').read_bytes(),
                          (ROOT / 'target/rust-roland-restore.flp').read_bytes())
    out.mkdir()
    profile = out / 'userdata'
    shutil.copytree(lab.SOURCE, profile)
    bundle, binary = helper.bundle(out, 'FL Rust Wrapper', wrapper, worker)
    database = profile / 'FL Studio/Presets/Plugin database/Installed'
    helper.redirect(database, 'Generators', 'FL Rust Wrapper', binary)
    prefix, fields = parse(routes[1])
    fields[55] = str(binary).encode()
    routes = (routes[0], encode(prefix, 8, fields))
    projects = {}
    for mode, preset in zip(('stock', 'wrapped'), routes, strict=True):
        data = single_note(make_project(LAB.read_bytes(), preset, 'D-50'), 24)
        projects[mode] = out / (mode + '.flp')
        with projects[mode].open('xb') as f:
            f.write(data)
    report = ET.Element('d50_preparation', component_sha256=digest(raw),
                        worker_sha256=digest(worker.read_bytes()), wrapper_sha256=digest(wrapper.read_bytes()),
                        lead_frames='4725', note_ticks='24')
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, lab.KEY, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        original, kind = winreg.QueryValueEx(key, 'Shared data')
        temporary = str(profile) + '\\'
        if running():
            raise RuntimeError('FL started independently')
        try:
            winreg.SetValueEx(key, 'Shared data', 0, kind, temporary)
            cases = [('stock', 'stock', False)]
            for index, (name, disabled) in enumerate((('enabled', False), ('disabled', True),
                                                       ('enabled-repeat', False), ('disabled-repeat', True)), 1):
                cases.append((name, 'wrapped', disabled))
                if index <= args.stock_repeats:
                    cases.append((f'stock-repeat-{index}', 'stock', False))
            for name, mode, disabled in cases:
                folder = out / name
                folder.mkdir()
                env = {k: v for k, v in os.environ.items() if not k.startswith(('FL_WRAPPER_', 'FL_FIXTURE_'))}
                env.update(LOCALAPPDATA=str(out / 'localappdata'), FL_WRAPPER_WORKER=str(worker),
                           FL_WRAPPER_TRACE=str(folder / 'engine.log'),
                           FL_WRAPPER_TEST_PREPARATION_LOG=str(folder / 'preparation.log'),
                           FL_WRAPPER_TEST_MIDI_LOG=str(folder / 'midi.log'),
                           FL_WRAPPER_TEST_VST3_MIDI_LOG=str(folder / 'vst3-midi.log'))
                if disabled:
                    env['FL_WRAPPER_TEST_DISABLE_D50_PREPARATION'] = '1'
                observed = set()
                worker_observed = set()
                with subprocess.Popen([lab.FL, '/R', '/Ewav', '/O' + str(folder), str(projects[mode])],
                                      env=env, creationflags=subprocess.CREATE_NO_WINDOW) as proc:
                    deadline = time.monotonic() + 120
                    try:
                        while proc.poll() is None:
                            observed.update(p.lower() for p in control.module_paths(proc.pid))
                            log_path = folder / 'engine.log'
                            if log_path.exists():
                                for pid in set(re.findall(r'load_ready pid=(\d+)', log_path.read_text(errors='replace'))):
                                    worker_observed.update(p.lower() for p in control.module_paths(int(pid)))
                            if time.monotonic() > deadline:
                                raise TimeoutError(name)
                            time.sleep(.1)
                        if proc.returncode:
                            raise RuntimeError(f'{name} FL exited {proc.returncode}')
                    finally:
                        if proc.poll() is None:
                            proc.kill()
                            proc.wait(timeout=10)
                if mode == 'wrapped' and str(binary).lower() not in observed:
                    raise RuntimeError('Local wrapper not observed')
                if mode == 'wrapped' and (str(worker).lower() not in worker_observed or
                                          not any('d-50.vst3' in p for p in worker_observed)):
                    raise RuntimeError('Diagnostic worker and D-50 were not observed together')
                wav = folder / (mode + '.wav')
                track = samples(wav)
                if not any(track):
                    raise RuntimeError(f'{name} is silent')
                log = (folder / 'engine.log').read_text(errors='replace') if mode == 'wrapped' else ''
                if mode == 'wrapped' and not re.search(r'load_ready pid=\d+', log):
                    raise RuntimeError('No worker load confirmation')
                if mode == 'wrapped':
                    preparation = (folder / 'preparation.log').read_text().splitlines()
                    expected = f'd50_preparation_frames={0 if disabled else 4410}'
                    if not preparation or any(line != expected for line in preparation):
                        raise RuntimeError(f'Unexpected D-50 preparation trace: {preparation!r}')
                    midi = validated_midi((folder / 'midi.log').read_text().splitlines())
                    vst3_midi = validated_vst3_midi((folder / 'vst3-midi.log').read_text().splitlines())
                row = ET.SubElement(report, 'run', name=name, project_sha256=digest(projects[mode].read_bytes()),
                                    pcm_sha256=hashlib.sha256(track.tobytes()).hexdigest(),
                                    last_above_512=str(last_signal(track)), frames=str(len(track)//2))
                row.attrib.update(attack(track, 4725))
                row.set('attack_valid', str(int(row.get('note_peak')) >= 2048 and int(row.get('attack_frame')) >= 0).lower())
                row.set('worker_path_observed', str(mode == 'wrapped').lower())
                if mode == 'wrapped':
                    row.set('preparation_frames_observed', str(0 if disabled else 4410))
                    for event in midi:
                        ET.SubElement(row, 'midi', **event)
                    for event in vst3_midi:
                        ET.SubElement(row, 'vst3_midi', **event)
                print(name, row.attrib, flush=True)
                ET.indent(report)
                ET.ElementTree(report).write(out / 'result.xml', encoding='utf-8', xml_declaration=True)
        finally:
            current, _ = winreg.QueryValueEx(key, 'Shared data')
            if current != temporary:
                raise RuntimeError('Shared data changed independently; not restoring over it')
            winreg.SetValueEx(key, 'Shared data', 0, kind, original)


if __name__ == '__main__':
    main()
