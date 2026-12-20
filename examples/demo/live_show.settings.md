# Mastering settings: live_show.wav

Target: **-14.0 LUFS** integrated, true peak at most **-1.0 dBTP** (Spotify / YouTube / Tidal).

Set these up in this order on the master bus (or in your editor), then check by ear at matched loudness.

## 1. De-hum
De-hum at 60 Hz with 11 harmonics (a de-hum plugin), or narrow notches (Q 30) at 60, 120, 180, 240, 300, 360, 420, 480, 540, 600, 660 Hz.

_Why: Steady tonal peaks at multiples of the mains frequency. Use a de-hum plugin, or a comb of narrow notches._

## 2. Feedback notches
| Type | Freq | Gain | Q | Bandwidth | When |
|---|---|---|---|---|---|
| dynamic notch | 2511.9 Hz | -36.0 dB | 24.00 | 0.06 oct | 12.0-14.9 s, 40.1-41.5 s |

Dynamic notches: use a dynamic EQ band that only cuts when that frequency rings (threshold just above the normal level), or automate a static notch over the listed times.

_Why: Narrow, pitch-stable peaks without harmonics. Check the listed times by ear before cutting._

## 3. De-clip
De-clip (severe clipping): a de-clipper plugin, threshold just under the clipped level. Spectral repair for the worst spots.

_Why: Rebuilds flattened peaks. Severe clipping cannot be fully repaired; re-record or re-export from the session if possible._

## 4. Noise reduction
Spectral noise reduction, about 6 dB (light). Learn the noise from the quietest passages. Back off if it sounds watery.

_Why: Use a spectral denoiser; go lighter if you hear watery artifacts._

## 5. Corrective / tonal EQ
| Type | Freq | Gain | Q | Bandwidth | When |
|---|---|---|---|---|---|
| highshelf | 12700 Hz | -6.0 dB | 0.71 | 1.89 oct | always |
| peak | 4490 Hz | +4.0 dB | 1.04 | 1.34 oct | always |
| lowshelf | 88.4 Hz | -5.0 dB | 0.71 | 1.89 oct | always |
| peak | 397 Hz | -4.5 dB | 1.20 | 1.17 oct | always |
| peak | 1000 Hz | -2.5 dB | 4.00 | 0.36 oct | always |
| peak | 2520 Hz | +2.0 dB | 0.74 | 1.83 oct | always |

_Why: Moves the long-term spectrum about 75% of the way to the live reference. Treat as a starting point and trust your ears._

## 6. Feedback re-check 1: notched 2512 Hz, 800 Hz
| Type | Freq | Gain | Q | Bandwidth | When |
|---|---|---|---|---|---|
| dynamic notch | 2511.9 Hz | -26.5 dB | 24.00 | 0.06 oct | 12.4-14.9 s |
| dynamic notch | 800 Hz | -27.3 dB | 24.00 | 0.06 oct | 25.4-29.0 s |

Dynamic notches: use a dynamic EQ band that only cuts when that frequency rings (threshold just above the normal level), or automate a static notch over the listed times.

_Why: Added when the render re-checked the result for feedback._

## 7. Loudness + true-peak limiter
True-peak limiter: ceiling -1.0 dBTP, lookahead 5 ms, release 100 ms. Raise the input gain until the integrated loudness reads the target on a loudness meter (about -4.6 dB from the unprocessed file).

_Why: Reach -14.0 LUFS for Spotify / YouTube / Tidal. Re-measure after the earlier steps, since they change loudness._

Q and bandwidth: plugins that ask for bandwidth in octaves use the Bandwidth column. Shelf Q 0.71 is a standard (Butterworth) shelf.
