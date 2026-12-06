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
