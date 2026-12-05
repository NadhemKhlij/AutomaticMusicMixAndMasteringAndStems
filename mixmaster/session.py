"""Cut a long session recording (a rehearsal or a gig) into songs, and describe each one.

Songs are found by loudness: the stretches between songs (silence, talking, tuning) are much quieter than the
music. Pieces shorter than `min_song` are treated as talk and left out. You always get an editable cut list
(cuts.csv) and short preview clips around each cut, so wrong cuts are easy to fix before exporting.

Nothing here can hear the music: tempo and key are estimates from measurements, and song names come from you.
"""

from __future__ import annotations

import csv
import json
import re
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

from .audio import FFmpegError, ffmpeg_bin, measure, run_ffmpeg

ANALYSIS_SR = 11025  # enough to find songs in a long file without using much memory
WINDOW_S = 0.5


@dataclass
class Cut:
    name: str
    start: float  # seconds
    end: float

    @property
    def length(self) -> float:
        return self.end - self.start


@dataclass
class Description:
    name: str
    start: str
    end: str
    length: str
    tempo_bpm: float | None
    key: str | None
    loudness_lufs: float
    true_peak_dbtp: float
    energy: str
    stereo: str
    clipping: bool
    notes: list[str] = field(default_factory=list)

    def line(self) -> str:
        parts = [f"{self.name}", f"{self.start}-{self.end} ({self.length})"]
        parts.append(f"~{self.tempo_bpm:.0f} BPM" if self.tempo_bpm else "tempo unclear")
        parts.append(f"likely {self.key}" if self.key else "key unclear")
        parts.append(f"{self.loudness_lufs:.1f} LUFS")
        parts.append(self.energy)
        parts.append(self.stereo)
        if self.clipping:
            parts.append("clips")
        return " | ".join(parts)


# --------------------------------------------------------------------------- time helpers

def fmt_time(s: float) -> str:
    s = max(s, 0.0)
    h, rem = divmod(int(round(s)), 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def fmt_cut(t: float) -> str:
    """Like fmt_time but keeps tenths, for the cut list: 4:05.5 or 1:04:05.5."""
    t = max(round(t, 1), 0.0)
    m, sec = divmod(t, 60)
    h, m = divmod(int(m), 60)
    return f"{h}:{m:02d}:{sec:04.1f}" if h else f"{m}:{sec:04.1f}"


def parse_time(text: str) -> float:
    """'245', '4:05', '1:04:05' or '4:05.5' to seconds."""
    text = text.strip()
    if not text:
        raise ValueError("empty time")
    parts = text.split(":")
    if len(parts) > 3:
        raise ValueError(f"bad time: {text}")
    total = 0.0
    for p in parts:
        total = total * 60 + float(p)
    return total


# --------------------------------------------------------------------------- finding songs

def level_curve(path: Path) -> tuple[np.ndarray, float, float]:
    """Loudness in dB per 0.5 s window, streamed so a 3-hour file stays small. Also returns L/R correlation
    and the duration."""
    cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(path), "-map", "0:a:0",
           "-f", "f32le", "-ac", "2", "-ar", str(ANALYSIS_SR), "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    win = int(ANALYSIS_SR * WINDOW_S)
    frame_bytes = win * 2 * 4
    levels = []
    lr = ll = rr = 0.0
    leftover = b""
    assert proc.stdout
    while True:
        chunk = proc.stdout.read(frame_bytes * 64)
        if not chunk:
            break
        data = leftover + chunk
        usable = len(data) // frame_bytes * frame_bytes
        leftover = data[usable:]
        if not usable:
            continue
        x = np.frombuffer(data[:usable], dtype=np.float32).reshape(-1, win, 2).astype(np.float64)
        mono = x.mean(axis=2)
        levels.extend(10 * np.log10((mono ** 2).mean(axis=1) + 1e-12))
        lr += float((x[..., 0] * x[..., 1]).sum())
        ll += float((x[..., 0] ** 2).sum())
        rr += float((x[..., 1] ** 2).sum())
    err = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
    if proc.wait() != 0:
        raise FFmpegError(err[-2000:])
    corr = lr / np.sqrt(ll * rr) if ll > 0 and rr > 0 else 1.0
    return np.array(levels), float(corr), len(levels) * WINDOW_S


def find_songs(levels: np.ndarray, gap_db: float = 18.0, min_gap: float = 4.0, min_song: float = 60.0,
               pre_roll: float = 0.5, tail: float = 1.5) -> list[tuple[float, float]]:
    """Split where the level stays `gap_db` under the music for at least `min_gap` seconds."""
    if len(levels) == 0:
        return []
    smooth_n = max(int(2.0 / WINDOW_S), 1)  # 2 s smoothing so drum hits and short pauses don't split a song
    padded = np.pad(levels, (smooth_n // 2, smooth_n - 1 - smooth_n // 2), mode="edge")  # no fake loud edges
    smooth = np.convolve(padded, np.ones(smooth_n) / smooth_n, mode="valid")
    music = np.percentile(smooth, 90)
    quiet = smooth < music - gap_db

    # Runs of "loud" windows, then join runs separated by short quiet stretches.
    runs = []
    start = None
    for i, q in enumerate(quiet):
        if not q and start is None:
            start = i
        elif q and start is not None:
            runs.append([start, i])
            start = None
    if start is not None:
        runs.append([start, len(quiet)])
    gap_w = min_gap / WINDOW_S
    merged: list[list[int]] = []
    for r in runs:
        if merged and r[0] - merged[-1][1] < gap_w:
            merged[-1][1] = r[1]
        else:
            merged.append(r)

    total = len(levels) * WINDOW_S
    songs = []
    threshold = music - gap_db
    for a, b in merged:
        # The smoothing blurs edges by about a second: snap to the first and last window that is really loud.
        lo, hi = max(a - smooth_n, 0), min(b + smooth_n, len(levels))
        loud = np.where(levels[lo:hi] >= threshold)[0]
        if len(loud):
            a, b = lo + int(loud[0]), lo + int(loud[-1]) + 1
        s, e = a * WINDOW_S, b * WINDOW_S
        if e - s >= min_song:
            songs.append((max(s - pre_roll, 0.0), min(e + tail, total)))
    # Pre-roll and tail must not overlap the neighbours.
    for i in range(1, len(songs)):
        if songs[i][0] < songs[i - 1][1]:
            mid = (songs[i][0] + songs[i - 1][1]) / 2
            songs[i - 1] = (songs[i - 1][0], mid)
            songs[i] = (mid, songs[i][1])
    return songs


# --------------------------------------------------------------------------- describing a piece

def _decode_piece(path: Path, start: float, end: float, sr: int = 22050) -> np.ndarray:
    cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-loglevel", "error", "-ss", f"{start:.3f}", "-t",
           f"{end - start:.3f}", "-i", str(path), "-map", "0:a:0", "-f", "f32le", "-ac", "2", "-ar", str(sr), "-"]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        raise FFmpegError(proc.stderr.decode("utf-8", "replace")[-2000:])
    return np.frombuffer(proc.stdout, dtype=np.float32).reshape(-1, 2)


def _stft_mag(mono: np.ndarray, n: int = 2048, hop: int = 512) -> np.ndarray:
    if len(mono) < n:
        return np.zeros((0, n // 2 + 1))
    frames = np.lib.stride_tricks.sliding_window_view(mono, n)[::hop]
    return np.abs(np.fft.rfft(frames * np.hanning(n), axis=1))


def estimate_tempo(mono: np.ndarray, sr: int = 22050) -> float | None:
    """Tempo from the autocorrelation of an onset envelope (spectral flux). Rough: can be off by 2x."""
    hop = 512
    mag = _stft_mag(mono, 2048, hop)
    if len(mag) < 64:
        return None
    logmag = np.log1p(100 * mag)
    flux = np.maximum(np.diff(logmag, axis=0), 0).sum(axis=1)
    flux = flux - np.convolve(flux, np.ones(16) / 16, mode="same")
    flux = np.maximum(flux, 0)
    if not flux.any():
        return None
    ac = np.correlate(flux, flux, mode="full")[len(flux) - 1:]
    fps = sr / hop
    lags = np.arange(len(ac))
    with np.errstate(divide="ignore"):
        bpm = 60 * fps / lags
    ok = (bpm >= 60) & (bpm <= 200)
    if not ok.any():
        return None
    # Prefer tempos near 120 a little, the usual tie-breaker between half and double time.
    weight = np.exp(-0.5 * (np.log2(np.where(ok, bpm, 1) / 120) / 1.0) ** 2)
    score = np.where(ok, ac * weight, -np.inf)
    lag = int(np.argmax(score))
    # Refine with a parabola through the neighbours.
    if 1 <= lag < len(ac) - 1:
        a, b, c = ac[lag - 1], ac[lag], ac[lag + 1]
        denom = a - 2 * b + c
        lag_f = lag + (0.5 * (a - c) / denom if denom else 0.0)
    else:
        lag_f = float(lag)
    peak = ac[lag] / (ac[0] + 1e-12)
    if peak < 0.05:
        return None
    return round(60 * fps / lag_f, 1)


_NOTES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])


def estimate_key(mono: np.ndarray, sr: int = 22050) -> str | None:
    """Key from a chroma profile matched against Krumhansl-Schmuckler key profiles. A guess, not a fact."""
    n = 8192
    mag = _stft_mag(mono, n, 4096)
    if len(mag) < 4:
        return None
    freqs = np.fft.rfftfreq(n, 1 / sr)
    sel = (freqs >= 55) & (freqs <= 2000)
    pitch = np.round(12 * np.log2(freqs[sel] / 440.0)).astype(int) + 9  # 0 = C
    power = (mag[:, sel] ** 2).sum(axis=0)
    chroma = np.bincount(pitch % 12, weights=power, minlength=12)
    if chroma.sum() <= 0:
        return None
    chroma = chroma / chroma.sum()
    best, best_r = None, -1.0
    for root in range(12):
        for prof, kind in ((_MAJOR, "major"), (_MINOR, "minor")):
            r = np.corrcoef(chroma, np.roll(prof, root))[0, 1]
            if r > best_r:
                best, best_r = f"{_NOTES[root]} {kind}", r
    return best if best_r > 0.5 else None


def energy_shape(mono: np.ndarray, sr: int = 22050) -> str:
    if len(mono) < sr * 8:
        return "short"
    q = np.array_split(mono, 4)
    db = np.array([10 * np.log10((p.astype(np.float64) ** 2).mean() + 1e-12) for p in q])
    spread = db.max() - db.min()
    if spread < 3:
        return "steady energy"
    words = []
    if db[0] < db[1:].mean() - 4:
        words.append("quiet intro")
    if db[-1] > db[:-1].mean() + 3:
        words.append("big ending")
    elif db[-1] < db[:-1].mean() - 4:
        words.append("quiet ending")
    if db[1] < db[0] - 4 or db[2] < max(db[1], db[3]) - 4:
        words.append("quiet middle part")
    if not words:
        words.append("builds up" if db[-1] - db[0] > 3 else "winds down" if db[0] - db[-1] > 3 else "varied energy")
    return ", ".join(words)


def describe(path: Path, cut: Cut) -> Description:
    x = _decode_piece(path, cut.start, cut.end)
    mono = x.mean(axis=1).astype(np.float64)
    corr = float(np.corrcoef(x[:, 0], x[:, 1])[0, 1]) if len(x) > 1 and x[:, 0].std() and x[:, 1].std() else 1.0
    loud = measure(path, f"atrim=start={cut.start:.3f}:end={cut.end:.3f}")
    clipping = bool((np.abs(x) >= 0.999).sum() > 50)
    notes = []
    tempo = estimate_tempo(mono)
    key = estimate_key(mono)
    if corr >= 0.99:
        stereo = "mono"
        notes.append("Mono: a Full run in the mix tab can place the parts in stereo.")
    elif corr < 0:
        stereo = "stereo, phase problems"
    else:
        stereo = "stereo"
    if clipping:
        notes.append("Clips in places.")
    return Description(name=cut.name, start=fmt_time(cut.start), end=fmt_time(cut.end), length=fmt_time(cut.length),
                       tempo_bpm=tempo, key=key, loudness_lufs=loud.integrated, true_peak_dbtp=loud.true_peak,
                       energy=energy_shape(mono), stereo=stereo, clipping=clipping, notes=notes)


# --------------------------------------------------------------------------- cut list file

def write_cuts(cuts: list[Cut], path: Path) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as f:  # utf-8-sig so Excel shows accents right
        w = csv.writer(f)
        w.writerow(["name", "start", "end"])
        for c in cuts:
            w.writerow([c.name, fmt_cut(c.start), fmt_cut(c.end)])


def read_cuts(path: Path) -> list[Cut]:
    text = path.read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    first = lines[0] if lines else ""
    delim = ";" if ";" in first and "," not in first else ","  # Excel in French saves with ';'
    rows = list(csv.reader(lines, delimiter=delim))
    cuts = []
    for i, row in enumerate(rows):
        if not row or (i == 0 and row[0].strip().lower() == "name"):
            continue
        if len(row) < 3:
            raise ValueError(f"Line {i + 1} of {path.name} needs name, start and end.")
        start, end = parse_time(row[1]), parse_time(row[2])
        if end <= start:
            raise ValueError(f"Line {i + 1}: the end ({row[2]}) is before the start ({row[1]}).")
        cuts.append(Cut(row[0].strip() or f"Song {len(cuts) + 1}", start, end))
    return cuts


def safe_name(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name).strip().rstrip(".")
    return name or "Song"


# --------------------------------------------------------------------------- exporting

def export(path: Path, cuts: list[Cut], folder: Path, fmt: str = "wav", fade_in: float = 0.3,
           fade_out: float = 1.5) -> list[Path]:
    files = []
    for i, c in enumerate(cuts, 1):
        dst = folder / f"{i:02d} - {safe_name(c.name)}.{fmt}"
        fo = min(fade_out, c.length / 4)
        af = f"afade=t=in:d={min(fade_in, c.length / 4):.2f},afade=t=out:st={c.length - fo:.3f}:d={fo:.2f}"
        codec = {"wav": ["-c:a", "pcm_s24le"], "flac": ["-c:a", "flac"],
                 "mp3": ["-c:a", "libmp3lame", "-b:a", "320k"]}[fmt]
        run_ffmpeg(["-ss", f"{c.start:.3f}", "-t", f"{c.length:.3f}", "-i", str(path), "-map", "0:a:0", "-af", af,
                    *codec, "-metadata", f"title={c.name}", "-metadata", f"track={i}", str(dst)])
        files.append(dst)
    return files


def cut_previews(path: Path, cuts: list[Cut], folder: Path, seconds: float = 6.0) -> list[Path]:
    """For each cut point, a short MP3: the seconds before and after it, with a beep at the cut."""
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    points = []
    for i, c in enumerate(cuts, 1):
        points.append((f"{i:02d} start", c.start))
        points.append((f"{i:02d} end", c.end))
    for label, t in points:
        a = max(t - seconds, 0.0)
        before = t - a
        dst = folder / f"cut {label} ({fmt_time(t).replace(':', '.')}).mp3"
        graph = (f"[0:a]atrim=0:{before:.3f},asetpts=PTS-STARTPTS[a];"
                 f"[0:a]atrim={before:.3f}:{before + seconds:.3f},asetpts=PTS-STARTPTS[b];"
                 "sine=f=1000:d=0.15,volume=0.2,aformat=channel_layouts=stereo:sample_rates=44100[beep];"
                 "[a]aformat=channel_layouts=stereo:sample_rates=44100[a2];"
                 "[b]aformat=channel_layouts=stereo:sample_rates=44100[b2];"
                 "[a2][beep][b2]concat=n=3:v=0:a=1[o]")
        run_ffmpeg(["-ss", f"{a:.3f}", "-t", f"{before + seconds:.3f}", "-i", str(path), "-filter_complex", graph,
                    "-map", "[o]", "-c:a", "libmp3lame", "-b:a", "192k", str(dst)])
        out.append(dst)
    return out


def write_descriptions(descs: list[Description], folder: Path) -> tuple[Path, Path]:
    txt = folder / "songs.txt"
    lines = ["Songs found (tempo and key are estimates from measurements):", ""]
    for i, d in enumerate(descs, 1):
        lines.append(f"{i:02d}. {d.line()}")
        lines += [f"    - {n}" for n in d.notes]
    txt.write_text("\n".join(lines) + "\n", encoding="utf-8")
    js = folder / "songs.json"
    js.write_text(json.dumps([asdict(d) for d in descs], indent=2), encoding="utf-8")
    return txt, js


@dataclass
class Detection:
    cuts: list[Cut]
    duration: float
    correlation: float


def detect(path: Path, gap_db: float = 18.0, min_gap: float = 4.0, min_song: float = 60.0) -> Detection:
    levels, corr, duration = level_curve(path)
    found = find_songs(levels, gap_db=gap_db, min_gap=min_gap, min_song=min_song)
    cuts = [Cut(f"Song {i}", round(s, 1), round(e, 1)) for i, (s, e) in enumerate(found, 1)]
    return Detection(cuts, duration, corr)
