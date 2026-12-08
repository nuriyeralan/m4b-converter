# M4B to MP3

A command-line utility that converts M4B audiobooks into one MP3 per chapter.
Accepts individual files, folders, or both. Books without chapter markers become
one MP3 containing the entire audiobook.

M4B usually contains AAC audio, so producing MP3 requires lossy re-encoding.
The source files are never modified. DRM-protected audiobooks are not supported.

## Requirements

- Python 3.10 or later.
- FFmpeg with the `libmp3lame` encoder, and ffprobe, on your PATH.

On Windows, install FFmpeg and then open a new terminal:

```powershell
winget install --id Gyan.FFmpeg --exact --source winget
```

## Usage

Run directly without installing any Python packages:

```powershell
python .\m4b_converter.py "C:\Books\My Book.m4b"
python .\m4b_converter.py "C:\Books" --output "C:\MP3"
python .\m4b_converter.py "C:\Books" --recursive --output "C:\MP3" --bitrate 192k
python .\m4b_converter.py "C:\Books\First.m4b" "D:\More Books\Second.m4b"
```

Alternatively, install the command into your Python environment:

```powershell
python -m pip install .
m4b-to-mp3 "C:\Books\My Book.m4b"
```

Use `--help` for all options. For tools outside PATH, supply their paths:

```powershell
python .\m4b_converter.py "C:\Books\My Book.m4b" `
  --ffmpeg "C:\Tools\ffmpeg\bin\ffmpeg.exe" `
  --ffprobe "C:\Tools\ffmpeg\bin\ffprobe.exe"
```

## Output and safety

- By default, output goes beside the source in a folder named after the M4B
  filename, without its extension. With `--output`, that book folder goes inside
  the chosen output root.
- Chapters are numbered in marker order: `001 - Chapter Title.mp3`, etc.
  Filename characters that are invalid on Windows are replaced with underscores.
- Chapter titles become MP3 titles; track numbers and the book's album/title are
  set explicitly. FFmpeg copies compatible source metadata, such as artist.
  Cover art is not copied.
- Only the first audio stream is converted. Chapter markers determine the audio
  ranges; unmarked audio outside those ranges is not included.
- MP3 bitrate defaults to 128 kbps. Re-encoding cannot improve source quality.
- Existing book output folders are never reused or overwritten. Select a fresh
  output root or move the existing book folder before converting again.
- Files are staged in a temporary folder on the destination drive. A book folder
  is published only when all its chapters succeed; errors or Ctrl+C remove its
  staged files. Abrupt process termination or power loss can leave `.m4b-*`
  temporary folders.
- Folder scanning is non-recursive unless `--recursive` is supplied. Duplicate
  inputs are ignored. Books with the same filename stem targeting the same
  output folder are rejected before conversion; convert them separately.
- Input validation errors stop the batch before conversion. Media conversion
  errors are reported per book and the remaining books are still attempted.
- Exit codes: `0` success, `1` input/tool/conversion failure, `2` invalid command
  arguments, `130` cancellation.

## Tests

```powershell
python -m unittest discover -s tests -v
```

Real-audio tests generate short synthetic M4Bs and check the resulting MP3
durations, codecs, and tags with ffprobe. They are skipped when FFmpeg or ffprobe
is missing; the remaining tests require only the Python standard library.
