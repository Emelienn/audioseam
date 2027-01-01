# AudioSeam

**Offline spoken-dialogue assembly, pause design and audio quality control.**

An audio-first finishing tool for episodic video, narration, animation and dialogue production. Feed it a collection of local audio takes and an explicit JSON edit list. AudioSeam cuts, joins and levels the takes on an integer-sample timeline, preserves deliberate pauses, exports an aligned reference track, and produces a portable review package. No API key, account, model download, or external server.

AudioSeam is **not** a speech generator, automatic transcription engine, lip-sync solver or general DAW. Timed text is supplied by the editor; no synthetic speech or music is bundled.

[Русское руководство](README.ru.md) · [Validation](VALIDATION.md) · [Security](SECURITY.md)

## Why it exists

Voiceover workflows often end up with dozens of takes in mixed formats and wildly different levels. Manual timelines are flexible but difficult to reproduce; a generic loudness command cannot tell you which take was clipped before normalization or whether the intended cue survived an edge trim. AudioSeam combines a machine-readable edit list, deterministic PCM output, explicit timing and an offline before/after review in one small tool.

## Features

- FFmpeg/ffprobe local decoding from ordinary audio and video containers; normalized to mono, signed 16-bit PCM.
- Sample-accurate source cuts and inter-take pauses at 16/22.05/24/32/44.1/48 kHz.
- Optional **edge-only** low-level trim, with configurable preserved margin and protection of supplied cue intervals. Internal low-level intervals are detected and retained.
- Active-window RMS gain matching, bounded automatic gain, per-take manual gain, sample-peak headroom and short seam fades.
- Pre/post waveform envelopes, sample peak / RMS / active RMS, saturation counts, low-level intervals and practical warning flags. Source clipping is flagged, never advertised as repaired.
- FFmpeg EBU R128 integrated loudness, true-peak and loudness-range measurements for the reference and output (measured only).
- SRT and WebVTT from supplied source-relative cue times or full-take text; no fabricated word timestamps.
- Paired WAVs of exactly equal duration; compare the aligned unprocessed edit with the level-matched master.
- Offline responsive HTML review: aligned A/B transport, keyboard-operable timeline slider, per-take waveform comparison, seek-to-take/cue buttons, and flags.
- Alternative-take audition: compare processed/reference previews for every candidate, choose one per slot with native radio controls, then validate the selected project against draft/source hashes.
- FrameRelay handoff: generate a local visual project with frame-rounded shot cuts and uninterrupted preprocessed PCM, plus original subtitles.
- JSON QC + CSV edit timeline; input/source hashes, output SHA-256, source stream metadata.
- Local-only paths within a project, strict validation, non-overwriting staged output. No Python dependencies beyond the standard library.

## Quick start

Requirements: Python 3.10+ and FFmpeg with ffprobe and the loudnorm filter on PATH.

```sh
python -m pip install .
audioseam doctor
audioseam demo demo-work --workflow
```

Open **demo-work/output/review.html** in a browser. The demo creates three synthetic tones with deliberately mismatched levels and clipping, then processes them locally. They are test signals, **not speech**. The optional `--workflow` also creates `alternatives/review.html`, a sample choice file, synthetic visual test images and `relay/project.json`. The basic demo still works without the option.

For a real job, place your media under a project folder; create a manifest there:

```json
{
  "version": 1,
  "title": "Episode 01",
  "settings": {
    "sample_rate": 48000,
    "target_rms_dbfs": -20,
    "peak_ceiling_dbfs": -1,
    "gap_ms": 180
  },
  "takes": [
    {
      "id": "line_01",
      "speaker": "NARRATOR",
      "file": "takes/line01.wav",
      "trim_silence": true,
      "keep_edge_ms": 80,
      "pause_after_ms": 320,
      "cues": [
        {"start_ms": 250, "end_ms": 1550, "text": "First line."}
      ]
    },
    {
      "id": "line_02",
      "speaker": "CHARACTER",
      "file": "takes/line02.m4a",
      "text": "Second line."
    }
  ]
}
```

The example requires your own files and actual timestamps. Save as `episode/project.json`:

```sh
audioseam validate episode/project.json
audioseam scan episode/takes/line01.wav
audioseam build episode/project.json episode/output
audioseam verify episode/output
```

A fresh output directory is required. The source takes are not rewritten.

| Artifact | Purpose |
|---|---|
| `master.wav` | Edited and level-matched mono 16-bit PCM |
| `reference.wav` | Same edits, durations and pauses, before gain and fade |
| `dialogue.srt`, `dialogue.vtt` | Subtitle files from explicitly supplied timing |
| `timeline.csv` | Sample-level output positions, milliseconds, gap lengths, gains and warning summaries |
| `qc.json` | Machine-readable inputs, digests, per-take QC, source/edited boundaries, cues and master measurements |
| `receipt.json` | SHA-256/size of each output; `verify` detects accidental changes (not a signature) |
| `review.html` | Offline browser report; keep beside WAVs and other outputs |

## Workflow 1: choose alternative takes

Create an audition draft next to the source files, using the same settings and take fields as a normal edit list. The [audition schema](audition.schema.json) and [example](examples/audition.json) show the structure. Each slot is a dialogue position; candidate IDs must be unique across the full draft.

```json
{
  "version": 1,
  "slots": [
    {"id": "greeting", "label": "Choose a greeting", "candidates": [
      {"id": "greeting-a", "file": "takes/a.wav", "text": "Good morning."},
      {"id": "greeting-b", "file": "takes/b.wav", "text": "Good morning."}
    ]},
    {"id": "reply", "candidates": [
      {"id": "reply-a", "file": "takes/c.wav", "text": "Hello."}
    ]}
  ]
}
```

```sh
audioseam audition episode/audition.json episode/alternatives
```

Open `episode/alternatives/review.html`. Compare each source cut without gain and with the planned gain/fade, inspect warnings, and manually select one candidate in every slot. No candidate is preselected or judged by a score. Download `selection.json`, then use its actual saved file location:

```sh
audioseam select episode/audition.json selection.json episode/selected.json
audioseam build episode/selected.json episode/output
```

The selection references the exact draft via SHA-256 and includes the chosen media digests, so edits or changed source files require a new audition. Output must be a fresh JSON file beside the draft so relative paths remain valid. Candidate previews exclude inter-take pauses; these are applied to the selected project in its new sequence. Comparison is a technical and listening aid, not speech assessment. The browser does not upload data; it downloads a local JSON file. The draft supports up to 250 slots, 20 candidates per slot, 500 total candidates and 30 minutes of candidate previews.

The optional workflow demo includes a deterministic **example** choice document, not a recommendation. Test selection without a browser:

```sh
audioseam select demo-work/audition.json demo-work/selection.example.json demo-work/selected.json
audioseam build demo-work/selected.json demo-work/selected-output
```

## Workflow 2: send audio to FrameRelay

For one visual per retained take, build your AudioSeam project at 48 kHz, then prepare a [visual mapping](visuals.schema.json) ([example](examples/visuals.json)). The `take_id` must match each selected project's take ID exactly once. Visual paths are relative to the mapping file, within its local directory.

```json
{
  "version": 1,
  "canvas": {"width": 1080, "height": 1920, "fps": 24},
  "subtitles": {"burn": true},
  "shots": [
    {"take_id": "line_01", "visual": "visuals/first.png", "motion": "push"},
    {"take_id": "line_02", "visual": "visuals/second.mp4", "fit": "pad"}
  ]
}
```

```sh
audioseam handoff episode/output episode/visuals.json episode/relay
cd episode/relay
framerelay plan project.json
framerelay build project.json --out rendered
```

FrameRelay is installed separately from [its repository](https://github.com/Emelienn/framerelay); AudioSeam itself neither installs it nor renders video. Export produces a self-contained `project.json`, copied `media/` (repeated paths copied once), frame-length `voice/shot-NNNN.wav`, source `dialogue.srt`, and `handoff.json` with exact cut offsets, frame counts and padding. It verifies the original AudioSeam receipt and contiguous QC timeline before exporting. Normalization and original visual-source audio are disabled in the FrameRelay manifest to avoid deliberately re-leveling or mixing the preprocessed dialogue.

**Timing contract:** the intermediate cut positions are rounded to the closest frame using cumulative sample positions, not individual clip lengths. At 48 kHz, every supported frame rate (24/25/30/50/60) divides the sample rate exactly. The original PCM is split at these boundaries and only the end is zero-padded by less than one frame. Thus concatenating the exported mono WAVs recovers the master byte-for-byte, plus final zeros. A visual transition can move up to half a frame relative to the corresponding take start; subtitle timestamps remain untouched. FrameRelay's downstream mono/stereo conversion/AAC encode can change levels or bytes, which is not the PCM handoff guarantee. Two cuts collapsing to one frame are rejected; adjust the take timing or FPS. FrameRelay still owns visual rendering, subtitle presentation and final A/V QC. For independently edited visual shots, use the normal exported master and SRT directly in your video workflow instead.

## Manifest reference

Use [manifest.schema.json](manifest.schema.json) for editor hints. Runtime additionally checks timestamps, files and project containment. Unknown keys and duplicate take IDs are rejected.

**Each take:**

| Field | Default / units |
|---|---|
| `id`, `file` | Required; unique ASCII ID, path relative to manifest |
| `speaker` | `Speaker` |
| `start_ms`, `end_ms` | 0 and decoded end; source-relative, before trimming |
| `pause_after_ms` | `settings.gap_ms`, final take defaults to zero |
| `trim_silence` | false; opt-in edge trim only |
| `keep_edge_ms` | 80 ms margin around detected active windows |
| `normalize` | true; set false to skip automatic RMS gain (peak ceiling still applies) |
| `gain_db` | 0; manual gain added after automatic gain |
| `text` | Optional single cue spanning whole retained take |
| `cues` | Optional list of nonoverlapping source-relative `start_ms`, `end_ms`, `text` entries; mutually exclusive with `text` |

**Settings:**

| Field | Default |
|---|---:|
| `sample_rate` | 48000 |
| `gap_ms` | 160 |
| `fade_ms` | 5 |
| `target_rms_dbfs` | -20 |
| `peak_ceiling_dbfs` | -1 |
| `max_auto_gain_db` | 12 |
| `silence_threshold_dbfs` | -50 |
| `analysis_window_ms` | 20 |
| `min_silence_ms` | 150 |
| `max_take_seconds` | 300 |
| `max_project_seconds` | 1800 |

Explicit source cuts always take precedence. Edge trim never removes an explicit cue. If a cue does not fit the cut or actual decoded stream, rendering fails rather than silently moving it. Milliseconds are converted to integer sample positions using nearest-sample half-up rounding; subtitle output uses nearest millisecond. Empty or collapsed cues are rejected.

## Interpreting levels

A low-level interval means the RMS of a fixed window falls below the threshold; it is **not a speech detector**. An all-silent take is retained and flagged. Active-window RMS matches audible sections better than whole-file RMS including long silence, but it is not perceptual loudness normalization. FFmpeg loudnorm reports integrated LUFS and true peak without changing the saved master. `null` means unmeasurable (for example silence). The sample ceiling controls PCM sample amplitude; true peaks between samples may exceed it.

The tool counts near-limit signed 16-bit PCM samples after decoding to mono. It cannot detect all clipping in compressed or downmixed media, recover waveform detail that was destroyed, or judge speech intelligibility. Always listen to dialogue and check fades at quiet consonants before publication. Gain may be capped when reaching bounds or headroom.

## Practical limits

- Up to 500 takes/cues per take, a 1 GiB source file, 600 seconds maximum per decoded take and 30 minutes total project duration. Split long projects.
- No overlap/crossfades between speakers, automatic selection of alternate takes, time stretching, noise removal or stereo spatial mix. The paired output is intentionally mono dialogue; mix music and effects separately in an appropriate rights-cleared workflow.
- Supported suffixes: WAV, MP3, FLAC, M4A, AAC, OGG/OPUS, MP4/MOV, AIFF, WEBM/MKV. Actual availability depends on your FFmpeg build.
- Determinism is verified on the same environment/FFmpeg version; decoder/resampler output can differ across versions/platforms.
- You own the responsibility for sourcing audio lawfully. The distribution contains source, documentation and synthetic test generation only.

## Development

```sh
python -m pip install --no-deps -e .
python -m unittest discover -s tests -v
audioseam demo fresh-demo
```

FFmpeg-dependent integration tests are skipped if FFmpeg is unavailable; pure Python validation/DSP tests still run. The CI definition exercises Linux and Windows; local validation results are documented separately. No telemetry.

MIT licensed source. FFmpeg is installed separately and has its own licensing conditions.
