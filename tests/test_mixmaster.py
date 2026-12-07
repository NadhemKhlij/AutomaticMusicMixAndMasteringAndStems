"""End-to-end tests on short generated audio. Needs ffmpeg on PATH."""

import shutil
import subprocess
from pathlib import Path

import pytest

from mixmaster.analyze import analyze
from mixmaster.audio import measure
from mixmaster.cli import main
from mixmaster.process import STEM_NAMES, ab_clip, mix_stems

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def make(path: Path, expr: str, seconds: int = 30) -> Path:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"aevalsrc='{expr}':s=44100:d={seconds}:c=stereo", "-c:a", "pcm_f32le", str(path)],
                   check=True)
    return path


# A busy "song": chords plus noise, pushed 6 dB past full scale so it clips.
LOUD = "2*(0.5*sin(2*PI*110*t)+0.4*sin(2*PI*277*t)+0.3*sin(2*PI*1650*t))*(0.6+0.4*sin(2*PI*0.5*t))+0.2*(random(0)-0.5)"


@pytest.fixture
def loud_song(tmp_path):
    return make(tmp_path / "loud.wav", LOUD)


def test_analyze_finds_clipping_and_no_hum(loud_song):
    rep = analyze(loud_song)
    assert rep.samples_over_full_scale > 0
    assert rep.loudness.true_peak > 0
    assert not any(v > 10 for f, v in rep.hum_db.items() if f in (50, 60))
    assert any("full scale" in f for f in rep.findings)


def test_analyze_finds_hum(tmp_path):
    song = make(tmp_path / "hum.wav", "0.3*(random(0)-0.5)+0.05*sin(2*PI*50*t)+0.03*sin(2*PI*100*t)")
    rep = analyze(song)
    assert rep.hum_db[50] > 10


def test_master_hits_targets_without_clipping(loud_song, tmp_path):
    out = tmp_path / "out"
    assert main(["master", str(loud_song), "-o", str(out), "--lufs", "-14", "-10"]) == 0
    files = {
        -14: [out / f"loud - final master (-14 LUFS).{e}" for e in ("wav", "mp3")],
        -10: [out / "extras" / f"loud - master -10 LUFS.{e}" for e in ("wav", "mp3")],
    }
    for t, paths in files.items():
        for f in paths:
            m = measure(f)
            assert abs(m.integrated - t) <= 0.8, (f, m)
            assert m.true_peak <= -0.9, (f, m)
    assert (out / "extras" / "loud - A-B original vs master.mp3").exists()
    # The song folder holds only the final master; everything else is in extras.
    assert sorted(p.name for p in out.iterdir()) == ["extras", "loud - final master (-14 LUFS).mp3",
                                                     "loud - final master (-14 LUFS).wav"]
    assert loud_song.exists()  # original untouched


def test_mix_from_existing_stems(tmp_path):
    stems = tmp_path / "stems"
    stems.mkdir()
    exprs = {
        "vocals": "0.3*sin(2*PI*440*t)*(0.5+0.5*sin(2*PI*0.3*t))",
        "drums": "0.6*(random(0)-0.5)*exp(-20*mod(t,0.5))",
        "bass": "0.4*sin(2*PI*55*t)",
        "other": "0.3*sin(2*PI*220*t)+0.2*sin(2*PI*330*t)",
    }
    for n in STEM_NAMES:
        make(stems / f"{n}.wav", exprs[n], 20)
    song = make(tmp_path / "song.wav", "+".join(exprs.values()), 20)
    out = tmp_path / "out"
    rc = main(["mix", str(song), "-o", str(out), "--stems", str(stems), "--lufs", "-14", "--format", "wav",
               "--vocals", "2"])
    assert rc == 0
    m = measure(out / "song - final master (-14 LUFS).wav")
    assert abs(m.integrated + 14) <= 0.8 and m.true_peak <= -0.9


def test_mix_flags_empty_stem(tmp_path):
    stems = {}
    for n in STEM_NAMES:
        expr = "0.0001*sin(2*PI*55*t)" if n == "bass" else "0.3*sin(2*PI*330*t)"
        stems[n] = make(tmp_path / f"{n}.wav", expr, 10)
    info = mix_stems(stems, tmp_path)
    assert any("bass" in n for n in info.notes)


def test_ab_clip_is_level_matched(loud_song, tmp_path):
    quiet = tmp_path / "quiet.wav"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(loud_song), "-af", "volume=-12dB",
                    str(quiet)], check=True)
    dst = ab_clip(loud_song, quiet, tmp_path / "ab.wav", seconds=10)
    a = measure(dst, "atrim=0:10")
    b = measure(dst, "atrim=11:21")
    assert abs(a.integrated - b.integrated) < 1.0


def test_all_quick_mode_layout_and_mono_note(tmp_path):
    song = make(tmp_path / "mono.wav", "0.4*sin(2*PI*220*t)+0.1*(random(0)-0.5)|0.4*sin(2*PI*220*t)+0.1*(random(0)-0.5)", 15)
    out = tmp_path / "out"
    assert main(["all", str(song), "-o", str(out), "--skip-stems", "--format", "mp3", "--no-ab"]) == 0
    assert (out / "mono - final master (-14 LUFS).mp3").exists()
    assert (out / "extras" / "mono - master -10 LUFS.mp3").exists()
    report = (out / "extras" / "report.txt").read_text(encoding="utf-8")
    assert "mono" in report


def _mono_stems(tmp_path):
    stems = tmp_path / "stems"
    stems.mkdir()
    exprs = {
        "vocals": "0.3*sin(2*PI*440*t)*(0.5+0.5*sin(2*PI*0.3*t))",
        "drums": "0.6*(random(0)-0.5)*exp(-20*mod(t,0.5))+0.4*sin(2*PI*60*t)*exp(-30*mod(t,0.5))",
        "bass": "0.4*sin(2*PI*55*t)",
        "other": "0.25*sin(2*PI*220*t)+0.2*sin(2*PI*330*t)+0.15*sin(2*PI*1320*t)+0.05*(random(1)-0.5)",
    }
    for n in STEM_NAMES:
        # Same signal on both channels = a mono recording.
        make(stems / f"{n}.wav", f"{exprs[n]}|{exprs[n]}", 15)
    return stems


def test_mono_stems_get_a_mono_safe_stereo_image(tmp_path):
    from mixmaster.process import find_stems, mix_stems, stereo_stats
    stems = find_stems(_mono_stems(tmp_path))
    for d in "abc":
        (tmp_path / d).mkdir()
    flat = mix_stems(stems, tmp_path / "a")
    wide = mix_stems(stems, tmp_path / "b", widen=True)
    assert stereo_stats(flat.path)["correlation"] > 0.99
    st = wide.stereo
    assert 0.5 < st["correlation"] < 0.97, st
    assert st["mono_drop_db"] > -1.5, st  # still fine in mono
    assert st["side_db"] < -6, st
    wider = mix_stems(stems, tmp_path / "c", widen=True, width=2)
    assert wider.stereo["correlation"] < st["correlation"]
    # Low end stays centred: below 150 Hz left and right are the same.
    import numpy as np
    from mixmaster.audio import decode
    x = decode(wide.path).astype(np.float64)
    spec_side = np.abs(np.fft.rfft(x[:, 0] - x[:, 1]))
    spec_mid = np.abs(np.fft.rfft(x[:, 0] + x[:, 1]))
    f = np.fft.rfftfreq(len(x), 1 / 44100)
    low = (f > 30) & (f < 150)
    assert spec_side[low].sum() < 0.05 * spec_mid[low].sum()


def test_mix_command_widens_only_mono_songs(tmp_path):
    stems = _mono_stems(tmp_path)
    mono_song = make(tmp_path / "mono.wav", "0.3*sin(2*PI*220*t)|0.3*sin(2*PI*220*t)", 15)
    stereo_song = make(tmp_path / "stereo.wav", "0.3*sin(2*PI*220*t)|0.3*sin(2*PI*331*t)", 15)
    for song, expect_wide in ((mono_song, True), (stereo_song, False)):
        out = tmp_path / f"out-{song.stem}"
        assert main(["mix", str(song), "-o", str(out), "--stems", str(stems), "--lufs", "-14", "--format", "wav",
                     "--no-ab"]) == 0
        x = measure(out / f"{song.stem} - final master (-14 LUFS).wav")
        from mixmaster.process import stereo_stats
        corr = stereo_stats(out / f"{song.stem} - final master (-14 LUFS).wav")["correlation"]
        assert (corr < 0.97) == expect_wide, (song, corr)
        assert x.true_peak <= -0.9
    out = tmp_path / "forced-off"
    assert main(["mix", str(mono_song), "-o", str(out), "--stems", str(stems), "--lufs", "-14", "--format", "wav",
                 "--no-ab", "--stereo", "off"]) == 0
    from mixmaster.process import stereo_stats
    assert stereo_stats(out / "mono - final master (-14 LUFS).wav")["correlation"] > 0.99
