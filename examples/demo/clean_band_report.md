# mastercheck report: clean_band.wav

60.0 s · 48000 Hz · 2 ch · WAV PCM_24
Content: **music** (you set it) · Target: **streaming** (-14.0 LUFS, -1.0 dBTP — Spotify / YouTube / Tidal)

## Issues
- 🟠 **stereo** — Wide or out-of-phase low end (below 120 Hz).
- 🟡 **tone** — Boomy / heavy low end (+5.0 dB vs reference).
- 🟡 **tone** — Muddy / thick low-mids (+3.6 dB vs reference).
- 🟡 **tone** — Dull / lacking presence (-6.7 dB vs reference).
- 🟡 **tone** — Brittle top end (+6.1 dB vs reference).
- 🟡 **level** — Loudness -17.1 LUFS vs target -14.0 LUFS (+3.1 dB).

## Suggested processing chain
1. **Corrective / tonal EQ** (medium confidence) — Moves the long-term spectrum about 75% of the way to a music reference curve. Treat as a starting point and trust your ears.
   - highshelf: 12700 Hz, -6 dB, Q 0.71
   - peak: 4490 Hz, +4 dB, Q 1.04
   - peak: 157 Hz, +4 dB, Q 1.4
   - peak: 78.7 Hz, -5.5 dB, Q 0.92
   - peak: 445 Hz, -4.5 dB, Q 0.92
   - lowshelf: 31.2 Hz, +3 dB, Q 0.71
2. **Mono bass** (medium confidence) — Out-of-phase bass weakens on mono speakers and clubs.
   - mono below hz: 120
3. **Loudness + true-peak limiter** (high confidence) — Reach -14.0 LUFS for Spotify / YouTube / Tidal. Re-measure after the earlier steps, since they change loudness.
   - input gain db: 3.1, ceiling dbtp: -1.0, expected gain reduction db: 1.1, lookahead ms: 5, release ms: 100

## Measurements
| Metric | Value |
|---|---|
| Integrated loudness | -17.1 LUFS |
| Loudness range (LRA) | 0.5 LU |
| Short-term max | -16.7 LUFS |
| True peak | -3.0 dBTP |
| Sample peak | -3.0 dBFS |
| Crest factor | 15.0 dB |
| Peak-to-loudness (PLR) | 14.1 dB |
| Noise floor | not measurable (no quiet gaps) |
| Tonal balance error | 5.2 dB RMS vs music reference |
| Stereo correlation | -0.303 (worst moments -0.381) |
| Low-end correlation (<120 Hz) | -0.438 |
| L/R balance | +0.5 dB |
| Side/mid | 2.7 dB |

_Suggestions are starting points from measurements. Always A/B by ear, at matched loudness._
