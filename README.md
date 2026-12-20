# audio-master (`mastercheck`)

Analyze an exported recording and get a concrete, ordered list of processing
suggestions: feedback notches, hum removal, clipping repair, noise reduction, an
EQ curve, dynamics, stereo fixes and a loudness target.

- **Phase 1 — analyze:** `mastercheck FILE` measures the recording and suggests the chain.
- **Phase 2 — render:** `mastercheck render FILE` applies that chain, hits the loudness target,
  re-analyzes the result and writes a loudness-matched A/B preview.
- **Phase 3 — web UI:** `mastercheck ui` opens a local page to upload a file, review the findings
  and charts, edit the chain, render, and compare A/B in the browser.
- **Phase 4 — match and export:** genre EQ curves, matching a reference track, and presets for
  Equalizer APO, Audacity and any DAW (`mastercheck export`).

## Install

```bash
pip install -e .            # needs Python 3.10+, numpy, scipy, soundfile
```

`ffmpeg`, if installed, is used for formats libsndfile can't read (m4a/AAC, etc.).

## Use

```bash
mastercheck show.wav --content live
mastercheck episode.flac --content speech --json report.json --md report.md
mastercheck *.wav --json reports/ --quiet       # batch: one report per file
```

| Option | Meaning |
|---|---|
| `--content auto\|music\|speech\|live` | Sets the reference EQ curve, high-pass and dynamics rules. `auto` guesses speech vs music (it never guesses `live`), and the guess is shown in the report. Setting it yourself gives better advice. |
| `--target` | `streaming` (−14 LUFS), `apple` (−16), `podcast` (−16), `podcast-mono` (−19), `broadcast-eu` (−23), `broadcast-us` (−24), `loud` (−9). Default: streaming for music and live, podcast for speech. |
| `--json PATH` | Full machine-readable report, including the 1/6-octave spectrum, the EQ curve and the short-term loudness timeline (for building a UI later). |
| `--md PATH` | The human-readable report that is also printed to the terminal. |

See `examples/demo/` for sample reports, and `python examples/make_demo.py` to rebuild them.

## Genre curves, reference tracks and presets (Phase 4)

```bash
mastercheck mix.wav --curve rock                     # EQ toward a genre curve
mastercheck mix.wav --reference "favourite song.flac"  # match a finished track
mastercheck render mix.wav --reference song.flac       # ...and render to it
mastercheck export mix.wav --curve hiphop              # presets from a fresh analysis
mastercheck export mix.mastered.render.json            # presets for exactly what was rendered
```

**`--curve NAME`** picks the reference EQ curve: `music`, `speech`, `live`, or a genre: `pop`,
`rock`, `hiphop`, `edm`, `acoustic`, `jazz`, `classical`. The genre curves are approximate
starting points based on typical spectra of commercial releases. They aren't fitted to a measured
collection of tracks, so use your ears.

**`--reference TRACK`** measures a finished track:
- Its smoothed 1/6-octave tonal balance becomes the EQ target. EQ matching stops where the
  reference runs out of content, so an MP3's 16 kHz low-pass doesn't turn into treble cuts.
- Its integrated loudness becomes the level target, unless you give `--target`.
- The report adds a "Compared with the reference" table (loudness, true peak, peak-to-loudness,
  loudness range, width, tonal difference) and notes. For example, the notes say when your mix is
  more dynamic than the reference and how to close the gap, or when the reference is so loud that
  streaming services will turn it down anyway.

`--curve` and `--reference` work with `mastercheck`, `render` and `export`, but not together.

**`mastercheck export INPUT`** takes an audio file (analyzed first), a saved `--json` report, or a
`.render.json`. A render result also includes the notches its feedback re-check added. It writes
`<name>.preset.*`:

| Format | File | What it holds |
|---|---|---|
| `apo` | `.apo.txt` | Equalizer APO config: high/low-pass (Butterworth sections), hum notches, EQ bands and a preamp that prevents clipping. Dynamic feedback notches are written `OFF` with their times, because APO is static. |
| `audacity` | `.audacity.xml` | An Audacity Filter Curve EQ curve (Import in *Manage Curves*). It holds the broad EQ only; the narrow notches are listed in the file for the Notch Filter effect. |
| `csv` | `.eq.csv` | One row per filter: type, frequency, gain, Q, bandwidth in octaves, slope, active times. |
| `sheet` | `.settings.md` | Every step in order, with the values to dial into whatever plugins you use (EQ table, compressor, de-esser, limiter, target). |
| `json` | `.preset.json` | Filters, steps and target, for scripts. |

Use `--format apo,sheet` to pick formats, `--skip` to leave steps out, and `-o BASE` to choose
where files go. Plugin-native presets (FabFilter, Waves, iZotope, ...) are closed binary formats,
so the sheet and CSV carry the same numbers instead.

In the web UI, choose an EQ reference or add a reference track on the start page, or later with
*Upload reference track…*. *Export presets* writes these files for the chain as you've edited it.

## Web UI (Phase 3)

```bash
mastercheck ui                     # opens http://localhost:8765/
mastercheck ui --port 0 --no-browser --workspace ~/mastering-sessions
```

Drop a recording on the page (choose the material and delivery target first, or re-analyze
later). You get:

- **Summary tiles:** loudness vs the target, true peak vs the ceiling, loudness range and issue counts.
- **Waveform** with each feedback occurrence marked. Click it to seek.
- **Findings** by severity, each with an icon and a label.
- **Charts:** tonal balance (measured, reference curve, and the predicted result of the enabled
  chain), the combined EQ curve, and short-term loudness against the target. Each chart has a
  hover readout and a table view, and works in light and dark mode.
- **Chain editor:** turn steps on or off, change their settings, and edit, add or remove EQ and
  notch bands. The spectrum and EQ charts update as you type.
- **Render** to any target at 16-, 24- or 32-bit float. Then you get a before/after table, what
  still needs checking, downloads, and an A/B switch in the player. Both versions play at the
  same loudness, and switching keeps your place (keys: Space, A, B, ←/→).

Everything stays on your computer. Uploads and results go in one folder per file under the
workspace (default `~/.mastercheck/sessions`), so you can reopen recent files or delete them from
the start page. The server uses only the Python standard library. It listens on 127.0.0.1 and has
no login, so only pass `--host` for a network you trust.

## Render (Phase 2)

```bash
mastercheck render show.wav --content live
mastercheck render show.wav --skip denoise,4 --bit-depth 16 -o show_cd.wav
mastercheck show.wav --json r.json      # save the suggestions, edit any step's params...
mastercheck render show.wav --chain r.json   # ...then render exactly that chain
```

| Option | Meaning |
|---|---|
| `-o, --output` | Output file. Default `<name>.mastered.wav` next to the input; the input is never overwritten. |
| `--skip STEPS` | Leave steps out, by number, name or processor (`--skip 3,denoise`). |
| `--chain REPORT.json` | Use the chain (and target) from a saved, possibly hand-edited, analysis report. |
| `--bit-depth 16\|24\|32f` | 16-bit gets TPDF dither. Default 24. |
| `--no-preview`, `--no-verify` | Skip the A/B files / the re-analysis. |

It writes, next to the output:

- `*.A-original.wav` and `*.B-processed.wav`: both at the **same integrated loudness**, so you
  judge the processing and not the volume. `*.ab.html` plays them with instant, in-sync switching
  (A/B keys or Tab).
- `*.render.md` / `*.render.json`: what each step did and a before/after table (loudness,
  true peak, feedback, hum, clipping, noise floor, tonal balance, open issues).

How each step is done (all in numpy/scipy, nothing to install):

| Step | Implementation |
|---|---|
| Trim / fade | Cut and raised-cosine fades; later time-based steps are shifted to match. |
| Polarity, balance | Channel inversion; equal-and-opposite channel gains. |
| DC, high-pass | Butterworth high-pass (5 Hz for DC; suggested frequency and slope otherwise). |
| De-hum | Cascade of narrow notches (Q 30) at the mains frequency and its harmonics. |
| Feedback notches | Narrow, deep peaking cuts. Static ones run all the time; dynamic ones fade in 0.3 s before each detected occurrence and out 0.5 s after. **Then the feedback detector runs again on the processed audio** and notches anything left, up to three passes: it catches howls the first analysis underestimated and ones that clipping hid until de-clip removed it. |
| De-clip | Each flat run is rebuilt with a cubic Hermite curve that matches the waveform's slope into and out of the clip, damped and capped at +6 dB. On dense material where the true peak can't be known, it does roughly nothing rather than inventing peaks. |
| Noise reduction | Spectral subtraction against a profile learned from the quietest 10% of frames, with a gain floor (the suggested reduction) and time/frequency smoothing. |
| EQ | The suggested biquads (RBJ cookbook). |
| De-esser | Zero-phase split above ~0.7× the sibilance frequency; the high band is turned down when its share of the energy jumps above typical. |
| Compressor | Stereo-linked RMS detector, soft knee, attack/release. With a target amount of gain reduction, the threshold is set so the loud passages get that much. |
| Leveler | Slow gain riding toward the median short-term loudness; gain is held through pauses so noise isn't pumped up. |
| Mono bass | Removes the side signal below the corner with a zero-phase low-pass. |
| Limiter | Lookahead true-peak limiter on 4×-oversampled block peaks. Its input gain is re-derived from the processed audio and refined until the result is within 0.2 LU of the target. |

## What it checks

| Area | How | Suggests |
|---|---|---|
| **Feedback** | Tracks narrow spectral peaks over time (85 ms windows at 24 kHz). Scores each one on height above the surrounding spectrum, pitch stability (feedback drifts < 3 cents, sung notes don't), absence of harmonic partners (a note has them; a howl is a lone sine) and rapid onset growth. | Notch frequency, Q and depth, with the times it occurs. Static notch if it keeps coming back, otherwise a dynamic notch or spot repair. |
| **Hum** | 50/60 Hz harmonic families in a ~0.7 Hz-resolution spectrum, of both the whole file and its quietest 5% (pauses, gaps between songs). Must beat non-mains "control" families, so quantized beats aren't mistaken for hum. | De-hum fundamental and harmonic count. |
| **Clipping** | Runs of 3+ samples flat at the peak value, including files that were clipped and then turned down. | De-clip, by severity. |
| **Noise floor** | Quietest frames, only when there are real gaps (≥ 0.5 s) to measure; classed as hiss, broadband or low-frequency. | Noise-reduction amount. |
| **Rumble / DC / silence** | Sub-20 Hz and 20–40 Hz energy compared with reference material; mean offset; long silent head/tail. | High-pass filter, DC removal, trim and fade. |
| **Tonal balance** | Long-term spectrum in 1/6-octave bands vs a reference curve for the content type, smoothed to ~5/6 octave. Notched tones (feedback, hum) are removed first so the EQ doesn't double-cut them. Band-limited sources aren't boosted where there's no content. | Up to 6 parametric bands (cuts ≤ −6 dB, boosts ≤ +4 dB and at least an octave wide), plus plain-language zones (muddy, harsh, dull...). |
| **Sibilance** | Bursts of 5–9 kHz energy relative to the voice band (speech). | De-esser frequency. |
| **Loudness** | ITU-R BS.1770-4 / EBU R128: integrated, LRA, short-term and momentary max, 4× oversampled true peak, crest factor, PLR. | Compressor / leveler settings, limiter input gain and ceiling for the target. |
| **Stereo** | Correlation (overall, worst moments, below 120 Hz), L/R balance, side/mid ratio, dual-mono and polarity checks. | Polarity flip, re-balance, mono bass. |

The chain is always in this order: trim → polarity → DC → high-pass → de-hum →
feedback notches → de-clip → denoise → EQ → de-esser → compression → stereo →
limiter.

## Accuracy and limits

- Integrated loudness matches `pyloudnorm` to within 0.1 LU, and the BS.1770 sine reference is exact at 44.1, 48 and 96 kHz.
- The detectors and processors are tested on synthetic signals with known problems (`pytest`, 62 tests). Feedback detection is tested to catch howls, including several frequencies at once and howls under a band, while ignoring steady notes, vibrato and chord progressions. **They have not yet been tuned on real recordings.** Expect to adjust thresholds once you run your own material through them.
- Things that can still fool the feedback detector: very pure sustained tones (sine synths, some organs, test tones) look like feedback, and feedback buried under heavy clipping can be missed.
- The reference EQ curves in `mastercheck/targets.py` are approximate averages, a starting point and not a rule.
- Clipping in MP3/AAC files is hard to detect, because the codec smooths the flat tops.
- De-clip is good on tonal material and moderate clipping and deliberately conservative on dense material. Noise reduction is basic spectral subtraction: fine for steady hiss and hum-free room tone, while dedicated tools (iZotope RX, etc.) do better on changing noise.
- Speed and memory: the decoded audio is held in RAM. For a 10-minute stereo 48 kHz file, analysis takes about 14 s (0.75 GB peak) and a full render with verification and A/B about 70 s (1.6 GB peak). An hour of stereo needs roughly 8–10 GB to render; chunked streaming is on the list.
- Surround files are measured with every channel at weight 1.0 (no LFE handling).

## Layout

```
mastercheck/
  audio.py          load (libsndfile, ffmpeg fallback), mono downmix
  dsp.py            STFT/Welch in chunks, band powers, biquads
  targets.py        loudness targets, reference curves
  analyzers/        loudness, feedback, noise, eq, stereo, content
  chain.py          measurements -> issues + ordered processing chain
  report.py         Markdown / JSON output
  processors.py     one function per chain step (Phase 2)
  render.py         run the chain, loudness loop, feedback re-check, verify, A/B levels
  preview.py        the A/B player page
  reference.py      reference-track profile, loudness target, comparison (Phase 4)
  presets.py        Equalizer APO / Audacity / CSV / settings sheet / JSON export (Phase 4)
  cli.py            command line
  web/server.py     local HTTP server: sessions, background jobs, file serving (Phase 3)
  web/static/       the page: index.html, app.js, style.css (no build step)
tests/              synthetic signals + tests (tests/ui: browser smoke test, needs Node + Playwright)
examples/           demo generator and sample reports
```

## Next

Calibrating the thresholds and genre curves on real recordings; chunked streaming for long files;
matching several reference tracks at once; per-section (verse/chorus) analysis.
