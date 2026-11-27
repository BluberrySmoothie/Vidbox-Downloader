$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'python-runtime.ps1')
$python = Find-VidboxPython -ProjectRoot $PSScriptRoot
& $python -c 'import yt_dlp, playwright, tkinter' 2>$null
if ($LASTEXITCODE -ne 0) { throw 'Python packages are missing. Double-click Setup.cmd first.' }
& $python (Join-Path $PSScriptRoot 'vidbox_downloader.py') @args
if ($LASTEXITCODE -ne 0) { throw "Vidbox Downloader exited with code $LASTEXITCODE." }
