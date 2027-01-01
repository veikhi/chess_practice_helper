<#  Build tt.exe with the table bundled.
    .\scripts\build_exe.ps1 -Table .\think_time_table.json          # onedir (recommended)
    .\scripts\build_exe.ps1 -Table .\think_time_table.json -OneFile
    Without -Table an UNMEASURED placeholder is bundled. #>
param([string]$Table = "", [switch]$OneFile)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if ($Table) { $Table = (Resolve-Path $Table).Path }
Set-Location $root

function Invoke-Checked([string[]]$Arguments) {
    & python @Arguments
    if ($LASTEXITCODE -ne 0) { throw "python $($Arguments -join ' ') failed ($LASTEXITCODE)" }
}

Invoke-Checked @("-m", "pip", "install", ".", "pyinstaller")

$stage = Join-Path $root "build\stage"
New-Item -ItemType Directory -Force $stage | Out-Null
if ($Table) {
    $ext = [IO.Path]::GetExtension($Table).ToLower()
    $data = Join-Path $stage "think_time_table$ext"
    Copy-Item $Table $data -Force
} else {
    Write-Warning "No -Table given: bundling the unmined placeholder prior."
    $data = Join-Path $stage "think_time_table.json"
    Invoke-Checked @("-m", "think_time_estimator", "init-prior", $data)
}

$mode = if ($OneFile) { "--onefile" } else { "--onedir" }
Invoke-Checked @("-m", "PyInstaller", "--noconfirm", "--clean", "--console", $mode,
    "--name", "tt", "--paths", "src", "--specpath", "build",
    "--add-data", "$data;.",
    "--exclude-module", "zstandard", "--exclude-module", "lightgbm",
    "--exclude-module", "think_time_estimator.collect", "--exclude-module", "sqlite3",
    "scripts\tt_entry.py")

$exe = if ($OneFile) { "dist\tt.exe" } else { "dist\tt\tt.exe" }
$req = Join-Path $stage "smoke.json"
Set-Content -Path $req -Value '{"moves":["e2e4"]}' -Encoding ascii
& $exe predict --json-file $req
if ($LASTEXITCODE -ne 0) { throw "smoke test failed" }
Write-Host "Built $exe"
