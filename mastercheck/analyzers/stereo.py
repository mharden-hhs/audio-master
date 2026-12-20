"""Stereo image: correlation, balance, width, low-end mono compatibility."""
from __future__ import annotations

import numpy as np
from scipy import signal

from .. import dsp


def analyze(audio) -> dict:
    if audio.n_channels < 2:
        return {"channels": 1}
    fs = audio.fs
    left_all, right_all = audio.data[:, 0], audio.data[:, 1]
    if np.max(np.abs(left_all - right_all)) < 1e-6:
        return {"channels": audio.n_channels, "dual_mono": True, "correlation": 1.0}

    sos = signal.butter(4, 120, btype="low", fs=fs, output="sos")
    zl = np.zeros((sos.shape[0], 2))
    zr = np.zeros((sos.shape[0], 2))
    block = int(round(0.4 * fs))
    chunk = block * 25
    sums = np.zeros(5)       # LL RR LR  SS(side) MM(mid)
    low = np.zeros(4)        # LL RR LR SS for <120 Hz
    block_corr = []
    for s in range(0, len(left_all), chunk):
        left = left_all[s:s + chunk].astype(np.float64)
        right = right_all[s:s + chunk].astype(np.float64)
        mid, side = (left + right) / 2, (left - right) / 2
        sums += [left @ left, right @ right, left @ right, side @ side, mid @ mid]
        ll, zl = signal.sosfilt(sos, left, zi=zl)
        rl, zr = signal.sosfilt(sos, right, zi=zr)
        sl = (ll - rl) / 2
        low += [ll @ ll, rl @ rl, ll @ rl, sl @ sl]
        nb = len(left) // block
        if nb:
            bl = left[: nb * block].reshape(nb, block)
            br = right[: nb * block].reshape(nb, block)
            e_l, e_r = (bl ** 2).sum(1), (br ** 2).sum(1)
            ok = (e_l > 1e-6 * block) & (e_r > 1e-6 * block)
            block_corr.extend(((bl * br).sum(1)[ok] / np.sqrt(e_l[ok] * e_r[ok])).tolist())

    corr = sums[2] / np.sqrt(sums[0] * sums[1]) if sums[0] > 0 and sums[1] > 0 else 0.0
    low_corr = low[2] / np.sqrt(low[0] * low[1]) if low[0] > 0 and low[1] > 0 else 1.0
    balance = float(dsp.power_db(sums[0] / max(sums[1], 1e-20)))
    side_mid = float(dsp.power_db(sums[3] / max(sums[4], 1e-20)))
    low_side = float(dsp.power_db(low[3] / max((low[0] + low[1]) / 2, 1e-20)))
    mono_loss = float(dsp.power_db(sums[4] * 2 / max(sums[0] + sums[1], 1e-20)))
    return {
        "channels": audio.n_channels,
        "dual_mono": False,
        "correlation": round(float(corr), 3),
        "worst_block_correlation": round(float(np.percentile(block_corr, 5)), 3) if block_corr else None,
        "low_end_correlation": round(float(low_corr), 3),
        "balance_db": round(balance, 2),
        "side_to_mid_db": round(side_mid, 1),
        "low_end_side_db": round(low_side, 1),
        "mono_fold_down_db": round(mono_loss, 1),
        "polarity_inverted": bool(corr < -0.7),
    }
