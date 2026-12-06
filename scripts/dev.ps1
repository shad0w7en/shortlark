# Run Shortlark from source as an isolated development copy.
#
#   .\scripts\dev.ps1 window            # open the Shortlark window
#   .\scripts\dev.ps1 doctor --offline  # any shortlark command
#
# It sets STREAMCLIPPER_HOME to a separate folder (default %LOCALAPPDATA%\ShortlarkDev) and
# STREAMCLIPPER_DEV=1, so the development copy:
#   - never reads or writes the real app folder (%APPDATA%\StreamClipper),
#   - never creates, removes or repoints the "Shortlark Shorts" Windows task,
#   - needs its own test replay folder (paths.replay_dir, not OBS's recording folder),
#   - only pretends to upload (youtube.dry_run = "auto" is on in development).
# Set STREAMCLIPPER_DEV_HOME or STREAMCLIPPER_DEV_PYTHON to use another folder or Python.

$ErrorActionPreference = "Stop"
$repo = Split-Path $PSScriptRoot -Parent
$python = $env:STREAMCLIPPER_DEV_PYTHON
if (-not $python) {
    $python = Join-Path (Split-Path $repo -Parent) "shortlark-dev-py312\Scripts\python.exe"
}
if (-not (Test-Path $python)) {
    throw "Python for development was not found at $python. Create it with: py -V:3.12 -m venv `"$(Split-Path (Split-Path $python -Parent) -Parent)`""
}
$home_dir = $env:STREAMCLIPPER_DEV_HOME
if (-not $home_dir) { $home_dir = Join-Path $env:LOCALAPPDATA "ShortlarkDev" }
$real = Join-Path $env:APPDATA "StreamClipper"
if ((Resolve-Path -LiteralPath $home_dir -ErrorAction SilentlyContinue).Path -eq (Resolve-Path -LiteralPath $real -ErrorAction SilentlyContinue).Path -and (Test-Path $real)) {
    throw "The development folder must not be the real app folder ($real)."
}
New-Item -ItemType Directory -Force $home_dir | Out-Null
$env:STREAMCLIPPER_HOME = $home_dir
$env:STREAMCLIPPER_DEV = "1"
Write-Host "Shortlark development copy. App folder: $home_dir (dry run unless youtube.dry_run = off)"

if ($args.Count -gt 0 -and $args[0] -eq "window") {
    & $python -c "from stream_clipper.gui import gui_main; raise SystemExit(gui_main())" @($args | Select-Object -Skip 1)
} else {
    & $python -m stream_clipper @args
}
exit $LASTEXITCODE
