<#
.SYNOPSIS
    Publishes CloneParity to a new public GitHub repository.

.DESCRIPTION
    Checks the prerequisites, runs the test suite, initializes Git if needed,
    creates the initial commit, creates the GitHub repository and pushes.
    Stops at the first error and never overwrites an existing remote repository.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\scripts\publish-cloneparity.ps1
    powershell -ExecutionPolicy Bypass -File .\scripts\publish-cloneparity.ps1 -Private
#>
[CmdletBinding()]
param(
    [string]$Owner = 'DamsLeMaso',
    [string]$Name = 'CloneParity',
    [string]$Path = '',
    [string]$Description = 'Your project works. But does a fresh clone? Finds the git-ignored local files your tests silently depend on.',
    [switch]$Private,
    [switch]$SkipTests
)

$ErrorActionPreference = 'Stop'

function Invoke-Checked {
    param([string]$Exe, [string[]]$Arguments)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Command failed ($LASTEXITCODE): $Exe $($Arguments -join ' ')"
    }
}

# $PSScriptRoot is empty in param defaults on Windows PowerShell 5.1.
if (-not $Path) { $Path = Split-Path -Parent $PSScriptRoot }
$Path = (Resolve-Path $Path).Path
if (-not (Test-Path (Join-Path $Path 'cloneparity\__init__.py'))) {
    throw "No CloneParity sources found in $Path"
}
Set-Location $Path

foreach ($tool in 'git', 'gh', 'python') {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
        throw "$tool is not installed or not on PATH."
    }
}

gh auth status *> $null
if ($LASTEXITCODE -ne 0) {
    throw "GitHub CLI is not authenticated. Run 'gh auth login' first."
}

$repo = "$Owner/$Name"
gh repo view $repo *> $null
if ($LASTEXITCODE -eq 0) {
    throw "$repo already exists on GitHub. Nothing was changed."
}

if (-not $SkipTests) {
    Write-Host 'Running tests...'
    Invoke-Checked python @('-m', 'unittest', 'discover', '-s', 'tests')
    Invoke-Checked python @('examples/demo.py')
}

if (-not (Test-Path (Join-Path $Path '.git'))) {
    Invoke-Checked git @('init', '-b', 'main')
}

Invoke-Checked git @('add', '-A')
git diff --cached --quiet
if ($LASTEXITCODE -ne 0) {
    Invoke-Checked git @('commit', '-m', 'CloneParity 0.1.0')
}

$visibility = if ($Private) { '--private' } else { '--public' }
Invoke-Checked gh @('repo', 'create', $repo, $visibility, '--source', '.', '--remote', 'origin',
    '--description', $Description, '--push')

Write-Host "Published: https://github.com/$repo"
