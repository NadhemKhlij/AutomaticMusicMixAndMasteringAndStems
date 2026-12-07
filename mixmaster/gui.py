"""A small window for mixmaster: pick songs, set sliders, press Go.

Start it with `python -m mixmaster.gui`, `mixmaster-app`, or by double-clicking mixmaster-app.bat on Windows.
It runs the same command line tool underneath, one song at a time, and shows its progress.
"""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import sys
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

SETTINGS_FILE = Path.home() / ".mixmaster-app.json"
AUDIO_TYPES = (".mp3", ".wav", ".flac", ".m4a", ".aiff", ".aif", ".ogg", ".opus", ".wma")
STEMS = ("vocals", "drums", "bass", "other")


@dataclass
class Settings:
    """Everything the window lets you choose. Saved between runs."""
    mode: str = "full"  # "full" = report, master, stems and a new mix; "master" = report and master only
    vocals: float = 1.5
    drums: float = 0.0
    bass: float = 0.0
    other: float = 0.0
    bright: float = 0.0
    low: float = 0.0
    streaming: bool = True  # -14 LUFS
    loud: bool = True  # -10 LUFS
    wav: bool = True
    mp3: bool = True
    trim: bool = False
    dehum: str = "off"  # off, 50, 60
    redo_stems: bool = False
    stereo: bool = True  # rebuild stereo for mono songs
    cleanup: bool = True  # de-noise and de-ess, each only when measured
    best_stems: bool = False  # slower, cleaner stem model
    width: float = 1.0
    artist: str = "dictature"
    last_folder: str = ""
    songs: list[str] = field(default_factory=list)

    @classmethod
    def load(cls) -> "Settings":
        try:
            data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
            return cls(**known)
        except (OSError, ValueError, TypeError):
            return cls()

    def save(self) -> None:
        try:
            SETTINGS_FILE.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        except OSError:
            pass


def build_args(song: str, s: Settings) -> list[str]:
    """The mixmaster command line for one song with these settings."""
    args = ["all", song]
    if s.mode == "master":
        args.append("--skip-stems")
    else:
        for name in STEMS:
            args += [f"--{name}", f"{getattr(s, name):g}"]
        if s.redo_stems:
            args.append("--redo-stems")
        args += ["--stereo", "auto" if s.stereo else "off"]
        if s.best_stems:
            args += ["--stem-quality", "best"]
        if s.stereo and s.width != 1.0:
            args += ["--width", f"{s.width:g}"]
    targets = [t for t, on in ((-14, s.streaming), (-10, s.loud)) if on] or [-14]
    args += ["--lufs", *[str(t) for t in targets]]
    formats = [f for f, on in (("wav", s.wav), ("mp3", s.mp3)) if on] or ["mp3"]
    args += ["--format", *formats]
    if s.bright:
        args += ["--bright", f"{s.bright:g}"]
    if s.low:
        args += ["--low", f"{s.low:g}"]
    if s.trim:
        args.append("--trim")
    mode = "auto" if s.cleanup else "off"
    args += ["--denoise", mode, "--deess", mode]
    if s.dehum in ("50", "60"):
        args += ["--dehum", s.dehum]
    if s.artist.strip():
        args += ["--artist", s.artist.strip()]
    return args


def output_folder(song: str) -> Path:
    p = Path(song)
    return p.parent / f"{p.stem} - mixmaster"


def open_folder(path: Path) -> None:
    if sys.platform.startswith("win"):
        os.startfile(path)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


_PROGRESS = re.compile(r"\d+%\|")  # Demucs/tqdm progress bars


class App:
    def __init__(self, root) -> None:
        import tkinter as tk
        from tkinter import ttk

        self.tk, self.ttk = tk, ttk
        self.root = root
        self.s = Settings.load()
        self.proc: subprocess.Popen | None = None
        self.stop_requested = False
        self.msgs: queue.Queue = queue.Queue()
        self.done_folders: list[Path] = []

        root.title("mixmaster: stems, mix and master")
        root.minsize(780, 660)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.tabs = ttk.Notebook(root)
        self.tabs.pack(fill="both", expand=True)
        main = ttk.Frame(self.tabs, padding=12)
        self.tabs.add(main, text="Mix & master")
        self.split_tab = SplitTab(self)
        self.tabs.add(self.split_tab.frame, text="Split a session")

        # --- Songs
        box = ttk.LabelFrame(main, text="1. Songs", padding=8)
        box.pack(fill="x")
        self.songs = tk.Listbox(box, height=5, selectmode="extended")
        self.songs.pack(side="left", fill="both", expand=True)
        for song in self.s.songs:
            if Path(song).exists():
                self.songs.insert("end", song)
        btns = ttk.Frame(box)
        btns.pack(side="left", padx=(8, 0), fill="y")
        for text, cmd in (("Add songs...", self.add_songs), ("Add folder...", self.add_folder),
                          ("Remove", self.remove_songs), ("Clear", lambda: self.songs.delete(0, "end"))):
            ttk.Button(btns, text=text, command=cmd, width=14).pack(pady=2)

        # --- What to make
        box = ttk.LabelFrame(main, text="2. What to make", padding=8)
        box.pack(fill="x", pady=(10, 0))
        self.mode = tk.StringVar(value=self.s.mode)
        ttk.Radiobutton(box, text="Full: stems + new mix + master (about 5 min per song)", value="full",
                        variable=self.mode, command=self.update_state).grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Radiobutton(box, text="Quick: clean and master the song as it is (about 2 min)", value="master",
                        variable=self.mode, command=self.update_state).grid(row=1, column=0, columnspan=3, sticky="w")
        self.streaming = tk.BooleanVar(value=self.s.streaming)
        self.loud = tk.BooleanVar(value=self.s.loud)
        self.wav = tk.BooleanVar(value=self.s.wav)
        self.mp3 = tk.BooleanVar(value=self.s.mp3)
        ttk.Label(box, text="Loudness:").grid(row=2, column=0, sticky="w", pady=(6, 0))
        ttk.Checkbutton(box, text="Streaming (-14 LUFS)", variable=self.streaming).grid(row=2, column=1, sticky="w",
                                                                                        pady=(6, 0))
        ttk.Checkbutton(box, text="Loud (-10 LUFS)", variable=self.loud).grid(row=2, column=2, sticky="w", pady=(6, 0))
        ttk.Label(box, text="Files:").grid(row=3, column=0, sticky="w")
        ttk.Checkbutton(box, text="WAV (best quality)", variable=self.wav).grid(row=3, column=1, sticky="w")
        ttk.Checkbutton(box, text="MP3 320k (to share)", variable=self.mp3).grid(row=3, column=2, sticky="w")

        # --- Sound
        box = ttk.LabelFrame(main, text="3. Sound (dB, 0 = default)", padding=8)
        box.pack(fill="x", pady=(10, 0))
        self.sliders = {}
        rows = [("vocals", "Vocals"), ("drums", "Drums"), ("bass", "Bass"), ("other", "Guitars / keys"),
                ("bright", "Brightness"), ("low", "Low end")]
        for i, (key, label) in enumerate(rows):
            r, c = divmod(i, 2)
            var = tk.DoubleVar(value=getattr(self.s, key))
            lo, hi = (-6, 6) if key in STEMS else (-3, 3)
            ttk.Label(box, text=label, width=14).grid(row=r, column=c * 3, sticky="w")
            scale = ttk.Scale(box, from_=lo, to=hi, variable=var, length=180,
                              command=lambda _v, k=key: self.show_value(k))
            scale.grid(row=r, column=c * 3 + 1, sticky="we", padx=4)
            val = ttk.Label(box, width=6)
            val.grid(row=r, column=c * 3 + 2, sticky="w", padx=(0, 16))
            self.sliders[key] = (var, scale, val)
            self.show_value(key)
        ttk.Button(box, text="Reset", command=self.reset_sound).grid(row=3, column=0, sticky="w", pady=(6, 0))

        # --- Extras
        box = ttk.LabelFrame(main, text="4. Extras", padding=8)
        box.pack(fill="x", pady=(10, 0))
        self.trim = tk.BooleanVar(value=self.s.trim)
        self.redo = tk.BooleanVar(value=self.s.redo_stems)
        self.dehum = tk.StringVar(value=self.s.dehum)
        self.artist = tk.StringVar(value=self.s.artist)
        ttk.Checkbutton(box, text="Cut silence at start/end", variable=self.trim).grid(row=0, column=0, sticky="w")
        self.redo_box = ttk.Checkbutton(box, text="Split stems again", variable=self.redo)
        self.redo_box.grid(row=0, column=1, sticky="w", padx=12)
        ttk.Label(box, text="Remove hum:").grid(row=0, column=2, sticky="e")
        ttk.Combobox(box, textvariable=self.dehum, values=("off", "50", "60"), width=5,
                     state="readonly").grid(row=0, column=3, sticky="w", padx=4)
        ttk.Label(box, text="Artist:").grid(row=0, column=4, sticky="e", padx=(12, 0))
        ttk.Entry(box, textvariable=self.artist, width=16).grid(row=0, column=5, sticky="w", padx=4)
        self.stereo = tk.BooleanVar(value=self.s.stereo)
        self.width = tk.DoubleVar(value=self.s.width)
        self.stereo_box = ttk.Checkbutton(box, text="Make mono songs stereo", variable=self.stereo,
                                          command=self.update_state)
        self.stereo_box.grid(row=1, column=0, sticky="w", pady=(6, 0))
        ttk.Label(box, text="Width:").grid(row=1, column=1, sticky="e", pady=(6, 0))
        self.width_scale = ttk.Scale(box, from_=0.25, to=2.0, variable=self.width, length=140,
                                     command=lambda _v: self.show_width())
        self.width_scale.grid(row=1, column=2, columnspan=2, sticky="w", pady=(6, 0))
        self.width_label = ttk.Label(box, width=6)
        self.width_label.grid(row=1, column=4, sticky="w", pady=(6, 0))
        self.show_width()
        self.cleanup = tk.BooleanVar(value=self.s.cleanup)
        self.best = tk.BooleanVar(value=self.s.best_stems)
        ttk.Checkbutton(box, text="Remove hiss and harsh 's' (only when measured)",
                        variable=self.cleanup).grid(row=2, column=0, columnspan=3, sticky="w", pady=(6, 0))
        self.best_box = ttk.Checkbutton(box, text="Cleaner stems (about 8x slower)", variable=self.best)
        self.best_box.grid(row=2, column=3, columnspan=3, sticky="w", pady=(6, 0))

        # --- Go
        bar = ttk.Frame(main)
        bar.pack(fill="x", pady=(10, 4))
        self.go_btn = ttk.Button(bar, text="Go", command=self.start)
        self.go_btn.pack(side="left")
        self.stop_btn = ttk.Button(bar, text="Stop", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left", padx=6)
        self.open_btn = ttk.Button(bar, text="Open results", command=self.open_results, state="disabled")
        self.open_btn.pack(side="left")
        self.status = ttk.Label(bar, text="Add a song, then press Go. Nothing is uploaded.")
        self.status.pack(side="left", padx=12)
        self.bar = ttk.Progressbar(main, mode="determinate", maximum=100)
        self.bar.pack(fill="x")

        self.log = tk.Text(main, height=10, wrap="word", state="disabled", font=("Consolas", 9))
        self.log.pack(fill="both", expand=True, pady=(6, 0))
        self.update_state()
        root.after(100, self.poll)

    # ---------------------------------------------------------------- UI helpers

    def show_value(self, key: str) -> None:
        var, _scale, label = self.sliders[key]
        v = round(var.get() * 2) / 2  # half-dB steps
        var.set(v)
        label.config(text=f"{v:+.1f}")

    def reset_sound(self) -> None:
        defaults = Settings()
        for key, (var, _s, _l) in self.sliders.items():
            var.set(getattr(defaults, key))
            self.show_value(key)

    def update_state(self) -> None:
        full = self.mode.get() == "full"
        for key in STEMS:
            self.sliders[key][1].state(["!disabled"] if full else ["disabled"])
        self.redo_box.state(["!disabled"] if full else ["disabled"])
        self.stereo_box.state(["!disabled"] if full else ["disabled"])
        self.best_box.state(["!disabled"] if full else ["disabled"])
        on = full and self.stereo.get()
        self.width_scale.state(["!disabled"] if on else ["disabled"])

    def show_width(self) -> None:
        v = round(self.width.get() * 4) / 4
        self.width.set(v)
        self.width_label.config(text=f"{v * 100:.0f}%")

    def add_songs(self) -> None:
        from tkinter import filedialog
        files = filedialog.askopenfilenames(
            title="Choose songs", initialdir=self.s.last_folder or None,
            filetypes=[("Audio", " ".join(f"*{e}" for e in AUDIO_TYPES)), ("All files", "*.*")])
        self.add_paths(files)

    def add_folder(self) -> None:
        from tkinter import filedialog
        folder = filedialog.askdirectory(title="Choose a folder of songs", initialdir=self.s.last_folder or None)
        if folder:
            files = sorted(str(p) for p in Path(folder).iterdir() if p.suffix.lower() in AUDIO_TYPES)
            self.add_paths(files)

    def add_paths(self, files) -> None:
        current = set(self.songs.get(0, "end"))
        for f in files:
            f = os.path.normpath(f)
            if f not in current:
                self.songs.insert("end", f)
                current.add(f)
            self.s.last_folder = os.path.dirname(f)

    def remove_songs(self) -> None:
        for i in reversed(self.songs.curselection()):
            self.songs.delete(i)

    def write(self, text: str, replace_last: bool = False) -> None:
        self.log.config(state="normal")
        if replace_last:
            self.log.delete("end-2l linestart", "end-1c")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.config(state="disabled")

    def collect(self) -> Settings:
        s = self.s
        s.mode = self.mode.get()
        for key, (var, _s, _l) in self.sliders.items():
            setattr(s, key, round(var.get() * 2) / 2)
        s.streaming, s.loud = self.streaming.get(), self.loud.get()
        s.wav, s.mp3 = self.wav.get(), self.mp3.get()
        s.trim, s.redo_stems = self.trim.get(), self.redo.get()
        s.stereo, s.width = self.stereo.get(), round(self.width.get() * 4) / 4
        s.cleanup, s.best_stems = self.cleanup.get(), self.best.get()
        s.dehum, s.artist = self.dehum.get(), self.artist.get()
        s.songs = list(self.songs.get(0, "end"))
        return s

    # ---------------------------------------------------------------- running

    def start(self) -> None:
        songs = list(self.songs.get(0, "end"))
        if not songs:
            self.status.config(text="Add at least one song first.")
            return
        s = self.collect()
        s.save()
        self.go_btn.state(["disabled"])
        self.stop_btn.state(["!disabled"])
        self.open_btn.state(["disabled"])
        self.stop_requested = False
        self.done_folders = []
        self.bar.config(value=0)
        threading.Thread(target=self.worker, args=(songs, s), daemon=True).start()

    def worker(self, songs: list[str], s: Settings) -> None:
        env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
        failed = 0
        for n, song in enumerate(songs, 1):
            if self.stop_requested:
                break
            self.msgs.put(("song", n, len(songs), song))
            cmd = [sys.executable, "-m", "mixmaster", *build_args(song, s)]
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                                             creationflags=flags)
            except OSError as e:
                self.msgs.put(("line", f"Could not start: {e}"))
                failed += 1
                continue
            buf = b""
            assert self.proc.stdout
            while True:
                chunk = self.proc.stdout.read1(4096) if hasattr(self.proc.stdout, "read1") else self.proc.stdout.read(1)
                if not chunk:
                    break
                buf += chunk
                parts = re.split(rb"[\r\n]", buf)
                buf = parts.pop()
                for p in parts:
                    if p.strip():
                        self.msgs.put(("line", p.decode("utf-8", "replace")))
            if buf.strip():
                self.msgs.put(("line", buf.decode("utf-8", "replace")))
            rc = self.proc.wait()
            if rc == 0:
                self.done_folders.append(output_folder(song))
            elif not self.stop_requested:
                failed += 1
                self.msgs.put(("line", f"!! {Path(song).name} failed (code {rc})."))
        self.proc = None
        self.msgs.put(("done", len(songs), failed, self.stop_requested))

    def stop(self) -> None:
        self.stop_requested = True
        proc = self.proc
        if proc and proc.poll() is None:
            if sys.platform.startswith("win"):
                # Also stop Demucs and ffmpeg started by the tool.
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            else:
                proc.terminate()
        self.status.config(text="Stopping...")

    def poll(self) -> None:
        last_was_progress = False
        try:
            while True:
                msg = self.msgs.get_nowait()
                kind = msg[0]
                if kind == "song":
                    _, n, total, song = msg
                    self.status.config(text=f"Song {n} of {total}: {Path(song).name}")
                    self.bar.config(value=100 * (n - 1) / total)
                    self.write(f"\n===== {Path(song).name} =====")
                    last_was_progress = False
                elif kind == "line":
                    line = msg[1]
                    is_progress = bool(_PROGRESS.search(line))
                    self.write(line.rstrip(), replace_last=is_progress and last_was_progress)
                    last_was_progress = is_progress
                elif kind == "done":
                    _, total, failed, stopped = msg
                    self.bar.config(value=100)
                    if stopped:
                        text = "Stopped."
                    elif failed:
                        text = f"Done, but {failed} of {total} failed. See the log."
                    else:
                        text = "All done. Press 'Open results'."
                    self.status.config(text=text)
                    self.go_btn.state(["!disabled"])
                    self.stop_btn.state(["disabled"])
                    if self.done_folders:
                        self.open_btn.state(["!disabled"])
        except queue.Empty:
            pass
        self.root.after(100, self.poll)

    def open_results(self) -> None:
        for folder in self.done_folders[:3]:
            if folder.exists():
                open_folder(folder)

    def on_close(self) -> None:
        self.collect().save()
        self.stop()
        self.root.destroy()


class SplitTab:
    """Cut a long recording into songs: find them, check and edit the list, then save and describe them."""

    def __init__(self, app: "App") -> None:
        import tkinter as tk
        from tkinter import ttk
        self.app, self.tk, self.ttk = app, tk, ttk
        self.frame = f = ttk.Frame(app.tabs, padding=12)
        self.msgs: queue.Queue = queue.Queue()
        self.busy = False
        self.saved: list[Path] = []
        self.folder: Path | None = None

        box = ttk.LabelFrame(f, text="1. Session recording", padding=8)
        box.pack(fill="x")
        self.path = tk.StringVar()
        ttk.Entry(box, textvariable=self.path).pack(side="left", fill="x", expand=True)
        ttk.Button(box, text="Choose...", command=self.choose).pack(side="left", padx=(8, 0))

        box = ttk.LabelFrame(f, text="2. Find the songs", padding=8)
        box.pack(fill="x", pady=(10, 0))
        self.gap_db = tk.DoubleVar(value=18.0)
        self.min_song = tk.IntVar(value=60)
        self.min_gap = tk.DoubleVar(value=4.0)
        ttk.Label(box, text="Gaps are quieter than the music by").grid(row=0, column=0, sticky="w")
        ttk.Spinbox(box, from_=6, to=40, increment=2, textvariable=self.gap_db, width=5).grid(row=0, column=1, padx=4)
        ttk.Label(box, text="dB (lower = finds more gaps)").grid(row=0, column=2, sticky="w")
        ttk.Label(box, text="Shortest song").grid(row=1, column=0, sticky="w")
        ttk.Spinbox(box, from_=10, to=600, increment=10, textvariable=self.min_song, width=5).grid(row=1, column=1,
                                                                                                   padx=4)
        ttk.Label(box, text="s (shorter = talk, skipped)   Shortest gap").grid(row=1, column=2, sticky="w")
        ttk.Spinbox(box, from_=1, to=30, increment=1, textvariable=self.min_gap, width=4).grid(row=1, column=3, padx=4)
        ttk.Label(box, text="s").grid(row=1, column=4, sticky="w")
        self.find_btn = ttk.Button(box, text="Find songs", command=self.find)
        self.find_btn.grid(row=0, column=5, rowspan=2, padx=(20, 0))

        box = ttk.LabelFrame(f, text="3. Check the list: click a song to rename it or move its cuts", padding=8)
        box.pack(fill="both", expand=True, pady=(10, 0))
        cols = ("n", "name", "start", "end", "length")
        self.table = ttk.Treeview(box, columns=cols, show="headings", height=7, selectmode="browse")
        for c, w, t in zip(cols, (40, 260, 90, 90, 80), ("#", "Name", "Start", "End", "Length")):
            self.table.heading(c, text=t)
            self.table.column(c, width=w, anchor="w")
        self.table.pack(fill="both", expand=True)
        self.table.bind("<<TreeviewSelect>>", self.on_select)
        edit = ttk.Frame(box)
        edit.pack(fill="x", pady=(6, 0))
        self.e_name, self.e_start, self.e_end = tk.StringVar(), tk.StringVar(), tk.StringVar()
        ttk.Label(edit, text="Name").pack(side="left")
        ttk.Entry(edit, textvariable=self.e_name, width=20).pack(side="left", padx=4)
        ttk.Label(edit, text="Start").pack(side="left")
        ttk.Entry(edit, textvariable=self.e_start, width=8).pack(side="left", padx=4)
        ttk.Label(edit, text="End").pack(side="left")
        ttk.Entry(edit, textvariable=self.e_end, width=8).pack(side="left", padx=4)
        ttk.Button(edit, text="Update", command=self.update_row).pack(side="left", padx=4)
        ttk.Button(edit, text="Add", command=self.add_row).pack(side="left")
        ttk.Button(edit, text="Remove", command=self.remove_row).pack(side="left", padx=4)

        bar = ttk.Frame(f)
        bar.pack(fill="x", pady=(10, 4))
        self.fmt = tk.StringVar(value="wav")
        ttk.Label(bar, text="Save as").pack(side="left")
        ttk.Combobox(bar, textvariable=self.fmt, values=("wav", "flac", "mp3"), width=5,
                     state="readonly").pack(side="left", padx=4)
        self.save_btn = ttk.Button(bar, text="Save songs + descriptions", command=self.save)
        self.save_btn.pack(side="left", padx=6)
        self.send_btn = ttk.Button(bar, text="Send to Mix & master", command=self.send, state="disabled")
        self.send_btn.pack(side="left")
        self.open_btn = ttk.Button(bar, text="Open folder", command=self.open, state="disabled")
        self.open_btn.pack(side="left", padx=6)
        self.status = ttk.Label(f, text="Choose a recording, then press Find songs. Nothing is uploaded.")
        self.status.pack(fill="x")
        self.out = tk.Text(f, height=8, wrap="word", state="disabled", font=("Consolas", 9))
        self.out.pack(fill="both", expand=True, pady=(6, 0))
        f.after(100, self.poll)

    # -- helpers
    def say(self, text: str) -> None:
        self.out.config(state="normal")
        self.out.insert("end", text + "\n")
        self.out.see("end")
        self.out.config(state="disabled")

    def choose(self) -> None:
        from tkinter import filedialog
        p = filedialog.askopenfilename(title="Choose the session recording",
                                       initialdir=self.app.s.last_folder or None,
                                       filetypes=[("Audio", " ".join(f"*{e}" for e in AUDIO_TYPES)),
                                                  ("All files", "*.*")])
        if p:
            self.path.set(os.path.normpath(p))

    def cuts(self):
        from .session import Cut, parse_time
        out = []
        for iid in self.table.get_children():
            _n, name, start, end, _l = self.table.item(iid, "values")
            out.append(Cut(name, parse_time(start), parse_time(end)))
        return out

    def fill(self, cuts) -> None:
        from .session import fmt_cut, fmt_time
        self.table.delete(*self.table.get_children())
        for i, c in enumerate(sorted(cuts, key=lambda c: c.start), 1):
            self.table.insert("", "end", values=(i, c.name, fmt_cut(c.start), fmt_cut(c.end), fmt_time(c.length)))

    def on_select(self, _e=None) -> None:
        sel = self.table.selection()
        if sel:
            _n, name, start, end, _l = self.table.item(sel[0], "values")
            self.e_name.set(name)
            self.e_start.set(start)
            self.e_end.set(end)

    def _edited(self):
        from .session import Cut, parse_time
        try:
            start, end = parse_time(self.e_start.get()), parse_time(self.e_end.get())
        except ValueError:
            self.status.config(text="Times look like 4:05 or 1:04:05.5.")
            return None
        if end <= start:
            self.status.config(text="The end must be after the start.")
            return None
        return Cut(self.e_name.get().strip() or "Song", start, end)

    def update_row(self) -> None:
        sel = self.table.selection()
        new = self._edited()
        if not sel or not new:
            return
        idx = self.table.index(sel[0])
        cuts = self.cuts()
        cuts[idx] = new
        self.fill(cuts)

    def add_row(self) -> None:
        new = self._edited()
        if new:
            self.fill(self.cuts() + [new])

    def remove_row(self) -> None:
        sel = self.table.selection()
        if sel:
            self.table.delete(sel[0])
            self.fill(self.cuts())

    def set_busy(self, busy: bool) -> None:
        self.busy = busy
        for b in (self.find_btn, self.save_btn):
            b.state(["disabled"] if busy else ["!disabled"])

    def source(self) -> Path | None:
        p = Path(self.path.get().strip().strip('"'))
        if not self.path.get().strip() or not p.exists():
            self.status.config(text="Choose the recording first.")
            return None
        return p

    # -- work
    def find(self) -> None:
        src = self.source()
        if not src or self.busy:
            return
        self.set_busy(True)
        self.status.config(text="Looking for songs... (about 10 s per hour of recording)")
        args = (src, float(self.gap_db.get()), float(self.min_gap.get()), float(self.min_song.get()))
        threading.Thread(target=self._find, args=args, daemon=True).start()

    def _find(self, src, gap_db, min_gap, min_song) -> None:
        from .session import detect, fmt_time
        try:
            det = detect(src, gap_db=gap_db, min_gap=min_gap, min_song=min_song)
            self.msgs.put(("found", det.cuts, f"{len(det.cuts)} songs found in {fmt_time(det.duration)}. "
                                              "Check them, then press Save."))
        except Exception as e:  # shown to the user, not swallowed
            self.msgs.put(("error", str(e)))

    def save(self) -> None:
        src = self.source()
        if not src or self.busy:
            return
        try:
            cuts = self.cuts()
        except ValueError as e:
            self.status.config(text=str(e))
            return
        if not cuts:
            self.status.config(text="The list is empty: press Find songs or Add.")
            return
        self.set_busy(True)
        self.status.config(text=f"Saving {len(cuts)} songs...")
        threading.Thread(target=self._save, args=(src, cuts, self.fmt.get()), daemon=True).start()

    def _save(self, src, cuts, fmt) -> None:
        from . import session as ss
        try:
            folder = src.parent / f"{src.stem} - songs"
            folder.mkdir(parents=True, exist_ok=True)
            ss.write_cuts(cuts, folder / "cuts.csv")
            files = ss.export(src, cuts, folder, fmt=fmt)
            self.msgs.put(("status", "Making preview clips around each cut..."))
            ss.cut_previews(src, cuts, folder / "extras" / "cut previews")
            descs = []
            for i, c in enumerate(cuts, 1):
                self.msgs.put(("status", f"Describing song {i} of {len(cuts)}..."))
                descs.append(ss.describe(src, c))
            txt, _ = ss.write_descriptions(descs, folder)
            self.msgs.put(("saved", folder, files, txt.read_text(encoding="utf-8")))
        except Exception as e:
            self.msgs.put(("error", str(e)))

    def poll(self) -> None:
        try:
            while True:
                m = self.msgs.get_nowait()
                if m[0] == "found":
                    self.fill(m[1])
                    self.status.config(text=m[2])
                    self.set_busy(False)
                elif m[0] == "status":
                    self.status.config(text=m[1])
                elif m[0] == "saved":
                    _, self.folder, self.saved, text = m
                    self.say(text)
                    self.status.config(text=f"Saved in {self.folder.name}. Cut previews are in extras.")
                    self.send_btn.state(["!disabled"])
                    self.open_btn.state(["!disabled"])
                    self.set_busy(False)
                elif m[0] == "error":
                    self.status.config(text="Something went wrong; see below.")
                    self.say("error: " + m[1])
                    self.set_busy(False)
        except queue.Empty:
            pass
        self.frame.after(100, self.poll)

    def send(self) -> None:
        self.app.add_paths([str(p) for p in self.saved])
        self.app.tabs.select(0)

    def open(self) -> None:
        if self.folder and self.folder.exists():
            open_folder(self.folder)


def main() -> int:
    try:
        import tkinter as tk
    except ImportError:
        print("This Python has no tkinter. Install Python from python.org (tick 'tcl/tk'), or use the "
              "command line: mixmaster --help", file=sys.stderr)
        return 1
    root = tk.Tk()
    App(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
