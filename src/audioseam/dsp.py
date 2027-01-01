"""PCM decoding, deterministic analysis and sample-accurate assembly."""

from array import array
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import wave

from .manifest import SeamError, ms_samples


def executable(name):
    p = shutil.which(name)
    if not p:
        raise SeamError(f"{name} not found on PATH")
    return p


def run(cmd, timeout=120):
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise SeamError(f"FFmpeg operation failed: {e}") from None
    if result.returncode:
        reason = result.stderr.decode("utf-8", errors="replace").strip().splitlines()[-4:]
        raise SeamError("FFmpeg failed: " + "\n".join(reason))
    return result


ALLOWED_EXTENSIONS = {".wav", ".wave", ".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".mp4", ".mov", ".aiff", ".aif", ".webm", ".mkv"}
DEMUXERS = "wav,mp3,flac,mov,aac,ogg,aiff,matroska,webm"


def validate_audio_path(path):
    if Path(path).suffix.lower() not in ALLOWED_EXTENSIONS:
        raise SeamError(f"unsupported audio extension: {Path(path).suffix}")
    if Path(path).stat().st_size > 1_073_741_824:
        raise SeamError("source media exceeds 1 GiB; split it into smaller local files")


def file_sha256(path):
    digest=hashlib.sha256()
    with Path(path).open("rb") as f:
        while chunk := f.read(1024*1024):
            digest.update(chunk)
    return digest.hexdigest()


def probe(path):
    validate_audio_path(path)
    result = run([executable("ffprobe"), "-v", "error", "-protocol_whitelist", "file,pipe",
                  "-format_whitelist", DEMUXERS, "-select_streams", "a:0",
                  "-show_entries", "stream=codec_name,sample_rate,channels,channel_layout,duration:format=format_name,duration",
                  "-of", "json", str(path)])
    data=json.loads(result.stdout)
    streams=data.get("streams",[])
    if not streams:
        raise SeamError("no audio stream found")
    return {"stream":streams[0],"container":data.get("format",{})}


def decode(path, rate, max_seconds):
    # A local path only. Demuxers cannot open secondary network protocols.
    ffmpeg = executable("ffmpeg")
    # Reject playlist/container formats capable of referencing additional files.
    validate_audio_path(path)
    # Restrict demuxers as well as protocols to prevent a playlist disguised as audio.
    with tempfile.TemporaryDirectory(prefix="audioseam-decode-") as work:
        raw = Path(work) / "decode.pcm"
        run([ffmpeg, "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
             "-format_whitelist", DEMUXERS,
             "-i", str(path), "-map", "0:a:0", "-vn", "-sn", "-dn", "-ac", "1",
             "-ar", str(rate), "-t", str(max_seconds + 1), "-f", "s16le", "-y", str(raw)])
        if raw.stat().st_size > max_seconds*rate*2:
            raise SeamError(f"decoded take exceeds {max_seconds} seconds")
        samples = array("h")
        with raw.open("rb") as f:
            samples.fromfile(f, raw.stat().st_size//2)
        if sys.byteorder != "little":
            samples.byteswap()
        if not samples:
            raise SeamError("audio stream is empty")
    return samples


def write_pcm(w, samples):
    if sys.byteorder == "little":
        w.writeframesraw(samples.tobytes())
    else:
        copy = array("h", samples)
        copy.byteswap()
        w.writeframesraw(copy.tobytes())


def db(x):
    return 20*math.log10(x/32768) if x > 0 else None


def rounded(value, digits=3):
    return round(value, digits) if value is not None else None


def analyse(samples, rate, settings):
    window = max(1, ms_samples(settings.analysis_window_ms, rate))
    threshold = 32768 * 10**(settings.silence_threshold_dbfs/20)
    total_sq = active_sq = active_count = clip = peak = 0
    silent, start = [], None
    active_edges = []
    envelope = []
    # The envelope is coarsened later for a small offline HTML report.
    for a in range(0, len(samples), window):
        chunk = samples[a:a+window]
        b = a + len(chunk)
        sq = sum(x*x for x in chunk)
        cp = max((abs(x) for x in chunk), default=0)
        clip += sum(abs(x) >= 32767 for x in chunk)
        total_sq += sq
        peak = max(peak, cp)
        rms = math.sqrt(sq/len(chunk))
        envelope.append(cp / 32768)
        if rms < threshold:
            if start is None:
                start = a
        else:
            active_sq += sq
            active_count += len(chunk)
            if not active_edges:
                active_edges = [a,b]
            else:
                active_edges[-1] = b
            if start is not None:
                silent.append((start,a))
                start = None
    if start is not None:
        silent.append((start,len(samples)))
    min_s = ms_samples(settings.min_silence_ms, rate)
    silence = [{"start_sample": a, "end_sample": b, "duration_ms": round((b-a)*1000/rate, 3)}
               for a,b in silent if b-a >= min_s]
    stride = max(1, math.ceil(len(envelope)/300))
    bars = [round(max(envelope[a:a+stride]), 4) for a in range(0,len(envelope),stride)]
    metrics = {
        "sample_count": len(samples),
        "duration_ms": round(len(samples)*1000/rate, 6),
        "peak_dbfs": rounded(db(peak)),
        "rms_dbfs": rounded(db(math.sqrt(total_sq/len(samples)))) if samples else None,
        "active_rms_dbfs": rounded(db(math.sqrt(active_sq/active_count))) if active_count else None,
        "active_percent": round(100*active_count/len(samples), 3) if samples else 0,
        "saturated_samples": clip,
        "silence_intervals": silence,
        "waveform": bars,
    }
    return metrics, tuple(active_edges)


def process(samples, take, settings):
    rate = settings.sample_rate
    a = ms_samples(take.start_ms, rate)
    b = ms_samples(take.end_ms, rate) if take.end_ms is not None else len(samples)
    if not 0 <= a < b <= len(samples):
        raise SeamError(f"{take.id}: source cut exceeds actual audio or has zero samples")
    selected = samples[a:b]
    original, edges = analyse(selected, rate, settings)
    trim_a, trim_b = 0, len(selected)
    warnings = []
    if not edges:
        warnings.append("all-silent take: automatic trimming and gain skipped")
    elif take.trim_silence:
        keep = ms_samples(take.keep_edge_ms, rate)
        trim_a = max(0, edges[0]-keep)
        trim_b = min(len(selected), edges[1]+keep)
        # Exact source-relative cue intervals must survive trimming unchanged.
        if take.cues:
            cue_a = min(ms_samples(c.start_ms, rate)-a for c in take.cues)
            cue_b = max(ms_samples(c.end_ms, rate)-a for c in take.cues)
            if cue_a < 0 or cue_b > len(selected):
                raise SeamError(f"{take.id}: cue lies outside decoded source cut")
            trim_a = min(trim_a, cue_a)
            trim_b = max(trim_b, cue_b)
    selected = selected[trim_a:trim_b]
    pre, _ = analyse(selected, rate, settings)
    measured = pre["active_rms_dbfs"]
    desired = settings.target_rms_dbfs-measured if measured is not None and take.normalize else 0
    auto = min(settings.max_auto_gain_db, max(-settings.max_auto_gain_db, desired))
    gain_db = auto + take.gain_db
    if pre["peak_dbfs"] is not None:
        allowed = settings.peak_ceiling_dbfs - pre["peak_dbfs"]
        if gain_db > allowed:
            warnings.append("gain reduced to preserve sample-peak headroom")
            gain_db = allowed
    internal_silence = [s for s in pre["silence_intervals"] if s["start_sample"] > 0 and s["end_sample"] < len(selected)]
    if internal_silence:
        warnings.append(f"{len(internal_silence)} internal low-level interval(s) retained for review")
    if original["saturated_samples"]:
        warnings.append("source contains saturated PCM samples; clipping cannot be repaired by gain")
    if measured is not None and abs(desired-auto) > 0.01:
        warnings.append("automatic gain reached configured limit")
    scale = 10**(gain_db/20)
    ceiling = math.floor(32768*10**(settings.peak_ceiling_dbfs/20))
    fade = min(ms_samples(settings.fade_ms, rate), len(selected)//2)
    result = array("h")
    for i, x in enumerate(selected):
        f = 1.0
        if fade:
            f = min(f, i/fade, (len(selected)-1-i)/fade)
        value = round(x*scale*f)
        result.append(max(-ceiling, min(ceiling, value)))
    after, _ = analyse(result, rate, settings)
    return result, a+trim_a, a+trim_b, {
        "id": take.id, "speaker": take.speaker, "source": take.source,
        "source_cut_start_sample": a, "source_cut_end_sample": b,
        "edited_source_start_sample": a+trim_a, "edited_source_end_sample": a+trim_b,
        "trimmed_start_samples": trim_a, "trimmed_end_samples": b-a-trim_b,
        "gain_db": round(gain_db, 3), "auto_gain_db": round(auto, 3), "manual_gain_db": take.gain_db,
        "fade_samples": fade, "before": original, "after": after, "warnings": warnings,
    }


def measure_lufs(master):
    """FFmpeg's EBU R128 measurement; no processing is applied to output."""
    result = run([executable("ffmpeg"), "-nostdin", "-hide_banner", "-i", str(master),
                  "-af", "loudnorm=I=-16:LRA=11:TP=-1.5:print_format=json", "-f", "null", "-"])
    log = result.stderr.decode("utf-8", errors="replace")
    matches = re.findall(r'\{[^{}]*"input_i"[^{}]*\}', log, re.DOTALL)
    if not matches:
        raise SeamError("FFmpeg loudness measurement did not return JSON")
    data = json.loads(matches[-1])
    out = {}
    for key, name in (("input_i","integrated_lufs"),("input_tp","true_peak_dbtp"),("input_lra","loudness_range_lu")):
        try:
            value = float(data[key])
            out[name] = rounded(value) if math.isfinite(value) else None
        except (ValueError, KeyError):
            out[name] = None
    return out


def master_wav(path, rate, samples):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        write_pcm(w, samples)
