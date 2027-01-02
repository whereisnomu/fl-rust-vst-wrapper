"""Run automation on an already prepared, disposable dynamic-tail FL profile."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import time
import wave
import winreg

from fl_studio_mcp.flp_builder import build_flp
import tail_effect_fl as helper
from check_fl_session import running

ROOT = Path(__file__).resolve().parents[1]


def automation_tag(flags):
    fixed = {'--repeat', '--shared-gain', '--gain-trace'}
    trials = [flag for flag in flags if flag.startswith('--trial=')]
    if len(flags) != len(set(flags)) or len(trials) > 1 or any(flag not in fixed and flag not in trials for flag in flags):
        raise ValueError('Invalid automation flags')
    trial = ''
    if trials:
        number = trials[0].removeprefix('--trial=')
        if not number.isascii() or not number.isdigit() or not 1 <= int(number) <= 999 or str(int(number)) != number:
            raise ValueError('Trial must be an integer from 1 to 999 without leading zeros')
        trial = '-trial-' + number
    return '-auto' + ('-shared' if '--shared-gain' in flags else '') + ('-repeat' if '--repeat' in flags else '') + trial


def main():
    out = Path(sys.argv[1]).resolve(strict=True)
    flags = sys.argv[2:]
    tag = automation_tag(flags)
    shared_gain = '--shared-gain' in flags
    if not out.is_relative_to((ROOT / 'target').resolve()) or not (out / 'userdata').is_dir():
        raise ValueError('Expected an existing disposable profile inside target')
    if running():
        raise RuntimeError('FL or a worker is already running')
    names = [out / f'{mode}{tag}{suffix}' for mode in ('native', 'wrapped')
             for suffix in ('.flp', '.wav', '-trace.log', '-engine.log', '-gain-traces')]
    if any(path.exists() for path in names):
        raise FileExistsError('Refusing to overwrite an existing automation result')
    for mode in ('native', 'wrapped'):
        build_flp(out / f'{mode}{tag}.flp', source_path=out / f'{mode}.flp',
                  channels=[{'name': 'Fixture Gain Automation', 'kind': 'automation_clip',
                             'target': {'kind': 'plugin_param', 'track': 0, 'slot': 1, 'param': 0},
                             'points': [{'bar': 0.0, 'value': 1.0}, {'bar': 0.125, 'value': 0.0},
                                        {'bar': 1.0, 'value': 0.0}]}],
                  placements=[{'pattern': 1, 'track': 1, 'start_bar': 1.0, 'length_bars': 1.0},
                              {'channel': 3, 'track': 2, 'start_bar': 1.0, 'length_bars': 1.0}], dry_run=False)
    lab = helper.load_script('tail_lab', 'scripts/tail-fl-lab.py')
    control = helper.load_script('tail_control', 'scripts/tail-fl-control.py')
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, lab.KEY, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        original, kind = winreg.QueryValueEx(key, 'Shared data')
        temporary = str(out / 'userdata') + '\\'
        if running():
            raise RuntimeError('FL started independently')
        try:
            winreg.SetValueEx(key, 'Shared data', 0, kind, temporary)
            for mode in ('native', 'wrapped'):
                env = {k: v for k, v in os.environ.items() if not k.startswith(('FL_WRAPPER_', 'FL_FIXTURE_'))}
                env.update(LOCALAPPDATA=str(out / 'localappdata'), FL_FIXTURE_TAIL='0', FL_FIXTURE_ECHO_FRAMES='0',
                           FL_WRAPPER_LIFECYCLE_TRACE=str(out / f'{mode}{tag}-trace.log'),
                           FL_WRAPPER_TRACE=str(out / f'{mode}{tag}-engine.log'))
                if shared_gain:
                    env['FL_FIXTURE_SHARED_GAIN'] = '1'
                if '--gain-trace' in flags:
                    trace_dir = out / f'{mode}{tag}-gain-traces'
                    trace_dir.mkdir()
                    env['FL_FIXTURE_GAIN_TRACE_DIR'] = str(trace_dir)
                modules = set()
                with subprocess.Popen([lab.FL, '/R', '/Ewav', '/O' + str(out), str(out / f'{mode}{tag}.flp')],
                                      env=env, creationflags=subprocess.CREATE_NO_WINDOW) as proc:
                    deadline = time.monotonic() + 120
                    try:
                        while proc.poll() is None:
                            modules.update(p.lower() for p in control.module_paths(proc.pid))
                            if time.monotonic() > deadline:
                                raise TimeoutError(f'{mode} export timed out')
                            time.sleep(.1)
                        if proc.returncode:
                            raise RuntimeError(f'{mode} FL exited {proc.returncode}')
                    finally:
                        if proc.poll() is None:
                            proc.kill()
                            proc.wait(timeout=10)
                name = 'FL Wrapper Test Effect' if mode == 'native' else 'FL Rust Wrapper Effect'
                binary = out / (name + '.vst3') / 'Contents/x86_64-win' / (name + '.vst3')
                if str(binary).lower() not in modules:
                    raise RuntimeError(f'{mode} local module not observed')
                with wave.open(str(out / f'{mode}{tag}.wav'), 'rb') as wav:
                    pcm = wav.readframes(wav.getnframes())
                    if not pcm or not any(pcm):
                        raise RuntimeError(f'{mode} rendered silence')
                    print(mode, wav.getparams(), 'pcm_sha256', hashlib.sha256(pcm).hexdigest(), flush=True)
        finally:
            current, _ = winreg.QueryValueEx(key, 'Shared data')
            if current != temporary:
                raise RuntimeError('Shared data changed independently; not restoring over it')
            winreg.SetValueEx(key, 'Shared data', 0, kind, original)


if __name__ == '__main__':
    main()
