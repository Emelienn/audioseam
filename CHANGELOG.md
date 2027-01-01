# Changelog

## 0.2.0

- Take audition: grouped alternatives, paired local audio previews, manual selection, stale draft/media hash checks and ordinary project export.
- Aligned reference/processed playback transport and seekable subtitle cues in the main review.
- FrameRelay handoff: verified 48 kHz master, one visual/take, frame-aligned contiguous PCM chunks, unchanged SRT, exact cut and padding receipt.
- Extended synthetic workflow demo; schemas, examples and regression/integration tests.

## 0.1.0

- Strict versioned dialogue manifest, local-source validation and cue protection.
- Sample-accurate cuts, inter-line pauses, edge-only trim, bounded active-RMS gain,
  peak ceiling and fades; aligned reference and output.
- Local FFmpeg/ffprobe media inspection and EBU R128 loudness measurements.
- Waveform-based review dashboard, subtitle export, JSON/CSV QC, verifiable file receipts.
- Synthetic demo, CLI scan and validate, test suite and CI.
