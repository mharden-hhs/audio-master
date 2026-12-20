# mastercheck report: live_show.wav

60.0 s · 48000 Hz · 2 ch · WAV PCM_16
Content: **live** (you set it) · Target: **streaming** (-14.0 LUFS, -1.0 dBTP — Spotify / YouTube / Tidal)

## Issues
- 🔴 **noise** — Mains hum at 60 Hz with 11 harmonics (up to 51.9 dB).
- 🔴 **feedback** — Feedback / ringing at 2512 Hz, 800 Hz.
- 🔴 **damage** — Clipping: 2322 flat-topped peaks (2322.0/min).
- 🟠 **stereo** — Wide or out-of-phase low end (below 120 Hz).
- 🟠 **level** — True peak 1.5 dBTP is over the -1.0 dBTP ceiling; lossy encoding may distort.
- 🟠 **level** — Loudness -9.4 LUFS vs target -14.0 LUFS (-4.6 dB).
- 🟡 **noise** — Background noise (low-frequency (HVAC, traffic, rumble)) at -38.7 dBFS, 27.6 dB below the signal.
- 🟡 **tone** — Muddy / thick low-mids (+4.6 dB vs reference).
- 🟡 **tone** — Dull / lacking presence (-4.9 dB vs reference).
- 🟡 **tone** — Brittle top end (+7.5 dB vs reference).

## Suggested processing chain
1. **De-hum** (high confidence) — Steady tonal peaks at multiples of the mains frequency. Use a de-hum plugin, or a comb of narrow notches.
   - fundamental hz: 60.0, harmonics: 11, q: 30
2. **Feedback notches** (high confidence) — Narrow, pitch-stable peaks without harmonics. Check the listed times by ear before cutting.
   - dynamic_notch: 2511.9 Hz, -15 dB, Q 24 — at 12.1–15.0s, 40.0–41.5s
   - dynamic_notch: 800 Hz, -15 dB, Q 24 — at 25.3–29.0s
3. **De-clip** (high confidence) — Rebuilds flattened peaks. Severe clipping cannot be fully repaired; re-record or re-export from the session if possible.
   - severity: severe
4. **Noise reduction** (low confidence) — Use a spectral denoiser; go lighter if you hear watery artifacts.
   - reduction db: 6, strength: light, learn from: quietest passages
5. **Corrective / tonal EQ** (medium confidence) — Moves the long-term spectrum about 75% of the way to a live reference curve. Treat as a starting point and trust your ears.
   - highshelf: 12700 Hz, -6 dB, Q 0.71
   - peak: 4490 Hz, +4 dB, Q 1.2
   - lowshelf: 49.6 Hz, -5.5 dB, Q 0.71
   - peak: 70.2 Hz, +4 dB, Q 1.4
   - peak: 397 Hz, -4.5 dB, Q 1.2
   - peak: 707 Hz, +3.5 dB, Q 1.4
6. **Mono bass** (medium confidence) — Out-of-phase bass weakens on mono speakers and clubs.
   - mono below hz: 120
7. **Loudness + true-peak limiter** (high confidence) — Reach -14.0 LUFS for Spotify / YouTube / Tidal. Re-measure after the earlier steps, since they change loudness.
   - input gain db: -4.6, ceiling dbtp: -1.0, expected gain reduction db: 0.0, lookahead ms: 5, release ms: 100

## Measurements
| Metric | Value |
|---|---|
| Integrated loudness | -9.4 LUFS |
| Loudness range (LRA) | 4.8 LU |
| Short-term max | -4.3 LUFS |
| True peak | 1.5 dBTP |
| Sample peak | 0.0 dBFS |
| Crest factor | 11.1 dB |
| Peak-to-loudness (PLR) | 10.9 dB |
| Noise floor (est.) | -38.7 dBFS, SNR 27.6 dB, low-frequency (HVAC, traffic, rumble) |
| Tonal balance error | 4.8 dB RMS vs live reference |
| Stereo correlation | -0.259 (worst moments -0.456) |
| Low-end correlation (<120 Hz) | -0.426 |
| L/R balance | +0.5 dB |
| Side/mid | 2.3 dB |

## Feedback candidates
| Freq | Note | Confidence | Prominence | Drift | Total time | Fix |
|---|---|---|---|---|---|---|
| 2511.9 Hz | D#7+16c | high | 43.8 dB | 0.2 c | 4.36 s | dynamic notch -15 dB Q24 |
| 800 Hz | G5+35c | medium | 39.2 dB | 0.4 c | 3.67 s | dynamic notch -15 dB Q24 |

_Suggestions are starting points from measurements. Always A/B by ear, at matched loudness._
