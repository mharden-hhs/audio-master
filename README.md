# audio-master (`mastercheck`)

Analyze an exported recording and get a concrete, ordered list of processing
suggestions: feedback notches, hum removal, clipping repair, noise reduction, an
EQ curve, dynamics, stereo fixes and a loudness target.

This is **Phase 1**: analysis and suggestions only. Nothing is applied to your audio.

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
- The detectors are tested on synthetic signals with known problems (`pytest`, 40 tests). Feedback detection is tested to catch howls, including several frequencies at once and howls under a band, while ignoring steady notes, vibrato and chord progressions. **They have not yet been tuned on real recordings.** Expect to adjust thresholds once you run your own material through them.
- Things that can still fool the feedback detector: very pure sustained tones (sine synths, some organs, test tones) look like feedback, and feedback buried under heavy clipping can be missed.
- The reference EQ curves in `mastercheck/targets.py` are approximate averages, a starting point and not a rule.
- Clipping in MP3/AAC files is hard to detect, because the codec smooths the flat tops.
- Memory: the decoded audio is held in RAM. A 10-minute stereo 48 kHz file takes about 14 s and peaks at about 0.75 GB; an hour needs a few GB.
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
  cli.py            command line
tests/              synthetic signals + tests
examples/           demo generator and sample reports
```

## Next (Phase 2+)

Render the suggested chain (e.g. with Spotify's `pedalboard`) with a
loudness-matched A/B preview; a web UI over the JSON; real-recording calibration
of the thresholds; reference-track matching; preset export for DAWs and plugins.
