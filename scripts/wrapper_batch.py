"""Headless functional checks through the installed Rust VST3 wrapper."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from html import escape
import hashlib
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET

import plugin_matrix as matrix
from bundle_install import bundle_manifest


def fingerprint(items):
    """Bind the audio report to the selected binaries, worker bundles and tester."""
    modules = {matrix.menu.FX_MODULE if x["kind"] == "effect" else matrix.menu.MODULE
               for x in items}
    bundles = {p.name: bundle_manifest(p) for p in modules}
    files = {matrix.PROBE, Path(__file__), Path(matrix.__file__)}
    for item in items:
        target = Path(item["target"])
        if target.is_dir():
            target = target / "Contents/x86_64-win" / target.name
        files.add(target)
    digests = {}
    for path in files:
        with path.open("rb") as stream:
            digests[str(path)] = hashlib.file_digest(stream, "sha256").hexdigest()
    data = [sorted(items, key=lambda x: x["entry"]), bundles, digests]
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def validate_checkpoint(root, attrs, items):
    if root.tag != "wrapper_batch" or root.attrib != attrs:
        raise ValueError("Different audio probe, VST binaries, inventory or options")
    live = {x["entry"]: x for x in items}
    if len(live) != len(items):
        raise ValueError("Duplicate input entry")
    for node in root:
        item = live.pop(node.get("entry"), None)
        if (node.tag != "plugin" or not item or any(node.get(k) != v for k, v in item.items())
                or len(node) != 1 or node[0].tag != "rust"
                or node.get("outcome") not in {"signal", "silent", "timeout", "error", "incomplete", "runner_error"}
                or node.get("outcome") != node[0].get("status")):
            raise ValueError("Duplicate, changed or invalid audio result")



def inventory(include_installed=False):
    items = list(matrix.inventory())
    if not include_installed:
        return items
    import menu_bridge as menu

    def identity(item):
        return (str(Path(item["target"])).casefold(), item["cid"], item["kind"])

    seen = {identity(item) for item in items}
    for kind in ("Effects", "Generators"):
        for folder in ("VST", "VST3"):
            base = matrix.DB / "Installed" / kind / folder
            for path in sorted(base.rglob("*.fst")):
                try:
                    _, fields = menu.parse(path.read_bytes())
                    target = Path(fields[55].decode("utf-8"))
                    if target.parent.name == "x86_64-win" and target.parent.parent.name == "Contents":
                        target = target.parents[2]
                    if (not target.is_absolute() or not target.exists()
                            or target.stem.casefold().startswith(("fl rust wrapper", "fl studio vsti"))):
                        continue
                    v2 = 51 in fields
                    if v2 and target.suffix.lower() != ".dll" or not v2 and target.suffix.lower() != ".vst3":
                        continue
                    cid = "" if v2 else fields[52].hex()
                    item = dict(name=path.stem, entry=path.relative_to(matrix.DB).as_posix(),
                                kind="effect" if kind == "Effects" else "instrument",
                                format="VST2" if v2 else "VST3", cid=cid, target=str(target))
                    if identity(item) not in seen:
                        items.append(item)
                        seen.add(identity(item))
                except (KeyError, ValueError, UnicodeError, OSError):
                    continue
    return items

def check(item, timeout):
    node = ET.Element("plugin", **item)
    result = matrix.run(item, "rust", timeout)
    ET.SubElement(node, "rust", **result)
    node.set("outcome", result["status"])
    return node


def html_report(root, path):
    rows = []
    for node in sorted(root, key=lambda n: (n.get("outcome") == "signal", n.get("name").casefold())):
        result = node.find("rust")
        cells = [node.get("name"), node.get("format"), node.get("kind"),
                 node.get("outcome"), result.get("first_signal_wall_ms", "—"),
                 result.get("detail", "")]
        rows.append("<tr>" + "".join("<td>" + escape(str(v)) + "</td>" for v in cells) + "</tr>")
    page = """<!doctype html><html lang="ru"><meta charset="utf-8"><title>Rust Wrapper</title>
<style>body{background:#151b23;color:#eef3f8;font:15px Segoe UI,sans-serif;margin:3%}
table{width:100%;border-collapse:collapse}td,th{padding:9px;text-align:left;border-bottom:1px solid #394553}
th{position:sticky;top:0;background:#263444}input{padding:9px;margin:12px 0}</style>
<h1>Проверка через Rust Wrapper</h1><p>48 кГц, 128 кадров. Сигнал подтверждает обработку, но не совпадение звука.</p>
<input id="q" placeholder="Поиск по названию или статусу"><table><thead><tr><th>Плагин</th><th>Формат</th><th>Тип</th><th>Статус</th><th>Первый сигнал, мс</th><th>Диагностика</th></tr></thead><tbody>"""
    page += "".join(rows) + """</tbody></table><script>
document.querySelector('#q').oninput=e=>{for(const r of document.querySelectorAll('tbody tr'))r.hidden=!r.textContent.toLowerCase().includes(e.target.value.toLowerCase())}
</script></html>"""
    with path.open("x", encoding="utf-8") as f:
        f.write(page)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--html", type=Path)
    parser.add_argument("--jobs", type=int, choices=range(1, 5), default=3)
    parser.add_argument("--timeout", type=int, default=35)
    parser.add_argument("--match", default=".")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--installed", action="store_true", help="include additional VST entries from FL Installed index")
    args = parser.parse_args()
    # Inherit a process-local error mode in probes and workers on Windows.
    import ctypes
    import os
    if os.name == "nt":
        kernel = ctypes.windll.kernel32
        kernel.SetErrorMode(kernel.GetErrorMode() | 0x0001 | 0x0002 | 0x8000)
    if args.report.suffix.lower() != ".xml" or args.timeout < 1 or not matrix.PROBE.exists():
        parser.error("Нужны release fl-probe, XML и положительный тайм-аут")
    if args.html and (args.html.suffix.lower() != ".html" or args.html.exists()):
        parser.error("Укажите новый HTML-файл")
    items = [x for x in inventory(args.installed) if re.search(args.match, x["name"], re.I)]
    if not items:
        parser.error("Нет подходящих подключённых пунктов")
    try:
        attrs = dict(version="2", timeout=str(args.timeout), rate="48000", block="128",
                     fingerprint=fingerprint(items))
        root = ET.parse(args.report).getroot() if args.resume else ET.Element("wrapper_batch", attrs)
        validate_checkpoint(root, attrs, items)
        if not args.resume:
            with args.report.open("xb") as f:
                ET.ElementTree(root).write(f, encoding="utf-8")
    except (OSError, ValueError, ET.ParseError) as exc:
        parser.error(str(exc))
    done = {n.get("entry") for n in root}
    pending = [x for x in items if x["entry"] not in done]
    print("Selected", len(items), "pending", len(pending), flush=True)
    with ThreadPoolExecutor(args.jobs) as pool:
        tasks = [pool.submit(check, x, args.timeout) for x in pending]
        for task in as_completed(tasks):
            node = task.result()
            root.append(node)
            matrix.save(root, args.report)
            print(len(root), ascii(node.get("name")), node.get("outcome"), flush=True)
    if fingerprint(items) != attrs["fingerprint"]:
        parser.error("Audio inputs changed while testing. Start a fresh report.")
    counts = Counter(n.get("outcome") for n in root)
    print(counts)
    if args.html:
        html_report(root, args.html)
    return int(bool(set(counts) - {"signal", "silent"}))


if __name__ == "__main__":
    raise SystemExit(main())
