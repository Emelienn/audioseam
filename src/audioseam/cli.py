"""Command-line entry point and self-contained demonstration."""

import argparse
from array import array
import json
import math
from pathlib import Path
import shutil
import sys
import struct
import tempfile
import zlib

from . import __version__
from .build import build, verify
from .audition import create_audition, selection_project
from .handoff import handoff
from .dsp import analyse, decode, master_wav, probe, file_sha256
from .manifest import SeamError, Settings, load_project


def demo_png(path,rgb):
    # Small, original geometric test image; no external assets or model required.
    def chunk(name,data):
        return struct.pack(">I",len(data))+name+data+struct.pack(">I",zlib.crc32(name+data)&0xffffffff)
    w,h=64,96
    pixels=b"".join(b"\0"+bytes(rgb)*w for _ in range(h))
    path.write_bytes(b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">2I5B",w,h,8,2,0,0,0))
                     +chunk(b"IDAT",zlib.compress(pixels))+chunk(b"IEND",b""))


def extended_demo(root,takes):
    draft={"version":1,"title":"Synthetic take audition","slots":[
        {"id":"opening","label":"Compare two synthetic signals", "candidates":takes[:2]},
        {"id":"response","label":"Inspect overloaded source", "candidates":takes[2:]}]}
    draft_path=root/"audition.json"
    draft_path.write_text(json.dumps(draft,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    create_audition(draft_path,root/"alternatives")
    selection={"version":1,"draft_sha256":file_sha256(draft_path),"choices":{"opening":takes[0]["id"],"response":takes[2]["id"]},
               "source_sha256":{"opening":file_sha256(root/takes[0]["file"]),"response":file_sha256(root/takes[2]["file"])}}
    # A deterministic example file is illustrative; the actual review has no preselection.
    (root/"selection.example.json").write_text(json.dumps(selection,indent=2)+"\n",encoding="utf-8")
    mapping={"version":1,"canvas":{"width":240,"height":426,"fps":24},"shots":[]}
    for i,(take,rgb) in enumerate(zip(takes,((18,64,100),(210,160,50),(178,62,82))),1):
        name=f"scene{i}.png";demo_png(root/name,rgb)
        mapping["shots"].append({"take_id":take["id"],"visual":name})
    visuals=root/"visuals.json"
    visuals.write_text(json.dumps(mapping,indent=2)+"\n",encoding="utf-8")
    handoff(root/"output",visuals,root/"relay")


def generate_demo(folder,workflow=False):
    folder=Path(folder).absolute()
    if folder.exists() or folder.is_symlink():
        raise SeamError("demo directory already exists; choose a fresh directory")
    if not folder.parent.is_dir():
        raise SeamError("demo parent directory does not exist")
    rate=48000
    with tempfile.TemporaryDirectory(prefix=".audioseam-demo-",dir=folder.parent) as work:
        root=Path(work)/"demo"
        root.mkdir()
        takes=[]
        for i,(name,amp,tone,lead,tail) in enumerate((
                ("quiet",1800,220,.24,.22),
                ("loud",22000,330,.18,.16),
                ("saturated",40000,440,.17,.19))):
            a=round(lead*rate); b=round(.72*rate); c=round(tail*rate)
            samples=array("h",[0])*a
            for j in range(b):
                modulation=.75+.25*math.sin(2*math.pi*4*j/rate)
                val=round(amp*modulation*math.sin(2*math.pi*tone*j/rate))
                samples.append(max(-32768,min(32767,val)))
            samples.extend(array("h",[0])*c)
            file=name+".wav"
            master_wav(root/file,rate,samples)
            takes.append({"id":name,"speaker":"Demo "+str(i+1),"file":file,"trim_silence":True,
                          "keep_edge_ms":40,"pause_after_ms":140 if i<2 else 0,
                          "cues":[{"start_ms":round(lead*1000),"end_ms":round((lead+.72)*1000),
                                   "text":"Synthetic tone — not speech ("+name+")"}]})
        manifest={"version":1,"title":"AudioSeam synthetic dialogue test",
                  "settings":{"target_rms_dbfs":-20,"max_auto_gain_db":12,"fade_ms":5},
                  "takes":takes}
        (root/"project.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        report=build(root/"project.json",root/"output")
        if workflow:
            extended_demo(root,takes)
        root.rename(folder)
    return report


def print_summary(report):
    print(f'{len(report["takes"])} takes | {report["master"]["duration_ms"]/1000:.3f} s | {len(report["cues"])} cues')
    warnings=sum(len(t["warnings"]) for t in report["takes"])
    print(f'{warnings} warning(s) | sample peak {report["master"]["peak_dbfs"]} dBFS')
    print(f'Measured loudness: {report["master"]["loudness_measurements"]["integrated_lufs"]} LUFS')


def main(argv=None):
    p=argparse.ArgumentParser(prog="audioseam",description="Offline dialogue assembly and quality control")
    p.add_argument("--version",action="version",version=__version__)
    sub=p.add_subparsers(dest="command",required=True)
    b=sub.add_parser("build",help="assemble dialogue and export a complete QC package")
    b.add_argument("manifest")
    b.add_argument("output")
    v=sub.add_parser("validate",help="validate manifest, paths and settings without decoding")
    v.add_argument("manifest")
    d=sub.add_parser("demo",help="generate and process synthetic test tones")
    d.add_argument("output")
    d.add_argument("--workflow",action="store_true",help="also demonstrate take audition and FrameRelay handoff")
    s=sub.add_parser("scan",help="inspect one local audio file as JSON")
    s.add_argument("file")
    s.add_argument("--silence-dbfs",type=float,default=-50)
    check=sub.add_parser("verify",help="check the package against its local SHA-256 receipt")
    check.add_argument("output")
    a=sub.add_parser("audition",help="compare alternate takes in an offline listening page")
    a.add_argument("draft")
    a.add_argument("output")
    pick=sub.add_parser("select",help="turn audition choices into a normal project manifest")
    pick.add_argument("draft")
    pick.add_argument("selection")
    pick.add_argument("destination")
    h=sub.add_parser("handoff",help="export verified 48 kHz dialogue to a frame-aligned FrameRelay project")
    h.add_argument("output")
    h.add_argument("visuals")
    h.add_argument("destination")
    sub.add_parser("doctor",help="check prerequisites")
    args=p.parse_args(argv)
    try:
        if args.command=="doctor":
            print(f"AudioSeam {__version__} | Python {sys.version.split()[0]}")
            missing=[]
            for name in ("ffmpeg","ffprobe"):
                found=shutil.which(name)
                print(f"{name}: {'OK' if found else 'MISSING'}")
                if not found: missing.append(name)
            return 1 if missing else 0
        if args.command=="validate":
            project=load_project(args.manifest)
            print(f"Valid manifest: {len(project.takes)} takes, {project.settings.sample_rate} Hz")
        elif args.command=="verify":
            count=verify(args.output)
            print(f"Verified {count} output artifacts against receipt.json (integrity, not authenticity)")
        elif args.command=="audition":
            report=create_audition(args.draft,args.output)
            print(f"{report['candidate_count']} candidates in {len(report['groups'])} slots")
            print(f"Review: {Path(args.output)/'review.html'}")
        elif args.command=="select":
            count=selection_project(args.draft,args.selection,args.destination)
            print(f"Selected {count} takes: {args.destination}")
        elif args.command=="handoff":
            report=handoff(args.output,args.visuals,args.destination)
            print(f"{len(report['cuts'])} shots | {report['total_frames']} frames at {report['fps']} fps")
            print(f"Only {report['padded_end_samples']} end-padding samples; master continuity preserved")
            print(f"FrameRelay project: {Path(args.destination)/'project.json'}")
        elif args.command=="scan":
            path=Path(args.file).resolve(strict=True)
            if not path.is_file() or not -90<=args.silence_dbfs<=-20:
                raise SeamError("scan requires local file and --silence-dbfs between -90 and -20")
            settings=Settings(silence_threshold_dbfs=args.silence_dbfs)
            samples=decode(path,settings.sample_rate,settings.max_take_seconds)
            metrics,_=analyse(samples,settings.sample_rate,settings)
            metrics["source_metadata"]=probe(path)
            metrics["source_sha256"]=file_sha256(path)
            print(json.dumps(metrics,ensure_ascii=False,indent=2,allow_nan=False))
        elif args.command=="build":
            print_summary(build(args.manifest,args.output))
            print(f"Review: {Path(args.output)/'review.html'}")
        elif args.command=="demo":
            print_summary(generate_demo(args.output,args.workflow))
            print(f"Review: {Path(args.output)/'output'/'review.html'}")
            if args.workflow:
                print(f"Audition: {Path(args.output)/'alternatives'/'review.html'}")
                print(f"FrameRelay handoff: {Path(args.output)/'relay'/'project.json'}")
        return 0
    except (SeamError,OSError) as exc:
        print(f"audioseam: {exc}",file=sys.stderr)
        return 2

if __name__=="__main__":
    raise SystemExit(main())
