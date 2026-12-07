"""The window: command building always; a real run only where a display is available."""

import os
import shutil
import subprocess
import time

import pytest

from mixmaster import gui
from mixmaster.gui import Settings, build_args


def test_build_args_defaults():
    args = build_args("C:/songs/a b (1).mp3", Settings())
    assert args[:2] == ["all", "C:/songs/a b (1).mp3"]
    assert args[args.index("--vocals") + 1] == "1.5"
    assert args[args.index("--lufs") + 1:args.index("--lufs") + 3] == ["-14", "-10"]
    assert args[args.index("--format") + 1:args.index("--format") + 3] == ["wav", "mp3"]
    assert "--skip-stems" not in args and "--trim" not in args and "--dehum" not in args
    assert args[args.index("--stereo") + 1] == "auto" and "--width" not in args
    assert args[-2:] == ["--artist", "dictature"]


def test_build_args_quick_mode_and_extras():
    s = Settings(mode="master", streaming=False, wav=False, bright=1.5, low=-1, trim=True, dehum="50", artist="")
    args = build_args("x.wav", s)
    assert "--skip-stems" in args and "--vocals" not in args
    assert args[args.index("--lufs") + 1] == "-10" and args[args.index("--lufs") + 2].startswith("--")
    assert args[args.index("--format") + 1] == "mp3"
    assert ["--bright", "1.5"] == args[args.index("--bright"):args.index("--bright") + 2]
    assert ["--low", "-1"] == args[args.index("--low"):args.index("--low") + 2]
    assert "--trim" in args and ["--dehum", "50"] == args[args.index("--dehum"):args.index("--dehum") + 2]
    assert "--artist" not in args


def test_build_args_stereo_options():
    args = build_args("x.wav", Settings(width=1.5))
    assert ["--stereo", "auto"] == args[args.index("--stereo"):args.index("--stereo") + 2]
    assert ["--width", "1.5"] == args[args.index("--width"):args.index("--width") + 2]
    args = build_args("x.wav", Settings(stereo=False, width=1.5))
    assert args[args.index("--stereo") + 1] == "off" and "--width" not in args


def test_build_args_cleanup_and_stem_quality():
    args = build_args("x.wav", Settings())
    assert ["--denoise", "auto", "--deess", "auto"] == args[args.index("--denoise"):args.index("--denoise") + 4]
    assert "--stem-quality" not in args
    args = build_args("x.wav", Settings(cleanup=False, best_stems=True))
    assert args[args.index("--denoise") + 1] == "off" and args[args.index("--deess") + 1] == "off"
    assert ["--stem-quality", "best"] == args[args.index("--stem-quality"):args.index("--stem-quality") + 2]
    assert "--stem-quality" not in build_args("x.wav", Settings(mode="master", best_stems=True))


def test_nothing_ticked_still_makes_something():
    args = build_args("x.wav", Settings(streaming=False, loud=False, wav=False, mp3=False))
    assert args[args.index("--lufs") + 1] == "-14" and args[args.index("--format") + 1] == "mp3"


def test_settings_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(gui, "SETTINGS_FILE", tmp_path / "s.json")
    Settings(vocals=3.0, artist="x").save()
    loaded = Settings.load()
    assert loaded.vocals == 3.0 and loaded.artist == "x"
    (tmp_path / "s.json").write_text("not json")
    assert Settings.load() == Settings()


def _display():
    try:
        import tkinter as tk
        r = tk.Tk()
        r.destroy()
        return True
    except Exception:
        return False


@pytest.mark.skipif(shutil.which("ffmpeg") is None or not _display(), reason="needs ffmpeg and a display")
def test_window_runs_a_song(tmp_path, monkeypatch):
    import tkinter as tk
    monkeypatch.setattr(gui, "SETTINGS_FILE", tmp_path / "s.json")
    song = tmp_path / "song one.wav"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "aevalsrc='0.5*sin(2*PI*220*t)+0.1*(random(0)-0.5)':s=44100:d=12:c=stereo", str(song)],
                   check=True)
    root = tk.Tk()
    app = gui.App(root)
    app.add_paths([str(song)])
    app.mode.set("master")
    app.loud.set(False)
    app.wav.set(False)
    app.start()
    deadline = time.time() + 180
    while time.time() < deadline and "done" not in app.status.cget("text").lower() \
            and "failed" not in app.status.cget("text").lower():
        root.update()
        time.sleep(0.05)
    status = app.status.cget("text")
    log = app.log.get("1.0", "end")
    root.destroy()
    assert status.startswith("All done"), (status, log)
    out = tmp_path / "song one - mixmaster"
    assert (out / "song one - final master (-14 LUFS).mp3").exists()
    assert "Mastering to -14 LUFS" in log


@pytest.mark.skipif(shutil.which("ffmpeg") is None or not _display(), reason="needs ffmpeg and a display")
def test_split_tab_finds_edits_saves_and_sends(tmp_path, monkeypatch):
    import tkinter as tk
    import numpy as np
    monkeypatch.setattr(gui, "SETTINGS_FILE", tmp_path / "s.json")
    sr = 44100
    rng = np.random.default_rng(3)
    t = np.arange(40 * sr) / sr
    song = (0.3 * np.sin(2 * np.pi * 220 * t) + 0.2 * rng.standard_normal(len(t)) * np.exp(-(t % 0.5) * 30))
    gap = rng.standard_normal(6 * sr) * 0.001
    x = np.concatenate([gap, song, gap, song, gap]).astype(np.float32)
    rec = tmp_path / "gig.wav"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "f32le", "-ar", str(sr), "-ac", "1", "-i", "-",
                    str(rec)], input=x.tobytes(), check=True)

    root = tk.Tk()
    app = gui.App(root)
    tab = app.split_tab
    tab.path.set(str(rec))
    tab.min_song.set(20)

    def wait(cond, secs=120):
        end = time.time() + secs
        while time.time() < end and not cond():
            root.update()
            time.sleep(0.05)

    tab.find()
    wait(lambda: not tab.busy)
    rows = tab.table.get_children()
    assert len(rows) == 2, tab.status.cget("text")
    tab.table.selection_set(rows[0])
    tab.on_select()
    tab.e_name.set("Our Land")
    tab.update_row()
    tab.fmt.set("mp3")
    tab.save()
    wait(lambda: not tab.busy)
    status = tab.status.cget("text")
    out = tmp_path / "gig - songs"
    assert (out / "01 - Our Land.mp3").exists(), (status, tab.out.get("1.0", "end"))
    assert (out / "02 - Song 2.mp3").exists()
    assert "Our Land" in tab.out.get("1.0", "end")
    tab.send()
    assert any(p.endswith("01 - Our Land.mp3") for p in app.songs.get(0, "end"))
    root.destroy()
