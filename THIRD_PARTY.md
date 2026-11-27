# External components

This source archive contains the application code and tests. It does not bundle
the following runtimes, binaries, or installed packages:

| Component | Use | Upstream |
| --- | --- | --- |
| Python / Tcl-Tk | Runtime and desktop UI | [python.org](https://www.python.org/) |
| yt-dlp | HLS downloads, checkpoints, and media processing orchestration | [yt-dlp](https://github.com/yt-dlp/yt-dlp) |
| Playwright | Connect to the separate verification browser | [Playwright Python](https://github.com/microsoft/playwright-python) |
| greenlet / pyee / typing_extensions | Python dependency support | Installed through requirements.txt |
| Node.js | Execute the provider's WebAssembly URL-decoder interface | [nodejs.org](https://nodejs.org/) |
| FFmpeg / ffprobe | MP4 remuxing and verification | [ffmpeg.org](https://ffmpeg.org/) |
| Microsoft Edge / Google Chrome | Optional manual verification | Installed by the user |

Each external component retains its upstream license. The provider's pages and
short-lived WebAssembly responses are fetched at runtime; they are not included
in this repository.
