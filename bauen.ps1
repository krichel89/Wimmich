# Wimmich lokal bauen - dieselben Schritte wie die GitHub-Action
# (.github/workflows/build.yml), nur auf diesem Rechner. Gedacht als
# Ersatz, solange der Actions-Speicher voll ist.
#
# Aufruf aus dem Projektverzeichnis:
#
#   .venv\Scripts\python.exe -m PowerShell   # NICHT nötig
#   powershell -ExecutionPolicy Bypass -File bauen.ps1
#
# Die Ausführungsrichtlinie steht hier bewusst im Aufruf: Activate.ps1
# wird auf diesem Rechner verweigert, deshalb wird auch dieses Skript
# nicht über ein aktiviertes venv gestartet, sondern greift direkt auf
# .venv\Scripts\python.exe zu.
#
# Ergebnis: dist\Wimmich\ und Wimmich_<version>_Windows.zip
#
# Schalter:
#   -MitOpenCV        OpenCV mitpacken (bessere Rissreparatur, +195 MB)
#   -OhneExiftool     exiftool nicht neu holen (nimmt build\exiftool,
#                     falls schon da) - spart bei wiederholten Läufen
#                     den Download

[CmdletBinding()]
param(
    [switch]$MitOpenCV,
    [switch]$OhneExiftool
)

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

# Festgenagelt wie in der Action: derselbe Tag soll in einem Jahr noch
# dasselbe Ergebnis bauen.
$ExiftoolVersion = "13.71"
$PyInstallerVersion = "6.22.0"

$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    throw "Kein .venv gefunden ($python). Erst: python -m venv .venv"
}

# --- Version aus dem Quelltext, nicht von Hand eintippen
$line = Select-String -Path wimmich/__init__.py -Pattern '__version__\s*=\s*"([^"]+)"'
$version = $line.Matches[0].Groups[1].Value
Write-Host "Wimmich $version wird gebaut" -ForegroundColor Cyan

# --- Abhängigkeiten
Write-Host "`n== Abhängigkeiten ==" -ForegroundColor Cyan
& $python -m pip install --upgrade pip
& $python -m pip install -r requirements.txt
if ($MitOpenCV) {
    Write-Host "OpenCV wird mitgepackt"
    & $python -m pip install "opencv-python>=4.9,<5"
}
& $python -m pip install "pyinstaller==$PyInstallerVersion"

# Achtung, schon zweimal passiert: pip landet auf diesem Rechner gern im
# Benutzerprofil statt in der venv. Dann baut PyInstaller gegen andere
# Fassungen, als das Programm im Betrieb sieht.
$ziel = & $python -c "import PyQt6, os; print(os.path.dirname(os.path.dirname(PyQt6.__file__)))"
if ($ziel -notlike "*$PSScriptRoot*") {
    Write-Host "WARNUNG: PyQt6 kommt aus $ziel, nicht aus der venv." -ForegroundColor Yellow
    Write-Host "         Weiterbauen geht, aber es wird gepackt, was DORT liegt." -ForegroundColor Yellow
}

# --- exiftool beilegen (kein Python-Modul, PyInstaller findet es nicht)
if ($OhneExiftool -and (Test-Path "build/exiftool/exiftool.exe")) {
    Write-Host "`n== exiftool: vorhandenes build\exiftool wird benutzt ==" -ForegroundColor Cyan
} else {
    Write-Host "`n== exiftool $ExiftoolVersion holen ==" -ForegroundColor Cyan
    New-Item -ItemType Directory -Force -Path build | Out-Null
    $zip = "build/exiftool.zip"
    # Gebraucht wird die WINDOWS-Fassung exiftool-<version>_64.zip (mit
    # eigener Perl-Umgebung), NICHT das Quellarchiv.
    $urls = @(
        "https://sourceforge.net/projects/exiftool/files/exiftool-${ExiftoolVersion}_64.zip/download",
        "https://exiftool.org/exiftool-${ExiftoolVersion}_64.zip"
    )
    $ok = $false
    foreach ($u in $urls) {
        Write-Host "Versuche $u"
        curl.exe -L --fail --retry 3 --retry-delay 5 -o $zip $u
        if ($LASTEXITCODE -eq 0 -and (Test-Path $zip)) { $ok = $true; break }
    }
    if (-not $ok) {
        throw "exiftool $ExiftoolVersion konnte nicht geladen werden. Neuere Fassung unter https://sourceforge.net/projects/exiftool/files/ nachsehen und ExiftoolVersion oben anpassen."
    }
    # SourceForge liefert bei Problemen eine HTML-Seite mit Code 200.
    $bytes = [System.IO.File]::ReadAllBytes($zip)[0..1]
    if ($bytes[0] -ne 0x50 -or $bytes[1] -ne 0x4B) {
        throw "Heruntergeladene Datei ist kein ZIP - vermutlich eine Fehlerseite."
    }
    Remove-Item build/exiftool_raw -Recurse -Force -ErrorAction SilentlyContinue
    Expand-Archive -Path $zip -DestinationPath build/exiftool_raw -Force

    $inner = Get-ChildItem build/exiftool_raw -Directory | Select-Object -First 1
    if ($null -eq $inner) { $inner = Get-Item build/exiftool_raw }
    Remove-Item build/exiftool -Recurse -Force -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Force -Path build/exiftool | Out-Null
    # Das (-k) im Dateinamen heißt „auf Tastendruck warten" - beim Aufruf
    # aus einem Programm heraus wäre das fatal, deshalb umbenennen.
    $exe = Get-ChildItem $inner.FullName -Filter "exiftool*.exe" | Select-Object -First 1
    if ($null -eq $exe) { throw "Keine exiftool-Programmdatei im Archiv gefunden." }
    Copy-Item $exe.FullName build/exiftool/exiftool.exe
    $files = Join-Path $inner.FullName "exiftool_files"
    if (-not (Test-Path $files)) {
        throw "exiftool_files fehlt. Versehentlich das Quellarchiv statt der Windows-Fassung geladen?"
    }
    Copy-Item $files build/exiftool/exiftool_files -Recurse
}

$out = & build/exiftool/exiftool.exe -ver
Write-Host "exiftool meldet: $out"
if ($LASTEXITCODE -ne 0) { throw "exiftool laeuft nicht" }

# --- Bauen
Write-Host "`n== PyInstaller ==" -ForegroundColor Cyan
# --onedir, nicht --onefile: exiftool_files besteht aus tausenden kleiner
# Perl-Dateien. Bei --onefile würden die bei JEDEM Start ausgepackt.
& $python -m PyInstaller `
    --noconfirm `
    --clean `
    --onedir `
    --windowed `
    --name Wimmich `
    --icon wimmich.ico `
    --add-data "build/exiftool;exiftool" `
    --collect-all rawpy `
    --exclude-module tkinter `
    --exclude-module matplotlib `
    --exclude-module pytest `
    --exclude-module IPython `
    main.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller ist gescheitert" }

# --- Paket prüfen (lieber hier scheitern als beim Benutzer)
Write-Host "`n== Paket prüfen ==" -ForegroundColor Cyan
if (-not (Test-Path "dist/Wimmich/Wimmich.exe")) { throw "Wimmich.exe wurde nicht gebaut" }
$bundled = Get-ChildItem dist/Wimmich -Recurse -Filter "exiftool.exe" | Select-Object -First 1
if ($null -eq $bundled) { throw "exiftool fehlt im Paket" }
& $bundled.FullName -ver | Out-Null
# Fehlt qjpeg.dll, bleiben ALLE Kacheln leer - ohne Fehlermeldung. Seit
# 0.3.26 weicht Wimmich auf Pillow aus, der schnelle Weg soll aber drin sein.
$jpeg = Get-ChildItem dist/Wimmich -Recurse -Filter "qjpeg.dll" | Select-Object -First 1
if ($null -eq $jpeg) {
    Write-Host "WARNUNG: qjpeg.dll fehlt - Vorschauen laufen über den Pillow-Notweg" -ForegroundColor Yellow
}
# Das fertige Programm sich selbst prüfen lassen: exiftool, JPEG,
# RAW, HEIC, HTTPS. Fensterprogramme warten nicht von allein.
$lauf = Start-Process "dist/Wimmich/Wimmich.exe" -ArgumentList "--selbsttest" -Wait -PassThru `
        -RedirectStandardOutput build/selbsttest.txt
Get-Content build/selbsttest.txt -Encoding utf8 -ErrorAction SilentlyContinue
if ($lauf.ExitCode -ne 0) { throw "Selbsttest fehlgeschlagen ($($lauf.ExitCode))" }

$groesse = [math]::Round((Get-ChildItem dist/Wimmich -Recurse |
           Measure-Object -Property Length -Sum).Sum / 1MB, 1)
Write-Host "Paketgroesse: $groesse MB"

# --- Zusatzdateien und ZIP
Copy-Item README.md dist/Wimmich/ -ErrorAction SilentlyContinue
if (Test-Path LICENSE) { Copy-Item LICENSE dist/Wimmich/ }
$lizenz = Get-ChildItem build/exiftool_raw -Recurse -Include "README","*.txt" `
          -ErrorAction SilentlyContinue |
          Where-Object { $_.Name -match "README|LICENSE|Artistic|Copying" } |
          Select-Object -First 1
if ($lizenz) { Copy-Item $lizenz.FullName dist/Wimmich/exiftool_README.txt }

$paket = "Wimmich_${version}_Windows.zip"
Compress-Archive -Path dist/Wimmich/* -DestinationPath $paket -Force
$mb = [math]::Round((Get-Item $paket).Length / 1MB, 1)
Write-Host "`nFertig: $paket ($mb MB)" -ForegroundColor Green
