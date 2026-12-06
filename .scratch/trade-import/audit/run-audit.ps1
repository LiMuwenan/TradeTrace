<#
  One-shot wrapper for the OCR import audit.

  Steps:
    1. OCR images -> ocr-rapid.json      (skipped with -SkipOcr)
    2. parse with vitest into out/report.json
    3. build out/index.html

  ASCII only on purpose: Windows PowerShell 5.1 reads a .ps1 as ANSI when it has no BOM,
  so non-ASCII text here would be garbled. See README.md for the manual commands.
#>
param(
  [string]$ImageDir = '',
  [switch]$SkipOcr
)

$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$repo = [System.IO.Path]::GetFullPath((Join-Path $here '..\..\..'))
$everything = Join-Path $repo 'everything'

if (-not $ImageDir) { $ImageDir = Join-Path $everything 'assets\ocr\tonghuashun' }
if (-not (Test-Path $ImageDir)) { throw "Image dir not found: $ImageDir" }

$venvPython = Join-Path $here '.venv\Scripts\python.exe'
if (Test-Path $venvPython) { $python = $venvPython } else { $python = 'python' }

if ($SkipOcr) {
  Write-Host '[1/3] OCR skipped (-SkipOcr)'
} else {
  Write-Host "[1/3] OCR: $ImageDir"
  & $python (Join-Path $here 'ocr_rapid.py') $ImageDir (Join-Path $here 'ocr-rapid.json')
  if ($LASTEXITCODE -ne 0) { throw 'OCR step failed' }
}

Write-Host '[2/3] parse with vitest'
Push-Location $everything
try {
  & npx.cmd vitest run --config (Join-Path $here 'vitest.audit.config.ts')
  if ($LASTEXITCODE -ne 0) { throw 'parse step failed' }
} finally {
  Pop-Location
}

Write-Host '[3/3] build report'
& $python (Join-Path $here 'build_report.py') $ImageDir (Join-Path $here 'ocr-rapid.json')
if ($LASTEXITCODE -ne 0) { throw 'report step failed' }

Write-Host ('done -> ' + (Join-Path $here 'out\index.html'))
