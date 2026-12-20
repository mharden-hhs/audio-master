# mastercheck render: live_show.wav

Output: `live_show.mastered.wav` · Target: streaming (-14.0 LUFS, -1.0 dBTP)

## Steps
1. De-hum: **applied** — 0.14 s
2. Feedback notches: **applied** — 0.11 s
3. De-clip: **applied** — 0.08 s
4. Noise reduction: **applied** — 0.62 s
5. Corrective / tonal EQ: **applied** — 0.09 s
   - Feedback re-check 1: notched 2512 Hz, 800 Hz: **applied** — 0.23 s
6. Loudness + true-peak limiter: **applied** — gain +0.6 dB, 1 pass(es), result -14.01 LUFS

## Before / after
| | Before | After |
|---|---|---|
| Integrated loudness | -9.4 LUFS | -14.0 LUFS |
| True peak | 1.5 dBTP | -1.1 dBTP |
| Loudness range | 4.8 LU | 1.2 LU |
| Feedback (Hz) | 2512 | none |
| Mains hum | yes | no |
| Clipped peaks | 1032 | 0 |
| Noise floor | -33.0 dBFS | – |
| Tonal balance error | 5.0 dB | 3.5 dB |
| Issues (high/med/low) | 3/2/5 | 0/0/2 |

## A/B
Open `live_show.mastered.ab.html` to switch between the original and the processed version at the same loudness (-14.0 LUFS).

_Listen before you trust the numbers: processing can remove problems the analyzer measures while adding ones it doesn't (pumping, artifacts, dullness)._
