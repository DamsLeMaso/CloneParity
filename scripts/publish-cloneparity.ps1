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
    [string]$Description = 'Your project works. But does a fresh clone? Finds the minimal, verified set of local files and settings your build or tests silently depend on.',
    [switch]$Private,
    [switch]$SkipTests
)

$ErrorActionPreference = 'Stop'

function Invoke-Checked {
    param([string]$Exe, [string[]]$Arguments)
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { & $Exe @Arguments 2>&1 | ForEach-Object { Write-Host $_ } }
    finally { $ErrorActionPreference = $previous }
    if ($LASTEXITCODE -ne 0) {
        throw "Command failed ($LASTEXITCODE): $Exe $($Arguments -join ' ')"
    }
}

# $PSScriptRoot is empty in param defaults on Windows PowerShell 5.1.
if (-not $Path) { $Path = Split-Path -Parent $PSScriptRoot }
function Test-Native {
    # Windows PowerShell 5.1 turns native stderr into a terminating error under 'Stop'.
    param([string]$Exe, [string[]]$Arguments)
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { & $Exe @Arguments *> $null; return ($LASTEXITCODE -eq 0) }
    finally { $ErrorActionPreference = $previous }
}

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

if (-not (Test-Native gh @('auth', 'status'))) {
    throw "GitHub CLI is not authenticated. Run 'gh auth login' first."
}

$repo = "$Owner/$Name"
if (Test-Native gh @('repo', 'view', $repo)) {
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
if (-not (Test-Native git @('diff', '--cached', '--quiet'))) {
    Invoke-Checked git @('commit', '-m', 'CloneParity 0.1.0')
}

$visibility = if ($Private) { '--private' } else { '--public' }
Invoke-Checked gh @('repo', 'create', $repo, $visibility, '--source', '.', '--remote', 'origin',
    '--description', $Description, '--push')

Write-Host "Published: https://github.com/$repo"
