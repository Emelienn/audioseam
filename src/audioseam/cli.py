"""Command-line entry point and self-contained demonstration."""

import argparse
from array import array
import json
import math
from pathlib import Path
import shutil
import sys
import tempfile

from . import __version__
from .build import build, verify
from .dsp import analyse, decode, master_wav, probe, file_sha256
from .manifest import SeamError, Settings, load_project


def generate_demo(folder):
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
    s=sub.add_parser("scan",help="inspect one local audio file as JSON")
    s.add_argument("file")
    s.add_argument("--silence-dbfs",type=float,default=-50)
    check=sub.add_parser("verify",help="check the package against its local SHA-256 receipt")
    check.add_argument("output")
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
            print_summary(generate_demo(args.output))
            print(f"Review: {Path(args.output)/'output'/'review.html'}")
        return 0
    except (SeamError,OSError) as exc:
        print(f"audioseam: {exc}",file=sys.stderr)
        return 2

if __name__=="__main__":
    raise SystemExit(main())
