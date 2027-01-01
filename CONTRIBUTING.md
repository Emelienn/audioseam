# Contributing

1. Install Python 3.10+, FFmpeg and ffprobe.
2. Install locally with `python -m pip install --no-deps -e .`.
3. Run `python -m unittest discover -s tests -v`.
4. Add edge-case tests with synthetic tones/PCM; do not attach client audio.
5. For DSP changes, document units, rounding and comparisons before/after.
   Report actual output durations, counts and measurements, not estimated
   listening quality. Distinguish sample peaks from true peaks and RMS
   from LUFS. Do not remove intentional pauses without explicit opt-in.
6. Keep the offline, standard-library-first design. Explain dependencies
   and test Linux and Windows when possible.

By contributing original code, you agree it is distributed under MIT.
