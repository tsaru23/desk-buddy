# desk-buddy のインストーラーを、この PC で一式ビルドする。
#
#   powershell -ExecutionPolicy Bypass -File packaging\build.ps1 [-SkipTests]
#
# 前提:
#   pip install -e ".[dev,gui,watch,build]"
#   winget install --id JRSoftware.InnoSetup -e --silent   （Inno Setup 6）
#
# 結果: packaging\output\desk-buddy-setup-<version>.exe
# （GitHub Actions の release.yml も同じ手順を踏む）

param(
    [switch]$SkipTests
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

# pyproject.toml の version を、インストーラーのファイル名に使う
$m = Select-String -Path "pyproject.toml" -Pattern '^version\s*=\s*"([^"]+)"' | Select-Object -First 1
if (-not $m) { throw "pyproject.toml から version を読めませんでした" }
$Version = $m.Matches[0].Groups[1].Value
Write-Host "== desk-buddy $Version をビルドします"

# 1. テスト
if (-not $SkipTests) {
    Write-Host "== テスト"
    $env:PYTHONIOENCODING = "utf-8"
    python -m pytest tests/ -q -p no:cacheprovider
    if ($LASTEXITCODE -ne 0) { throw "テストが失敗しました" }
}

# 2. PyInstaller（onedir）
Write-Host "== PyInstaller"
if (Test-Path "dist\desk-buddy") { Remove-Item -Recurse -Force "dist\desk-buddy" }
python -m PyInstaller packaging\desk-buddy.spec --noconfirm --distpath dist --workpath build
if ($LASTEXITCODE -ne 0) { throw "PyInstaller が失敗しました" }
foreach ($f in "desk-buddy.exe", "desk-buddy-hook.exe") {
    if (-not (Test-Path "dist\desk-buddy\$f")) { throw "$f ができていません" }
}

# 3. Inno Setup
Write-Host "== Inno Setup"
$candidates = @(
    (Get-Command ISCC.exe -ErrorAction SilentlyContinue).Source,
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
) | Where-Object { $_ -and (Test-Path $_) }
if (-not $candidates) { throw "ISCC.exe が見つかりません。Inno Setup 6 を入れてください" }
$iscc = @($candidates)[0]

& $iscc "/DAppVersion=$Version" "packaging\desk-buddy.iss"
if ($LASTEXITCODE -ne 0) { throw "Inno Setup が失敗しました" }

$out = "packaging\output\desk-buddy-setup-$Version.exe"
if (-not (Test-Path $out)) { throw "$out ができていません" }
$mb = [math]::Round((Get-Item $out).Length / 1MB, 1)
Write-Host "== できました: $out ($mb MB)"
