function Find-VidboxPython {
    param([string]$ProjectRoot, [switch]$IgnoreVirtualEnvironment)
    $candidates = [Collections.Generic.List[string]]::new()
    if (-not $IgnoreVirtualEnvironment) {
        $candidates.Add((Join-Path $ProjectRoot '.venv\Scripts\python.exe'))
    }
    foreach ($commandName in @('python.exe','python3.exe')) {
        foreach ($command in @(Get-Command $commandName -All -ErrorAction SilentlyContinue)) {
            if ($command.Source -and $command.Source -notlike '*\WindowsApps\*') {
                $candidates.Add($command.Source)
            }
        }
    }
    $launcher = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($launcher -and $launcher.Source -notlike '*\WindowsApps\*') {
        try {
            $detected = & $launcher.Source -3 -c 'import sys; print(sys.executable)' 2>$null
            if ($LASTEXITCODE -eq 0 -and $detected) { $candidates.Add(([string]$detected).Trim()) }
        } catch { }
    }
    $ytCommand = Get-Command yt-dlp.exe -ErrorAction SilentlyContinue
    if ($ytCommand) {
        $candidates.Add((Join-Path (Split-Path (Split-Path $ytCommand.Source -Parent) -Parent) 'python.exe'))
    }
    foreach ($registryRoot in @('HKCU:\Software\Python\PythonCore','HKLM:\Software\Python\PythonCore','HKLM:\Software\WOW6432Node\Python\PythonCore')) {
        foreach ($version in @(Get-ChildItem $registryRoot -ErrorAction SilentlyContinue)) {
            $installKey = Get-Item (Join-Path $version.PSPath 'InstallPath') -ErrorAction SilentlyContinue
            if ($installKey) {
                $executable = $installKey.GetValue('ExecutablePath')
                $installDirectory = $installKey.GetValue('')
                if ($executable) { $candidates.Add([string]$executable) }
                elseif ($installDirectory) { $candidates.Add((Join-Path $installDirectory 'python.exe')) }
            }
        }
    }
    foreach ($candidate in @($candidates | Select-Object -Unique)) {
        if (Test-Path -LiteralPath $candidate -PathType Leaf) {
            try {
                & $candidate -c 'import sys, tkinter; sys.exit(0 if (3,10) <= sys.version_info[:2] < (3,15) and sys.maxsize > 2**32 else 1)' 2>$null
                if ($LASTEXITCODE -eq 0) { return $candidate }
            } catch { }
        }
    }
    throw 'Install 64-bit Python 3.10-3.14 with Tcl/Tk support, then run Setup.cmd again.'
}
