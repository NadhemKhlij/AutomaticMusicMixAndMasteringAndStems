"""Command line: mixmaster analyze | master | stems | mix | all."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

from . import __version__
from .analyze import analyze, format_report
from .audio import FFmpegError
from .process import (STEM_NAMES, STEM_QUALITY, ab_clip, demucs_available, find_stems, is_mono, master_to,
                      mix_stems, prepare, stems_made_with,
                      separate)


def out_folder(song: Path, given: str | None) -> Path:
    folder = Path(given) if given else song.parent / f"{song.stem} - mixmaster"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def extras_folder(folder: Path) -> Path:
    """Everything except the final master goes here, so the song folder stays simple."""
    extras = folder / "extras"
    extras.mkdir(parents=True, exist_ok=True)
    return extras


def promote(made: list[Path], folder: Path, song: Path, label: str, target: float) -> list[Path]:
    """Move the chosen master (WAV/MP3/FLAC) to the top of the folder as '<song> - final master'."""
    wanted = f"{song.stem} - {label} {lufs_label(target)}."
    final = []
    for f in list(made):
        if f.name.startswith(wanted):
            dst = folder / f"{song.stem} - final master ({lufs_label(target)}){f.suffix}"
            if dst.exists():
                dst.unlink()
            f.replace(dst)
            made[made.index(f)] = dst
            final.append(dst)
    return final


def say(msg: str) -> None:
    print(msg, flush=True)


def lufs_label(t: float) -> str:
    return f"{t:g} LUFS"


# --------------------------------------------------------------------------- commands

def cmd_analyze(args) -> int:
    rep = analyze(args.song)
    if args.json:
        print(json.dumps(rep.to_dict(), indent=2))
    else:
        say(format_report(rep))
    return 0


def _trim_range(args, song: Path):
    if not getattr(args, "trim", False):
        return None
    rep = analyze(song)
    begin = max(rep.lead_in_s - 0.1, 0.0)
    end = rep.duration_s - max(rep.tail_s - 0.5, 0.0)
    return (begin, end)


def _master(src: Path, original: Path, folder: Path, label: str, args, profile: str) -> list[Path]:
    made = []
    with tempfile.TemporaryDirectory() as tmp:
        say(f"Preparing ({'EQ + ' if not args.no_eq else ''}compression)...")
        notes: list[str] = []
        # On a stem mix the vocal stem already got its own de-esser, so only a forced "on" applies here.
        deess = "on" if args.deess == "on" and profile == "repair" else "off"
        prepared = prepare(src, Path(tmp), profile=profile, eq=not args.no_eq, bright=args.bright,
                           low=args.low, dehum=args.dehum, trim=_trim_range(args, src),
                           denoise=args.denoise, deess=deess, notes=notes)
        for n in notes:
            say(f"  {n}")
        for target in args.lufs:
            base = extras_folder(folder) / f"{original.stem} - {label} {lufs_label(target)}"
            say(f"Mastering to {lufs_label(target)}...")
            res = master_to(prepared, base, target, args.format, title=f"{original.stem} ({label})",
                            artist=args.artist)
            say(f"  {res.loudness}")
            for n in res.notes:
                say(f"  note: {n}")
            made += res.files
    if not args.no_ab and made:
        ab = extras_folder(folder) / f"{original.stem} - A-B original vs {label}.mp3"
        say("Making the A/B clip (original, then new, same loudness)...")
        ab_clip(original, made[0], ab, start=args.ab_start, seconds=args.ab_length)
        made.append(ab)
    return made


def cmd_master(args) -> int:
    song = args.song
    folder = out_folder(song, args.out)
    made = _master(song, song, folder, "master", args, profile="repair")
    final = promote(made, folder, song, "master", args.lufs[0])
    _done(made, final)
    return 0


def _stem_settings(args) -> tuple[str, int]:
    q = STEM_QUALITY[args.stem_quality]
    return (args.model or q["model"]), (args.shifts or q["shifts"])


def _get_stems(args, song: Path, folder: Path) -> dict[str, Path]:
    if getattr(args, "stems", None):
        stems = find_stems(Path(args.stems))
        if not stems:
            raise SystemExit(f"Could not find {', '.join(n + '.wav' for n in STEM_NAMES)} in {args.stems}")
        return stems
    stem_dir = extras_folder(folder) / "stems"
    stems = None if args.redo_stems else (find_stems(stem_dir) or find_stems(folder / "stems"))
    if stems:
        made = stems_made_with(stems["vocals"].parent)
        model, shifts = _stem_settings(args)
        if (made.get("model"), made.get("shifts", 1)) != (model, shifts):
            say(f"The existing stems were made with {made.get('model')} (x{made.get('shifts', 1)}); "
                f"splitting again with {model} (x{shifts}).")
            stems = None
    if stems:
        say(f"Using the stems already in {stems['vocals'].parent}")
        return stems
    say("Splitting into stems with Demucs (several minutes on a normal computer)...")
    t = time.time()
    model, shifts = _stem_settings(args)
    stems = separate(song, stem_dir, model=model, device=args.device, shifts=shifts)
    say(f"  done in {time.time() - t:.0f} s")
    return stems


def cmd_stems(args) -> int:
    folder = out_folder(args.song, args.out)
    stems = _get_stems(args, args.song, folder)
    _done(list(stems.values()))
    return 0


def _balance(args) -> dict[str, float]:
    return {n: getattr(args, n) for n in STEM_NAMES if getattr(args, n) is not None}


def _mix(args, song: Path, stems: dict, work: Path):
    widen = args.stereo == "on" or (args.stereo == "auto" and is_mono(song))
    if widen:
        say("The song is mono: rebuilding a stereo image (vocals and bass centred, guitars/keys and drums wide)..."
            if args.stereo == "auto" else "Widening the stereo image...")
    info = mix_stems(stems, work, _balance(args), widen=widen, width=args.width, deess=args.deess)
    for n in info.notes:
        say(f"  note: {n}")
    if info.stereo:
        st = info.stereo
        say(f"  stereo: L/R correlation {st['correlation']} (1 = mono), side {st['side_db']} dB under the middle, "
            f"{st['mono_drop_db']} dB quieter in mono")
    return info


def cmd_mix(args) -> int:
    song = args.song
    folder = out_folder(song, args.out)
    stems = _get_stems(args, song, folder)
    say("Mixing the stems...")
    with tempfile.TemporaryDirectory() as tmp:
        info = _mix(args, song, stems, Path(tmp))
        made = _master(info.path, song, folder, "mix master", args, profile="light")
    final = promote(made, folder, song, "mix master", args.lufs[0])
    _done(made, final)
    return 0


def cmd_all(args) -> int:
    song = args.song
    folder = out_folder(song, args.out)
    say("Analyzing...")
    rep = analyze(song)
    text = format_report(rep)
    say(text)
    extras = extras_folder(folder)
    (extras / "report.txt").write_text(text + "\n", encoding="utf-8")
    (extras / "report.json").write_text(json.dumps(rep.to_dict(), indent=2), encoding="utf-8")
    say("\n== Master of the stereo file ==")
    made = _master(song, song, folder, "master", args, profile="repair")
    final_label = "master"
    if args.skip_stems:
        pass
    elif demucs_available() or args.stems:
        say("\n== Stems, new mix and master ==")
        stems = _get_stems(args, song, folder)
        made += list(stems.values())
        with tempfile.TemporaryDirectory() as tmp:
            info = _mix(args, song, stems, Path(tmp))
            made += _master(info.path, song, folder, "mix master", args, profile="light")
            final_label = "mix master"
    else:
        say("\nDemucs isn't installed, so stems and the new mix were skipped. "
            "Install it with: pip install \"mixmaster[stems]\"")
    final = promote(made, folder, song, final_label, args.lufs[0])
    _done(made + [extras / "report.txt"], final)
    return 0


def cmd_split(args) -> int:
    from . import session as ss
    src = args.song
    folder = Path(args.out) if args.out else src.parent / f"{src.stem} - songs"
    folder.mkdir(parents=True, exist_ok=True)
    cuts_file = folder / "cuts.csv"
    if args.cuts:
        cuts = ss.read_cuts(Path(args.cuts))
        say(f"Using {len(cuts)} cuts from {args.cuts}")
    else:
        say("Looking for songs (quiet stretches between them)...")
        det = ss.detect(src, gap_db=args.gap_db, min_gap=args.min_gap, min_song=args.min_song)
        cuts = det.cuts
        say(f"  {ss.fmt_time(det.duration)} recording, {len(cuts)} songs found")
        if not cuts:
            say("No songs found. Try a lower --gap-db (e.g. 12) or a shorter --min-song.")
            return 1
    if Path(args.cuts or "") != cuts_file:
        ss.write_cuts(cuts, cuts_file)
    say("")
    for i, c in enumerate(cuts, 1):
        say(f"  {i:02d}. {c.name:<24} {ss.fmt_time(c.start)} - {ss.fmt_time(c.end)}  ({ss.fmt_time(c.length)})")
    say(f"\nCut list: {cuts_file}\n  Rename songs or move cuts there, then run again with --cuts \"{cuts_file}\"")
    if args.detect_only:
        return 0
    say("\nSaving the songs...")
    files = ss.export(src, cuts, folder, fmt=args.format)
    extras = extras_folder(folder)
    if not args.no_previews:
        say("Making short preview clips around each cut (a beep marks the cut)...")
        ss.cut_previews(src, cuts, extras / "cut previews")
    say("Describing each song...")
    descs = [ss.describe(src, c) for c in cuts]
    txt, _js = ss.write_descriptions(descs, folder)
    say("")
    say(txt.read_text(encoding="utf-8"))
    _done(files + [txt, cuts_file])
    return 0


def _done(files: list[Path], final: list[Path] | None = None) -> None:
    if final:
        say("\nFinal master:")
        for f in final:
            say(f"  {f}")
    rest = [f for f in files if not final or f not in final]
    if rest:
        say("\nAlso made" + (" (in the extras folder):" if final else ":"))
        for f in rest:
            say(f"  {f}")


# --------------------------------------------------------------------------- parser

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mixmaster", description=(
        "Analyze, split into stems, mix and master songs on your own computer. Nothing is uploaded. "
        "Your original file is never changed."))
    p.add_argument("--version", action="version", version=f"mixmaster {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    def song_arg(sp):
        sp.add_argument("song", type=Path, help="the song file (mp3, wav, flac, m4a...)")
        sp.add_argument("-o", "--out", help="output folder (default: '<song> - mixmaster' next to the song)")

    def master_args(sp):
        sp.add_argument("--lufs", type=float, nargs="+", default=[-14.0, -10.0],
                        help="loudness targets, one file each (default: -14 for streaming and -10 for loud). "
                             "The first one becomes the final master; the others go to the extras folder")
        sp.add_argument("--format", nargs="+", default=["wav", "mp3"], choices=["wav", "mp3", "flac"],
                        help="output formats (default: wav mp3)")
        sp.add_argument("--bright", type=float, default=0.0, help="dB more (+) or less (-) presence and air")
        sp.add_argument("--low", type=float, default=0.0, help="dB more (+) or less (-) low end")
        sp.add_argument("--no-eq", action="store_true", help="skip EQ, only compression and loudness")
        sp.add_argument("--dehum", type=int, choices=[50, 60], help="remove mains hum at 50 or 60 Hz")
        sp.add_argument("--trim", action="store_true", help="cut silence at the start and end, fade out")
        sp.add_argument("--no-ab", action="store_true", help="don't make the A/B comparison clip")
        sp.add_argument("--ab-start", type=float, help="A/B clip start in seconds (default: the loudest part)")
        sp.add_argument("--ab-length", type=float, default=25.0, help="A/B clip length in seconds (default 25)")
        sp.add_argument("--artist", help="artist name written into the files")
        sp.add_argument("--denoise", choices=["auto", "on", "off"], default="auto",
                        help="remove hiss: auto = only if hiss is measured in the quiet moments (default)")
        sp.add_argument("--deess", choices=["auto", "on", "off"], default="auto",
                        help="soften harsh 's' sounds: auto = on the vocal stem only if it measures harsh "
                             "(default); on = always (also on Quick masters)")

    def stem_args(sp):
        sp.add_argument("--stems", help="folder that already has vocals/drums/bass/other.wav")
        sp.add_argument("--stem-quality", choices=["fast", "best"], default="fast",
                        help="fast = htdemucs (default); best = fine-tuned htdemucs_ft averaged twice: cleaner "
                             "stems, fewer artefacts, about 8x slower")
        sp.add_argument("--model", help="a specific Demucs model (overrides --stem-quality)")
        sp.add_argument("--shifts", type=int, help="Demucs shifts (overrides --stem-quality)")
        sp.add_argument("--device", help="cpu or cuda (default: Demucs picks)")
        sp.add_argument("--redo-stems", action="store_true", help="split again even if stems already exist")

    def balance_args(sp):
        sp.add_argument("--stereo", choices=["auto", "on", "off"], default="auto",
                        help="rebuild a stereo image from the stems: auto = only for mono songs (default)")
        sp.add_argument("--width", type=float, default=1.0,
                        help="how wide, when stereo is rebuilt: 0.5 = narrower, 1 = default, 1.5 = wider")
        for n in STEM_NAMES:
            sp.add_argument(f"--{n}", type=float, help=f"dB change for {n} in the mix" +
                            (" (default +1.5)" if n == "vocals" else ""))

    sp = sub.add_parser("analyze", help="measure loudness, clipping, hum, balance and silence")
    sp.add_argument("song", type=Path)
    sp.add_argument("--json", action="store_true", help="print the raw measurements as JSON")
    sp.set_defaults(func=cmd_analyze)

    sp = sub.add_parser("master", help="clean and master the stereo file")
    song_arg(sp); master_args(sp)
    sp.set_defaults(func=cmd_master)

    sp = sub.add_parser("stems", help="split into vocals, drums, bass, other (needs Demucs)")
    song_arg(sp); stem_args(sp)
    sp.set_defaults(func=cmd_stems)

    sp = sub.add_parser("mix", help="split into stems, remix them and master the new mix")
    song_arg(sp); stem_args(sp); balance_args(sp); master_args(sp)
    sp.set_defaults(func=cmd_mix)

    sp = sub.add_parser("split", help="cut a long session recording into songs, with a description of each")
    sp.add_argument("song", type=Path, help="the session recording")
    sp.add_argument("-o", "--out", help="output folder (default: '<recording> - songs' next to it)")
    sp.add_argument("--cuts", help="use this cut list (name,start,end per line) instead of detecting")
    sp.add_argument("--detect-only", action="store_true", help="only find the songs and write cuts.csv")
    sp.add_argument("--gap-db", type=float, default=18.0,
                    help="how much quieter the gaps are than the music (default 18; lower finds more gaps)")
    sp.add_argument("--min-gap", type=float, default=4.0, help="shortest gap between songs, seconds (default 4)")
    sp.add_argument("--min-song", type=float, default=60.0,
                    help="shorter pieces are treated as talk and skipped, seconds (default 60)")
    sp.add_argument("--format", default="wav", choices=["wav", "flac", "mp3"], help="song file format")
    sp.add_argument("--no-previews", action="store_true", help="don't make the cut preview clips")
    sp.set_defaults(func=cmd_split)

    sp = sub.add_parser("all", help="analyze, master, stems and a new mix in one go")
    song_arg(sp); stem_args(sp); balance_args(sp); master_args(sp)
    sp.add_argument("--skip-stems", action="store_true", help="only analyze and master the stereo file")
    sp.set_defaults(func=cmd_all)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    song = getattr(args, "song", None)
    if song is not None and not song.exists():
        print(f"File not found: {song}", file=sys.stderr)
        return 2
    try:
        return args.func(args)
    except (FFmpegError, RuntimeError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
