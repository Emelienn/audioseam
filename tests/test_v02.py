import array
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
import zlib

from audioseam.audition import create_audition,load_draft,selection_project
from audioseam.build import build
from audioseam.dsp import master_wav,file_sha256
from audioseam.handoff import frame_boundaries,handoff
from audioseam.manifest import SeamError

MEDIA_TOOLS=shutil.which("ffmpeg") and shutil.which("ffprobe")


def make_png(path,rgb):
    def chunk(name,data):
        return struct.pack(">I",len(data))+name+data+struct.pack(">I",zlib.crc32(name+data)&0xffffffff)
    w,h=32,48
    payload=b"".join(b"\0"+bytes(rgb)*w for _ in range(h))
    path.write_bytes(b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">2I5B",w,h,8,2,0,0,0))
                     +chunk(b"IDAT",zlib.compress(payload))+chunk(b"IEND",b""))


class FrameMathTests(unittest.TestCase):
    def test_rounding_and_padding_all_supported_fps(self):
        for fps in (24,25,30,50,60):
            spf=48000//fps
            with self.subTest(fps=fps):
                starts=[0,37001,81234];total=121111
                frames=frame_boundaries(starts,total,fps)
                self.assertTrue(all(abs(frame*spf-start)<=spf//2 for frame,start in zip(frames,starts)))
                self.assertLess(frames[-1]*spf-total,spf)
                self.assertGreaterEqual(frames[-1]*spf,total)

    def test_colliding_boundaries_rejected(self):
        with self.assertRaisesRegex(SeamError,"collapse"):
            frame_boundaries([0,2],10000,24)

    def test_invalid_fps(self):
        with self.assertRaisesRegex(SeamError,"frame rate"):
            frame_boundaries([0],50000,23)

    def test_reversed_timing(self):
        with self.assertRaisesRegex(SeamError,"strictly"):
            frame_boundaries([0,10000,3000],50000,24)


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        for i in range(3):
            values=array.array("h",[round((i+1)*2000*math.sin(2*math.pi*(200+100*i)*j/48000)) for j in range(27000+i*1234)])
            master_wav(self.root/f"tone{i}.wav",48000,values)
        self.draft={"version":1,"title":"Audition <test>","settings":{"sample_rate":48000},"slots":[
            {"id":"opening","label":"Opening <line>","candidates":[{"id":"a","file":"tone0.wav","text":"One"},
                {"id":"b","file":"tone1.wav","text":"Alternative & text"}]},
            {"id":"response","candidates":[{"id":"c","file":"tone2.wav","text":"Response"}]}]}
        self.base={"version":1,"settings":{"sample_rate":48000},"takes":[
            {"id":"a","file":"tone0.wav","pause_after_ms":71,"text":"First"},
            {"id":"c","file":"tone2.wav","text":"Second"}]}
        self.visuals={"version":1,"canvas":{"width":240,"height":426,"fps":24},"subtitles":{"burn":False},"shots":[
            {"take_id":"c","visual":"scene.png"},{"take_id":"a","visual":"scene.png"}]}
        make_png(self.root/"scene.png",(32,104,144))

    def jsonfile(self,name,obj):
        p=self.root/name
        p.write_text(json.dumps(obj,ensure_ascii=False),encoding="utf-8")
        return p

    def cli(self,*args):
        return subprocess.run([sys.executable,"-m","audioseam",*map(str,args)],
                              text=True,encoding="utf-8",capture_output=True,timeout=60)

    def selection(self):
        d=self.jsonfile("audition.json",self.draft)
        s=self.jsonfile("selection.json",{"version":1,"draft_sha256":file_sha256(d),
                                        "choices":{"opening":"b","response":"c"},"source_sha256":{
                                            "opening":file_sha256(self.root/"tone1.wav"),
                                            "response":file_sha256(self.root/"tone2.wav")}})
        return d,s

    def result(self):
        manifest=self.jsonfile("base.json",self.base)
        dest=self.root/"output"
        report=build(manifest,dest)
        return dest,report


class SelectionTests(Fixture):
    def test_selection_reuses_manifest(self):
        d,s=self.selection();dest=self.root/"selected.json"
        r=self.cli("select",d,s,dest)
        self.assertEqual(r.returncode,0,r.stderr)
        selection=json.loads(dest.read_text(encoding="utf-8"))
        self.assertEqual([x["id"] for x in selection["takes"]],["b","c"])
        self.assertEqual(selection["takes"][0]["text"],"Alternative & text")
        self.assertEqual(self.cli("select",d,s,dest).returncode,2)

    def test_invalid_candidate(self):
        d,s=self.selection()
        choices=json.loads(s.read_text(encoding="utf-8"))
        choices["choices"]["opening"]="c"
        self.jsonfile("selection.json",choices)
        with self.assertRaisesRegex(SeamError,"invalid candidate"):
            selection_project(d,s,self.root/"selected.json")

    def test_changed_draft_rejected(self):
        d,s=self.selection()
        self.draft["title"]="changed"
        self.jsonfile("audition.json",self.draft)
        with self.assertRaisesRegex(SeamError,"different or changed draft"):
            selection_project(d,s,self.root/"selected.json")

    def test_changed_candidate_source(self):
        d,s=self.selection()
        with (self.root/"tone1.wav").open("ab") as f:f.write(b"changed")
        with self.assertRaisesRegex(SeamError,"source changed"):
            selection_project(d,s,self.root/"selected.json")

    def test_selection_wrong_directory(self):
        d,s=self.selection();other=self.root/"other";other.mkdir()
        with self.assertRaisesRegex(SeamError,"beside"):
            selection_project(d,s,other/"selected.json")

    def test_duplicate_candidate_global(self):
        self.draft["slots"][1]["candidates"][0]["id"]="a"
        with self.assertRaisesRegex(SeamError,"duplicate id"):
            load_draft(self.jsonfile("audition.json",self.draft))


@unittest.skipUnless(MEDIA_TOOLS,"FFmpeg and ffprobe required")
class V02Integration(Fixture):
    def test_extended_demo_all_workflows(self):
        dest=self.root/"demo"
        r=self.cli("demo",dest,"--workflow")
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertTrue((dest/"alternatives/review.html").is_file())
        self.assertTrue((dest/"relay/project.json").is_file())
        chosen=dest/"selected.json"
        r=self.cli("select",dest/"audition.json",dest/"selection.example.json",chosen)
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertEqual(self.cli("build",chosen,dest/"selected-output").returncode,0)
        self.assertIn('id=position type=range',(dest/"output/review.html").read_text(encoding="utf-8"))

    def test_audition_cli_and_selected_build(self):
        d,s=self.selection()
        output=self.root/"audition-review"
        r=self.cli("audition",d,output)
        self.assertEqual(r.returncode,0,r.stderr)
        report=json.loads((output/"audition.json").read_text(encoding="utf-8"))
        self.assertEqual(report["candidate_count"],3)
        html=(output/"review.html").read_text(encoding="utf-8")
        self.assertIn("Opening &lt;line&gt;",html)
        self.assertIn('input type="radio"',html)
        self.assertIn("Alternative &amp; text",html)
        self.assertIn("Download selection.json",html)
        self.assertEqual(html.count("<audio controls"),6)
        for g in report["groups"]:
            for c in g["candidates"]:
                with wave.open(str(output/c["reference_file"]),"rb") as a, wave.open(str(output/c["processed_file"]),"rb") as b:
                    self.assertEqual(a.getnframes(),b.getnframes())
                    self.assertEqual(a.getframerate(),48000)
        chosen=self.root/"selected.json"
        self.assertEqual(self.cli("select",d,s,chosen).returncode,0)
        built=build(chosen,self.root/"selected-output")
        self.assertEqual([x["id"] for x in built["takes"]],["b","c"])

    def test_audition_invalid_cue_is_atomic(self):
        a=self.draft["slots"][0]["candidates"][0]
        a.pop("text")
        a["cues"]=[{"start_ms":1,"end_ms":60000,"text":"outside"}]
        path=self.jsonfile("audition.json",self.draft);out=self.root/"bad"
        with self.assertRaisesRegex(SeamError,"cue lies outside"):
            create_audition(path,out)
        self.assertFalse(out.exists())

    def test_handoff_preserves_every_pcm_sample(self):
        output,report=self.result()
        dest=self.root/"relay"
        r=self.cli("handoff",output,self.jsonfile("visuals.json",self.visuals),dest)
        self.assertEqual(r.returncode,0,r.stderr)
        meta=json.loads((dest/"handoff.json").read_text(encoding="utf-8"))
        project=json.loads((dest/"project.json").read_text(encoding="utf-8"))
        self.assertEqual(len(project["shots"]),2)
        self.assertFalse(project["normalize_audio"])
        self.assertEqual(len(list((dest/"media").iterdir())),1) # duplicate image copied once
        with wave.open(str(output/"master.wav"),"rb") as f:
            original=f.readframes(f.getnframes())
        combined=b""
        for shot,cut in zip(project["shots"],meta["cuts"]):
            self.assertFalse(shot["use_source_audio"])
            with wave.open(str(dest/shot["voice"]),"rb") as f:
                self.assertEqual(f.getnframes(),cut["frames"]*2000)
                combined+=f.readframes(f.getnframes())
        self.assertEqual(combined,original+bytes(2*meta["padded_end_samples"]))
        self.assertLess(meta["padded_end_samples"],2000)
        self.assertEqual((dest/"dialogue.srt").read_bytes(),(output/"dialogue.srt").read_bytes())

    def test_handoff_requires_verified_build(self):
        output,_=self.result()
        with (output/"dialogue.srt").open("ab") as f:f.write(b"changed")
        with self.assertRaisesRegex(SeamError,"modified"):
            handoff(output,self.jsonfile("visuals.json",self.visuals),self.root/"relay")

    def test_handoff_incomplete_mapping_rejected(self):
        output,_=self.result()
        self.visuals["shots"].pop()
        with self.assertRaisesRegex(SeamError,"cover every take"):
            handoff(output,self.jsonfile("visuals.json",self.visuals),self.root/"relay")

    def test_handoff_path_escape_rejected(self):
        output,_=self.result()
        self.visuals["shots"][0]["visual"]="../scene.png"
        with self.assertRaisesRegex(SeamError,"missing file or path escapes"):
            handoff(output,self.jsonfile("visuals.json",self.visuals),self.root/"relay")

    def test_handoff_wrong_sample_rate(self):
        self.base["settings"]["sample_rate"]=16000
        output,_=self.result()
        with self.assertRaisesRegex(SeamError,"48000 Hz"):
            handoff(output,self.jsonfile("visuals.json",self.visuals),self.root/"relay")


if __name__=="__main__":
    unittest.main()
