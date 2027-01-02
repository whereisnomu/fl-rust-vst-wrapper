"""Windows x64. Probe only active favourites, never open FL or change presets."""
import argparse
import collections
import concurrent.futures as futures
import ctypes as c
import os
from pathlib import Path
import re
import subprocess as sp
import tempfile
import time
import xml.etree.ElementTree as ET

import menu_bridge as menu

ROOT=Path(__file__).resolve().parents[1]
PROBE=ROOT/"target/release/fl-probe.exe"
DB=Path.home()/"Documents/Image-Line/FL Studio/Presets/Plugin database"
BACK=Path(os.environ["LOCALAPPDATA"])/"FLWrapperTest/menu-originals"


def inventory():
    entries, skipped=menu.bulk(DB,BACK)
    for path,_,original,current,expected in entries:
        if current!=expected:
            continue
        fx=path.is_relative_to(DB/"Effects")
        _, fields, v2=menu.normalized(original,DB/("Effects" if fx else "Generators"),path,current)
        target=Path(fields[55].decode())
        if target.parent.name=="x86_64-win" and target.parent.parent.name=="Contents":
            target=target.parents[2]
        yield dict(name=path.stem,entry=path.relative_to(DB).as_posix(),
                   kind="effect" if fx else "instrument",format="VST2" if v2 else "VST3",
                   cid="" if v2 else fields[52].hex(),target=str(target))


def invoke(cmd, env, timeout, *, payload=b""):
    # The probe waits on stdin until the entire descendant tree is contained.
    if c.sizeof(c.c_void_p)!=8:
        raise RuntimeError("64-bit Python required")
    k=c.WinDLL("kernel32",use_last_error=True)
    k.CreateJobObjectW.restype=c.c_void_p
    job=c.c_void_p(k.CreateJobObjectW(None,None))
    if not job.value:
        raise c.WinError(c.get_last_error())
    try:
        # x64 JOBOBJECT_EXTENDED_LIMIT_INFORMATION, BasicLimitInformation.LimitFlags
        limits=(c.c_uint64*18)()
        limits[2]=0x2000
        if not k.SetInformationJobObject(job,9,c.byref(limits),c.sizeof(limits)):
            raise c.WinError(c.get_last_error())
        with sp.Popen(cmd,stdin=sp.PIPE,stdout=sp.PIPE,stderr=sp.STDOUT,
                      creationflags=sp.CREATE_NO_WINDOW,env=env) as proc:
            try:
                if not k.AssignProcessToJobObject(job,c.c_void_p(int(proc._handle))):
                    raise c.WinError(c.get_last_error())
                out=proc.communicate(b"run\n" + payload,timeout=timeout)[0]
                return proc.returncode,out.decode(errors="replace")
            finally:
                k.TerminateJobObject(job,1)
                if proc.poll() is None:
                    proc.kill()
    finally:
        k.CloseHandle(job)


def classify(code,out,trace,wrapped):
    keys="load_ms inner_ready_ms first_signal_wall_ms latency_frames peak stopped_ms non_processed_callbacks"
    result=dict(re.findall(r"\b("+keys.replace(" ","|")+r")=(-?\d+(?:\.\d+)?)",out))
    frame = re.search(r"\bfirst_signal_frame=Some\((\d+)\)", out)
    if frame:
        result["first_signal_frame"] = frame[1]
    errors=[s for s in (out+"\n"+trace).splitlines()
            if any(k in s for k in ("probe_error=","load_failed","worker_failed","panicked at"))]
    if code or errors:
        result.update(status="error",detail=" ".join(errors or [out[-250:] or "process exited"])[:400])
    elif wrapped and ("load_ready pid=" not in trace or "inner_ready_ms" not in result):
        result.update(status="incomplete",detail="missing inner worker confirmation")
    elif "status=Running" not in out or "final_status=Stopped" not in out or "first_signal_wall_ms" not in result:
        result.update(status="incomplete")
    elif float(result["first_signal_wall_ms"])<0:
        result.update(status="silent")
    else:
        result.update(status="signal")
    return result


def run(item,mode,timeout):
    wrapped=mode=="rust"
    fx=item["kind"]=="effect"
    cmd=[PROBE,item["target"],"--block128","--matrix"]
    if fx:
        cmd.append("--effect")
    if wrapped:
        cmd.extend(["--wrapped",menu.FX_MODULE if fx else menu.MODULE])
    start=time.monotonic()
    with tempfile.TemporaryDirectory(dir=ROOT/"target") as tmp:
        trace=Path(tmp)/"trace.log"
        env={k:v for k,v in os.environ.items() if not k.startswith("FL_WRAPPER_")}
        if item["cid"]:
            env["FL_WRAPPER_CLASS_ID"]=item["cid"]
        if wrapped:
            env["FL_WRAPPER_TRACE"]=str(trace)
        try:
            code,out=invoke(cmd,env,timeout)
            log=trace.read_text(errors="replace") if trace.exists() else ""
            result=classify(code,out,log,wrapped)
            result["exit"]=str(code)
        except sp.TimeoutExpired:
            result=dict(status="timeout")
        except OSError as exc:
            result=dict(status="runner_error",detail=str(exc))
    result["seconds"]=f"{time.monotonic()-start:.3f}"
    return result


def check(item,timeout):
    node=ET.Element("plugin",**item)
    for mode in ("direct","rust"):
        ET.SubElement(node,mode,**run(item,mode,timeout))
    a,b=[n.get("status") for n in node]
    node.set("outcome","both_signal" if a==b=="signal" else "both_silent" if a==b=="silent"
             else "rust_review" if a=="signal" else "direct_review" if b=="signal" else "review")
    return node


def save(root,path):
    ET.indent(root)
    tmp = path.with_name(path.name + ".tmp")
    stream = tmp.open("xb")
    try:
        with stream:
            stream.write(re.sub(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]",b"",ET.tostring(root,encoding="utf-8")))
        # A Windows reader can briefly hold the previous checkpoint without
        # FILE_SHARE_DELETE. Never truncate the known-good report in place.
        for attempt in range(8):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(min(0.025 * 2**attempt, 0.4))
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def dashboard(root,path):
    from html import escape
    labels={"signal":"Сигнал","silent":"Тишина","error":"Ошибка","timeout":"Тайм-аут",
            "incomplete":"Нет подтверждения","runner_error":"Сбой тестера"}
    rows=[]
    for node in sorted(root,key=lambda x:(x.get("outcome")=="both_signal",x.get("name").casefold())):
        cells=[]
        for run in node:
            key=run.get("status")
            ms=run.get("first_signal_wall_ms","-1")
            value=f"{float(ms):.0f} мс" if float(ms)>=0 else "—"
            cells.append(f'<td class="{escape(key)}">{escape(labels.get(key,key))}</td><td>{value}</td>')
        notes=" · ".join(escape(n.get("detail","")) for n in node if n.get("detail"))
        if "3221225477" in notes:
            notes="Аварийный выход worker 0xC0000005"
        state=node.get("outcome")
        group="signal" if state=="both_signal" else "silent" if state=="both_silent" else "review"
        name=escape(node.get("name"))
        kind="FX" if node.get("kind")=="effect" else "INS"
        rows.append(f'<tr data-group="{group}"><td><b>{name}</b><small>{kind} · {escape(node.get("format"))}</small></td>{"".join(cells)}<td>{notes}</td></tr>')
    counts=collections.Counter(x.get("outcome") for x in root)
    a,b=counts["both_signal"],counts["both_silent"]
    page="""<!doctype html><html lang="ru"><meta charset="utf-8"><title>FL Rust · Проверка плагинов</title>
<style>body{background:#12171e;color:#eef3f8;font:15px Segoe UI,sans-serif;max-width:1300px;margin:4% auto;padding:0 3%}
small{display:block;color:#9eb0c4}p{color:#bac9d9}input,select{background:#202b39;border:1px solid #475569;color:white;padding:10px;border-radius:6px}
table{width:100%;border-collapse:collapse;text-align:left;margin-top:20px}td,th{padding:10px;border-bottom:1px solid #344256}th{position:sticky;top:0;background:#222e3d}
td:last-child{font-size:13px;color:#bcc9d8;max-width:340px;overflow-wrap:anywhere}td{font-variant-numeric:tabular-nums}.signal{color:#6bdfbd}.silent{color:#f2cb7c}.error,.timeout{color:#ff9797}</style>
<h1>Проверка плагинов · FL Rust</h1>
<p>fl-probe · 48 кГц · 128 кадров · Время до первого сигнала. Оба маршрута используют один движок. Это не сравнение со штатным FL Studio.</p>
<p>Сигнал на обоих маршрутах не гарантирует совпадения звука. Пустой инструмент может молчать.</p>
<input id="query" placeholder="Поиск по названию" aria-label="Поиск">
<select id="group" aria-label="Фильтр"><option value="">Все · TOTAL</option><option value="review">Проверить · REVIEW</option><option value="silent">Оба молчат · SILENT</option><option value="signal">Оба звучат · SOUND</option></select>
<table><thead><tr><th>Плагин</th><th>Напрямую</th><th>Первый звук</th><th>Через Rust</th><th>Первый звук</th><th>Диагностика</th></tr></thead><tbody>"""
    for key,value in (("TOTAL",len(root)),("REVIEW",len(root)-a-b),("SILENT",b),("SOUND",a)):
        page=page.replace(key,str(value))
    page+="".join(rows)+"""</tbody></table><script>
const q=document.querySelector('#query'),g=document.querySelector('#group');
function filter(){for(const r of document.querySelectorAll('tbody tr'))r.hidden=(g.value&&r.dataset.group!==g.value)||!r.cells[0].textContent.toLowerCase().includes(q.value.toLowerCase())}
q.oninput=g.onchange=filter</script></html>"""
    with path.open("x",encoding="utf-8") as f:
        f.write(page)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--match",default=".")
    parser.add_argument("--jobs",type=int,choices=range(1,5),default=2)
    parser.add_argument("--timeout",type=int,default=20)
    parser.add_argument("--limit",type=int)
    parser.add_argument("--report",type=Path,required=True)
    parser.add_argument("--resume",action="store_true")
    parser.add_argument("--html",type=Path,help="new offline dashboard")
    parser.add_argument("--retry-from",type=Path,help="retest entries without signal on both routes")
    args=parser.parse_args()
    if args.html and (args.html.exists() or args.html.suffix.lower()!=".html"):
        parser.error("choose a new .html file")
    path=args.report
    if path.suffix.lower()!=".xml" or args.timeout<1 or not PROBE.exists():
        parser.error("build release probe, supply XML path and positive timeout")
    items=[x for x in inventory() if re.search(args.match,x["name"],re.I)][:args.limit]
    if args.retry_from:
        retry={n.get("entry") for n in ET.parse(args.retry_from).getroot() if n.get("outcome")!="both_signal"}
        items=[x for x in items if x["entry"] in retry]
    if not items:
        parser.error("no matching active favourites")
    if path.exists():
        if not args.resume:
            parser.error("report exists, use --resume or a new file")
        root=ET.parse(path).getroot()
        if root.tag!="matrix" or root.get("version")!="1":
            parser.error("unexpected report")
        if root.get("jobs")!=str(args.jobs) or root.get("timeout")!=str(args.timeout):
            parser.error("resume with the original --jobs and --timeout")
        live={x["entry"]:x for x in items}
        for node in root:
            item=live.get(node.get("entry"))
            if not item or any(node.get(k)!=v for k,v in item.items()):
                parser.error("selection or plugin identity changed, use a fresh report")
    else:
        root=ET.Element("matrix",version="1",host="fl-probe",rate="48000",block="128",
                        jobs=str(args.jobs),timeout=str(args.timeout))
        with path.open("xb") as f:
            ET.ElementTree(root).write(f)
    done={x.get("entry") for x in root}
    pending=[x for x in items if x["entry"] not in done]
    print("Selected",len(items),"pending",len(pending),flush=True)
    with futures.ThreadPoolExecutor(args.jobs) as pool:
        tasks=[pool.submit(check,item,args.timeout) for item in pending]
        for task in futures.as_completed(tasks):
            node=task.result()
            root.append(node)
            save(root,path)
            print(len(root),ascii(node.get("name")),node.get("outcome"),flush=True)
    print(collections.Counter(n.get("outcome") for n in root))
    if args.html:
        dashboard(root,args.html)


if __name__=="__main__":
    main()
