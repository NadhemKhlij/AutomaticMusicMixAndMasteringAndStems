"""Hiss detection and de-noise, sibilance detection and de-essing, and the stem quality setting."""

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from mixmaster import process
from mixmaster.audio import decode
from mixmaster.cleanup import measure_hiss, measure_sibilance

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
SR = 44100


def write(path: Path, x: np.ndarray) -> Path:
    st = np.stack([x, x], axis=1) if x.ndim == 1 else x
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", "-",
                    "-c:a", "pcm_f32le", str(path)], input=st.astype(np.float32).tobytes(), check=True)
    return path


def song_with_quiet_parts(seconds=20, hiss_db=None, seed=0):
    rng = np.random.default_rng(seed)
    t = np.arange(seconds * SR) / SR
    env = np.where((t % 10) < 7, 1.0, 0.01)  # 7 s playing, 3 s nearly silent
    x = env * (0.3 * np.sin(2 * np.pi * 220 * t) + 0.2 * np.sin(2 * np.pi * 660 * t) + 0.1 * np.sin(2 * np.pi * 1760 * t))
    x += env * (env > 0.5) * 0.1 * rng.standard_normal(len(t)) * np.exp(-(t % 0.5) * 10)  # cymbal-ish hits
    if hiss_db is not None:
        x += rng.standard_normal(len(t)) * 10 ** (hiss_db / 20)
    return x


def hf_level_in_gaps(x):
    """4-16 kHz level during the quiet 3 s of each 10 s."""
    mono = x.mean(axis=1) if x.ndim == 2 else x
    t = np.arange(len(mono)) / SR
    gap = mono[((t % 10) > 7.5) & ((t % 10) < 9.5)]
    spec = np.abs(np.fft.rfft(gap)) ** 2
    f = np.fft.rfftfreq(len(gap), 1 / SR)
    return 10 * np.log10(spec[(f > 4000) & (f < 16000)].sum() + 1e-20)


def test_hiss_found_only_when_present():
    assert measure_hiss(song_with_quiet_parts(hiss_db=-55)).found
    assert measure_hiss(song_with_quiet_parts(hiss_db=-65)).found
    assert not measure_hiss(song_with_quiet_parts()).found
    assert not measure_hiss(song_with_quiet_parts(hiss_db=-80)).found  # too quiet to matter
    # Wall-to-wall distorted noise music: no quiet moments, so its noise is the music, not hiss.
    rng = np.random.default_rng(1)
    assert not measure_hiss(0.3 * rng.standard_normal(20 * SR)).found


def test_prepare_denoises_hissy_song_and_leaves_clean_one(tmp_path):
    hissy = write(tmp_path / "hissy.wav", song_with_quiet_parts(hiss_db=-55))
    clean = write(tmp_path / "clean.wav", song_with_quiet_parts())
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "c").mkdir()
    notes = []
    off = process.prepare(hissy, tmp_path / "a", eq=False, denoise="off")
    on = process.prepare(hissy, tmp_path / "b", eq=False, denoise="auto", notes=notes)
    assert "Hiss found" in notes[0]
    reduction = hf_level_in_gaps(decode(off)) - hf_level_in_gaps(decode(on))
    assert reduction > 6, reduction
    notes = []
    process.prepare(clean, tmp_path / "c", eq=False, denoise="auto", notes=notes)
    assert "No hiss" in notes[0]


def vocal(harsh: float, seconds=20, seed=0):
    rng = np.random.default_rng(seed)
    t = np.arange(seconds * SR) / SR
    voice = sum(np.sin(2 * np.pi * 200 * k * t) / k for k in range(1, 15)) * 0.1
    s_times = np.sin(2 * np.pi * 1 * t) > 0.9
    n = len(t)
    spec = np.fft.rfft(rng.standard_normal(n))
    f = np.fft.rfftfreq(n, 1 / SR)
    spec[(f < 5500) | (f > 9000)] = 0
    ess = np.fft.irfft(spec, n)
    ess /= np.abs(ess).max()
    return voice * (~s_times) + (ess * harsh + voice * 0.3) * s_times


def test_deesser_cuts_only_the_s_sounds(tmp_path):
    from mixmaster.cleanup import deess
    harsh = write(tmp_path / "harsh.wav", vocal(0.15))
    cut = deess(harsh, tmp_path / "harsh.out.wav")
    assert cut > 6
    before, after = measure_sibilance(decode(harsh)), measure_sibilance(decode(tmp_path / "harsh.out.wav"))
    assert after.score_db < before.score_db - 6 and not after.harsh
    smooth = write(tmp_path / "smooth.wav", vocal(0.0))
    assert deess(smooth, tmp_path / "smooth.out.wav") == 0.0
    assert np.abs(decode(smooth) - decode(tmp_path / "smooth.out.wav")).max() < 1e-5  # untouched


def test_sibilance_detection():
    assert measure_sibilance(vocal(0.15)).harsh
    assert not measure_sibilance(vocal(0.0)).harsh
    assert not measure_sibilance(vocal(0.03)).harsh


def _stems(tmp_path, harsh):
    stems = tmp_path / f"stems-{harsh}"
    stems.mkdir()
    t = np.arange(20 * SR) / SR
    write(stems / "vocals.wav", vocal(harsh))
    write(stems / "drums.wav", 0.4 * np.sin(2 * np.pi * 60 * t) * np.exp(-(t % 0.5) * 20))  # kick only
    write(stems / "bass.wav", 0.3 * np.sin(2 * np.pi * 55 * t))
    write(stems / "other.wav", 0.2 * np.sin(2 * np.pi * 330 * t))
    return process.find_stems(stems)


def test_mix_deesses_harsh_vocals_only(tmp_path):
    harsh = _stems(tmp_path, 0.15)
    for d in ("on", "off", "smooth"):
        (tmp_path / d).mkdir()
    with_deess = process.mix_stems(harsh, tmp_path / "on", deess="auto")
    without = process.mix_stems(harsh, tmp_path / "off", deess="off")
    assert any("Harsh" in n for n in with_deess.notes)
    # Sibilance of the vocal part, measured on the mix: lower with the de-esser.
    assert measure_sibilance(decode(with_deess.path)).score_db < measure_sibilance(decode(without.path)).score_db - 3
    smooth = process.mix_stems(_stems(tmp_path, 0.0), tmp_path / "smooth", deess="auto")
    assert any("aren't harsh" in n for n in smooth.notes)


def test_stem_quality_settings_and_reuse(tmp_path, monkeypatch):
    calls = []
    real_run = subprocess.run

    def fake_run(cmd, *a, **k):
        if "demucs" not in cmd:
            return real_run(cmd, *a, **k)
        calls.append(cmd)
        out = Path(cmd[cmd.index("-o") + 1]) / cmd[cmd.index("-n") + 1]
        out.mkdir(parents=True, exist_ok=True)
        for n in process.STEM_NAMES:
            write(out / f"{n}.wav", 0.1 * np.sin(2 * np.pi * 220 * np.arange(SR) / SR))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(process, "demucs_available", lambda: True)
    monkeypatch.setattr(process.subprocess, "run", fake_run)
    song = tmp_path / "song.wav"
    song.write_bytes(b"")
    from mixmaster import cli
    args = cli.build_parser().parse_args(["stems", str(song), "-o", str(tmp_path / "out"), "--stem-quality", "best"])
    stems = cli._get_stems(args, song, tmp_path / "out")
    assert "htdemucs_ft" in calls[0] and calls[0][calls[0].index("--shifts") + 1] == "2"
    info = json.loads((stems["vocals"].parent / "stems.json").read_text())
    assert info == {"model": "htdemucs_ft", "shifts": 2}
    cli._get_stems(args, song, tmp_path / "out")  # same quality: reused
    assert len(calls) == 1
    fast = cli.build_parser().parse_args(["stems", str(song), "-o", str(tmp_path / "out")])
    cli._get_stems(fast, song, tmp_path / "out")  # different quality: split again
    assert len(calls) == 2 and "htdemucs" in calls[1] and "--shifts" not in calls[1]


def test_quick_master_with_deess_on_and_denoise_report(tmp_path):
    from mixmaster.cli import main
    from mixmaster.audio import measure
    song = write(tmp_path / "harsh song.wav", vocal(0.15) + 0.05 * np.sin(2 * np.pi * 110 * np.arange(20 * SR) / SR))
    out = tmp_path / "out"
    assert main(["master", str(song), "-o", str(out), "--lufs", "-14", "--format", "wav", "--no-ab",
                 "--deess", "on"]) == 0
    final = out / "harsh song - final master (-14 LUFS).wav"
    assert abs(measure(final).integrated + 14) < 0.8
    assert measure_sibilance(decode(final)).score_db < measure_sibilance(decode(song)).score_db
