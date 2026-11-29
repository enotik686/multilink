# Сборка Multilink.exe и Multilink-Setup.exe. Нужен Python с пакетами pyinstaller, pystray, pillow:
#   .\build.ps1 -Python C:\path\to\venv\Scripts\python.exe
# Подпись (чтобы Windows не предупреждала): .\build.ps1 -Python ... -SignPfx cert.pfx -SignPass пароль
# Нужен сертификат подписи кода (покупается у Sectigo, DigiCert и т. п.) и signtool из Windows SDK.
param([string]$Python = 'python', [string]$SignPfx = '', [string]$SignPass = '')
$ErrorActionPreference = 'Continue'   # PyInstaller пишет лог в stderr; ошибки ловим по коду выхода
Set-Location $PSScriptRoot
$work = Join-Path $env:TEMP 'multilink-build'
Remove-Item -Recurse -Force $work, dist -ErrorAction SilentlyContinue

$env:PYTHONIOENCODING = 'utf-8'
& $Python locales\build_translations.py --strict          # locales/*.json -> translations.py
if ($LASTEXITCODE) { throw 'translations incomplete' }

& $Python -c "import multilink_app as a; im=a.make_icon(True); im.save('multilink.ico', sizes=[(16,16),(24,24),(32,32),(48,48),(64,64)])"
if ($LASTEXITCODE) { throw 'icon failed' }

& $Python -m PyInstaller --noconfirm --onefile --windowed --uac-admin --collect-data customtkinter --exclude-module numpy --name Multilink --icon "$PSScriptRoot\multilink.ico" `
    --workpath "$work\app" --specpath $work --distpath "$work\app-dist" "$PSScriptRoot\multilink_app.py"
if ($LASTEXITCODE) { throw 'app build failed' }

function Sign-File([string]$File) {
    if (-not $SignPfx) { return }
    $tool = Get-ChildItem "${env:ProgramFiles(x86)}\Windows Kits\10\bin\*\x64\signtool.exe" -ErrorAction SilentlyContinue |
        Sort-Object FullName -Descending | Select-Object -First 1
    if (-not $tool) { throw 'signtool не найден — установи Windows SDK' }
    & $tool.FullName sign /f $SignPfx /p $SignPass /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 $File
    if ($LASTEXITCODE) { throw "подпись не удалась: $File" }
}
Sign-File "$work\app-dist\Multilink.exe"

& $Python -m PyInstaller --noconfirm --onefile --windowed --name Multilink-Setup --icon "$PSScriptRoot\multilink.ico" `
    --add-data "$work\app-dist\Multilink.exe;." `
    --workpath "$work\setup" --specpath $work --distpath "$PSScriptRoot\dist" "$PSScriptRoot\setup_app.py"
if ($LASTEXITCODE) { throw 'setup build failed' }
Sign-File "$PSScriptRoot\dist\Multilink-Setup.exe"

Get-Item dist\Multilink-Setup.exe | Select-Object Name, @{n='MB';e={[math]::Round($_.Length/1MB,1)}}
