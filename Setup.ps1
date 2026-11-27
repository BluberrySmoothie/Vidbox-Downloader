param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'python-runtime.ps1')

foreach ($tool in @('node.exe','ffmpeg.exe','ffprobe.exe')) {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
        throw "$tool is missing from PATH. See README.md for Node.js and FFmpeg installation links."
    }
}

if ($CheckOnly) {
    $python = Find-VidboxPython -ProjectRoot $PSScriptRoot
} else {
    $basePython = Find-VidboxPython -ProjectRoot $PSScriptRoot -IgnoreVirtualEnvironment
    $environmentPath = Join-Path $PSScriptRoot '.venv'
    $python = Join-Path $environmentPath 'Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $python)) {
        Write-Host 'Creating a project-local Python environment...'
        & $basePython -m venv $environmentPath
        if ($LASTEXITCODE -ne 0) { throw 'Could not create the local Python environment.' }
    }
    & $python -m pip --disable-pip-version-check install --requirement (Join-Path $PSScriptRoot 'requirements.txt')
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed. Check the error above and run Setup.cmd again.' }
}

& $python -c 'import sys, tkinter, yt_dlp, playwright; import importlib.metadata as m; print("Python:",sys.version.split()[0]); print("yt-dlp:",m.version("yt-dlp")); print("Playwright:",m.version("playwright"))'
if ($LASTEXITCODE -ne 0) { throw 'Python dependencies or Tcl/Tk are missing. Run Setup.cmd to install the packages.' }
& $python -m pip check
if ($LASTEXITCODE -ne 0) { throw 'Python dependency versions are inconsistent.' }
Write-Host 'Setup checks passed. Launch Vidbox Downloader.cmd.'
