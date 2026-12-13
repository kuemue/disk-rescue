# Builds dist\disk-rescue.exe. Run from the repo folder: .\build.ps1
# CI passes -Python with its own interpreter.
param([string]$Python = ".venv\Scripts\python.exe")
$ErrorActionPreference = "Stop"
& $Python -m PyInstaller --noconfirm --clean disk-rescue.spec
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$exe = "dist\disk-rescue.exe"
"{0}  {1:N1} MB" -f $exe, ((Get-Item $exe).Length / 1MB)
