"""Thin helpers around the ffmpeg command line."""

from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np

SAMPLE_RATE = 44100


class FFmpegError(RuntimeError):
    pass


def _winget_ffmpeg() -> str | None:
    """winget's FFmpeg isn't on PATH until a new terminal is opened; look in its package folder."""
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return None
    hits = sorted(glob.glob(os.path.join(local, "Microsoft", "WinGet", "Packages", "Gyan.FFmpeg*", "*", "bin",
                                         "ffmpeg.exe")))
    return hits[-1] if hits else None


def ffmpeg_bin() -> str:
    path = shutil.which("ffmpeg") or _winget_ffmpeg()
    if path and not shutil.which("ffmpeg"):
        # Make it visible to child processes too (Demucs calls ffmpeg to decode MP3s).
        os.environ["PATH"] = os.path.dirname(path) + os.pathsep + os.environ.get("PATH", "")
    if not path:
        raise FFmpegError(
            "ffmpeg was not found. Install it (Windows: `winget install -e --id Gyan.FFmpeg`, "
            "macOS: `brew install ffmpeg`, Linux: your package manager) and open a new terminal."
        )
    return path


def run_ffmpeg(args: list[str]) -> str:
    """Run ffmpeg quietly and return its stderr (where ffmpeg writes its reports)."""
    cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        tail = "\n".join(proc.stderr.strip().splitlines()[-15:])
        raise FFmpegError(f"ffmpeg failed ({proc.returncode}):\n{tail}")
    return proc.stderr


def decode(path: Path, sr: int = SAMPLE_RATE) -> np.ndarray:
    """Decode any audio file to a float32 array of shape (frames, 2). Values above 1.0 are kept."""
    cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(path),
           "-map", "0:a:0", "-f", "f32le", "-ac", "2", "-ar", str(sr), "-"]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        raise FFmpegError(proc.stderr.decode("utf-8", "replace")[-2000:])
    return np.frombuffer(proc.stdout, dtype=np.float32).reshape(-1, 2)


@dataclass
class Loudness:
    integrated: float  # LUFS
    lra: float  # LU
    true_peak: float  # dBTP

    def __str__(self) -> str:
        return f"{self.integrated:.1f} LUFS, true peak {self.true_peak:+.1f} dBTP, range {self.lra:.1f} LU"


_SUMMARY = re.compile(r".*Summary:(.*)", re.S)  # greedy: the last Summary block


def measure(path: Path, filters: str | None = None) -> Loudness:
    """EBU R128 loudness of a file, optionally after a filter chain."""
    chain = f"{filters}," if filters else ""
    err = run_ffmpeg(["-i", str(path), "-map", "0:a:0", "-af", f"{chain}ebur128=peak=true", "-f", "null", "-"])
    summary = _SUMMARY.search(err)
    if not summary:
        raise FFmpegError("Could not read the loudness report from ffmpeg.")
    text = summary.group(1)

    def grab(label: str) -> float:
        m = re.search(rf"{label}:\s+(-?[\d.]+|-inf)", text)
        if not m:
            raise FFmpegError(f"Missing '{label}' in the ffmpeg loudness report.")
        return float("-inf") if m.group(1) == "-inf" else float(m.group(1))

    return Loudness(grab("I"), grab("LRA"), grab("Peak"))


def encode(src: Path, dst: Path, filters: str | None = None, title: str | None = None,
           artist: str | None = None) -> Path:
    """Write src to dst. Format comes from dst's extension: .wav = 24-bit PCM, .mp3 = 320k."""
    args = ["-i", str(src), "-map", "0:a:0"]
    if filters:
        args += ["-af", filters]
    ext = dst.suffix.lower()
    if ext == ".wav":
        args += ["-c:a", "pcm_s24le"]
    elif ext == ".mp3":
        args += ["-c:a", "libmp3lame", "-b:a", "320k"]
    elif ext == ".flac":
        args += ["-c:a", "flac", "-sample_fmt", "s32"]
    else:
        raise ValueError(f"Unsupported output format: {ext}")
    if title:
        args += ["-metadata", f"title={title}"]
    if artist:
        args += ["-metadata", f"artist={artist}"]
    args += ["-ar", str(SAMPLE_RATE), str(dst)]
    run_ffmpeg(args)
    return dst


def render_float(src: Path, dst: Path, filters: str | None = None) -> Path:
    """Render to a 32-bit float WAV so nothing clips between processing steps."""
    args = ["-i", str(src), "-map", "0:a:0"]
    if filters:
        args += ["-af", filters]
    args += ["-c:a", "pcm_f32le", "-ar", str(SAMPLE_RATE), "-ac", "2", str(dst)]
    run_ffmpeg(args)
    return dst


def peak_db(path: Path) -> float:
    x = decode(path)
    p = float(np.abs(x).max()) if x.size else 0.0
    return 20 * np.log10(p) if p > 0 else float("-inf")
