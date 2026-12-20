# mastercheck report: clean_band.wav

60.0 s · 48000 Hz · 2 ch · WAV PCM_24
Content: **music** (you set it) · Target: **streaming** (-14.0 LUFS, -1.0 dBTP — Spotify / YouTube / Tidal)
EQ reference: **music**

## Issues
- 🟡 **tone** — Muddy / thick low-mids (+4.6 dB vs reference).
- 🟡 **tone** — Dull / lacking presence (-7.2 dB vs reference).
- 🟡 **tone** — Brittle top end (+5.5 dB vs reference).
- 🟡 **level** — Loudness -17.1 LUFS vs target -14.0 LUFS (+3.1 dB).

## Suggested processing chain
1. **Corrective / tonal EQ** (medium confidence) — Moves the long-term spectrum about 75% of the way to the music reference. Treat as a starting point and trust your ears.
   - highshelf: 12700 Hz, -6 dB, Q 0.71
   - peak: 4490 Hz, +4 dB, Q 1.04
   - peak: 397 Hz, -4 dB, Q 0.82
   - peak: 49.6 Hz, -3 dB, Q 1.04
   - peak: 2520 Hz, +2.5 dB, Q 0.74
   - peak: 157 Hz, +2.5 dB, Q 1.4
2. **Loudness + true-peak limiter** (high confidence) — Reach -14.0 LUFS for Spotify / YouTube / Tidal. Re-measure after the earlier steps, since they change loudness.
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
| Tonal balance error | 4.8 dB RMS vs music reference |
| Stereo correlation | 0.849 (worst moments 0.636) |
| Low-end correlation (<120 Hz) | 0.995 |
| L/R balance | +0.5 dB |
| Side/mid | -10.8 dB |

_Suggestions are starting points from measurements. Always A/B by ear, at matched loudness._
