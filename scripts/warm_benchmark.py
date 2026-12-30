"""Release engine test. Run once in a clean output directory from the workspace."""
from pathlib import Path
import subprocess,os,re,xml.etree.ElementTree as ET
import sys
out=Path(sys.argv[1])
out.mkdir(exist_ok=False)
root=ET.Element("prewarm",rate="48000",frames="128",scope="engine only",os_cache="uncontrolled")
for path in [Path('dist/FL Wrapper Test.vst3').resolve(),Path('C:/Program Files/Common Files/VST3/kiloHearts/kHs Gain.vst3')]:
 for mode in ['off','on']:
    env=dict(os.environ,FL_WRAPPER_TRACE=str((out/'warm.log').resolve()),FL_WRAPPER_PREWARM=str(path) if mode=='on' else '')
    args=['target/release/fl-lifecycle.exe',str(path),'--repeat']+(['--stage-test'] if path.name.startswith('FL') else [])
    r=subprocess.run(args,capture_output=True,text=True,timeout=40,env=env,creationflags=subprocess.CREATE_NO_WINDOW)
    print(path.name,mode,r.stderr,flush=True)
    group=ET.SubElement(root,'series',plugin=path.name,mode=mode)
    for line in r.stdout.splitlines():
        if line.startswith('engine_load_ms='):
            row=ET.SubElement(group,'run',dict(re.findall(r'(\w+)=(\S+)',line)))
        if line.startswith(('first_signal','drop_return')):
            row.attrib.update(dict(re.findall(r'(\w+)=(\S+)',line)))
            print(line)
    r.check_returncode()
    assert len(group)==len(set(x.get('worker_pid') for x in group))==4
    assert all(x.get('stopped')=='true' and x.get('status')=='Running' for x in group)
    trace=(out/'warm.log').read_text()
    ready=set(re.findall(r"prime_ready pid=(\d+)",trace))
    for j,row in enumerate(group):
        assert (row.get("worker_pid") in ready)==(mode=="on" and j>0)
        expected=(0.019685 if j==0 else 0.078740) if path.name.startswith("FL") else 0.25
        assert abs(float(row.get("peak"))-expected)<0.00001
    ET.indent(root)
    ET.ElementTree(root).write(out/'warm.xml')
