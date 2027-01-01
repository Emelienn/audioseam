"""Compare alternative dialogue takes offline and export an explicit selection."""

from dataclasses import dataclass
import html
import json
from pathlib import Path
import re
import tempfile

from .build import waveform, fmt
from .dsp import analyse, decode, process, master_wav, file_sha256, validate_audio_path
from .manifest import SeamError, read_json, require_dict, string, parse_project, ms_samples, safe_path


@dataclass(frozen=True)
class Draft:
    root: Path
    raw: dict
    title: str
    groups: tuple
    project: object
    digest: str


def load_draft(path):
    path=Path(path).resolve(strict=True)
    data=require_dict(read_json(path),"audition draft",("version","title","settings","slots"))
    if type(data.get("version")) is not int or data["version"]!=1:
        raise SeamError("audition draft version must be 1")
    title=string(data,"title",300,"Dialogue audition")
    slots=data.get("slots")
    if not isinstance(slots,list) or not 1<=len(slots)<=250:
        raise SeamError("slots must contain 1–250 dialogue positions")
    groups=[];ids=set();flat=[]
    for slot in slots:
        require_dict(slot,"slot",("id","label","candidates"))
        ident=string(slot,"id",64)
        if ident in ids or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*",ident):
            raise SeamError(f"duplicate or invalid slot id: {ident}")
        ids.add(ident)
        label=string(slot,"label",300,ident)
        candidates=slot.get("candidates")
        if not isinstance(candidates,list) or not 1<=len(candidates)<=20:
            raise SeamError(f"slot {ident}: expected 1–20 candidates")
        start=len(flat)
        flat.extend(candidates)
        groups.append((ident,label,start,len(flat)))
    # Reuse exactly the normal project validator, including globally unique take IDs,
    # strict timing, settings and containment rules. A flat draft has the same 500-take cap.
    project=parse_project({"version":1,"title":title,"settings":data.get("settings",{}),"takes":flat},path.parent)
    return Draft(path.parent,data,title,tuple(groups),project,file_sha256(path))


def selection_project(draft_path, selection_path, destination):
    draft=load_draft(draft_path)
    selection=require_dict(read_json(selection_path,100_000),"selection",("version","draft_sha256","choices","source_sha256"))
    if type(selection.get("version")) is not int or selection["version"]!=1:
        raise SeamError("selection version must be 1")
    if selection.get("draft_sha256")!=draft.digest:
        raise SeamError("selection was made against a different or changed draft; regenerate the audition")
    choices=selection.get("choices");hashes=selection.get("source_sha256")
    slot_ids={s[0] for s in draft.groups}
    if not isinstance(hashes,dict) or set(hashes)!=slot_ids:
        raise SeamError("selection must include a source SHA-256 for each slot")
    if not isinstance(choices,dict) or set(choices)!=slot_ids:
        raise SeamError("select exactly one candidate in every slot")
    selected=[]
    for slot in draft.raw["slots"]:
        chosen=choices[slot["id"].strip()]
        if not isinstance(chosen,str):
            raise SeamError("candidate selection must be a take ID")
        matches=[entry for entry in slot["candidates"] if entry["id"].strip()==chosen]
        if len(matches)!=1:
            raise SeamError(f"invalid candidate {chosen!r} in slot {slot['id']}")
        source=safe_path(draft.root,matches[0]["file"].strip())
        validate_audio_path(source)
        digest=hashes[slot["id"].strip()]
        if not isinstance(digest,str) or not re.fullmatch(r"[a-f0-9]{64}",digest) or file_sha256(source)!=digest:
            raise SeamError(f"source changed since audition for slot {slot['id']}; regenerate it")
        selected.append(matches[0])
    manifest={"version":1,"title":draft.title,"settings":draft.raw.get("settings",{}),"takes":selected}
    parse_project(manifest,draft.root)
    dest=Path(destination).absolute()
    if dest.suffix.lower()!=".json" or dest.parent.resolve()!=draft.root:
        raise SeamError("selected project must be a new .json file beside the audition draft")
    with dest.open("x",encoding="utf-8") as f:
        f.write(json.dumps(manifest,ensure_ascii=False,indent=2,allow_nan=False)+"\n")
    return len(selected)


def audition_html(path, report):
    e=html.escape
    chunks=[]
    for group in report["groups"]:
        sid=e(group["id"],quote=True)
        cards=[]
        for item in group["candidates"]:
            cid=e(item["id"],quote=True)
            after=item["after"]; before=item["before"]
            flags="".join(f"<li>{e(w)}</li>" for w in item["warnings"]) or "<li class=quiet>No flags</li>"
            cards.append(f"""<article class=card><label class=choose><input type="radio" name="{sid}" value="{cid}" data-sha="{item["source_sha256"]}" required> <strong>{cid}</strong> · {e(item['speaker'])}</label>
<p class=meta>{e(item['source'])} · {after['duration_ms']/1000:.3f}s · gain {item['gain_db']:+.2f} dB</p><p>{e(item['transcript']) if item['transcript'] else 'No transcript supplied'}</p>
<div class=audio-pair><div><h3>Aligned unprocessed</h3><audio controls preload="none" aria-label="{cid}: unprocessed audio" src="{item['reference_file']}"></audio>
<div class=meta>Active RMS {fmt(item['reference']['active_rms_dbfs'],' dBFS')}</div>{waveform(item['reference']['waveform'])}</div>
<div><h3>Processed</h3><audio controls preload="none" aria-label="{cid}: processed audio" src="{item['processed_file']}"></audio>
<div class=meta>Active RMS {fmt(after['active_rms_dbfs'],' dBFS')}</div>{waveform(after['waveform'])}</div></div>
<p class=meta>Source peak {fmt(before['peak_dbfs'],' dBFS')} · saturated samples {before['saturated_samples']} · {item['cue_count']} supplied/full-take cues</p><ul>{flags}</ul></article>""")
        chunks.append(f'<fieldset data-slot="{sid}"><legend>{e(group["label"])} <span class=meta>({sid})</span></legend>{"".join(cards)}</fieldset>')
    page=f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(report['title'])} — AudioSeam audition</title>
<style>:root{{color-scheme:dark;--bg:#0e151d;--panel:#17222e;--accent:#77e3cc;--muted:#a9bac9}}*{{box-sizing:border-box}}body{{margin:0 auto;padding:24px;max-width:1060px;background:var(--bg);color:#ecf5f8;font:15px/1.5 system-ui,sans-serif}}h1{{font-size:clamp(28px,6vw,48px);line-height:1.12;margin:10px 0}}h3{{margin:0;font-size:15px}}.label{{color:var(--accent);font-weight:bold;letter-spacing:.1em}}.meta,.quiet{{color:var(--muted)}}fieldset{{border:1px solid #2a3848;border-radius:12px;padding:12px;margin:20px 0;min-width:0}}legend{{font-size:18px;font-weight:bold;padding:0 6px}}.card{{border-radius:8px;background:var(--panel);margin:10px 0;padding:16px}}.choose{{display:block;font-size:18px;cursor:pointer}}.choose input{{width:20px;height:20px;vertical-align:middle;accent-color:var(--accent)}}.audio-pair{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:15px}}audio{{width:100%;margin:8px 0}}.wave{{height:60px;width:100%;fill:var(--accent);background:#101a24;border-radius:6px;display:block;margin:8px 0}}li{{color:#f5cf9e}}button{{background:var(--accent);color:#0e151d;font-weight:bold;border:0;border-radius:8px;padding:12px 18px;font:inherit;cursor:pointer}}:focus-visible{{outline:3px solid #fff;outline-offset:3px}}a{{color:var(--accent)}}@media(max-width:600px){{body{{padding:14px}}.audio-pair{{grid-template-columns:1fr}}}}</style>
<body><main><p class="label">AUDIOSEAM · TAKE AUDITION</p><h1>{e(report['title'])}</h1>
<p>Choose one take per position by listening. No take is automatically scored or selected. Waveform and gain metrics are technical checks, not acting or intelligibility ratings.</p>
<p class=meta>Previews include the candidate's edits and gain but are not synchronized with each other. Inter-take pauses are applied when you build the selected project. Only one player runs at a time.</p>
<form id=selection data-draft-sha="{report['draft_sha256']}">{''.join(chunks)}<button type=submit>Download selection.json</button><p id=status role=status aria-live=polite>0 of {len(report['groups'])} chosen</p></form>
<p>Use <code>audioseam select audition.json selection.json project.json</code> to validate the choices and write a buildable project beside the draft.</p><p><a href="audition.json">Technical comparison JSON</a></p></main>
<script>
const form=document.querySelector('#selection'); const fields=Array.from(form.querySelectorAll('fieldset[data-slot]'));
const status=document.querySelector('#status');
function choices(){{const pairs=[];for(const f of fields){{const option=f.querySelector('input:checked');if(option)pairs.push([f.dataset.slot,option.value]);}}return Object.fromEntries(pairs);}}
form.addEventListener('change',()=>{{status.textContent=Object.keys(choices()).length+' of '+fields.length+' chosen';}});
document.querySelectorAll('audio').forEach(player=>player.addEventListener('play',()=>{{document.querySelectorAll('audio').forEach(p=>{{if(p!==player)p.pause();}});}}));
form.addEventListener('submit',ev=>{{ev.preventDefault();const selected=choices();if(Object.keys(selected).length!==fields.length){{status.textContent='Choose one take in every position.';return;}}
const hashes=Object.fromEntries(fields.map(f=>[f.dataset.slot,f.querySelector('input:checked').dataset.sha]));const data={{version:1,draft_sha256:form.dataset.draftSha,choices:selected,source_sha256:hashes}};const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)+'\\n'],{{type:'application/json'}}));const a=document.createElement('a');a.href=url;a.download='selection.json';document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),2000);status.textContent='Selection prepared for download.';}});
</script></body></html>"""
    path.write_text(page,encoding="utf-8")


def create_audition(draft_path,destination):
    draft=load_draft(draft_path)
    settings=draft.project.settings
    dest=Path(destination).absolute()
    if dest.exists() or dest.is_symlink() or not dest.parent.is_dir():
        raise SeamError("audition destination must be a fresh directory with an existing parent")
    report={"version":1,"title":draft.title,"draft_sha256":draft.digest,"sample_rate":settings.sample_rate,"groups":[]}
    count=0;total_samples=0
    with tempfile.TemporaryDirectory(prefix=".audioseam-audition-",dir=dest.parent) as stage:
        out=Path(stage)/"audition";out.mkdir();(out/"media").mkdir()
        for ident,label,start,end in draft.groups:
            group={"id":ident,"label":label,"candidates":[]}
            for take in draft.project.takes[start:end]:
                before_stat=take.path.stat()
                decoded=decode(take.path,settings.sample_rate,settings.max_take_seconds)
                digest=file_sha256(take.path)
                after_stat=take.path.stat()
                if (before_stat.st_size,before_stat.st_mtime_ns)!=(after_stat.st_size,after_stat.st_mtime_ns):
                    raise SeamError(f"{take.id}: source changed while reading")
                processed,a,b,info=process(decoded,take,settings)
                for cue in take.cues:
                    ca,cb=ms_samples(cue.start_ms,settings.sample_rate),ms_samples(cue.end_ms,settings.sample_rate)
                    if not a<=ca<cb<=b:
                        raise SeamError(f"{take.id}: cue lies outside decoded edited take")
                count+=1;total_samples+=len(processed)
                if total_samples>settings.sample_rate*1800:
                    raise SeamError("candidate previews exceed 30 minutes; split your audition")
                ref=f"media/take-{count:04d}-raw.wav";proc=f"media/take-{count:04d}-processed.wav"
                master_wav(out/ref,settings.sample_rate,decoded[a:b])
                master_wav(out/proc,settings.sample_rate,processed)
                info["reference"]=analyse(decoded[a:b],settings.sample_rate,settings)[0]
                info.update({"reference_file":ref,"processed_file":proc,"cue_count":len(take.cues) or int(take.text is not None),
                             "source_sha256":digest,"transcript":take.text or " · ".join(c.text for c in take.cues)})
                group["candidates"].append(info)
            report["groups"].append(group)
        report["candidate_count"]=count
        (out/"audition.json").write_text(json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False)+"\n",encoding="utf-8")
        audition_html(out/"review.html",report)
        if dest.exists() or dest.is_symlink():raise SeamError("audition output appeared during export")
        out.rename(dest)
    return report
