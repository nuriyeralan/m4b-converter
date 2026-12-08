from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import m4b_converter as converter


def probe_data(chapters: list[dict[str, object]]) -> dict[str, object]:
    return {
        "streams": [{"codec_type": "audio"}],
        "format": {"tags": {"TITLE": "Test Book", "ARTIST": "Test Author"}},
        "chapters": chapters,
    }


def run_cli(arguments: list[str]) -> tuple[int, str, str]:
    stdout, stderr = StringIO(), StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        result = converter.main(arguments)
    return result, stdout.getvalue(), stderr.getvalue()


class ChapterTests(unittest.TestCase):
    def test_chapter_metadata_and_missing_title(self) -> None:
        book = converter.parse_audiobook(
            probe_data([
                {"start_time": "0", "end_time": "0.8", "tags": {"TITLE": "Opening"}},
                {"start_time": "0.8", "end_time": "2"},
            ]),
            "Fallback",
        )
        self.assertEqual(book.album, "Test Book")
        self.assertEqual(
            book.chapters,
            (
                converter.Chapter("Opening", 0.0, 0.8),
                converter.Chapter("Chapter 2", 0.8, 2.0),
            ),
        )

    def test_no_markers_uses_whole_stream_without_duration_limit(self) -> None:
        book = converter.parse_audiobook(probe_data([]), "Fallback")
        self.assertEqual(book.chapters, (converter.Chapter("Test Book", 0.0, None),))
        bare_book = converter.parse_audiobook(
            {"streams": [{"codec_type": "audio"}]}, "Filename"
        )
        self.assertEqual(bare_book.album, "Filename")
        self.assertEqual(bare_book.chapters[0].title, "Filename")

    def test_invalid_markers_are_rejected(self) -> None:
        for start, end in [
            ("nan", "2"), ("inf", "2"), ("-1", "2"), ("0", "0"),
            ("2", "1"), (None, "2"), (True, "2"), ("not a time", "2"),
        ]:
            with self.subTest(start=start, end=end):
                with self.assertRaises(converter.ConversionError):
                    converter.parse_audiobook(
                        probe_data([{"start_time": start, "end_time": end}]), "Book"
                    )

    def test_missing_audio_is_rejected(self) -> None:
        with self.assertRaisesRegex(converter.ConversionError, "No audio"):
            converter.parse_audiobook({"streams": [{"codec_type": "video"}]}, "Book")

    def test_filename_is_numbered_and_windows_safe(self) -> None:
        self.assertEqual(
            converter.chapter_filename(1, 2, ' A: B/C\\D?*"<>|. '),
            "001 - A_ B_C_D______.mp3",
        )
        self.assertEqual(converter.chapter_filename(1, 2, " ... "), "001 - Chapter.mp3")
        self.assertTrue(converter.chapter_filename(1, 1000, "Opening").startswith("0001 - "))


class InputAndSafetyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def test_folder_recursion_case_and_duplicate_inputs(self) -> None:
        first = self.root / "First.M4B"
        first.touch()
        (self.root / "not-a-book.mp3").touch()
        nested = self.root / "nested"
        nested.mkdir()
        second = nested / "Second.m4b"
        second.touch()
        self.assertEqual(
            converter.collect_inputs([self.root, first], False), [first.resolve()]
        )
        self.assertEqual(
            set(converter.collect_inputs([self.root], True)),
            {first.resolve(), second.resolve()},
        )

    def test_empty_folder_and_wrong_file_type_fail(self) -> None:
        with self.assertRaisesRegex(converter.ConversionError, "No M4B"):
            converter.collect_inputs([self.root], False)
        wrong = self.root / "wrong.mp3"
        wrong.touch()
        with self.assertRaisesRegex(converter.ConversionError, "Not an M4B"):
            converter.collect_inputs([wrong], False)

    def test_duplicate_book_destinations_are_rejected(self) -> None:
        with self.assertRaisesRegex(converter.ConversionError, "collision"):
            converter.plan_outputs(
                [self.root / "a" / "Book.m4b", self.root / "b" / "Book.m4b"],
                self.root / "output",
            )

    def test_existing_output_is_not_touched(self) -> None:
        destination = self.root / "Book"
        destination.mkdir()
        existing = destination / "keep.mp3"
        existing.write_bytes(b"original")
        with self.assertRaisesRegex(converter.ConversionError, "already exists"):
            converter.convert_audiobook(
                self.root / "Book.m4b", destination, "ffmpeg", "ffprobe", "128k"
            )
        self.assertEqual(existing.read_bytes(), b"original")

    def test_failed_or_cancelled_conversion_removes_staging(self) -> None:
        book = converter.Audiobook("Book", (converter.Chapter("Opening", 0, 1),))
        destination = self.root / "output" / "Book"
        for failure in (converter.ConversionError("encoder failed"), KeyboardInterrupt()):
            with self.subTest(failure=type(failure).__name__):
                with (
                    patch.object(converter, "probe_audiobook", return_value=book),
                    patch.object(converter, "run_media_tool", side_effect=failure),
                    redirect_stdout(StringIO()),
                ):
                    with self.assertRaises(type(failure)):
                        converter.convert_audiobook(
                            self.root / "Book.m4b", destination, "ffmpeg", "ffprobe", "128k"
                        )
                self.assertFalse(destination.exists())
                self.assertEqual(list(destination.parent.iterdir()), [])

    def test_missing_tool_is_reported(self) -> None:
        source = self.root / "Book.m4b"
        source.touch()
        with patch.object(converter.shutil, "which", return_value=None):
            code, _, error = run_cli([str(source)])
        self.assertEqual(code, 1)
        self.assertIn("Install FFmpeg", error)

    def test_batch_continues_after_a_book_fails(self) -> None:
        good, bad = self.root / "Good.m4b", self.root / "Bad.m4b"
        good.touch()
        bad.touch()
        with (
            patch.object(converter, "require_tool", side_effect=lambda name: name),
            patch.object(
                converter, "convert_audiobook",
                side_effect=[converter.ConversionError("bad media"), 2],
            ) as convert,
        ):
            code, output, error = run_cli([str(bad), str(good)])
        self.assertEqual(code, 1)
        self.assertEqual(convert.call_count, 2)
        self.assertIn("bad media", error)
        self.assertIn("Converted 1/2", output)


@unittest.skipUnless(
    shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg and ffprobe required"
)
class RealAudioTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def make_book(self, filename: str, chapters: bool) -> Path:
        metadata = self.root / f"{Path(filename).stem}.ffmetadata"
        text = ";FFMETADATA1\ntitle=Test Book\nartist=Test Author\n"
        if chapters:
            text += (
                "[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=800\n"
                "title=Opening: / Start\n"
                "[CHAPTER]\nTIMEBASE=1/1000\nSTART=800\nEND=2000\n"
                "title=The End\n"
            )
        metadata.write_text(text, encoding="utf-8")
        source = self.root / filename
        subprocess.run(
            [
                "ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i",
                "sine=frequency=440:sample_rate=44100:duration=2",
                "-f", "ffmetadata", "-i", str(metadata), "-map", "0:a:0",
                "-map_metadata", "1", "-map_chapters", "1",
                "-c:a", "aac", "-b:a", "64k", str(source),
            ],
            check=True, capture_output=True,
        )
        return source

    def inspect_mp3(self, path: Path) -> dict:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error", "-show_format", "-show_streams",
                "-show_chapters", "-of", "json", str(path),
            ],
            check=True, capture_output=True, text=True, encoding="utf-8",
        )
        return json.loads(result.stdout)

    def test_chapters_have_expected_durations_codecs_and_tags(self) -> None:
        source = self.make_book("A Book.m4b", chapters=True)
        original = source.read_bytes()
        code, _, error = run_cli([str(source)])
        self.assertEqual(code, 0, error)
        output = self.root / "A Book"
        files = sorted(output.glob("*.mp3"))
        self.assertEqual(
            [file.name for file in files],
            ["001 - Opening_ _ Start.mp3", "002 - The End.mp3"],
        )
        for index, (file, duration, title) in enumerate(
            zip(files, (0.8, 1.2), ("Opening: / Start", "The End")), start=1
        ):
            data = self.inspect_mp3(file)
            self.assertEqual(data["streams"][0]["codec_name"], "mp3")
            self.assertAlmostEqual(float(data["format"]["duration"]), duration, delta=0.1)
            tags = data["format"]["tags"]
            self.assertEqual(tags["title"], title)
            self.assertEqual(tags["album"], "Test Book")
            self.assertEqual(tags["artist"], "Test Author")
            self.assertEqual(tags["track"], f"{index}/2")
            self.assertFalse(data.get("chapters"))
        self.assertEqual(source.read_bytes(), original)
        self.assertFalse(list(self.root.glob(".m4b-*")))

    def test_folder_batch_including_a_book_without_markers(self) -> None:
        self.make_book("Chaptered.M4B", chapters=True)
        self.make_book("Unchaptered.m4b", chapters=False)
        output = self.root / "mp3"
        code, summary, error = run_cli(
            [str(self.root), "--output", str(output), "--bitrate", "96k"]
        )
        self.assertEqual(code, 0, error)
        self.assertIn("Converted 2/2", summary)
        self.assertEqual(len(list((output / "Chaptered").glob("*.mp3"))), 2)
        files = list((output / "Unchaptered").glob("*.mp3"))
        self.assertEqual(len(files), 1)
        data = self.inspect_mp3(files[0])
        self.assertAlmostEqual(float(data["format"]["duration"]), 2.0, delta=0.1)
        self.assertEqual(int(data["streams"][0]["bit_rate"]), 96000)

    def test_invalid_media_reports_failure_without_publishing_a_book(self) -> None:
        source = self.root / "Broken.m4b"
        source.write_bytes(b"not an audiobook")
        code, _, error = run_cli([str(source)])
        self.assertEqual(code, 1)
        self.assertIn("ffprobe", error)
        self.assertFalse((self.root / "Broken").exists())


if __name__ == "__main__":
    unittest.main()
