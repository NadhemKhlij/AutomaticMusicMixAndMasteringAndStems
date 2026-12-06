"""Session splitting on a generated rehearsal: 3 songs, a talk break, silences."""

import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from mixmaster import session as ss
from mixmaster.cli import main

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
SR = 44100
C_MAJOR = [261.63, 329.63, 392.0, 130.81]
A_MINOR = [220.0, 261.63, 329.63, 110.0]
E_MAJOR = [329.63, 415.30, 493.88, 164.81]
# (start, end) in seconds of each song in the generated file
TRUTH = [(3, 73), (107, 187), (195, 260)]


def _song(rng, sec, bpm, freqs):
    t = np.arange(int(sec * SR)) / SR
    tones = sum(np.sin(2 * np.pi * f * t) for f in freqs) / len(freqs) * 0.3
    clicks = rng.standard_normal(len(t)) * np.exp(-(t % (60 / bpm)) * 40) * 0.4
    return tones + clicks


def _talk(rng, sec):
    t = np.arange(int(sec * SR)) / SR
    return rng.standard_normal(len(t)) * 0.02 * (np.sin(2 * np.pi * 3 * t) > 0.3)


@pytest.fixture(scope="module")
def rehearsal(tmp_path_factory):
    rng = np.random.default_rng(7)
    quiet = lambda s: rng.standard_normal(int(s * SR)) * 0.001  # noqa: E731
    x = np.concatenate([quiet(3), _song(rng, 70, 120, C_MAJOR), quiet(8), _talk(rng, 20), quiet(6),
                        _song(rng, 80, 90, A_MINOR), quiet(8), _song(rng, 65, 140, E_MAJOR), quiet(4)])
    stereo = np.stack([x, 0.8 * x + 0.05 * rng.standard_normal(len(x))], axis=1).astype(np.float32)
    path = tmp_path_factory.mktemp("sess") / "rehearsal (live) 05.12.mp3"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", "-",
                    "-b:a", "192k", str(path)], input=stereo.tobytes(), check=True)
    return path


def test_finds_the_songs_and_skips_the_talk(rehearsal):
    det = ss.detect(rehearsal, min_song=45)
    assert len(det.cuts) == 3
    for cut, (s, e) in zip(det.cuts, TRUTH):
        # The cut starts just before the music and ends a short tail after it.
        assert -1.5 < cut.start - s <= 0.5 and 0 <= cut.end - e < 3.0, (cut, s, e)


def test_descriptions(rehearsal):
    expected = [(120, "C major"), (90, "A minor"), (140, "E major")]
    for (s, e), (bpm, key) in zip(TRUTH, expected):
        d = ss.describe(rehearsal, ss.Cut("x", s, e))
        assert d.tempo_bpm and abs(d.tempo_bpm - bpm) / bpm < 0.03, d
        assert d.key == key, d
        assert d.stereo == "stereo"


def test_time_parsing_and_cut_file(tmp_path):
    assert ss.parse_time("245") == 245 and ss.parse_time("4:05") == 245 and ss.parse_time("1:04:05.5") == 3845.5
    assert ss.fmt_cut(3845.5) == "1:04:05.5" and ss.fmt_cut(65) == "1:05.0"
    cuts = [ss.Cut("Bull Riding", 3, 73.5), ss.Cut("Ça va", 107, 187)]
    f = tmp_path / "cuts.csv"
    ss.write_cuts(cuts, f)
    assert ss.read_cuts(f) == cuts
    f.write_text("name;start;end\nOur land;1:00;2:30\n", encoding="utf-8")  # French Excel style
    assert ss.read_cuts(f) == [ss.Cut("Our land", 60, 150)]
    f.write_text("a,2:00,1:00\n", encoding="utf-8")
    with pytest.raises(ValueError):
        ss.read_cuts(f)
    assert ss.safe_name('a/b:c*?"<>|.') == "abc"


def test_cli_split_then_resplit_with_edited_cuts(rehearsal, tmp_path):
    out = tmp_path / "out"
    assert main(["split", str(rehearsal), "-o", str(out), "--min-song", "45", "--format", "mp3"]) == 0
    names = sorted(p.name for p in out.iterdir())
    assert names == ["01 - Song 1.mp3", "02 - Song 2.mp3", "03 - Song 3.mp3", "cuts.csv", "extras", "songs.json",
                     "songs.txt"]
    assert len(list((out / "extras" / "cut previews").iterdir())) == 6
    text = (out / "songs.txt").read_text(encoding="utf-8")
    assert "~120 BPM" in text and "likely A minor" in text

    edited = tmp_path / "my cuts.csv"
    edited.write_text("name,start,end\nBull Riding,0:03,1:13\nOur land,3:15,4:20\n", encoding="utf-8")
    out2 = tmp_path / "out2"
    assert main(["split", str(rehearsal), "-o", str(out2), "--cuts", str(edited), "--no-previews"]) == 0
    assert (out2 / "01 - Bull Riding.wav").exists() and (out2 / "02 - Our land.wav").exists()
    length = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                   str(out2 / "02 - Our land.wav")], capture_output=True, text=True).stdout)
    assert abs(length - 65) < 0.2
