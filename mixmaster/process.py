"""Mastering, stem separation, mixing from stems and A/B clips."""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .audio import SAMPLE_RATE, Loudness, decode, encode, ffmpeg_bin, measure, render_float, run_ffmpeg

STEM_NAMES = ("vocals", "drums", "bass", "other")
WORKING_LUFS = -18.0  # every song is brought here first, so compressor settings act the same on any input
LIMIT_DB = -1.5  # limiter ceiling (oversampled), leaves room for true peaks and MP3 encoding
MAX_TRUE_PEAK = -1.0


@dataclass
class MasterResult:
    target: float
    files: list[Path]
    loudness: Loudness  # of the WAV/first file
    notes: list[str] = field(default_factory=list)


def _db_to_lin(db: float) -> float:
    return 10 ** (db / 20)


# --------------------------------------------------------------------------- filter chains

def repair_eq(bright: float = 0.0, low: float = 0.0) -> list[str]:
    """EQ for a finished stereo mix that is muddy and a bit dull (typical band demo).

    Moves are deliberately small. `bright` and `low` add or remove dB from the presence/air and low-end moves.
    """
    return [
        "highpass=f=28:poles=2",
        f"equalizer=f=70:t=q:w=0.9:g={1.5 + low:.2f}",
        "equalizer=f=280:t=q:w=1.0:g=-2",
        f"equalizer=f=3000:t=q:w=0.9:g={1.5 + bright:.2f}",
        f"treble=g={1.0 + bright:.2f}:f=10000:t=s",
    ]


def light_eq(bright: float = 0.0, low: float = 0.0) -> list[str]:
    """EQ for the master bus of a fresh mix from stems (the stems already got their own EQ)."""
    return [
        "highpass=f=25:poles=2",
        f"equalizer=f=100:t=q:w=0.8:g={0.5 + low:.2f}",
        f"treble=g={1.0 + bright:.2f}:f=12000:t=s",
    ]


GLUE = {
    "repair": "acompressor=threshold=-20dB:ratio=2:attack=20:release=200:knee=4:makeup=1:detection=rms",
    "light": "acompressor=threshold=-18dB:ratio=1.5:attack=30:release=250:knee=6:makeup=1:detection=rms",
}


def limiter(gain_db: float) -> str:
    return (f"volume={gain_db:.2f}dB,aresample={SAMPLE_RATE * 4},"
            f"alimiter=limit={_db_to_lin(LIMIT_DB):.4f}:attack=2:release=80:level=false:latency=1,"
            f"aresample={SAMPLE_RATE}")


def dehum_filters(mains: int) -> list[str]:
    return [f"bandreject=f={mains * k}:width_type=q:w=30" for k in range(1, 5)]


# --------------------------------------------------------------------------- mastering

def prepare(src: Path, work: Path, profile: str = "repair", eq: bool = True, bright: float = 0.0,
            low: float = 0.0, dehum: int | None = None, trim: tuple[float, float] | None = None,
            denoise: str = "off", deess: str = "off", notes: list[str] | None = None) -> Path:
    """Gain to the working level, then EQ and glue compression, rendered to float (no clipping).

    denoise: "auto" removes hiss only if it is measured in the quiet moments, "on" always, "off" never.
    deess: "on" adds a gentle de-esser on the whole mix (on stems, the vocal-only de-esser is better).
    """
    from .cleanup import Hiss, deess as deess_file, denoise_filter, hiss_of
    if deess == "on":
        # Whole mix: a gentler target than on a vocal stem, so cymbals keep most of their sparkle.
        deessed = work / "deessed.wav"
        deess_file(src, deessed, target_db=-8.0, max_cut_db=6.0)
        src = deessed
    start = measure(src)
    pre = []
    if denoise != "off":
        hiss = hiss_of(src)
        if denoise == "on" and not hiss.found:
            hiss = Hiss(True, hiss.level_db, hiss.flatness, hiss.floor_db)
        if notes is not None:
            notes.append(hiss.describe())
        if hiss.found:
            pre.append(denoise_filter(hiss))  # before the gain change: the floor was measured at this level
    pre.append(f"volume={WORKING_LUFS - start.integrated:.2f}dB")

    if trim:
        begin, end = trim
        pre.insert(0, f"atrim=start={begin:.3f}:end={end:.3f},asetpts=PTS-STARTPTS")
    if dehum:
        pre += dehum_filters(dehum)
    if eq:
        pre += repair_eq(bright, low) if profile == "repair" else light_eq(bright, low)
    pre.append(GLUE[profile])
    if trim:
        pre.append(f"afade=t=out:st={max(trim[1] - trim[0] - 0.5, 0):.3f}:d=0.5")
    out = work / "prepared.wav"
    render_float(src, out, ",".join(pre))
    return out


def find_gain(prepared: Path, target: float) -> tuple[float, Loudness]:
    """Find the gain that lands on `target` LUFS after the limiter (the limiter eats some loudness)."""
    base = measure(prepared).integrated
    gain = target - base
    got = measure(prepared, limiter(gain))
    for _ in range(4):
        miss = target - got.integrated
        if abs(miss) <= 0.2:
            break
        gain += miss
        got = measure(prepared, limiter(gain))
    return gain, got


def master_to(prepared: Path, out_base: Path, target: float, formats: list[str], title: str | None,
              artist: str | None) -> MasterResult:
    gain, loud = find_gain(prepared, target)
    res = MasterResult(target=target, files=[], loudness=loud)
    if abs(loud.integrated - target) > 0.5:
        res.notes.append(f"Reached {loud.integrated:.1f} LUFS instead of {target:.0f}: the limiter can't push it "
                         "further without obvious distortion.")
    for fmt in formats:
        dst = out_base.with_name(f"{out_base.name}.{fmt}")
        chain = limiter(gain)
        encode(prepared, dst, chain, title, artist)
        if fmt == "mp3":
            # MP3 encoding raises peaks by about 0.5 dB; pull the file down until it's back under the line.
            trim_db = 0.0
            for _ in range(4):
                tp = measure(dst).true_peak
                if tp <= MAX_TRUE_PEAK:
                    break
                trim_db += MAX_TRUE_PEAK - tp - 0.2
                encode(prepared, dst, f"{chain},volume={trim_db:.2f}dB", title, artist)
            if trim_db:
                res.notes.append(f"MP3 lowered by {-trim_db:.1f} dB to keep its peaks under {MAX_TRUE_PEAK} dBTP.")
        res.files.append(dst)
    res.loudness = measure(res.files[0])
    return res


# --------------------------------------------------------------------------- stems

def demucs_available() -> bool:
    return importlib.util.find_spec("demucs") is not None


STEM_QUALITY = {
    "fast": {"model": "htdemucs", "shifts": 1},  # about 4 min for a 6.5 min song on a laptop CPU
    "best": {"model": "htdemucs_ft", "shifts": 2},  # fine-tuned model, averaged twice: cleaner, about 8x slower
}
STEMS_INFO = "stems.json"


def separate(src: Path, out_dir: Path, model: str = "htdemucs", device: str | None = None,
             shifts: int = 1) -> dict[str, Path]:
    """Split a song into vocals, drums, bass and other with Demucs. Runs locally.

    `shifts` > 1 runs the model several times on slightly shifted audio and averages: fewer artefacts, slower.
    """
    if not demucs_available():
        raise RuntimeError("Demucs is not installed. Run: pip install \"mixmaster[stems]\" "
                           "(or: pip install demucs soundfile)")
    out_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg_bin()  # fails early with install help, and puts a winget FFmpeg on PATH for Demucs
    cmd = [sys.executable, "-m", "demucs", "-n", model, "-o", str(out_dir), "--filename",
           "{stem}.{ext}"]
    if shifts > 1:
        cmd += ["--shifts", str(shifts)]
    if device:
        cmd += ["-d", device]
    cmd.append(str(src))
    proc = subprocess.run(cmd)
    if proc.returncode != 0:
        raise RuntimeError("Demucs failed; see the messages above.")
    folder = out_dir / model
    stems = {name: folder / f"{name}.wav" for name in STEM_NAMES}
    missing = [n for n, p in stems.items() if not p.exists()]
    if missing:
        raise RuntimeError(f"Demucs did not produce: {', '.join(missing)} (looked in {folder})")
    # Flatten: <out_dir>/vocals.wav ...
    final = {}
    for name, p in stems.items():
        dst = out_dir / f"{name}.wav"
        shutil.move(str(p), dst)
        final[name] = dst
    shutil.rmtree(folder, ignore_errors=True)
    (out_dir / STEMS_INFO).write_text(json.dumps({"model": model, "shifts": shifts}), encoding="utf-8")
    return final


def stems_made_with(folder: Path) -> dict:
    """How existing stems were made. Stems from before this was recorded were made with the fast setting."""
    try:
        return json.loads((folder / STEMS_INFO).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return dict(STEM_QUALITY["fast"])


def find_stems(folder: Path) -> dict[str, Path] | None:
    stems = {n: folder / f"{n}.wav" for n in STEM_NAMES}
    return stems if all(p.exists() for p in stems.values()) else None


# --------------------------------------------------------------------------- mixing

STEM_CHAINS = {
    "vocals": ["highpass=f=100:poles=2", "equalizer=f=300:t=q:w=1:g=-1.5", "equalizer=f=3500:t=q:w=1:g=1.5",
               "acompressor=threshold=-20dB:ratio=2:attack=10:release=150:knee=4:makeup=1:detection=rms"],
    "drums": ["highpass=f=28:poles=2", "equalizer=f=420:t=q:w=1:g=-1",
              "acompressor=threshold=-16dB:ratio=2:attack=25:release=150:knee=4:makeup=1"],
    "bass": ["highpass=f=35:poles=2", "equalizer=f=250:t=q:w=1:g=-1.5",
             "acompressor=threshold=-20dB:ratio=3:attack=15:release=200:knee=4:makeup=1:detection=rms"],
    "other": ["highpass=f=50:poles=2", "equalizer=f=275:t=q:w=1:g=-1.5", "equalizer=f=3000:t=q:w=1.2:g=-1"],
}
DEFAULT_BALANCE = {"vocals": 1.5, "drums": 0.0, "bass": 0.0, "other": 0.0}


# Rebuilding a stereo image for mono recordings. Each wide stem gets a side signal made from its own sound,
# high-passed (so bass and kick stay centred) and delayed (a different delay per stem so they don't smear).
# L = M + S and R = M - S, so S cancels completely when the mix is played in mono.
# Values tuned on a real mono band recording: correlation about 0.83, mono fold-down about -0.6 dB.
WIDEN = {
    "other": {"highpass": 300, "delay_ms": 22, "amount": 0.70},
    "drums": {"highpass": 500, "delay_ms": 12, "amount": 0.50},
}


def is_mono(path: Path, threshold: float = 0.99) -> bool:
    x = decode(path)
    if len(x) < 2 or not x[:, 0].std() or not x[:, 1].std():
        return True
    return float(np.corrcoef(x[:, 0], x[:, 1])[0, 1]) >= threshold


@dataclass
class MixInfo:
    path: Path
    stem_loudness: dict[str, float]
    notes: list[str] = field(default_factory=list)
    stereo: dict[str, float] | None = None  # correlation, mono_drop_db, side_db when widened


def _widen(label_in: str, label_out: str, name: str, width: float) -> str:
    w = WIDEN[name]
    amount = w["amount"] * width
    return (f"[{label_in}]pan=mono|c0=0.5*c0+0.5*c1,asplit=2[{label_out}m][{label_out}d];"
            f"[{label_out}d]highpass=f={w['highpass']}:poles=2,adelay=delays={w['delay_ms']}:all=1,"
            f"volume={amount:.3f}[{label_out}s];"
            f"[{label_out}m][{label_out}s]join=inputs=2:channel_layout=stereo,"
            f"pan=stereo|c0=c0+c1|c1=c0-c1[{label_out}]")


def stereo_stats(path: Path) -> dict[str, float]:
    x = decode(path).astype(np.float64)
    corr = float(np.corrcoef(x[:, 0], x[:, 1])[0, 1])
    mid, side = (x[:, 0] + x[:, 1]) / 2, (x[:, 0] - x[:, 1]) / 2
    rms = lambda v: float(np.sqrt((v ** 2).mean()) + 1e-12)  # noqa: E731
    stereo_rms = np.sqrt((rms(x[:, 0]) ** 2 + rms(x[:, 1]) ** 2) / 2)
    return {"correlation": round(corr, 2), "mono_drop_db": round(float(20 * np.log10(rms(mid) / stereo_rms)), 1),
            "side_db": round(float(20 * np.log10(rms(side) / rms(mid))), 1)}


def mix_stems(stems: dict[str, Path], work: Path, balance: dict[str, float] | None = None,
              widen: bool = False, width: float = 1.0, deess: str = "auto") -> MixInfo:
    """EQ and compress each stem, sum in float with headroom. Balance values are dB offsets per stem.

    widen=True rebuilds a stereo image (for mono recordings): vocals and bass stay centred, the "other" stem
    (guitars, keys) and the top of the drums are spread out. `width` scales the spread (0 = none, 2 = double).
    """
    from .cleanup import deess as deess_file, sibilance_of
    bal = {**DEFAULT_BALANCE, **(balance or {})}
    inputs, chains, labels, levels, notes = [], [], [], {}, []
    for i, name in enumerate(STEM_NAMES):
        p = stems[name]
        inputs += ["-i", str(p)]
        lvl = measure(p).integrated
        levels[name] = lvl
        if lvl < -35:
            notes.append(f"The {name} stem is nearly empty ({lvl:.0f} LUFS); that part is probably blended "
                         "into the other stems, so changing it has little effect.")
        if name == "vocals" and deess != "off" and lvl >= -35:
            sib = sibilance_of(p)
            if deess == "on" or sib.harsh:
                p = work / "vocals.deessed.wav"
                most = deess_file(stems[name], p)
                inputs[-1] = str(p)
                notes.append((sib.describe() if deess == "auto" else "De-essing the vocals.")
                             + f" (up to {most:.0f} dB on the 's' sounds)")
            else:
                notes.append(sib.describe())
        chain = ",".join(STEM_CHAINS[name] + [f"volume={bal[name]:.2f}dB"])
        if widen and name in WIDEN and width > 0:
            chains.append(f"[{i}:a]aformat=sample_fmts=fltp:channel_layouts=stereo,{chain}[p{i}]")
            chains.append(_widen(f"p{i}", f"s{i}", name, width))
        else:
            chains.append(f"[{i}:a]aformat=sample_fmts=fltp:channel_layouts=stereo,{chain}[s{i}]")
        labels.append(f"[s{i}]")
    graph = ";".join(chains) + f";{''.join(labels)}amix=inputs={len(labels)}:normalize=0[m]"
    summed = work / "mix_raw.wav"
    run_ffmpeg([*inputs, "-filter_complex", graph, "-map", "[m]", "-c:a", "pcm_f32le",
                "-ar", str(SAMPLE_RATE), str(summed)])
    peak = float(np.abs(decode(summed)).max())
    gain = -6.0 - 20 * np.log10(peak) if peak > 0 else 0.0
    out = work / "mix.wav"
    render_float(summed, out, f"volume={gain:.2f}dB")
    info = MixInfo(out, levels, notes)
    if widen:
        info.stereo = stereo_stats(out)
    return info


# --------------------------------------------------------------------------- A/B clips

def loudest_window(path: Path, seconds: float = 25.0) -> float:
    x = decode(path)
    mono = x.mean(axis=1)
    sr = SAMPLE_RATE
    if len(mono) <= seconds * sr:
        return 0.0
    sec = len(mono) // sr
    rms = np.sqrt((mono[: sec * sr].reshape(sec, sr) ** 2).mean(axis=1))
    w = int(seconds)
    sums = np.convolve(rms, np.ones(w), "valid")
    return float(np.argmax(sums))


def ab_clip(original: Path, processed: Path, dst: Path, start: float | None = None,
            seconds: float = 25.0, level: float = -16.0) -> Path:
    """Original section, 1 s of silence, same section processed; both at the same loudness."""
    if start is None:
        start = loudest_window(original, seconds)
    duration = len(decode(original)) / SAMPLE_RATE
    seconds = min(seconds, duration)
    start = min(max(start, 0.0), max(duration - seconds, 0.0))
    with tempfile.TemporaryDirectory() as tmp:
        parts = []
        for i, src in enumerate((original, processed)):
            cut = Path(tmp) / f"cut{i}.wav"
            run_ffmpeg(["-ss", f"{start:.2f}", "-t", f"{seconds:.2f}", "-i", str(src), "-map", "0:a:0",
                        "-c:a", "pcm_f32le", "-ar", str(SAMPLE_RATE), "-ac", "2", str(cut)])
            g = level - measure(cut).integrated
            parts.append((cut, g))
        (a, ga), (b, gb) = parts
        graph = (f"[0:a]volume={ga:.2f}dB,afade=t=in:d=0.2,afade=t=out:st={seconds - 0.5:.2f}:d=0.5[a];"
                 f"[1:a]volume={gb:.2f}dB,afade=t=in:d=0.2,afade=t=out:st={seconds - 0.5:.2f}:d=0.5[b];"
                 f"anullsrc=r={SAMPLE_RATE}:cl=stereo,atrim=0:1[s];[a][s][b]concat=n=3:v=0:a=1,"
                 f"alimiter=limit={_db_to_lin(-1.0):.4f}:level=false[o]")
        codec = ["-c:a", "libmp3lame", "-b:a", "320k"] if dst.suffix.lower() == ".mp3" else ["-c:a", "pcm_s24le"]
        run_ffmpeg(["-i", str(a), "-i", str(b), "-filter_complex", graph, "-map", "[o]", *codec, str(dst)])
    return dst
