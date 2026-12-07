# AutomaticMusicMixAndMasteringAndStems

Tool to help music makers and bands cut their songs into stems and mix and master them.

`mixmaster` runs on your own computer with [FFmpeg](https://ffmpeg.org) and
[Demucs](https://github.com/facebookresearch/demucs). Nothing is uploaded, and your original files are never changed.

[Product page](https://nadhemkhlij.github.io/AutomaticMusicMixAndMasteringAndStems/) · [Roadmap](ROADMAP.md)

## Quick start (Windows)

1. Install Python 3.12 and FFmpeg once: `winget install -e --id Python.Python.3.12` and
   `winget install -e --id Gyan.FFmpeg`. If winget fails, see [Good to know](#good-to-know).
2. Download this repo (**Code → Download ZIP**) and unzip it, or `git clone` it.
3. Double-click **`install.bat`** once.
4. Double-click **`mixmaster-app.bat`**.

To update later, download the ZIP again (or `git pull`) and run `install.bat` again.

## What it does

For each song:

- **Analyze**: loudness (LUFS), true peak, clipping and where it happens, flattened wave tops, mains hum, frequency
  balance, mono or stereo, and silence at the start and end, explained in plain words.
- **Master** the song as it is: gentle repair EQ (rumble cut, less low-mid mud, a bit of presence and air), glue
  compression, and an oversampled limiter that keeps true peak at or under -1 dBTP.
- **Split into stems** (vocals, drums, bass, other) with Demucs.
- **Mix** from the stems: EQ and compression per stem and a balance you can change (vocals +1.5 dB by default),
  summed in 32-bit float with headroom, then mastered.
- **Make mono songs stereo**: when the recording is mono (left and right identical), the new mix rebuilds a stereo
  image from the stems. Vocals, bass and kick stay in the centre, while guitars/keys and the top of the drums are
  spread out. It stays mono-safe: the added width cancels out when the song is played in mono. It's on by default
  for mono songs; use the **Width** slider or `--width` to adjust it.
- **Smart cleanup**, decided from measurements:
  - **De-noise** runs only when there's hiss in the quiet moments of the song. It's never applied to music that is
    simply bright or distorted.
  - **De-ess** runs only when the vocal stem's "s" sounds measure harsh. It's a split-band de-esser that turns down
    just the part above about 4.5 kHz, and only while an "s" is sounding.
- **Cleaner stems** option: a slower, fine-tuned separation model, run twice and averaged. It leaves fewer
  artefacts and takes about 8x as long.
- Make **A/B clips**: 25 s of the loudest part of the original, then the same 25 s of the new version at the same
  loudness, so you compare the sound and not the volume.

For a whole rehearsal or gig recording:

- **Split a session**: find the songs, let you fix the cut list, then save each song with a description: tempo,
  key, loudness, energy, and mono or stereo.

The output stays simple: one **final master** per song, with everything else in an `extras` folder.

The processing moves are deliberately moderate. Listen, then adjust with the sliders (or `--bright`, `--low` and
the stem balance flags).

## The window

![mixmaster window](docs/window.png)

Double-click **`mixmaster-app.bat`**, or run `mixmaster-app`. Then:

1. Add songs, or a whole folder.
2. Pick **Full** (stems, new mix and master) or **Quick** (clean and master the song as it is), the loudness
   (streaming -14 and/or loud -10) and the file types.
3. Move the sliders: vocals, drums, bass, guitars/keys, brightness and low end, in dB. 0 means the default sound.
4. Press **Go**. Progress shows in the window. **Open results** opens the output folder.

Your choices are remembered for next time. Stems are reused, so after you listen, moving a slider and pressing
Go again only takes 2 to 3 minutes.

## Split a session into songs

![Split a session tab](docs/split-session.png)

You can cut a long rehearsal or gig recording into separate songs in the window's **Split a session** tab, or
with `mixmaster split recording.wav`:

1. **Find songs.** The tool looks for stretches that stay much quieter than the music (silence, talking, tuning)
   for at least a few seconds. Pieces shorter than a minute are treated as talk and skipped. If songs run
   together, lower "Gaps are quieter than the music by". If songs get cut in two, raise it or raise "Shortest gap".
2. **Check the list.** Click a song to rename it or to move its start or end (`4:05`, `1:04:05.5`). Use Add for a
   song it missed and Remove for one you don't want.
3. **Save.** Each song is saved as `01 - Name.wav` with a short fade in and out, in `<recording> - songs`, next to:
   - `songs.txt`, with one line per song: start and end, length, estimated tempo and key, loudness, energy shape
     (for example quiet intro, big ending), and mono or stereo
   - `cuts.csv`, the cut list, which you can edit in Excel and reuse with `mixmaster split rec.wav --cuts cuts.csv`
   - `extras/cut previews/`, a few seconds around every cut with a beep at the cut point, so you can check cuts
     quickly
4. **Send to Mix & master** adds the songs to the first tab.

Tempo and key are estimates from measurements and can be off, for example half or double the tempo. The tool
can't hear lyrics, so song names come from you.

## Where the results go

`install.bat` creates a `.venv` folder here with mixmaster and Demucs (about 1-2 GB with PyTorch). The first time you
split a song into stems, Demucs also downloads its model from Meta's server. Besides the window, you can also
**drag songs onto `drop-song-here.bat`** to process them with the default settings.

Results go in a `<song> - mixmaster` folder next to the song. On top there's just the one file to use and share:

```
<song> - final master (-14 LUFS).wav / .mp3   the new mix from the stems (Quick mode: the cleaned song)
extras/
  report.txt / report.json                    what was measured
  <song> - mix master -10 LUFS.wav / .mp3     the other loudness level(s)
  <song> - master -14 / -10 LUFS.wav / .mp3   the original song cleaned and mastered as it is
  <song> - A-B original vs ....mp3            comparison clips at equal loudness
  stems/vocals.wav drums.wav bass.wav other.wav
```

The first `--lufs` value (or the first ticked loudness in the window) becomes the final master.

The artist tag defaults to `dictature`. Set `MIXMASTER_ARTIST` to change it.

## Command line

```
pip install -e ".[stems]"        # or just: pip install -e .   (no stems)

mixmaster analyze song.mp3
mixmaster master  song.mp3 --lufs -14 -10 --bright 1 --low -0.5
mixmaster stems   song.mp3
mixmaster mix     song.mp3 --vocals 2.5 --drums 1 --other -1
mixmaster all     song.mp3 --artist "dictature"
mixmaster split   rehearsal.wav                    # then edit cuts.csv and: --cuts cuts.csv
```

Useful options:

| Option | What it does |
| --- | --- |
| `--lufs -14 -10` | loudness targets, one master each |
| `--format wav mp3 flac` | output formats |
| `--bright N` / `--low N` | N dB more (or less, if negative) presence/air or low end |
| `--no-eq` | only compression and loudness |
| `--dehum 50` | remove mains hum (50 Hz in Europe and Africa, 60 Hz in the Americas) |
| `--trim` | cut silence at the start and end, with a short fade-out |
| `--vocals/--drums/--bass/--other N` | change a stem's level in the mix by N dB |
| `--stems DIR` | reuse stems you already have (vocals/drums/bass/other.wav) |
| `--redo-stems` | split again even if stems already exist |
| `--stereo auto/on/off` | rebuild a stereo image from the stems (auto = only for mono songs) |
| `--width N` | how wide that stereo image is: 0.5 narrower, 1 default, 1.5 wider |
| `--ab-start S` / `--ab-length S` | where the A/B clip starts (default: the loudest part) and how long it is (default 25 s) |
| `--stem-quality best` | cleaner stems: fine-tuned Demucs model averaged twice (about 8x slower); stems are re-split when the quality changes |
| `--denoise auto/on/off` | remove hiss: auto = only if measured in the quiet moments |
| `--deess auto/on/off` | soften harsh "s" sounds: auto = on the vocal stem when it measures harsh; on = also on Quick masters |
| `--model NAME` / `--shifts N` | a specific Demucs model and number of shifts (override `--stem-quality`) |
| `-o DIR` | output folder |

Stems are reused if they're already in the output folder. On a normal laptop CPU, a 6.5-minute song takes about
5 minutes the first time (about 4 of them for Demucs) and 2 to 3 minutes for a remix with reused stems.

## Good to know

Windows:
- If `winget install Python.Python.3.12` fails with **error 1618**, another installer is stuck. Restart the PC, or
  use the `python` package from [nuget.org](https://www.nuget.org/packages/python): unzip it, then run
  `set PYTHON=C:\path\to\tools\python.exe` and `install.bat` in the same window.
- FFmpeg installed with winget isn't on PATH until you open a new terminal. mixmaster finds it in winget's folder
  anyway.
- Demucs may print "You are sending unauthenticated requests to the HF Hub". This is harmless.
- Song names with spaces and brackets, like `BULL RIDING (VER.2) PT.2.mp3`, are fine.

Sound:
- If the analysis reports **flattened wave tops**, the song clipped before it was exported. Mastering hides this
  but can't undo it, so export a WAV from your recording software, or better, the separate tracks.
- Demucs separates what it can hear as bass. When bass is blended into guitars and kick, the bass stem can come
  out nearly empty. The tool tells you when that happens.
- De-noise only runs when the report finds hiss: steady, flat noise in the 4-16 kHz range that's audible in the
  song's quiet moments. Loud songs with no quiet moments are left alone, because there the "noise" is the music.
- A **mono** recording (left and right identical) can't be made wide by mastering alone. The report flags it, and
  a Full run rebuilds the stereo image from the stems automatically. After mixing, the tool prints the width it
  reached: L/R correlation (1 = mono) and how much quieter the mix gets in mono.

## Tests

```
pip install -e ".[dev]"
pytest
```

The tests generate audio with FFmpeg and check:
- loudness targets and true peak
- hum, clipping and mono detection
- mixing from stems
- A/B level matching
- the output folder layout
- session splitting: cut positions, tempo, key and the cut list
- both tabs of the window, which runs under a virtual display (`xvfb-run pytest` on Linux) and is skipped where no
  display exists
