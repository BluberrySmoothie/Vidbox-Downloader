# Vidbox Downloader

A Windows desktop downloader for video files from the vidbox.wtf website, with a season/episode picker, sequential downloads,
resumable progress, and a configurable speed limit. Includes a command-line interface.

## Features

- Select entire seasons or individual episodes using a checkbox dropdown.
- Save each movie or episode as an MP4 and track its queue status.
- Resume partial downloads and retry interrupted segments without skipping them.
- Keep the playback token and stream requests on the same Windows network route.
- Recover empty cached media segments using an authenticated uncached request.
- Default to 1 MB/s, background CPU priority, and one segment at a time.
- Reuse a lightweight HTTP helper and keep only the latest 600 log lines.
- Open a separate Edge/Chrome window if the player requires manual verification.

The resolver currently supports Vidbox's **Max** player. Availability depends on
that provider, and changes to its pages or API may require updates to this app.

## Requirements

- Windows 10 or 11, 64-bit.
- [Python 3.10–3.14](https://www.python.org/downloads/windows/), 64-bit, with Tcl/Tk.
  Python 3.14 is the version used to validate this release.
- [Node.js LTS](https://nodejs.org/en/download) on `PATH`.
- [FFmpeg and ffprobe](https://www.ffmpeg.org/download.html) on `PATH`.
- Microsoft Edge or Google Chrome for titles that need browser verification.

Python dependencies are pinned in [requirements.txt](requirements.txt).
Node.js, FFmpeg, browsers, and their binaries are not bundled in this repository.

## Quick start

1. Download and extract the source ZIP, or clone this repository.
2. Install the requirements above. Reopen your terminal after changing `PATH`.
3. Double-click **Setup.cmd**. It creates `.venv` in this project and installs
   the pinned Python packages. It does not change global Python packages.
4. Double-click **Vidbox Downloader.cmd**.
5. Paste a Vidbox movie or TV URL, choose a folder, and click **Download selection**.

For TV URLs, the episode list loads automatically. Open **Choose episodes**, tick
seasons or individual episodes, then click **Done**. Files download in episode order.
An episode that exhausts its retries is marked Failed and the queue moves on.

If verification is required, complete the check and press Play in the separate
player window. The app captures the stream and closes that window. Your ordinary
browser profile is not used.

To resume, select the same titles, quality, and output folder. Completed MP4 files
are not overwritten. **Stop** preserves partial progress and cancels pending items.
Choose **0.5 MB/s** for a lighter load, or raise the speed limit when desired.

## Command line

From PowerShell in the project folder, replace `12345` with the numeric ID from
your Vidbox link:

```powershell
& '.\Vidbox Downloader.cmd' https://vidbox.wtf/movie/12345
& '.\Vidbox Downloader.cmd' https://vidbox.wtf/tv/12345 --list-episodes
& '.\Vidbox Downloader.cmd' https://vidbox.wtf/tv/12345 --season 1 --episode 2
& '.\Vidbox Downloader.cmd' https://vidbox.wtf/tv/12345 --seasons 1-2
& '.\Vidbox Downloader.cmd' https://vidbox.wtf/tv/12345 --seasons 1,3 --episodes 1-3,7
& '.\Vidbox Downloader.cmd' https://vidbox.wtf/tv/12345 --all-episodes --speed-limit 0.5
```

Useful options:

| Option | Behavior |
| --- | --- |
| `--output "D:\Videos"` | Choose an output folder. |
| `--quality 720` | Limit the selected video height; default is `best`. |
| `--speed-limit 0.5` | Limit downloads in MB/s; `0` means unlimited. Default: `1`. |
| `--retries 10` | Set recovery retries per file, from 0 to 20. Default: `5`. |
| `--test` | Verify one short temporary sample of a single selected title. |
| `--no-browser` | Report verification requirements without opening a browser. |
| `--resolve-only` | Print a temporary stream URL and its required referer. |
| `--version` | Show the release version. |

Run `powershell -NoProfile -ExecutionPolicy Bypass -File .\Setup.ps1 -CheckOnly`
to check dependencies without installing anything.

## Local data and troubleshooting

Downloads default to `downloads/`. Browser verification uses `.vidbox-browser/`.
Temporary worker files are cleaned up after a queue or episode-list request.
These paths, virtual environments, logs, and video files are excluded by `.gitignore`.

- **No episode list:** check the URL and use **Load episodes**. The Max provider
  may be unavailable for that title.
- **Stream source changed:** the partial file is preserved. Use a new output
  folder to restart rather than append a different source to it.
- **Repeated refusals:** restart to obtain fresh credentials, keep the same
  connection during a download, and include the redacted log when filing an issue.
- **Missing dependency:** install Node.js/FFmpeg on `PATH`, then rerun Setup.cmd.

Temporary stream URLs contain access tokens. Omit those URLs, browser profiles,
and downloaded content from issues and pull requests.

## Development and tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -p 'test_*.py' -v
node --check decode-streams.cjs
```

Tests use synthetic video and local HTTP fixtures; they do not download movies
or depend on the live provider. They exercise recovery, frame counts, worker reuse,
cancellation, the picker, resource limits, and source-archive contents.
GitHub Actions is configured for Windows with Python 3.11 and 3.14.

## Build and share a release

```powershell
.\.venv\Scripts\python.exe tools\build_release.py
```

This creates a versioned source ZIP and SHA-256 checksum in `dist/`. The builder
uses [release-files.txt](release-files.txt) as an explicit allowlist, so local data
and environments cannot be accidentally swept into the archive.

To publish a new empty GitHub repository, run these commands in this folder
after substituting your account name and configuring your Git identity:

```powershell
git init -b main
git add .
git commit -m "Initial release"
git remote add origin https://github.com/YOUR_NAME/vidbox-downloader.git
git push -u origin main
```

Alternatively, extract the source ZIP and upload the files inside its top-level
folder through GitHub's website. Attach the ZIP and checksum to a GitHub Release
when you want a downloadable source package. This is a source release, so users
still run Setup.cmd; it is not a standalone executable.

## License

[MIT](LICENSE). See [THIRD_PARTY.md](THIRD_PARTY.md) for external components.
