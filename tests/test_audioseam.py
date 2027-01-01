import array
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave

from audioseam.build import build, stamp
from audioseam.dsp import analyse, master_wav, process
from audioseam.manifest import load_project, SeamError, Settings, ms_samples

FFMPEG=shutil.which("ffmpeg")


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        signal=array.array("h",[0]*3200+[round(3000*math.sin(2*math.pi*220*i/16000)) for i in range(9600)]+[0]*3200)
        master_wav(self.root/"take.wav",16000,signal)
        self.raw={"version":1,"settings":{"sample_rate":16000},"takes":[{"id":"a","file":"take.wav"}]}

    def manifest(self, raw=None):
        p=self.root/"project.json"
        p.write_text(json.dumps(self.raw if raw is None else raw),encoding="utf-8")
        return p

    def change(self,**kwargs):
        self.raw["takes"][0].update(kwargs)
        return self.manifest()

    def cli(self,*args):
        return subprocess.run([sys.executable,"-m","audioseam",*map(str,args)],
                              text=True,capture_output=True,timeout=60)


class ManifestTests(Fixture):
    def test_valid(self):
        project=load_project(self.manifest())
        self.assertEqual(project.settings.sample_rate,16000)
        self.assertEqual(project.takes[0].pause_after_ms,0)

    def test_default_pause(self):
        self.raw["takes"].append({"id":"b","file":"take.wav"})
        self.assertEqual([x.pause_after_ms for x in load_project(self.manifest()).takes],[160,0])

    def test_duplicate_keys(self):
        p=self.manifest()
        p.write_text('{"version":1,"version":1,"takes":[]}',encoding="utf-8")
        with self.assertRaisesRegex(SeamError,"duplicate"):
            load_project(p)

    def test_duplicate_ids(self):
        self.raw["takes"]*=2
        with self.assertRaisesRegex(SeamError,"duplicate id"):
            load_project(self.manifest())

    def test_non_numeric(self):
        self.raw["settings"]["fade_ms"]=True
        with self.assertRaises(SeamError):
            load_project(self.manifest())

    def test_infinite_and_huge_setting(self):
        for value in (float("inf"),10**500):
            with self.subTest(value=str(value)[:12]):
                self.raw["settings"]["fade_ms"]=value
                with self.assertRaises(SeamError):
                    load_project(self.manifest())

    def test_unsupported_rate(self):
        self.raw["settings"]["sample_rate"]=20000
        with self.assertRaisesRegex(SeamError,"sample_rate"):
            load_project(self.manifest())

    def test_path_escape(self):
        for path in ("../not-local.wav","https://example.com/audio.wav",str(self.root/"take.wav")):
            with self.subTest(path=path):
                with self.assertRaises(SeamError):
                    load_project(self.change(file=path))

    def test_symlink_escape(self):
        with tempfile.TemporaryDirectory() as external:
            target=Path(external)/"outside.wav"
            target.write_bytes(b"not audio")
            link=self.root/"link.wav"
            try:
                link.symlink_to(target)
            except OSError:
                self.skipTest("symlink not available")
            with self.assertRaisesRegex(SeamError,"escapes project"):
                load_project(self.change(file="link.wav"))

    def test_overlapping_cues(self):
        with self.assertRaisesRegex(SeamError,"overlap"):
            load_project(self.change(cues=[{"start_ms":1,"end_ms":8,"text":"a"},{"start_ms":7,"end_ms":9,"text":"b"}]))

    def test_text_or_cues(self):
        with self.assertRaisesRegex(SeamError,"either text"):
            load_project(self.change(text="a",cues=[{"start_ms":1,"end_ms":8,"text":"a"}]))

    def test_unknown_setting(self):
        self.raw["settings"]["typo"]=1
        with self.assertRaisesRegex(SeamError,"unknown"):
            load_project(self.manifest())

    def test_sample_half_up(self):
        self.assertEqual(ms_samples(.03125,16000),1)
        self.assertEqual(stamp(16000,16000),"00:00:01,000")


class DSPTests(Fixture):
    def test_silence_and_clipping(self):
        samples=array.array("h",[0]*3200+[32767,-32768]*4800+[0]*3200)
        m,edges=analyse(samples,16000,Settings(sample_rate=16000))
        self.assertEqual(m["saturated_samples"],9600)
        self.assertEqual(edges,(3200,12800))
        self.assertEqual(len(m["silence_intervals"]),2)

    def test_active_rms_gain(self):
        samples=array.array("h",[1000,-1000]*400)
        p=load_project(self.manifest())
        processed,_,_,info=process(samples,p.takes[0],p.settings)
        self.assertGreater(info["gain_db"],0)
        self.assertAlmostEqual(info["after"]["active_rms_dbfs"],-20,delta=2)
        self.assertEqual(len(samples),len(processed))

    def test_trim_preserves_explicit_cues(self):
        p=load_project(self.change(trim_silence=True,keep_edge_ms=0,cues=[{"start_ms":100,"end_ms":890,"text":"preserved"}]))
        samples=array.array("h",[0]*3200+[1000,-1000]*4800+[0]*3200)
        _,a,b,info=process(samples,p.takes[0],p.settings)
        self.assertEqual((a,b),(1600,14240))
        self.assertEqual(info["trimmed_start_samples"],1600)

    def test_peak_limited(self):
        p=load_project(self.change(normalize=False,gain_db=24))
        samples=array.array("h",[32767,-32768]*5000)
        processed,_,_,info=process(samples,p.takes[0],p.settings)
        self.assertLessEqual(max(abs(x) for x in processed),int(32768*10**(-1/20)))
        self.assertEqual(info["after"]["saturated_samples"],0)
        self.assertTrue(any("cannot be repaired" in x for x in info["warnings"]))

    def test_all_silent_preserved(self):
        p=load_project(self.change(trim_silence=True))
        samples=array.array("h",[0]*16000)
        result,a,b,info=process(samples,p.takes[0],p.settings)
        self.assertEqual((len(result),a,b),(16000,0,16000))
        self.assertIsNone(info["after"]["active_rms_dbfs"])
        self.assertTrue(any("all-silent" in x for x in info["warnings"]))

    def test_internal_silence_preserved(self):
        p=load_project(self.change(trim_silence=True,keep_edge_ms=0))
        samples=array.array("h",[1000,-1000]*1600+[0]*3200+[1000,-1000]*1600)
        result,a,b,info=process(samples,p.takes[0],p.settings)
        self.assertEqual((a,b),(0,len(samples)))
        self.assertEqual(len(result),len(samples))
        self.assertTrue(any("internal" in x for x in info["warnings"]))


@unittest.skipUnless(FFMPEG,"FFmpeg is required for end-to-end rendering")
class IntegrationTests(Fixture):
    def test_cli_build_timing_reference(self):
        self.raw["takes"]=[{"id":"a","file":"take.wav","trim_silence":True,"keep_edge_ms":0,"pause_after_ms":125,
                            "cues":[{"start_ms":200,"end_ms":800,"text":"Привет"}]},
                           {"id":"b","file":"take.wav","start_ms":250,"end_ms":750,"text":"Next"}]
        out=self.root/"build"
        result=self.cli("build",self.manifest(),out)
        self.assertEqual(result.returncode,0,result.stderr)
        report=json.loads((out/"qc.json").read_text(encoding='utf-8'))
        self.assertEqual(report["master"]["sample_count"],19600)
        self.assertEqual(report["cues"][1]["start_sample"],11600)
        self.assertEqual(report["cues"][1]["end_sample"],19600)
        for file in ("master.wav","reference.wav"):
            with wave.open(str(out/file),"rb") as w:
                self.assertEqual(w.getnframes(),19600)
                self.assertEqual(w.getframerate(),16000)
        self.assertIn("00:00:00,725 --> 00:00:01,225",(out/"dialogue.srt").read_text(encoding='utf-8'))
        self.assertIn("Привет",(out/"dialogue.vtt").read_text(encoding="utf-8"))
        self.assertIn("user-supplied",(out/"review.html").read_text(encoding="utf-8"))

    def test_failed_build_no_output(self):
        result=self.cli("build",self.change(end_ms=3000),self.root/"fail")
        self.assertEqual(result.returncode,2)
        self.assertIn("actual audio",result.stderr)
        self.assertFalse((self.root/"fail").exists())
        self.assertFalse(list(self.root.glob(".audioseam-*")))

    def test_existing_directory_untouched(self):
        out=self.root/"existing"
        out.mkdir()
        (out/"sentinel").write_text("unchanged")
        result=self.cli("build",self.manifest(),out)
        self.assertEqual(result.returncode,2)
        self.assertEqual((out/"sentinel").read_text(encoding='utf-8'),"unchanged")

    def test_qc_and_csv_escape(self):
        self.raw["title"]="<script>alert(1)</script>"
        p=self.change(speaker="=cmd",text="<b>unsafe --> tag</b>")
        out=self.root/"build"
        build(p,out)
        self.assertNotIn("<script>alert(1)</script>",(out/"review.html").read_text(encoding='utf-8'))
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;",(out/"review.html").read_text(encoding='utf-8'))
        self.assertIn("'=cmd",(out/"timeline.csv").read_text(encoding='utf-8'))
        self.assertIn("&lt;b&gt;",(out/"dialogue.vtt").read_text(encoding='utf-8'))
        self.assertIn("→",(out/"dialogue.vtt").read_text(encoding='utf-8'))

    def test_silent_build(self):
        master_wav(self.root/"zero.wav",16000,array.array("h",[0]*16000))
        report=build(self.change(file="zero.wav",trim_silence=True),self.root/"build")
        self.assertEqual(report["master"]["sample_count"],16000)
        self.assertIsNone(report["master"]["loudness_measurements"]["integrated_lufs"])

    def test_verify_integrity_and_tamper(self):
        out=self.root/"build"
        build(self.manifest(),out)
        result=self.cli("verify",out)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn("Verified 7",result.stdout)
        with (out/"dialogue.srt").open("a") as f:
            f.write("changed")
        result=self.cli("verify",out)
        self.assertEqual(result.returncode,2)
        self.assertIn("modified: dialogue.srt",result.stderr)

    def test_verify_refuses_arbitrary_path(self):
        out=self.root/"build"
        build(self.manifest(),out)
        receipt=json.loads((out/"receipt.json").read_text(encoding='utf-8'))
        receipt["artifacts"]["../take.wav"]=receipt["artifacts"].pop("master.wav")
        (out/"receipt.json").write_text(json.dumps(receipt))
        result=self.cli("verify",out)
        self.assertEqual(result.returncode,2)
        self.assertIn("artifact list",result.stderr)

    def test_scan_local_file(self):
        result=self.cli("scan",self.root/"take.wav")
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(json.loads(result.stdout)["sample_count"],48000)

    def test_invalid_source_audio(self):
        (self.root/"fake.wav").write_text("#EXTM3U\nhttps://example.com/audio")
        result=self.cli("build",self.change(file="fake.wav"),self.root/"fail")
        self.assertEqual(result.returncode,2)
        self.assertIn("FFmpeg failed",result.stderr)

    def test_repeat_render_pcm_bytes(self):
        p=self.manifest()
        build(p,self.root/"one")
        build(p,self.root/"two")
        self.assertEqual((self.root/"one/master.wav").read_bytes(),(self.root/"two/master.wav").read_bytes())

    def test_demo_outputs(self):
        result=self.cli("demo",self.root/"demo")
        self.assertEqual(result.returncode,0,result.stderr)
        report=json.loads((self.root/"demo/output/qc.json").read_text(encoding='utf-8'))
        self.assertEqual(len(report["takes"]),3)
        self.assertEqual(len(report["cues"]),3)
        self.assertGreater(report["takes"][2]["before"]["saturated_samples"],0)
        self.assertEqual(report["master"]["saturated_samples"],0)

    def test_maximum_project_length(self):
        self.raw["settings"]["max_project_seconds"]=1
        result=self.cli("build",self.change(pause_after_ms=500),self.root/"fail")
        self.assertEqual(result.returncode,2)
        self.assertIn("max_project_seconds",result.stderr)

    def test_cue_outside_actual_audio(self):
        result=self.cli("build",self.change(cues=[{"start_ms":900,"end_ms":1250,"text":"late"}]), self.root/"fail")
        self.assertEqual(result.returncode,2)
        self.assertIn("cue lies outside",result.stderr)


if __name__=="__main__":
    unittest.main()
