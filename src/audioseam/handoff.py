"""Export a frame-aligned, self-contained FrameRelay project from a verified build."""

import json
from pathlib import Path
import shutil
import tempfile
import wave

from .build import configure_wave, verify
from .dsp import file_sha256, executable, run
from .manifest import SeamError, read_json, require_dict, number, boolean, string, safe_path

FPS = (24,25,30,50,60)
RATE=48000
IMAGE_SUFFIXES={".png",".jpg",".jpeg",".webp",".bmp",".tiff"}
VIDEO_SUFFIXES={".mp4",".mov",".webm",".mkv",".avi"}
VISUAL_DEMUXERS="image2,png_pipe,jpeg_pipe,webp_pipe,bmp_pipe,tiff_pipe,mov,matroska,webm,avi"
VISUAL_CAP=1_073_741_824
PACKAGE_VISUAL_CAP=4_294_967_296


def frame_boundaries(starts, total, fps):
    """Round intermediate cuts to nearest frame, pad the end up to a frame.

    PCM is split, never independently stretched/rounded for each take.
    """
    if fps not in FPS or type(fps) is not int:
        raise SeamError("unsupported frame rate")
    if type(total) is not int or total<1 or total>RATE*1800:
        raise SeamError("invalid or excessive verified master duration")
    if not starts or starts[0]!=0 or any(type(s) is not int or not 0<=s<total for s in starts):
        raise SeamError("invalid take start positions")
    if any(b<=a for a,b in zip(starts,starts[1:])):
        raise SeamError("take positions must increase strictly")
    samples_per_frame=RATE//fps
    cuts=[(s+samples_per_frame//2)//samples_per_frame for s in starts]
    cuts.append((total+samples_per_frame-1)//samples_per_frame)
    if any(b<=a for a,b in zip(cuts,cuts[1:])):
        raise SeamError("two take boundaries collapse onto one frame; adjust pauses/cuts, or choose a higher FPS")
    if cuts[-1]/fps>1800 or any((b-a)/fps>600 for a,b in zip(cuts,cuts[1:])):
        raise SeamError("timeline exceeds FrameRelay limits (30 min total, 10 min/shot)")
    return cuts


def load_result(directory):
    root=Path(directory).resolve(strict=True)
    verify(root)
    report=read_json(root/"qc.json",limit=100_000_000)
    if not isinstance(report,dict) or report.get("version")!=1 or report.get("sample_rate")!=RATE:
        raise SeamError("handoff requires a verified AudioSeam output built at 48000 Hz")
    master=report.get("master")
    takes=report.get("takes")
    cues=report.get("cues")
    if not isinstance(master,dict) or not isinstance(takes,list) or not 1<=len(takes)<=500 or not isinstance(cues,list):
        raise SeamError("invalid QC timeline")
    total=master.get("sample_count")
    if type(total) is not int or not 1<=total<=RATE*1800:
        raise SeamError("invalid QC master sample count")
    ids=[];starts=[];cursor=0
    for take in takes:
        if not isinstance(take,dict):
            raise SeamError("invalid QC take object")
        a=take.get("timeline_start_sample");b=take.get("timeline_end_sample");pause=take.get("pause_after_samples");i=take.get("id")
        if not isinstance(i,str) or not i or len(i)>64 or i in ids or any(type(v) is not int for v in (a,b,pause)):
            raise SeamError("invalid QC take identity or timing")
        if a!=cursor or b<=a or pause<0 or b+pause>total:
            raise SeamError("QC timeline is not contiguous")
        ids.append(i);starts.append(a);cursor=b+pause
    if cursor!=total:
        raise SeamError("QC timeline length differs from master")
    cue_end=0
    for c in cues:
        if not isinstance(c,dict):
            raise SeamError("invalid QC cue")
        a=c.get("start_sample");b=c.get("end_sample")
        if type(a) is not int or type(b) is not int or a<cue_end or not a<b<=total:
            raise SeamError("QC cues are invalid or overlap")
        cue_end=b
    with wave.open(str(root/"master.wav"),"rb") as wav:
        if (wav.getframerate(),wav.getsampwidth(),wav.getnchannels(),wav.getnframes())!=(RATE,2,1,total):
            raise SeamError("master WAV does not match QC timeline")
    return root,report,ids,starts,total


def visual_info(path):
    if path.suffix.lower() not in IMAGE_SUFFIXES|VIDEO_SUFFIXES:
        raise SeamError(f"unsupported FrameRelay visual suffix: {path.suffix}")
    if path.stat().st_size>VISUAL_CAP:
        raise SeamError("visual exceeds 1 GiB")
    result=run([executable("ffprobe"),"-v","error","-protocol_whitelist","file,pipe",
                "-format_whitelist",VISUAL_DEMUXERS,"-select_streams","v:0","-show_entries",
                "stream=codec_name,width,height,duration:format=duration","-of","json",str(path)])
    try:
        info=json.loads(result.stdout)
        stream=info["streams"][0]
        if stream.get("width",0)<1 or stream.get("height",0)<1:
            raise ValueError("invalid size")
    except (ValueError,KeyError,IndexError,TypeError):
        raise SeamError("visual has no valid video stream") from None
    if path.suffix.lower() in VIDEO_SUFFIXES:
        duration=None
        for value in (stream.get("duration"),info.get("format",{}).get("duration")):
            try: seconds=float(value)
            except (TypeError,ValueError): continue
            if 0<seconds<1e6:
                duration=seconds
                break
        if duration is None:
            raise SeamError("video duration is unavailable")
        return "video",duration
    # Match the declared extension to FrameRelay's still-image behavior.
    return "image",None


def load_visuals(path, take_ids):
    path=Path(path).resolve(strict=True)
    data=require_dict(read_json(path),"visual mapping",("version","title","canvas","subtitles","shots"))
    if type(data.get("version")) is not int or data["version"]!=1:
        raise SeamError("visual mapping version must be 1")
    if "title" in data: string(data,"title",300)
    canvas=require_dict(data.get("canvas",{}),"canvas",("width","height","fps"))
    width=number(canvas,"width",240,2160,1080);height=number(canvas,"height",240,3840,1920);fps=number(canvas,"fps",24,60,24)
    if any(type(x) is not int for x in (width,height,fps)) or width%2 or height%2 or fps not in FPS:
        raise SeamError("canvas requires even integer dimensions and FPS 24/25/30/50/60")
    sub=require_dict(data.get("subtitles",{}),"subtitles",("burn",))
    burn=boolean(sub,"burn",True)
    entries=data.get("shots")
    if not isinstance(entries,list) or len(entries)!=len(take_ids):
        raise SeamError("visual mapping must cover every take exactly once")
    mapping={}
    probe_cache={}
    for entry in entries:
        require_dict(entry,"shot",("take_id","visual","video_start","fit","motion","transition"))
        ident=string(entry,"take_id",64)
        if ident not in take_ids or ident in mapping:
            raise SeamError(f"unknown or duplicate take_id: {ident}")
        source=safe_path(path.parent,string(entry,"visual",512),"visual")
        if source not in probe_cache:
            probe_cache[source]=visual_info(source)
        kind,duration=probe_cache[source]
        vs=number(entry,"video_start",0,7200,0)
        if (kind=="image" and vs!=0) or (kind=="video" and vs>=duration):
            raise SeamError("video_start exceeds source or is not for a video")
        choices={"fit":("crop","pad","blur"),"motion":("none","push","pull"),"transition":("cut","fade")}
        defaults={"fit":"crop","motion":"none","transition":"cut"}
        config={"video_start":vs}
        for key,allowed in choices.items():
            value=entry.get(key,defaults[key])
            if value not in allowed:
                raise SeamError(f"{key}: choose {'/'.join(allowed)}")
            config[key]=value
        if kind=="video" and config["motion"]!="none":
            raise SeamError("still-image motion is not supported on video")
        mapping[ident]=(source,config)
    if sum(s.stat().st_size for s in probe_cache)>PACKAGE_VISUAL_CAP:
        raise SeamError("unique visual assets exceed 4 GiB; split the project")
    return mapping,{"width":width,"height":height,"fps":fps},burn,data.get("title")


def handoff(build_directory, visual_manifest, destination):
    try:
        root,report,ids,starts,total=load_result(build_directory)
    except (wave.Error,EOFError) as exc:
        raise SeamError(f"invalid master WAV: {exc}") from None
    mapping,canvas,burn,title=load_visuals(visual_manifest,ids)
    fps=canvas["fps"];spf=RATE//fps
    frames=frame_boundaries(starts,total,fps)
    dest=Path(destination).absolute()
    if dest.exists() or dest.is_symlink() or not dest.parent.is_dir():
        raise SeamError("handoff destination must be a fresh directory with an existing parent")
    output_samples=frames[-1]*spf
    padding=output_samples-total
    with tempfile.TemporaryDirectory(prefix=".audioseam-handoff-",dir=dest.parent) as stage:
        out=Path(stage)/"handoff"
        out.mkdir();(out/"media").mkdir();(out/"voice").mkdir()
        copied={}; shots=[]; cut_report=[]
        with wave.open(str(root/"master.wav"),"rb") as master:
            for i,ident in enumerate(ids,1):
                source,config=mapping[ident]
                if source not in copied:
                    relative=f"media/scene-{len(copied)+1:04d}{source.suffix.lower()}"
                    before=source.stat()
                    shutil.copyfile(source,out/relative)
                    after=source.stat()
                    if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):
                        raise SeamError("visual changed during handoff")
                    copied[source]=relative
                voice=f"voice/shot-{i:04d}.wav"
                a,b=frames[i-1]*spf,frames[i]*spf
                expected=min(b-a,total-a)
                remaining=expected
                with wave.open(str(out/voice),"wb") as w:
                    configure_wave(w,RATE)
                    while remaining:
                        n=min(remaining,48000)
                        chunk=master.readframes(n)
                        if len(chunk)!=n*2:
                            raise SeamError("master PCM ended prematurely during export")
                        w.writeframesraw(chunk);remaining-=n
                    if b-a>expected:
                        w.writeframesraw(bytes((b-a-expected)*2))
                shots.append({"visual":copied[source],"voice":voice,"duration":(b-a)/RATE,
                              "tail":0,"voice_delay":0,"audio_start":0,"gain_db":0,"use_source_audio":False,**config})
                cut_report.append({"take_id":ident,"take_start_sample":starts[i-1],"shot_start_sample":a,
                                   "cut_offset_samples":a-starts[i-1],"cut_offset_ms":round((a-starts[i-1])*1000/RATE,6),
                                   "start_frame":frames[i-1],"frames":frames[i]-frames[i-1]})
        shutil.copyfile(root/"dialogue.srt",out/"dialogue.srt")
        project={"version":1,"title":title or report.get("title","AudioSeam dialogue"),"canvas":canvas,
                 "normalize_audio":False,"subtitles":{"srt":"dialogue.srt","burn":burn},"shots":shots}
        (out/"project.json").write_text(json.dumps(project,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        info={"version":1,"source_master_sha256":file_sha256(root/"master.wav"),"sample_rate":RATE,"fps":fps,
              "source_samples":total,"output_samples":output_samples,"padded_end_samples":padding,"total_frames":frames[-1],
              "cue_count":len(report["cues"]),"cuts":cut_report,
              "media_sha256":{relative:file_sha256(out/relative) for relative in copied.values()},
              "note":"PCM concatenation equals the source master plus final zero-padding. Visual cuts moved by at most half a frame; subtitles keep original timestamps."}
        (out/"handoff.json").write_text(json.dumps(info,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        (out/"README.txt").write_text("FrameRelay handoff\n\nframerelay plan project.json\nframerelay build project.json --out rendered\n\nAll copied media and split PCM are local. Review the visual cuts and subtitle playback before publishing.\n",encoding="utf-8")
        if dest.exists() or dest.is_symlink():raise SeamError("handoff output appeared during export")
        out.rename(dest)
    return info
