"""Measure a song and describe its problems in plain words."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

from .audio import SAMPLE_RATE, Loudness, decode, measure

BANDS = [(20, 60), (60, 120), (120, 250), (250, 500), (500, 1000), (1000, 2000),
         (2000, 4000), (4000, 8000), (8000, 12000), (12000, 16000), (16000, 20000)]


@dataclass
class Report:
    path: str
    duration_s: float
    loudness: Loudness
    samples_over_full_scale: int
    flat_top_runs: int  # runs of >= 4 samples near full scale: clipping baked in before encoding
    clipped_sections: list[tuple[int, int]]  # (start second, samples over) for the worst 10 s windows
    band_db: dict[str, float]  # energy per band relative to the loudest band
    hum_db: dict[int, float]  # how far an exact mains peak stands above its neighbours
    stereo_correlation: float
    lead_in_s: float  # time before sound starts
    tail_s: float  # time after sound ends
    quiet_gap_found: bool
    hiss_db: float = -120.0  # 4-16 kHz level in the quietest moments
    hiss_found: bool = False
    findings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["loudness"] = asdict(self.loudness)
        return d


def _window_db(mono: np.ndarray, win: int) -> np.ndarray:
    n = len(mono) // win
    if n == 0:
        return np.array([-120.0])
    frames = mono[: n * win].reshape(n, win)
    return 20 * np.log10(np.sqrt((frames ** 2).mean(axis=1)) + 1e-12)


def _hum(mono: np.ndarray, sr: int) -> dict[int, float]:
    """Look for narrow peaks exactly at mains frequencies (50/60 Hz and harmonics)."""
    n = 2 ** 18 if len(mono) >= 2 ** 18 else 2 ** int(np.log2(max(len(mono), 1024)))
    win = np.hanning(n)
    power = np.zeros(n // 2 + 1)
    hop = n // 2
    count = 0
    for start in range(0, max(len(mono) - n, 0) + 1, hop):
        seg = mono[start:start + n]
        if len(seg) < n:
            break
        power += np.abs(np.fft.rfft(seg * win)) ** 2
        count += 1
    if count == 0:
        return {}
    db = 10 * np.log10(power / count + 1e-20)
    freqs = np.fft.rfftfreq(n, 1 / sr)
    res = {}
    for f0 in (50, 60, 100, 120, 150, 180):
        i = int(np.argmin(np.abs(freqs - f0)))
        local = db[i - 1:i + 2].max()
        around = np.r_[db[i - 40:i - 6], db[i + 7:i + 41]]
        res[f0] = round(float(local - np.median(around)), 1)
    return res


def analyze(path: Path) -> Report:
    sr = SAMPLE_RATE
    x = decode(path, sr)
    if len(x) == 0:
        raise ValueError(f"No audio found in {path}")
    loud = measure(path)
    mono = x.mean(axis=1).astype(np.float64)
    a = np.abs(x)

    over = int((a >= 1.0).sum())
    runs = 0
    for ch in range(2):
        hot = (a[:, ch] >= 0.97).astype(np.int8)
        edges = np.diff(np.r_[0, hot, 0])
        lengths = np.where(edges == -1)[0] - np.where(edges == 1)[0]
        runs += int((lengths >= 4).sum())

    sections = []
    step = 10 * sr
    for s in range(0, len(x), step):
        n_over = int((a[s:s + step] >= 1.0).sum())
        if n_over:
            sections.append((s // sr, n_over))
    sections.sort(key=lambda t: -t[1])

    # Spectrum
    n = 8192
    win = np.hanning(n)
    power = np.zeros(n // 2 + 1)
    count = 0
    for s in range(0, len(mono) - n, n):
        power += np.abs(np.fft.rfft(mono[s:s + n] * win)) ** 2
        count += 1
    freqs = np.fft.rfftfreq(n, 1 / sr)
    bands = {}
    if count:
        for lo, hi in BANDS:
            sel = (freqs >= lo) & (freqs < hi)
            bands[f"{lo}-{hi}"] = 10 * np.log10(power[sel].sum() + 1e-20)
        top = max(bands.values())
        bands = {k: round(v - top, 1) for k, v in bands.items()}

    env = _window_db(mono, sr // 100)  # 10 ms windows
    loud_idx = np.where(env > -50)[0]
    lead = float(loud_idx[0] / 100) if len(loud_idx) else 0.0
    tail = float((len(env) - 1 - loud_idx[-1]) / 100) if len(loud_idx) else 0.0

    sec_db = _window_db(mono, sr)
    # A "quiet gap" is a second at least 30 dB under the song's loud parts, away from the edges.
    body = sec_db[2:-3] if len(sec_db) > 6 else sec_db
    quiet_gap = bool(len(body) and body.min() < np.percentile(sec_db, 90) - 30)

    corr = float(np.corrcoef(x[:, 0], x[:, 1])[0, 1]) if x[:, 0].std() and x[:, 1].std() else 1.0

    from .cleanup import measure_hiss
    hiss = measure_hiss(x, sr)
    rep = Report(
        path=str(path), duration_s=round(len(x) / sr, 2), loudness=loud,
        samples_over_full_scale=over, flat_top_runs=runs, clipped_sections=sections[:5],
        band_db=bands, hum_db=_hum(mono, sr), stereo_correlation=round(corr, 2),
        lead_in_s=round(lead, 2), tail_s=round(tail, 2), quiet_gap_found=quiet_gap,
        hiss_db=hiss.level_db, hiss_found=hiss.found,
    )
    rep.findings = describe(rep)
    return rep


def describe(r: Report) -> list[str]:
    out = []
    L = r.loudness
    if L.integrated > -10:
        out.append(f"Very loud: {L.integrated:.1f} LUFS. Streaming services play at about -14 and will turn it down.")
    elif L.integrated < -18:
        out.append(f"Quiet: {L.integrated:.1f} LUFS. It will sound weak next to other songs.")
    else:
        out.append(f"Loudness is reasonable: {L.integrated:.1f} LUFS.")
    if L.true_peak > -1:
        out.append(f"Peaks reach {L.true_peak:+.1f} dBTP, above the safe -1 dBTP, so it can distort on playback.")
    if r.samples_over_full_scale:
        where = ", ".join(f"{s // 60}:{s % 60:02d}" for s, _ in r.clipped_sections[:3])
        out.append(f"{r.samples_over_full_scale:,} samples go over full scale (worst around {where}).")
    if r.flat_top_runs > 100:
        out.append(f"{r.flat_top_runs:,} flattened wave tops: it was clipped before it was exported. "
                   "Processing can hide this but not undo it; the original WAV or stems are better sources.")
    hum = {f: v for f, v in r.hum_db.items() if v > 10}
    if hum:
        out.append("Possible mains hum at " + ", ".join(f"{f} Hz" for f in hum) + ". Consider --dehum.")
    else:
        out.append("No mains hum found.")
    if r.hiss_found:
        out.append(f"Hiss in the quiet moments ({r.hiss_db:.0f} dB): de-noise will remove it.")
    elif not r.quiet_gap_found:
        out.append("No hiss found, though the song has few quiet moments to hear it in; de-noise stays off.")
    else:
        out.append("No hiss worth removing; de-noise stays off.")
    b = r.band_db
    if b:
        low_mid = max(b.get("120-250", -99), b.get("250-500", -99))
        presence = b.get("2000-4000", -99)
        if low_mid - presence > 8:
            out.append("Low mids (120-500 Hz) are strong compared with presence (2-4 kHz): it may sound muddy.")
        if b.get("20-60", -99) < -20:
            out.append("Very little deep bass under 60 Hz.")
    if r.stereo_correlation >= 0.99:
        out.append("The song is mono (left and right are the same). Mastering can't add real width; a Full run "
                   "with stems places the parts in stereo.")
    if r.stereo_correlation < 0:
        out.append("Left and right are out of phase: it will lose parts when played in mono.")
    if r.lead_in_s > 1.0:
        out.append(f"{r.lead_in_s:.1f} s of silence at the start: can be trimmed with --trim.")
    if r.tail_s > 2.0:
        out.append(f"{r.tail_s:.1f} s of silence at the end: can be trimmed with --trim.")
    return out


def format_report(r: Report) -> str:
    m, s = divmod(int(round(r.duration_s)), 60)
    lines = [f"File: {Path(r.path).name}  ({m}:{s:02d})", f"Loudness: {r.loudness}", "", "Findings:"]
    lines += [f"  - {f}" for f in r.findings]
    if r.band_db:
        lines += ["", "Frequency balance (dB, relative to the loudest band):"]
        lines += [f"  {k:>12} Hz  {v:6.1f}" for k, v in r.band_db.items()]
    return "\n".join(lines)
