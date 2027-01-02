"""Run from repository root with a trusted local wrapper_batch XML and exact plugin names."""
import argparse
import hashlib
from datetime import date
from html import escape
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
import json
import os
import re
import tempfile
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET
import plugin_matrix as matrix
from bundle_install import bundle_manifest
from menu_bridge import NATIVE_EDITOR_IDS


def metadata(args, root, plugins):
    audio = ET.parse(args.inventory).getroot()
    if audio.get("version") == "2":
        from wrapper_batch import fingerprint, validate_checkpoint
        items = [{k: v for k, v in p.attrib.items() if k != "outcome"} for p in audio]
        attrs = dict(version="2", timeout=audio.attrib["timeout"], rate="48000", block="128",
                     fingerprint=fingerprint(items))
        validate_checkpoint(audio, attrs, items)
        if args.dist:
            for name in ("FL Rust Wrapper.vst3", "FL Rust Wrapper Effect.vst3"):
                installed = Path(os.environ["LOCALAPPDATA"]) / "Programs/Common/VST3" / name
                if bundle_manifest(root / name) != bundle_manifest(installed):
                    raise ValueError("Dist differs from the installed audio test bundles")
    names = {"FL Rust Wrapper" + (" Effect" if p.get("kind") == "effect" else "") + ".vst3"
             for p in plugins}
    manifest = {name: bundle_manifest(root / name) for name in sorted(names)}
    probe = Path("target/release/fl-ui-probe.exe")
    inputs = [manifest, hashlib.sha256(probe.read_bytes()).hexdigest(),
              hashlib.sha256(args.inventory.read_bytes()).hexdigest(),
              [p.get("entry") for p in plugins], os.environ.get("FL_PROBE_DPI"),
              sorted(cid.hex() for cid in NATIVE_EDITOR_IDS)]
    if args.jobs != 1:
        inputs.append({"jobs": args.jobs})
    return dict(scope="offscreen HWND only", bundles="dist" if args.dist else "installed",
                skip_native=str(args.skip_native), slow=str(args.slow), format=args.format,
                fingerprint=hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest())


def checkpoint(path, attrs, plugins, resume):
    entries = [p.get("entry") for p in plugins]
    if not all(entries) or len(set(entries)) != len(entries):
        raise ValueError("Expected unique nonempty inventory entries")
    if not resume:
        out = ET.Element("gui_checks", attrs)
        with path.open("xb") as report:
            ET.ElementTree(out).write(report, encoding="utf-8")
        return out
    out = ET.parse(path).getroot()
    if out.tag != "gui_checks" or out.attrib != attrs or len(out) > len(plugins):
        raise ValueError("Report differs from the inventory, probe, wrapper or options")
    for old, current in zip(out, plugins):
        if old.tag != "plugin" or any(old.get(k) != current.get(k) for k in ("name","entry","format","cid")):
            raise ValueError("GUI checkpoint order or plugin identity changed")
        if old.get("status") not in {"native_menu","parameter_ui","pass","timeout","unconfirmed","worker_failed","load_failed"}:
            raise ValueError("Unknown GUI result")
        excluded = attrs["skip_native"] == "True" and bytes.fromhex(current.get("cid","")) in NATIVE_EDITOR_IDS
        if excluded != (old.get("status") == "native_menu"):
            raise ValueError("Inconsistent native menu exclusion")
        if old.get("status") == "pass" and not native_complete(old.text or ""):
            raise ValueError("Incomplete native GUI checkpoint")
        if old.get("status") == "parameter_ui" and not parameters_complete(old.text or ""):
            raise ValueError("Incomplete parameter UI checkpoint")
    return out


def idle_checks(log, cycles):
    rows = re.findall(r"^idle_stage=(hide|remove) capture=free responsive_windows=(\d+)\r?$", log, re.M)
    if ([stage for stage, count in rows] != ["hide", "remove"] * cycles
            or log.count("idle_stage=") != 2 * cycles):
        raise ValueError("Missing or out-of-order idle editor checks")
    return [int(count) for stage, count in rows]


def native_complete(log):
    try:
        counts = idle_checks(log, 2)
    except ValueError:
        return False
    return (log.count("visible_child=") == 4 and all(counts)
            and re.findall(r"^compact_cycle=(\d+) hide_show_remove=ok", log, re.M) == ["0", "1"]
            and "packaged_editor_probe=ok" in log)


def parameters_complete(log):
    return (re.findall(r"^parameter_cycle=(\d+) ", log, re.M) == ["0", "1"]
            and "packaged_editor_probe=ok" in log)


def check(p, root, slow):
    name = "FL Rust Wrapper" + (" Effect" if p.get("kind") == "effect" else "") + ".vst3"
    dll = root / name / "Contents/x86_64-win" / name
    env = {k: v for k, v in os.environ.items()
           if k == "FL_PROBE_DPI" or not k.startswith(("FL_PROBE_", "FL_FIXTURE_", "FL_WRAPPER_"))}
    env.update(FL_PROBE_NATIVE_GUI="1", FL_PROBE_COMPACT="1", FL_PROBE_WAIT_JOB="1",
               FL_WRAPPER_PLUGIN=p.attrib["target"], FL_WRAPPER_CLASS_ID=p.attrib["cid"])
    timeout = 100 if slow else 32
    if slow:
        env["FL_PROBE_SLOW_GUI"] = "1"
    with tempfile.TemporaryDirectory() as directory:
        trace = Path(directory) / "editor.log"
        env["FL_WRAPPER_TRACE"] = str(trace)
        try:
            code, log = matrix.invoke(["target/release/fl-ui-probe.exe", str(dll)],env,timeout)
        except subprocess.TimeoutExpired:
            return "timeout", f"Probe exceeded {timeout} seconds"
        events = trace.read_text(errors="replace") if trace.exists() else ""
    stages = [line for line in events.splitlines() if "gui_stage=" in line]
    log += "".join(line + "\n" for line in events.splitlines() if "layout inputs=" in line)
    if "load_failed" in events:
        return "load_failed", log + "\n".join(line for line in events.splitlines() if "load_failed" in line)
    if "worker_failed" in events or "editor_failed worker exited" in events:
        return "worker_failed", log + "\n".join(stages)
    if code == 0 and parameters_complete(log) and not stages:
        return "parameter_ui", log
    ok = code == 0 and native_complete(log)
    return ("pass" if ok else "unconfirmed"), log


def dashboard(plugins, gui):
    labels = {"pass": "Редактор", "parameter_ui": "Параметры", "native_menu": "Штатное меню",
              "timeout": "Тайм-аут", "unconfirmed": "Не подтверждено", "worker_failed": "Сбой процесса",
              "load_failed": "Ошибка загрузки", "signal": "Сигнал", "silent": "Тишина"}
    rows = []
    counts = Counter()
    for audio, window in zip(plugins, gui, strict=True):
        if any(audio.get(k) != window.get(k) for k in ("entry", "cid", "format", "name")):
            raise ValueError("Different GUI and audio entries")
        result = audio.find("rust")
        status, sound = window.get("status"), audio.get("outcome")
        if result is None or not sound or result.get("status") != sound or status not in labels:
            raise ValueError("Incomplete probe result")
        counts.update((status, sound))
        group = ("error" if status not in ("pass", "native_menu", "parameter_ui") or
                 sound not in ("silent", "signal") else status)
        cells = (audio.get("name"), audio.get("format"),
                 "Installed" if audio.get("entry").startswith("Installed/") else "Избранное",
                 labels[status], labels.get(sound, "Ошибка"), result.get("inner_ready_ms", "—"))
        row = "".join("<td>" + escape(str(value)) + "</td>" for value in cells)
        rows.append((cells[0].casefold(), f'<tr data-group="{group}" data-quiet="{int(sound=="silent")}">{row}</tr>'))
    page = """<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>FL Rust Wrapper · Совместимость</title>
<style>
body{background:#111820;color:#ebf1fa;font:16px/1.5 "Segoe UI",sans-serif;margin:4% auto;padding:0 4%;max-width:1060px}
h1{font-size:clamp(23px,4vw,36px);margin:0}small,p,th{color:#aabdd2}strong{color:#6fe2bc}
input,select{padding:10px;border:1px solid #54677d;background:#192738;color:inherit;border-radius:6px;font:inherit;margin:4px 8px 12px 0}
div{overflow:auto;max-height:65vh}table{border-collapse:collapse;width:100%;white-space:nowrap}
th,td{padding:9px 13px;text-align:left;border-bottom:1px solid #344150}
th{position:sticky;top:0;background:#202e40}td:last-child,th:last-child{text-align:right;font-variant-numeric:tabular-nums}
tr[data-group=pass] td:nth-child(4),td:nth-child(5){color:#6fe2bc}
tr[data-group=native_menu] td:nth-child(4){color:#aabdd2}
tr[data-group=parameter_ui] td:nth-child(4),tr[data-quiet="1"] td:nth-child(5){color:#ffca74}
tr[data-group=error] td{color:#ffa095}
</style><body><small>FL RUST WRAPPER · VST2 / VST3</small><h1>Редакторы и звук</h1>"""
    page += (f'<p>Редакторы <strong>{counts["pass"]}</strong> · Панели параметров {counts["parameter_ui"]} · '
             f'Штатное меню {counts["native_menu"]} · Сигнал {counts["signal"]} · Тишина {counts["silent"]}</p>')
    page += """<p>Строка соответствует записи FL. Названия могут повторяться. Окно проверено вне экрана.
«Штатное меню» означает пропуск теста окна. Звук измерен отдельно через Rust.
Тишина требует проверки с подходящей нотой и пресетом.</p>
<input id="q" type="search" placeholder="Поиск плагина" aria-label="Поиск плагина">
<select id="filter" aria-label="Результат"><option value="">Все проверки</option>
<option value="error">Ошибки</option><option value="quiet">Без сигнала</option>
<option value="native_menu">Штатное меню</option><option value="parameter_ui">Панель параметров</option>
<option value="pass">Редактор</option></select><output aria-live="polite"></output>
<div><table><thead><tr><th>Плагин</th><th>Формат</th><th>Источник</th><th>Окно</th>
<th>Аудиопроба</th><th>Готовность, мс</th></tr></thead><tbody>"""
    page += "".join(row for _,row in sorted(rows))
    return page + """</tbody></table></div><script>
const search=document.querySelector('#q'),filter=document.querySelector('#filter'),rows=document.querySelectorAll('tbody tr');
function update(){
 let n=0;
 for(const r of rows){
  const matches=filter.value==='quiet'?r.dataset.quiet==='1':!filter.value||r.dataset.group===filter.value;
  r.hidden=!matches||!r.textContent.toLowerCase().includes(search.value.trim().toLowerCase());
  if(!r.hidden)n++;
 }
 document.querySelector('output').textContent=n+' / '+rows.length;
}
search.oninput=filter.onchange=update;update();
</script></body></html>"""


def worker_bits(path):
    if path.is_dir():
        path = path / "Contents/x86_64-win" / path.name
    with path.open("rb") as stream:
        if stream.read(2) != b"MZ":
            raise ValueError("Invalid DOS signature")
        stream.seek(60)
        stream.seek(int.from_bytes(stream.read(4), "little"))
        signature = stream.read(6)
    if signature == b"PE\0\0\x4c\x01":
        return "32"
    if signature == b"PE\0\0\x64\x86":
        return "64"
    raise ValueError("Unsupported processor architecture")


def summary(audio, gui, setup_hash):
    """Keep only the public result fields, never raw logs, paths or preset contents."""
    dashboard(list(audio), gui)  # same strict ordering and status checks as the HTML
    if (audio.get("version") != "2" or gui.get("bundles") != "installed"
            or not audio.get("fingerprint") or not gui.get("fingerprint")):
        raise ValueError("Use a full installed run and a version 2 audio report")
    root = ET.Element("regression", date=date.today().isoformat(),
                      scope="Windows, installed wrapper, offscreen GUI and separate audio probe",
                      gui_fingerprint=gui.attrib["fingerprint"], audio_fingerprint=audio.attrib["fingerprint"],
                      rate=audio.attrib["rate"], block=audio.attrib["block"], setup_sha256=setup_hash)
    for plugin, window in zip(audio, gui, strict=True):
        result = plugin.find("rust")
        fields = {k: plugin.attrib[k] for k in ("name", "format", "kind", "cid")}
        fields.update(source="Installed" if plugin.attrib["entry"].startswith("Installed/") else "favourite",
                      gui=window.attrib["status"], audio=result.attrib["status"],
                      worker_bits=worker_bits(Path(plugin.attrib["target"])))
        for src, dst in (("inner_ready_ms", "ready_ms"), ("peak", "peak"),
                         ("first_signal_frame", "first_signal_frame")):
            if src in result.attrib:
                fields[dst] = result.attrib[src]
        if fields["gui"] == "pass":
            counts = idle_checks(window.text or "", 2)
            if not all(counts):
                raise ValueError("Worker input queue not confirmed")
            fields["idle_responses"] = ",".join(map(str, counts))
        ET.SubElement(root, "plugin", **fields)
    ET.indent(root)
    return root


def ordered_checks(plugins, root, slow, skip_native, jobs):
    """Keep checkpoint order deterministic. Never run two classes from one DLL together."""
    def key(item):
        return os.path.normcase(os.path.abspath(item.get("target", "")))

    locks = {key(p): Lock() for p in plugins}

    def inspect(p):
        if skip_native and bytes.fromhex(p.get("cid", "")) in NATIVE_EDITOR_IDS:
            return "native_menu", "Excluded by menu policy, no GUI test"
        with locks[key(p)]:
            return check(p, root, slow)

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        for plugin, result in zip(plugins, pool.map(inspect, plugins), strict=True):
            yield plugin, result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inventory", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--html", type=Path, help="New local searchable audio and GUI report")
    parser.add_argument("--summary", type=Path, help="New XML without file paths or logs. Requires verified installed setup")
    parser.add_argument("--dist", action="store_true", help="Test local bundles instead of installed ones")
    parser.add_argument("--resume", action="store_true", help="Continue the same run, retaining failures")
    parser.add_argument("--slow", action="store_true", help="Allow larger plugins extra initialization time")
    parser.add_argument("--jobs", type=int, choices=range(1, 5), default=1,
                        help="Parallel offscreen probes, one at a time per module")
    parser.add_argument("--all", action="store_true", help="Use every matching entry in the trusted report")
    parser.add_argument("--skip-native", action="store_true", help="Record menu exceptions without starting them")
    parser.add_argument("--controller-regression", action="store_true",
                        help="Require the full set of previously failing VST3 class IDs and their original editors")
    parser.add_argument("--format", choices=("VST2", "VST3", "both"), default="VST3")
    parser.add_argument("names", nargs="*")
    args = parser.parse_args()
    if sum((args.all, bool(args.names), args.controller_regression)) != 1:
        parser.error("Supply exact names, --all or --controller-regression")
    if args.controller_regression and (args.skip_native or args.format == "VST2"):
        parser.error("Controller regression requires VST3 without exclusions")
    root = Path("dist").resolve() if args.dist else Path(os.environ["LOCALAPPDATA"]) / "Programs/Common/VST3"
    plugins = [p for p in ET.parse(args.inventory).getroot().findall("plugin")
               if (args.all or args.controller_regression or p.get("name") in args.names)
               and p.get("format") in ("VST2", "VST3") and args.format in ("both", p.get("format"))]
    if args.controller_regression:
        rows = Path(__file__).with_name("controller_regression.txt").read_text(encoding="utf-8").splitlines()
        ids = {row.split()[0] for row in rows}
        if len(ids) != 34 or len(ids) != len(rows) or any(len(bytes.fromhex(cid)) != 16 for cid in ids):
            parser.error("Invalid controller regression list")
        plugins = [p for p in plugins if p.get("format") == "VST3" and p.get("cid") in ids]
        missing_ids = ids - {p.get("cid") for p in plugins}
        if missing_ids:
            parser.error(f"Missing controller regression IDs: {sorted(missing_ids)}")
    if not plugins:
        parser.error("No matching VST entries")
    missing = set(args.names) - {p.get("name") for p in plugins}
    if missing:
        parser.error(f"No matching VST entries for {sorted(missing)}")
    if args.output.suffix.lower() != ".xml":
        parser.error("Expected an XML output")
    if args.html and (args.html.suffix.lower() != ".html" or args.html.exists()):
        parser.error("Choose a new HTML output")
    if args.summary and (args.summary.suffix.lower() != ".xml" or args.summary.exists()
                         or args.summary.resolve() == args.output.resolve() or args.dist
                         or not args.all or args.format != "both" or args.skip_native):
        parser.error("Choose a new summary XML and use --all --format both on installed bundles")
    try:
        attrs = metadata(args, root, plugins)
        out = checkpoint(args.output, attrs, plugins, args.resume)
    except (OSError, ValueError, ET.ParseError, KeyError) as exc:
        parser.error(str(exc))
    for p, (status, log) in ordered_checks(plugins[len(out):], root, args.slow, args.skip_native, args.jobs):
        print(p.get("name"), status, flush=True)
        ET.SubElement(out, "plugin", name=p.get("name"), cid=p.get("cid"), format=p.get("format"),
                      entry=p.get("entry"), status=status).text = log
        matrix.save(out, args.output)
    if metadata(args, root, plugins) != attrs:
        parser.error("Inputs changed during GUI checks. Rerun with a fresh XML file.")
    if args.summary:
        import sys
        setup = Path("releases/FL-Rust-Wrapper-Setup.exe")
        digest = hashlib.sha256(setup.read_bytes()).hexdigest()
        subprocess.run([sys.executable, "-B", "scripts/release_check.py", "--installed"],
                       check=True, timeout=150, creationflags=subprocess.CREATE_NO_WINDOW)
        if digest != hashlib.sha256(setup.read_bytes()).hexdigest():
            parser.error("Installer changed during validation")
        report = summary(ET.parse(args.inventory).getroot(), out, digest)
        with args.summary.open("xb") as stream:
            ET.ElementTree(report).write(stream, encoding="utf-8", xml_declaration=True)
    if args.html:
        page = dashboard(plugins, out)
        with args.html.open("x", encoding="utf-8") as stream:
            stream.write(page)
    allowed = ("pass",) if args.controller_regression else ("pass", "parameter_ui", "native_menu")
    return int(any(p.get("status") not in allowed for p in out))


if __name__ == "__main__":
    raise SystemExit(main())
