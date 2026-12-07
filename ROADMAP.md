# Roadmap

What mixmaster does today, and what's coming next. Order = priority. Want something else? Open an issue.

## Done

- **Analyze, master, stems, mix**: plain-words report, repair mastering at -14 and -10 LUFS, Demucs stems, a per-stem
  remix, and A/B clips at equal loudness.
- **Window app** with sliders and remembered settings, plus `drop-song-here.bat`.
- **Tidy output**: one final master per song, with everything else in `extras/`.
- **Split a session**: cut a rehearsal or gig into songs, with an editable cut list, preview clips, and tempo, key
  and energy for each song.
- **Make mono songs stereo** (PR #4): a mono-safe stereo image rebuilt from the stems, with a Width slider.

## In progress

- **Cleaner stems**: an optional slower, higher-quality separation model (`htdemucs_ft`, plus more shifts) for
  cleaner vocals and fewer artefacts, at about 4x the time.
- **Smarter cleanup**: de-noise only when the song really has hiss (measured in its quiet parts), and a de-esser
  that softens harsh "s" sounds on the vocal stem.

## Planned

1. **Match a reference song**: give it a track whose sound you love, and it matches that tone balance and loudness.
2. **Style presets** (Gentle, Bold, Live, Demo): the Bold master becomes one click.
3. **6-stem mode**: guitar and piano get their own stems and sliders (`htdemucs_6s`).
4. **Listen in the app**: play the A/B clip and switch original/new with one key.
5. **Batch a whole folder** overnight, with one summary report.
6. **Session splitter, part 2**: drag the cuts on a waveform view, then mix every song in one go.
7. **One-click Windows installer** (.exe), so bandmates don't need Python.
