"""Smarter cleanup: de-noise only where hiss is measured, de-ess only harsh vocals.

Both are decided from measurements, because a denoiser on a clean recording dulls guitars and cymbals, and a
de-esser on smooth vocals makes them lisp.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .audio import SAMPLE_RATE, decode

# --------------------------------------------------------------------------- hiss

HISS_BAND = (4000, 16000)
HISS_MIN_DB = -72.0  # quieter hiss than this is inaudible next to the music
HISS_MIN_FLATNESS = 0.25  # white-ish noise is flat; music in the same band is peaky
HISS_MAX_DB = -45.0  # louder than this in the "quiet" moments, it's the music itself (distorted guitars, cymbals)
MIN_QUIET_DEPTH = 20.0  # the quiet moments must be this much under the loud ones, or there's nowhere to hear hiss


@dataclass
class Hiss:
    found: bool
    level_db: float  # level of the 4-16 kHz band in the song's quietest moments, dBFS
    flatness: float  # 0 = tonal, about 0.56 = white noise
    floor_db: float  # full-band level of the quietest moments, used as the denoiser's noise floor

    def describe(self) -> str:
        if self.found:
            return (f"Hiss found: {self.level_db:.0f} dB in the quiet moments. It will be reduced "
                    "(only the steady noise, so the music keeps its top end).")
        return "No hiss worth removing, so de-noise is left off."


def measure_hiss(x: np.ndarray, sr: int = SAMPLE_RATE) -> Hiss:
    """Look at the quietest 10% of non-silent 100 ms windows: hiss lives there, music mostly doesn't."""
    mono = x.mean(axis=1).astype(np.float64) if x.ndim == 2 else x.astype(np.float64)
    n = 4096
    hop = sr // 10
    starts = np.arange(0, max(len(mono) - n, 0), hop)
    if len(starts) < 20:
        return Hiss(False, -120.0, 0.0, -80.0)
    frames = np.stack([mono[s:s + n] for s in starts])
    level = 10 * np.log10((frames ** 2).mean(axis=1) + 1e-20)
    alive = level > -90  # ignore digital silence
    if alive.sum() < 20:
        return Hiss(False, -120.0, 0.0, -80.0)
    idx = np.where(alive)[0]
    quiet = idx[level[idx] <= np.percentile(level[idx], 10)]
    spec = np.abs(np.fft.rfft(frames[quiet] * np.hanning(n), axis=1)) ** 2
    freqs = np.fft.rfftfreq(n, 1 / sr)
    band = (freqs >= HISS_BAND[0]) & (freqs < HISS_BAND[1])
    # Band level in dBFS: Parseval with the Hann window's energy.
    win_energy = (np.hanning(n) ** 2).sum()
    band_pow = spec[:, band].sum(axis=1) * 2 / (n * win_energy)
    level_db = float(10 * np.log10(np.median(band_pow) + 1e-20))
    p = spec[:, band] + 1e-20
    flat = np.exp(np.log(p).mean(axis=1)) / p.mean(axis=1)
    flatness = float(np.median(flat))
    floor = float(np.clip(np.median(level[quiet]), -80, -20))
    loud = float(np.median(level[idx][level[idx] >= np.percentile(level[idx], 50)]))
    depth = loud - float(np.median(level[quiet]))
    found = (HISS_MIN_DB < level_db < HISS_MAX_DB and flatness > HISS_MIN_FLATNESS
             and depth > MIN_QUIET_DEPTH)
    return Hiss(found, round(level_db, 1), round(flatness, 2), round(floor, 1))


def denoise_filter(h: Hiss) -> str:
    """FFT denoiser that tracks the noise floor, set a little above the measured floor."""
    nf = float(np.clip(h.floor_db + 3, -80, -20))
    return f"afftdn=nr=12:nf={nf:.1f}:tn=1"


# --------------------------------------------------------------------------- sibilance

SIBILANT_BAND = (5000, 10000)
BODY_BAND = (300, 3000)
HARSH_DB = -3.0  # 95th percentile of sibilant-to-body ratio above this = harsh "s" sounds
DEESS_SPLIT_HZ = 4500
DEESS_TARGET_DB = -12.0  # "s" sounds (above 4.5 kHz) are turned down until about this far under the rest of the voice
DEESS_MAX_CUT_DB = 12.0


@dataclass
class Sibilance:
    harsh: bool
    score_db: float  # how loud the "s" sounds get compared with the body of the voice

    def describe(self) -> str:
        if self.harsh:
            return f"Harsh 's' sounds in the vocals ({self.score_db:+.0f} dB): de-essing them."
        return "Vocals aren't harsh, so de-essing is left off."


def measure_sibilance(x: np.ndarray, sr: int = SAMPLE_RATE) -> Sibilance:
    mono = x.mean(axis=1).astype(np.float64) if x.ndim == 2 else x.astype(np.float64)
    n = 1024  # about 23 ms: short enough to catch a single "s"
    hop = 512
    if len(mono) < n * 8:
        return Sibilance(False, -99.0)
    frames = np.lib.stride_tricks.sliding_window_view(mono, n)[::hop]
    level = 10 * np.log10((frames ** 2).mean(axis=1) + 1e-20)
    active = level > max(np.percentile(level, 95) - 30, -50)  # where someone is singing
    if active.sum() < 8:
        return Sibilance(False, -99.0)
    spec = np.abs(np.fft.rfft(frames[active] * np.hanning(n), axis=1)) ** 2
    freqs = np.fft.rfftfreq(n, 1 / sr)
    sib = spec[:, (freqs >= SIBILANT_BAND[0]) & (freqs < SIBILANT_BAND[1])].sum(axis=1)
    body = spec[:, (freqs >= BODY_BAND[0]) & (freqs < BODY_BAND[1])].sum(axis=1)
    ratio = 10 * np.log10((sib + 1e-20) / (body + 1e-20))
    score = float(np.percentile(ratio, 95))
    return Sibilance(score > HARSH_DB, round(score, 1))


def deess(src, dst, target_db: float = DEESS_TARGET_DB, max_cut_db: float = DEESS_MAX_CUT_DB,
          ratio: float = 4.0) -> float:
    """Split-band de-esser: only the part above 4.5 kHz is turned down, and only while an "s" is louder than
    the target compared with the rest of the voice. low = x - highpass(x), so with no "s" the output is the
    input exactly. Returns the largest cut applied, in dB.
    """
    from .audio import render_float
    from pathlib import Path
    src, dst = Path(src), Path(dst)
    x = decode(src).astype(np.float64)
    # Zero-phase split (FFT mask with a smooth 3.5-5.5 kHz transition): low + high is exactly the input, and
    # turning the high part down never leaves a phase-shifted copy of it behind in the low part.
    freqs = np.fft.rfftfreq(len(x), 1 / SAMPLE_RATE)
    mask = np.clip((freqs - (DEESS_SPLIT_HZ - 1000)) / 2000, 0, 1)
    mask = 0.5 - 0.5 * np.cos(np.pi * mask)
    high = np.stack([np.fft.irfft(np.fft.rfft(x[:, c]) * mask, len(x)) for c in range(x.shape[1])], axis=1)
    low = x - high
    hop = int(SAMPLE_RATE * 0.005)  # 5 ms
    n = len(x) // hop
    if n < 4:
        render_float(src, dst)
        return 0.0
    def env(sig):
        e = (sig[: n * hop].reshape(n, hop, -1) ** 2).mean(axis=(1, 2))
        return np.convolve(e, np.ones(3) / 3, mode="same")  # 15 ms window
    ratio_db = 10 * np.log10((env(high) + 1e-20) / (env(low) + 1e-20))
    over = np.maximum(ratio_db - target_db, 0)
    cut = np.minimum(over * (1 - 1 / ratio), max_cut_db)
    cut = np.maximum.reduce([cut, np.roll(cut, 1), np.roll(cut, -1)])  # fast attack (look-around)
    smooth = np.empty_like(cut)
    coef = np.exp(-1 / (40 / 5))  # 40 ms release
    acc = 0.0
    for i, c in enumerate(cut):
        acc = c if c > acc else coef * acc + (1 - coef) * c
        smooth[i] = acc
    gain = 10 ** (-np.repeat(smooth, hop) / 20)
    gain = np.r_[gain, np.full(len(x) - len(gain), gain[-1] if len(gain) else 1.0)]
    y = low + high * gain[:, None]
    _write_float(dst, y)
    return float(smooth.max())


def _write_float(dst, y: np.ndarray) -> None:
    import subprocess
    from .audio import ffmpeg_bin
    subprocess.run([ffmpeg_bin(), "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-f", "f32le", "-ar",
                    str(SAMPLE_RATE), "-ac", "2", "-i", "-", "-c:a", "pcm_f32le", str(dst)],
                   input=y.astype(np.float32).tobytes(), check=True)


def sibilance_of(path) -> Sibilance:
    return measure_sibilance(decode(path))


def hiss_of(path) -> Hiss:
    return measure_hiss(decode(path))
