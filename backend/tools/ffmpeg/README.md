# ffmpeg (local copy, optional)

The backend needs **ffmpeg** and **ffprobe** for frame extraction and some stream paths. **Do not commit** the executables from this folder: they are large (~200MB+ each) and **GitHub rejects files over 100MB**.

This directory is **gitignored** so you can drop binaries here for a portable setup:

- `bin/ffmpeg.exe` and `bin/ffprobe.exe` (Windows)
- or `bin/ffmpeg` and `bin/ffprobe` (Linux / macOS)

## Recommended: system install

- **Windows:** `winget install Gyan.FFmpeg` (or `choco install ffmpeg`), then ensure `ffmpeg` is on `PATH`.
- **macOS:** `brew install ffmpeg`
- **Linux:** `apt install ffmpeg` / your distro package

## Override path

Set either environment variable to the **ffmpeg** executable:

- `FFMPEG_PATH` or `FFMPEG_BINARY`

Resolution order is implemented in `backend/app/services.py` (`_ffmpeg_executable`).
