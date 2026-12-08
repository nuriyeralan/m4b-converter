"""Convert M4B audiobooks to chapter MP3s using FFmpeg."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Sequence


class ConversionError(Exception):
    """An input or media-tool error that can be shown to the user."""


@dataclass(frozen=True)
class Chapter:
    title: str
    start: float
    end: float | None


@dataclass(frozen=True)
class Audiobook:
    album: str
    chapters: tuple[Chapter, ...]


def tag_value(tags: object, name: str) -> str | None:
    if isinstance(tags, dict):
        for key, value in tags.items():
            if (
                isinstance(key, str)
                and key.casefold() == name
                and isinstance(value, str)
                and value.strip()
            ):
                return value.strip()
    return None


def timestamp(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ConversionError(f"Invalid chapter timestamp: {value!r}")
    try:
        result = float(value)
    except ValueError as exc:
        raise ConversionError(f"Invalid chapter timestamp: {value!r}") from exc
    if not math.isfinite(result) or result < 0:
        raise ConversionError(f"Invalid chapter timestamp: {value!r}")
    return result


def parse_audiobook(data: object, fallback_title: str) -> Audiobook:
    if not isinstance(data, dict):
        raise ConversionError("ffprobe returned an invalid audiobook description.")
    streams = data.get("streams", [])
    if not isinstance(streams, list) or not any(
        isinstance(stream, dict) and stream.get("codec_type") == "audio"
        for stream in streams
    ):
        raise ConversionError("No audio stream found.")

    media_format = data.get("format", {})
    tags = media_format.get("tags", {}) if isinstance(media_format, dict) else {}
    title = tag_value(tags, "title") or fallback_title
    album = tag_value(tags, "album") or title
    raw_chapters = data.get("chapters", [])
    if not isinstance(raw_chapters, list):
        raise ConversionError("ffprobe returned an invalid chapter list.")

    chapters: list[Chapter] = []
    for index, raw in enumerate(raw_chapters, start=1):
        if not isinstance(raw, dict):
            raise ConversionError(f"Invalid chapter description at chapter {index}.")
        start = timestamp(raw.get("start_time"))
        end = timestamp(raw.get("end_time"))
        if end <= start:
            raise ConversionError(f"Chapter {index} must end after it starts.")
        if chapters and start < chapters[-1].start:
            raise ConversionError("Chapter markers are not in chronological order.")
        chapter_title = tag_value(raw.get("tags"), "title") or f"Chapter {index}"
        chapters.append(Chapter(chapter_title, start, end))

    if not chapters:
        chapters.append(Chapter(title, 0.0, None))
    return Audiobook(album, tuple(chapters))


def run_media_tool(command: list[str]) -> str:
    result = subprocess.run(
        command, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if result.returncode:
        detail = result.stderr.strip() or f"exit status {result.returncode}"
        raise ConversionError(f"{Path(command[0]).name} failed: {detail}")
    return result.stdout


def probe_audiobook(source: Path, ffprobe: str) -> Audiobook:
    output = run_media_tool(
        [
            ffprobe, "-v", "error", "-show_chapters", "-show_format",
            "-show_streams", "-of", "json", str(source),
        ]
    )
    try:
        data = json.loads(output)
    except json.JSONDecodeError as exc:
        raise ConversionError(f"ffprobe returned invalid JSON: {exc}") from exc
    return parse_audiobook(data, source.stem)


def chapter_filename(index: int, total: int, title: str) -> str:
    safe_title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", title)
    safe_title = safe_title.strip(" .")[:120].rstrip(" .") or "Chapter"
    width = max(3, len(str(total)))
    return f"{index:0{width}d} - {safe_title}.mp3"


def collect_inputs(paths: Sequence[Path], recursive: bool) -> list[Path]:
    found: dict[Path, None] = {}
    for path in paths:
        if path.is_dir():
            entries = path.rglob("*") if recursive else path.iterdir()
            matches = sorted(
                (
                    entry.resolve() for entry in entries
                    if entry.is_file() and entry.suffix.casefold() == ".m4b"
                ),
                key=lambda entry: str(entry).casefold(),
            )
            if not matches:
                raise ConversionError(f"No M4B files found in folder: {path}")
        elif path.is_file() and path.suffix.casefold() == ".m4b":
            matches = [path.resolve()]
        else:
            raise ConversionError(f"Not an M4B file or folder: {path}")
        for match in matches:
            found[match] = None
    return list(found)


def plan_outputs(sources: Sequence[Path], output: Path | None) -> list[tuple[Path, Path]]:
    destinations: dict[Path, Path] = {}
    jobs: list[tuple[Path, Path]] = []
    for source in sources:
        destination = ((output or source.parent) / source.stem).resolve()
        if destination in destinations:
            raise ConversionError(
                f"Output folder collision between {destinations[destination]} and "
                f"{source}: {destination}. Convert them separately."
            )
        destinations[destination] = source
        jobs.append((source, destination))
    return jobs


def convert_audiobook(
    source: Path, destination: Path, ffmpeg: str, ffprobe: str, bitrate: str
) -> int:
    if destination.exists():
        raise ConversionError(
            f"Output already exists: {destination}. Choose a different --output folder."
        )
    book = probe_audiobook(source, ffprobe)
    destination.parent.mkdir(parents=True, exist_ok=True)
    total = len(book.chapters)
    print(f"Converting {source} -> {destination}", flush=True)

    # Publish a book only after every chapter succeeds; failures remove the staging folder.
    with tempfile.TemporaryDirectory(prefix=".m4b-", dir=destination.parent) as temporary:
        staging = Path(temporary)
        for index, chapter in enumerate(book.chapters, start=1):
            target = staging / chapter_filename(index, total, chapter.title)
            print(f"  [{index}/{total}] {chapter.title}", flush=True)
            command = [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
                "-n", "-ss", str(chapter.start), "-i", str(source),
            ]
            if chapter.end is not None:
                command.extend(["-t", str(chapter.end - chapter.start)])
            command.extend(
                [
                    "-map", "0:a:0", "-vn", "-map_metadata", "0",
                    "-map_chapters", "-1", "-c:a", "libmp3lame", "-b:a", bitrate,
                    "-id3v2_version", "3",
                    "-metadata", f"title={chapter.title}",
                    "-metadata", f"album={book.album}",
                    "-metadata", f"track={index}/{total}", str(target),
                ]
            )
            run_media_tool(command)
            if not target.is_file() or target.stat().st_size == 0:
                raise ConversionError(f"FFmpeg produced no MP3 for chapter {index}.")
        if destination.exists():
            raise ConversionError(f"Output appeared during conversion: {destination}")
        staging.rename(destination)
    return total


def require_tool(name: str) -> str:
    executable = shutil.which(name)
    if executable is None:
        raise ConversionError(
            f"Cannot find {name!r}. Install FFmpeg (including ffprobe), restart "
            "your terminal, or specify --ffmpeg and --ffprobe paths."
        )
    return executable


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="m4b-to-mp3",
        description=(
            "Convert M4B audiobooks into one MP3 per chapter. "
            "Books without chapter markers become one MP3."
        ),
    )
    parser.add_argument("inputs", nargs="+", type=Path, help="M4B files or folders")
    parser.add_argument(
        "-o", "--output", type=Path, metavar="FOLDER",
        help="output root; each book gets a subfolder (default: beside the source)",
    )
    parser.add_argument(
        "-r", "--recursive", action="store_true", help="search input folders recursively"
    )
    parser.add_argument(
        "-b", "--bitrate", default="128k",
        choices=("64k", "96k", "128k", "160k", "192k", "256k", "320k"),
        help="MP3 bitrate (default: 128k)",
    )
    parser.add_argument("--ffmpeg", default="ffmpeg", help="FFmpeg executable name or path")
    parser.add_argument("--ffprobe", default="ffprobe", help="ffprobe executable name or path")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        sources = collect_inputs(args.inputs, args.recursive)
        jobs = plan_outputs(sources, args.output)
        ffmpeg = require_tool(args.ffmpeg)
        ffprobe = require_tool(args.ffprobe)
        succeeded = 0
        for source, destination in jobs:
            try:
                count = convert_audiobook(source, destination, ffmpeg, ffprobe, args.bitrate)
                print(f"Created {count} MP3(s).", flush=True)
                succeeded += 1
            except (ConversionError, OSError) as exc:
                print(f"Error converting {source}: {exc}", file=sys.stderr)
        print(f"Converted {succeeded}/{len(jobs)} audiobook(s).", flush=True)
        return 0 if succeeded == len(jobs) else 1
    except (ConversionError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Cancelled. Unfinished book output was removed.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
