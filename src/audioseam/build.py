"""Build a dialogue track and browser-readable audit without external services."""

from array import array
import csv
from dataclasses import asdict
import html
import json
from pathlib import Path
import tempfile
import wave

from . import __version__
from .dsp import analyse, decode, measure_lufs, process, write_pcm, file_sha256, probe
from .manifest import SeamError, load_project, ms_samples, unique_pairs


ARTIFACTS = ("master.wav", "reference.wav", "dialogue.srt", "dialogue.vtt", "timeline.csv", "qc.json", "review.html")


def receipt(directory):
    data={"version":1,"artifacts":{name:{"sha256":file_sha256(directory/name),"bytes":(directory/name).stat().st_size} for name in ARTIFACTS}}
    (directory/"receipt.json").write_text(json.dumps(data,indent=2)+"\n",encoding="utf-8")


def verify(directory):
    """Check accidental result corruption, not authenticity or a signature."""
    root=Path(directory).resolve(strict=True)
    path=root/"receipt.json"
    if not path.is_file() or path.is_symlink() or path.stat().st_size>100_000:
        raise SeamError("missing or invalid receipt.json")
    try:
        data=json.loads(path.read_text(encoding="utf-8"),object_pairs_hook=unique_pairs)
    except (ValueError,UnicodeError) as e:
        raise SeamError(f"invalid receipt JSON: {e}") from None
    if not isinstance(data,dict) or set(data)!={"version","artifacts"} or type(data["version"]) is not int or data["version"]!=1:
        raise SeamError("invalid receipt structure")
    artifacts=data["artifacts"]
    if not isinstance(artifacts,dict) or set(artifacts)!=set(ARTIFACTS):
        raise SeamError("receipt artifact list does not match expected outputs")
    for name in ARTIFACTS:
        item=artifacts[name]
        f=root/name
        if not isinstance(item,dict) or set(item)!={"bytes","sha256"} or type(item["bytes"]) is not int or not isinstance(item["sha256"],str):
            raise SeamError(f"invalid receipt metadata for {name}")
        if f.is_symlink() or not f.is_file() or f.stat().st_size!=item["bytes"] or file_sha256(f)!=item["sha256"]:
            raise SeamError(f"artifact missing or modified: {name}")
    return len(ARTIFACTS)


def stamp(sample, rate, sep=","):
    ms = (sample*1000 + rate//2)//rate
    hours, ms = divmod(ms, 3600000)
    minutes, ms = divmod(ms, 60000)
    seconds, ms = divmod(ms, 1000)
    return f"{hours:02}:{minutes:02}:{seconds:02}{sep}{ms:03}"


def escaped(s):
    # Prevent WebVTT/SRT tag injection and embedded cue delimiters.
    return html.escape(" ".join(s.replace("-->", "→").split()), quote=False)


def subtitles(directory, cues, rate):
    srt, vtt = [], ["WEBVTT", ""]
    for i, cue in enumerate(cues,1):
        a,b = cue["start_sample"], cue["end_sample"]
        if stamp(a,rate) == stamp(b,rate):
            raise SeamError(f"cue {i} is shorter than one millisecond after rounding")
        t = escaped(cue["text"])
        srt += [str(i), f"{stamp(a,rate)} --> {stamp(b,rate)}", t, ""]
        vtt += [str(i), f"{stamp(a,rate,'.')} --> {stamp(b,rate,'.')}", t, ""]
    (directory/"dialogue.srt").write_text("\n".join(srt)+"\n", encoding="utf-8")
    (directory/"dialogue.vtt").write_text("\n".join(vtt)+"\n", encoding="utf-8")


def waveform(bars):
    if not bars:
        return '<svg class="wave" viewBox="0 0 300 60"></svg>'
    width = 300/len(bars)
    parts = []
    for i,value in enumerate(bars):
        h = max(0.7,value*28)
        parts.append(f'<rect x="{i*width:.3f}" y="{30-h:.3f}" width="{max(.2,width*.75):.3f}" height="{2*h:.3f}" rx=".3"/>')
    return '<svg class="wave" viewBox="0 0 300 60" preserveAspectRatio="none" aria-hidden="true">' + "".join(parts) + "</svg>"


def fmt(value, suffix=""):
    return "—" if value is None else f"{value}{suffix}"


def report_html(path, report):
    e = html.escape
    rows = []
    for take in report["takes"]:
        before, after = take["before"], take["after"]
        warnings = "".join(f"<li>{e(w)}</li>" for w in take["warnings"]) or "<li class=quiet>No flags</li>"
        src = e(take["source"])
        name = f'{e(take["id"])} · {e(take["speaker"])}'
        rows.append(f'<section class="take"><header><h2>{name}</h2><button data-seek="{take["timeline_start_sample"]/report["sample_rate"]:.6f}">▶ Seek</button></header>'
                    f'<div class="meta">{src} • {after["duration_ms"]:.1f} ms • gain {take["gain_db"]:+.2f} dB • gap {take["pause_after_ms"]:.1f} ms</div>'
                    f'<div class="wavegrid"><div><strong>Before (source cut)</strong>{waveform(before["waveform"])}<div class="meta">Active RMS {fmt(before["active_rms_dbfs"]," dBFS")} · peak {fmt(before["peak_dbfs"]," dBFS")} · saturated {before["saturated_samples"]}</div></div>'
                    f'<div><strong>After</strong>{waveform(after["waveform"])}<div class="meta">Active RMS {fmt(after["active_rms_dbfs"]," dBFS")} · peak {fmt(after["peak_dbfs"]," dBFS")} · saturated {after["saturated_samples"]}</div></div></div>'
                    f'<ul>{warnings}</ul></section>')
    total = report["master"]
    lufs = total["loudness_measurements"]
    ref = report["reference"]["loudness_measurements"]
    title = e(report["title"])
    items = "".join(f'<div class="stat"><span>{e(label)}</span><b>{e(str(value))}</b></div>'
                    for label,value in [("Runtime",f'{total["duration_ms"]/1000:.3f}s'),("Takes",len(report["takes"])),("Subtitle cues",len(report["cues"])),("Reference LUFS",fmt(ref["integrated_lufs"])),("Master LUFS",fmt(lufs["integrated_lufs"])),("Master true peak",fmt(lufs["true_peak_dbtp"]," dBTP"))])
    cue_rows = "".join(f'<tr><td><button type="button" class="seekcue" data-seek="{c["start_sample"]/report["sample_rate"]:.6f}" aria-label="Seek to cue beginning {e(stamp(c["start_sample"],report["sample_rate"],"."))}">{e(stamp(c["start_sample"],report["sample_rate"],"."))}</button> – {e(stamp(c["end_sample"],report["sample_rate"],"."))}</td><td>{e(c["speaker"])}</td><td>{e(c["text"])}</td><td>{e(c["timing_source"])}</td></tr>' for c in report["cues"])
    doc = f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{title} — AudioSeam</title>
<style> :root{{color-scheme:dark;--bg:#0e151d;--panel:#17222e;--accent:#77e3cc;--muted:#a9bac9}} *{{box-sizing:border-box}} body{{margin:0 auto;padding:24px;max-width:1060px;background:var(--bg);color:#ecf5f8;font:15px/1.5 system-ui,sans-serif}} h1{{font-size:clamp(28px,6vw,48px);line-height:1.12;margin:10px 0}} .label{{color:var(--accent);font-weight:bold;letter-spacing:.1em}} .meta,.quiet{{color:var(--muted)}} .stats{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin:20px 0}} .stat,.take,.play{{background:var(--panel);padding:16px;border:1px solid #2a3848;border-radius:12px}} .stat span{{display:block;color:var(--muted)}} .stat b{{font-size:22px}} .play,.wavegrid{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:15px}} audio{{max-width:100%;width:100%}} .take{{margin:12px 0}} h2{{font-size:18px;margin:0}} header{{display:flex;justify-content:space-between;align-items:center;gap:12px}} .wavegrid{{margin-top:12px}} .wave{{height:60px;width:100%;fill:var(--accent);background:#101a24;border-radius:6px;display:block;margin:8px 0}} li{{color:#f5cf9e}} button{{border:1px solid var(--accent);border-radius:8px;background:transparent;color:var(--accent);padding:7px 12px;cursor:pointer}} a{{color:var(--accent)}} table{{width:100%;border-collapse:collapse;overflow-wrap:anywhere}} th,td{{text-align:left;padding:8px;border-bottom:1px solid #2a3848;vertical-align:top}} .transport{{background:var(--panel);margin:14px 0;padding:16px;border:1px solid #2a3848;border-radius:12px}} .transport label{{font-weight:bold;display:block}} .transport input{{width:100%;margin:12px 0;accent-color:var(--accent)}} .toolbar{{display:flex;flex-wrap:wrap;gap:8px;align-items:center}} .seekcue{{white-space:nowrap}} :focus-visible{{outline:3px solid white;outline-offset:3px}} @media(max-width:600px){{body{{padding:14px}}.play,.wavegrid{{grid-template-columns:1fr}}}}</style>
<body><p class="label">AUDIOSEAM · OFFLINE QC</p><h1>{title}</h1><p class=meta>Sample-accurate timeline • {report['sample_rate']} Hz mono PCM • sample-peak bars, active-window RMS</p>
<div class=stats>{items}</div><div class=play><div><h2>Reference (same cuts / timing)</h2><audio id=ref aria-label="Aligned reference audio" controls preload=metadata src="reference.wav"></audio></div><div><h2>Processed dialogue</h2><audio id=master aria-label="Processed dialogue audio" controls preload=metadata src="master.wav"></audio></div></div>
<section class=transport aria-label="Aligned playback"><label for=position>Timeline position</label><input id=position type=range min=0 max="{total["duration_ms"]/1000:.6f}" value=0 step=0.001>
<div class=toolbar><output id=time for=position>0.000 s</output><button type=button data-play="ref">Play reference here</button><button type=button data-play="master">Play processed here</button><button type=button id=pause>Pause</button></div><p class=meta id=playstatus role=status>Choose a track; switching retains the shared timeline position.</p></section>
<p class=meta>Measurements are estimates of levels, not a judgment of speech intelligibility or artistic quality. Loudness is measured, not normalized to LUFS. The sample ceiling does not guarantee a true-peak ceiling.</p><p><a href="timeline.csv">Timeline CSV</a> · <a href="qc.json">QC JSON</a> · <a href="dialogue.srt">Subtitles SRT</a> · <a href="dialogue.vtt">Subtitles VTT</a></p>{''.join(rows)}
<section class="take"><h2>Transcript timing</h2><table><thead><tr><th>Time</th><th>Speaker</th><th>Text</th><th>Timing source</th></tr></thead><tbody>{cue_rows}</tbody></table><p class="meta">Full-take cues span the whole retained clip. User-supplied cues are not speech recognition.</p></section>
<script>
const players=[document.querySelector('#ref'),document.querySelector('#master')];const position=document.querySelector('#position'),time=document.querySelector('#time'),status=document.querySelector('#playstatus');
let active=null,shared=0;
function display(t){{shared=Math.min(Number(position.max),Math.max(0,t));position.value=String(shared);time.textContent=shared.toFixed(3)+' s';}}
function seek(p,t){{try{{p.currentTime=t;}}catch(e){{p.addEventListener('loadedmetadata',()=>{{try{{p.currentTime=shared;}}catch(e){{}}}},{{once:true}});}}}}
function jump(t){{if(!Number.isFinite(t))return;display(t);players.forEach(p=>seek(p,shared));}}
function choose(p){{players.forEach(q=>{{if(q!==p)q.pause();}});active=p;seek(p,shared);p.play().catch(()=>{{status.textContent='Playback unavailable. Use the native audio controls.';}});}}
players.forEach(p=>{{p.addEventListener('play',()=>{{players.forEach(q=>{{if(q!==p)q.pause();}});active=p;status.textContent=(p.id==='ref'?'Reference':'Processed')+' playing';}});
p.addEventListener('timeupdate',()=>{{if(active===p&&!p.seeking)display(p.currentTime);}});p.addEventListener('seeked',()=>{{if(active===p)display(p.currentTime);}});}});
position.addEventListener('input',()=>jump(Number(position.value)));
document.querySelectorAll('button[data-play]').forEach(b=>b.addEventListener('click',()=>choose(document.getElementById(b.dataset.play))));
document.querySelector('#pause').addEventListener('click',()=>{{players.forEach(p=>p.pause());status.textContent='Paused';}});
document.querySelectorAll('button[data-seek]').forEach(b=>b.addEventListener('click',()=>{{jump(Number(b.dataset.seek));status.textContent='Position updated; choose a track to listen.';}}));
</script></body></html>"""
    path.write_text(doc, encoding="utf-8")


def configure_wave(w, rate):
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(rate)


def build(manifest, destination):
    project = load_project(manifest)
    settings = project.settings
    rate = settings.sample_rate
    dest = Path(destination).absolute()
    if dest.exists() or dest.is_symlink():
        raise SeamError("output directory already exists; choose a fresh directory")
    if not dest.parent.is_dir():
        raise SeamError("output parent directory does not exist")
    report = {"version": 1, "audioseam_version": __version__, "title": project.title,
              "sample_rate": rate, "settings": asdict(settings), "manifest_sha256":file_sha256(manifest), "takes": [], "cues": []}
    cursor = 0
    # Stage beside the final directory, then rename only after every artifact succeeds.
    with tempfile.TemporaryDirectory(prefix=".audioseam-", dir=dest.parent) as stage:
        work = Path(stage)
        output = work/"result"
        output.mkdir()
        with wave.open(str(output/"master.wav"), "wb") as master, wave.open(str(output/"reference.wav"), "wb") as reference:
            configure_wave(master, rate)
            configure_wave(reference, rate)
            for take in project.takes:
                stat_before=take.path.stat()
                metadata=probe(take.path)
                digest=file_sha256(take.path)
                decoded = decode(take.path, rate, settings.max_take_seconds)
                stat_after=take.path.stat()
                if (stat_before.st_size, stat_before.st_mtime_ns) != (stat_after.st_size, stat_after.st_mtime_ns):
                    raise SeamError(f"{take.id}: source changed while reading; retry with stable media")
                processed, a,b,info = process(decoded,take,settings)
                info.update({"source_sha256":digest,"source_bytes":stat_after.st_size,"source_metadata":metadata,
                             "decoded_sample_count":len(decoded)})
                pause = ms_samples(take.pause_after_ms, rate)
                end = cursor + len(processed)
                if end+pause > rate*settings.max_project_seconds:
                    raise SeamError("assembled project exceeds max_project_seconds; split the project")
                info.update({"timeline_start_sample": cursor, "timeline_end_sample": end,
                             "pause_after_samples": pause, "pause_after_ms": round(pause*1000/rate,6)})
                # Reference preserves identical boundaries and pauses, without gain or fades.
                selected = decoded[a:b]
                ref_metrics,_ = analyse(selected,rate,settings)
                info["reference"] = ref_metrics
                for cue in take.cues:
                    ca,cb = ms_samples(cue.start_ms,rate),ms_samples(cue.end_ms,rate)
                    if not a <= ca < cb <= b:
                        raise SeamError(f"{take.id}: cue lies outside decoded edited take, or rounds to zero samples")
                    report["cues"].append({"take_id":take.id,"speaker":take.speaker,"text":cue.text,
                                           "start_sample":cursor+ca-a,"end_sample":cursor+cb-a,
                                           "timing_source":"user-supplied"})
                if take.text:
                    report["cues"].append({"take_id":take.id,"speaker":take.speaker,"text":take.text,
                                           "start_sample":cursor,"end_sample":end,"timing_source":"full-take"})
                write_pcm(master,processed)
                write_pcm(reference,selected)
                if pause:
                    silence = array("h",[0])*pause
                    write_pcm(master,silence)
                    write_pcm(reference,silence)
                cursor = end + pause
                report["takes"].append(info)
        report["master"]={"sample_count":cursor,"duration_ms":round(cursor*1000/rate,6),
                          "loudness_measurements":measure_lufs(output/"master.wav"),
                          "peak_dbfs":max((t["after"]["peak_dbfs"] for t in report["takes"] if t["after"]["peak_dbfs"] is not None),default=None),
                          "saturated_samples":sum(t["after"]["saturated_samples"] for t in report["takes"])}
        report["reference"]={"sample_count":cursor,"duration_ms":round(cursor*1000/rate,6),
                             "loudness_measurements":measure_lufs(output/"reference.wav")}
        report["master"]["sha256"]=file_sha256(output/"master.wav")
        report["reference"]["sha256"]=file_sha256(output/"reference.wav")
        subtitles(output,report["cues"],rate)
        with (output/"timeline.csv").open("w",encoding="utf-8",newline="") as f:
            writer=csv.DictWriter(f, fieldnames=["id","speaker","source","timeline_start_sample","timeline_end_sample",
                "start_ms","end_ms","pause_after_ms","gain_db","warnings"])
            writer.writeheader()
            for take in report["takes"]:
                # Spreadsheet formulas cannot be introduced through arbitrary text.
                def cell(x):
                    return "'" + x if isinstance(x,str) and x.lstrip().startswith(("=","+","-","@","\t","\r")) else x
                row={k:cell(take[k]) for k in ("id","speaker","source","timeline_start_sample","timeline_end_sample","pause_after_ms","gain_db")}
                row["start_ms"]=round(take["timeline_start_sample"]*1000/rate,6)
                row["end_ms"]=round(take["timeline_end_sample"]*1000/rate,6)
                row["warnings"]=cell("; ".join(take["warnings"]))
                writer.writerow(row)
        (output/"qc.json").write_text(json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False)+"\n",encoding="utf-8")
        report_html(output/"review.html",report)
        receipt(output)
        if dest.exists() or dest.is_symlink():
            raise SeamError("output path appeared during build; choose a new destination")
        output.rename(dest)
    return report
