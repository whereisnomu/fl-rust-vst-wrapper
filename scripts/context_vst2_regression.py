"""Verify VST2 getTime through isolated x64 and x86 workers."""
import argparse
import os
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET

from context_regression import ROOT, machine, sha


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('report', type=Path, help='New XML report')
    parser.add_argument('--values', action='store_true', help='Check numeric context fields')
    args = parser.parse_args()
    worker_dir = ROOT / 'target/vst2-context-test'
    probe = ROOT / 'target/release/fl-audio-regression.exe'
    fixtures = {64: ROOT / 'target/vst2-context-fixture.dll',
                32: ROOT / 'target/vst2-context-fixture-x86.dll'}
    source = ROOT / 'fixture/vst2_context_fixture.rs'
    if args.values:
        probe = ROOT / 'target/context-values-build/release/fl-audio-regression.exe'
        fixtures = {64: ROOT / 'target/vst2-context-values.dll',
                    32: ROOT / 'target/vst2-context-values-x86.dll'}
        source = ROOT / 'fixture/vst2_context_values.rs'
    workers = {64: worker_dir / 'fl-wrapper-worker.exe',
               32: worker_dir / 'fl-wrapper-worker-x86.exe'}
    artifacts = [probe, *fixtures.values(), *workers.values(), source]
    hashes = {str(p.relative_to(ROOT)): sha(p) for p in artifacts}
    for bits, expected in ((64, 0x8664), (32, 0x14c)):
        if machine(fixtures[bits]) != expected or machine(workers[bits]) != expected:
            raise RuntimeError(f'Unexpected PE architecture: {bits}')
    env = {k: v for k, v in os.environ.items() if not k.startswith(('FL_WRAPPER_', 'FL_FIXTURE_'))}
    env['FL_WRAPPER_WORKER'] = str(workers[64])
    report = ET.Element('vst2_context_regression', protocol='6',
                        scope='offline synthetic effect through separate worker, no FL',
                        limitations='No realtime, FL Studio, third-party VST2, or complete numeric-field coverage',
                        mode='values' if args.values else 'flags')
    for path, digest in hashes.items():
        ET.SubElement(report, 'artifact', path=path, sha256=digest)
    expected = ('context_values=pass cases=5 missed_frames=0' if args.values else
                'contexts=5 null=2 empty=1 partial=1 full=1 missed_frames=0')
    for bits, fixture in fixtures.items():
        run = subprocess.run([probe, fixture, '--context-vst2-values' if args.values else '--context-vst2'], env=env, cwd=ROOT,
                             capture_output=True, text=True, timeout=100,
                             creationflags=subprocess.CREATE_NO_WINDOW)
        if run.returncode or expected not in run.stdout:
            raise RuntimeError(f'{bits}-bit failed: {run.stdout} {run.stderr}')
        print(f'{bits}-bit: {run.stdout.strip()}', flush=True)
        ET.SubElement(report, 'run', architecture=str(bits), result='pass', observed=expected)
    if hashes != {str(p.relative_to(ROOT)): sha(p) for p in artifacts}:
        raise RuntimeError('Test artifact changed')
    ET.indent(report)
    with args.report.open('xb') as stream:
        ET.ElementTree(report).write(stream, encoding='utf-8', xml_declaration=True)


if __name__ == '__main__':
    main()
