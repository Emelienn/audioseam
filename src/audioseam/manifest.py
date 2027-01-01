"""Strict, dependency-free manifest validation."""

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import json
import math
from pathlib import Path
import re


class SeamError(Exception):
    """An actionable project error (not a traceback)."""


def ms_samples(ms, rate):
    return int((Decimal(str(ms)) * rate / 1000).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def require_dict(data, name, keys):
    if not isinstance(data, dict):
        raise SeamError(f"{name}: expected an object")
    extra = set(data) - set(keys)
    if extra:
        raise SeamError(f"{name}: unknown fields: {', '.join(sorted(extra))}")
    return data


def number(data, name, low, high, default=None):
    value = data.get(name, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SeamError(f"{name}: expected a number in [{low}, {high}]")
    if not low <= value <= high or (isinstance(value, float) and not math.isfinite(value)):
        raise SeamError(f"{name}: expected a finite number in [{low}, {high}]")
    return value


def boolean(data, name, default):
    value = data.get(name, default)
    if type(value) is not bool:
        raise SeamError(f"{name}: must be true or false")
    return value


def string(data, name, limit, default=None):
    value = data.get(name, default)
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise SeamError(f"{name}: expected non-empty text of at most {limit} characters")
    if "\x00" in value or any(ord(c)<32 and c not in "\r\n\t" for c in value):
        raise SeamError(f"{name}: contains unsupported control characters")
    return value.strip()


def safe_path(root, value, label="file"):
    p = Path(value)
    if p.is_absolute() or p.drive or ":" in value or "\\" in value:
        raise SeamError(f"{label}: use a relative local path with forward slashes")
    try:
        path = (root / p).resolve(strict=True)
        path.relative_to(root)
    except (ValueError, OSError, RuntimeError):
        raise SeamError(f"{label}: missing file or path escapes project: {value}") from None
    if not path.is_file():
        raise SeamError(f"{label}: not a regular file: {value}")
    return path


@dataclass(frozen=True)
class Settings:
    sample_rate: int = 48000
    gap_ms: float = 160
    fade_ms: float = 5
    target_rms_dbfs: float = -20
    peak_ceiling_dbfs: float = -1
    max_auto_gain_db: float = 12
    silence_threshold_dbfs: float = -50
    analysis_window_ms: int = 20
    min_silence_ms: float = 150
    max_take_seconds: int = 300
    max_project_seconds: int = 1800


@dataclass(frozen=True)
class Cue:
    start_ms: float
    end_ms: float
    text: str


@dataclass(frozen=True)
class Take:
    id: str
    speaker: str
    source: str
    path: Path
    start_ms: float
    end_ms: float | None
    pause_after_ms: float
    trim_silence: bool
    keep_edge_ms: float
    normalize: bool
    gain_db: float
    text: str | None
    cues: tuple[Cue, ...]


@dataclass(frozen=True)
class Project:
    title: str
    settings: Settings
    takes: tuple[Take, ...]
    root: Path


def unique_pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise SeamError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def read_json(path, limit=5_000_000):
    path = Path(path).resolve()
    try:
        if path.stat().st_size > limit:
            raise SeamError(f"JSON file exceeds {limit} bytes")
        raw = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_pairs)
    except (OSError, UnicodeError, ValueError, RecursionError) as e:
        raise SeamError(f"cannot read manifest: {e}") from None
    return raw


def load_project(path):
    path = Path(path).resolve()
    return parse_project(read_json(path),path.parent)


def parse_project(raw, root):
    root = Path(root).resolve()
    require_dict(raw, "project", ("version", "title", "settings", "takes"))
    if type(raw.get("version")) is not int or raw["version"] != 1:
        raise SeamError("project.version must be 1")
    title = string(raw, "title", 300, "Dialogue assembly")
    s = require_dict(raw.get("settings", {}), "settings", Settings.__annotations__)
    defaults = Settings()
    params = {}
    limits = {
        "sample_rate": (16000, 48000),
        "gap_ms": (0, 10000), "fade_ms": (0, 1000),
        "target_rms_dbfs": (-40, -8), "peak_ceiling_dbfs": (-12, -0.1),
        "max_auto_gain_db": (0, 24), "silence_threshold_dbfs": (-90, -20),
        "analysis_window_ms": (5, 100), "min_silence_ms": (0, 10000),
        "max_take_seconds": (1, 600), "max_project_seconds": (1, 1800),
    }
    for key, (low, high) in limits.items():
        val = number(s, key, low, high, getattr(defaults, key))
        if key in ("sample_rate", "analysis_window_ms", "max_take_seconds", "max_project_seconds") and type(val) is not int:
            raise SeamError(f"{key}: expected integer")
        params[key] = val
    settings = Settings(**params)
    if settings.sample_rate not in (16000, 22050, 24000, 32000, 44100, 48000):
        raise SeamError("sample_rate: choose 16000, 22050, 24000, 32000, 44100 or 48000")
    entries = raw.get("takes")
    if not isinstance(entries, list) or not 1 <= len(entries) <= 500:
        raise SeamError("takes: expected 1–500 entries")
    takes, ids = [], set()
    for i, item in enumerate(entries):
        name = f"take[{i}]"
        require_dict(item, name, ("id", "speaker", "file", "start_ms", "end_ms",
                                  "pause_after_ms", "trim_silence", "keep_edge_ms",
                                  "normalize", "gain_db", "text", "cues"))
        ident = string(item, "id", 64)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", ident):
            raise SeamError(f"{name}: id must use ASCII letters, numbers, '.', '_' or '-'")
        if ident in ids:
            raise SeamError(f"{name}: duplicate id: {ident}")
        ids.add(ident)
        speaker = string(item, "speaker", 100, "Speaker")
        file = string(item, "file", 512)
        src = safe_path(root, file, name)
        begin = number(item, "start_ms", 0, settings.max_take_seconds*1000, 0)
        end = number(item, "end_ms", 0, settings.max_take_seconds*1000) if "end_ms" in item else None
        if end is not None and end <= begin:
            raise SeamError(f"{name}: end_ms must exceed start_ms")
        gap = number(item, "pause_after_ms", 0, 10000, 0 if i == len(entries)-1 else settings.gap_ms)
        trim = boolean(item, "trim_silence", False)
        keep = number(item, "keep_edge_ms", 0, 1000, 80)
        norm = boolean(item, "normalize", True)
        gain = number(item, "gain_db", -36, 24, 0)
        text = string(item, "text", 3000) if "text" in item else None
        cues_raw = item.get("cues", [])
        if not isinstance(cues_raw, list) or len(cues_raw) > 500:
            raise SeamError(f"{name}: cues must be a list of at most 500 entries")
        if text and cues_raw:
            raise SeamError(f"{name}: choose either text or explicit cues")
        cues, last = [], begin
        for n, cue in enumerate(cues_raw):
            require_dict(cue, f"{name}.cues[{n}]", ("start_ms", "end_ms", "text"))
            a = number(cue, "start_ms", 0, settings.max_take_seconds*1000)
            b = number(cue, "end_ms", 0, settings.max_take_seconds*1000)
            t = string(cue, "text", 3000)
            if a < last or b <= a or (end is not None and b > end):
                raise SeamError(f"{name}: cues must not overlap and must fit the explicit source cut")
            cues.append(Cue(a, b, t))
            last = b
        takes.append(Take(ident, speaker, file, src, begin, end, gap, trim, keep, norm, gain, text, tuple(cues)))
    return Project(title, settings, tuple(takes), root)
