# Security and privacy

AudioSeam is a local CLI, not a hosted service. It has no telemetry, keys,
credentials, account setup, package downloads at runtime or network calls.

- It accepts only explicitly selected local inputs, and manifest-relative
  files must resolve inside the project directory (including symlinks).
- FFmpeg and ffprobe receive an argv list rather than shell expressions.
  Network protocols and playlist demuxers are excluded by allowlists.
- Source size, decoded duration, manifest size, cue count and assembled
  duration are bounded. Commands have timeouts.
- Existing output directories are rejected; output is staged on the
  destination filesystem and moved after processing succeeds.
- HTML and subtitle text are escaped. User-controlled CSV cells that resemble
  spreadsheet formulas are prefixed with an apostrophe.
- JSON/HTML artifacts contain source filenames, transcript, QC measurements
  and SHA-256. Treat them as private unless you intend to share these data.
- FFmpeg is native media-decoding software, not a sandbox. Keep it updated,
  do not process hostile untrusted media, and do not run the CLI as admin.
  The project directory must not be modified concurrently while processing.

Report reproducible issues without including private speech or source media.
The synthetic demo is sufficient for most timing and gain issues.

The audition report includes candidate transcripts, local sample previews and
selected-media SHA-256 values; keep the directory and downloaded selection private
when working with client material. Selection hashes detect stale inputs, not authenticity.
Handoff copies only explicitly listed visuals within the mapping's directory and
verifies the existing output receipt. The files are not posted or uploaded.
