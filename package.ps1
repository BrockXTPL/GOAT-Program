$ErrorActionPreference='Stop'
Set-Location $PSScriptRoot
$env:PYINSTALLER_CONFIG_DIR=Join-Path $PSScriptRoot 'cache'
python -m PyInstaller --noconfirm --clean --onefile --windowed --noupx --name 'The Burning Goat' --icon Goat.ico --version-file version.txt --add-data 'Goat.ico:.' --add-data 'badge.png:.' --add-data 'goat.so:.' --add-data 'goat-test-only.so:.' --add-data 'dashboard:dashboard' --copy-metadata solders --copy-metadata typing_extensions --copy-metadata jsonalias --exclude-module numpy --exclude-module matplotlib --exclude-module IPython --exclude-module pytest --exclude-module pandas desktop.py *> compile.log
Get-Content compile.log -Tail 16
exit $LASTEXITCODE
