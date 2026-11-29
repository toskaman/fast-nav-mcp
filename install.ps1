<#
.SYNOPSIS
    One-command Windows installer for FastNavMCP + Cross-Agent Token Shield.
.DESCRIPTION
    Builds fast-nav-mcp.exe in release mode, optionally installs companion CLI tools
    (ripgrep, fd, ast-grep, rtk), synchronizes MCP configs/rules/skills/hooks across
    installed AI coding agents, and verifies the deployment.
.EXAMPLE
    .\install.ps1
.EXAMPLE
    .\install.ps1 -InstallCliTools -OnlyInstalled
.EXAMPLE
    .\install.ps1 -ScanRoots "D:\Projects","E:\Workspace"
#>
[CmdletBinding()]
param(
    [switch]$InstallCliTools,
    [switch]$OnlyInstalled,
    [string[]]$ScanRoots = @()
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = $PSScriptRoot
$BinaryPath = Join-Path $RepoRoot "target\release\fast-nav-mcp.exe"
$SyncScript = Join-Path $RepoRoot "scripts\sync_agents.py"

function Write-Step([string]$Msg) {
    Write-Host "==> $Msg" -ForegroundColor Cyan
}

function Write-Ok([string]$Msg) {
    Write-Host "[OK] $Msg" -ForegroundColor Green
}

function Write-WarnMsg([string]$Msg) {
    Write-Host "[WARN] $Msg" -ForegroundColor Yellow
}

function Find-Python311 {
    $candidates = @(
        @{ Cmd = "py"; Prefix = @("-3") },
        @{ Cmd = "python"; Prefix = @() },
        @{ Cmd = "python3"; Prefix = @() }
    )
    foreach ($c in $candidates) {
        if (-not (Get-Command $c.Cmd -ErrorAction SilentlyContinue)) {
            continue
        }
        try {
            $ver = & $c.Cmd @($c.Prefix + @("-c", "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")) 2>$null
            if ($LASTEXITCODE -eq 0 -and $ver) {
                $parts = $ver.Trim().Split(".")
                if ([int]$parts[0] -gt 3 -or ([int]$parts[0] -eq 3 -and [int]$parts[1] -ge 11)) {
                    return $c
                }
            }
        } catch {
            continue
        }
    }
    throw "Python 3.11+ is required but was not found on PATH. Install Python 3.11+ and re-run."
}

function Remove-32BitMinGWFromPath {
    $segments = $env:PATH -split ";"
    $kept = New-Object System.Collections.Generic.List[string]
    $removed = New-Object System.Collections.Generic.List[string]

    foreach ($seg in $segments) {
        if ([string]::IsNullOrWhiteSpace($seg)) { continue }
        $is32BitMinGW = $false
        if ($seg -match "(?i)(mingw32|i686|dev-cpp)") {
            $is32BitMinGW = $true
        } elseif ($seg -match "(?i)mingw") {
            $gcc = Join-Path $seg "gcc.exe"
            if (Test-Path $gcc) {
                try {
                    $target = (& $gcc -dumpmachine 2>$null)
                    if ($target -match "(?i)(i686|mingw32)") {
                        $is32BitMinGW = $true
                    }
                } catch {
                    # Keep segment if probe fails
                }
            }
        }

        if ($is32BitMinGW) {
            $removed.Add($seg)
        } else {
            $kept.Add($seg)
        }
    }

    if ($removed.Count -gt 0) {
        $env:PATH = ($kept -join ";")
        Write-WarnMsg "Temporarily bypassed 32-bit MinGW on PATH for clean 64-bit build: $($removed -join ', ')"
    }
}

function Install-CompanionCliTools {
    Write-Step "Installing companion CLI tools (ripgrep, fd, ast-grep, rtk)..."
    $hasScoop = [bool](Get-Command "scoop" -ErrorAction SilentlyContinue)
    $hasCargo = [bool](Get-Command "cargo" -ErrorAction SilentlyContinue)

    if ($hasScoop) {
        foreach ($pkg in @("ripgrep", "fd", "ast-grep")) {
            Write-Host "  scoop install $pkg"
            & scoop install $pkg
        }
        # Attempt rtk via scoop or cargo
        if (-not (Get-Command "rtk" -ErrorAction SilentlyContinue)) {
            & scoop install rtk 2>$null
            if ($LASTEXITCODE -ne 0 -and $hasCargo) {
                Write-Host "  cargo install --locked rtk"
                & cargo install --locked rtk
            }
        }
    } elseif ($hasCargo) {
        foreach ($crate in @("ripgrep", "fd-find", "ast-grep", "rtk")) {
            Write-Host "  cargo install --locked $crate"
            & cargo install --locked $crate
        }
    } else {
        Write-WarnMsg "Neither scoop nor cargo found for optional CLI tools. Skipping."
    }
}

# 1. Verify toolchain
Write-Step "Checking Rust & Python prerequisites..."
if (-not (Get-Command "cargo" -ErrorAction SilentlyContinue)) {
    throw "Rust/Cargo not found. Install from https://rustup.rs/ and re-run."
}
$py = Find-Python311
Remove-32BitMinGWFromPath

# 2. Build release binary (rename locked running exe cleanly on Windows if active in an MCP client)
$OldBinaryPath = "$BinaryPath.old"
if (Test-Path $OldBinaryPath) {
    Remove-Item $OldBinaryPath -Force -ErrorAction SilentlyContinue
}
if (Test-Path $BinaryPath) {
    try {
        Move-Item -Path $BinaryPath -Destination $OldBinaryPath -Force -ErrorAction Stop
        Write-WarnMsg "Moved active fast-nav-mcp.exe to .old so Cargo can emit fresh release binary."
    } catch {
        # Best effort; proceed with cargo build
    }
}
Write-Step "Building fast-nav-mcp (release, --locked)..."
Push-Location $RepoRoot
try {
    & cargo build --release --locked
    if ($LASTEXITCODE -ne 0) {
        throw "cargo build failed with exit code $LASTEXITCODE"
    }
} finally {
    Pop-Location
}

if (-not (Test-Path $BinaryPath)) {
    throw "Expected binary not found at $BinaryPath"
}

$versionOut = & $BinaryPath --version
$schemaOut = & $BinaryPath --schema-stats
Write-Ok "Built $versionOut ($schemaOut)"

# 3. Optional companion CLI tools
if ($InstallCliTools) {
    Install-CompanionCliTools
}

# 4. Sync agents (+ optional project scan roots)
$commonArgs = @($SyncScript, "--binary", $BinaryPath)
if ($OnlyInstalled) {
    $commonArgs += "--only-installed"
}
if ($ScanRoots.Count -gt 0) {
    $commonArgs += "--scan-roots"
    $commonArgs += $ScanRoots
}

Write-Step "Synchronizing agents, rules, skills, and fail-open Claude hooks..."
& $py.Cmd @($py.Prefix + $commonArgs + @("--apply"))
if ($LASTEXITCODE -ne 0) {
    throw "sync_agents.py --apply failed with exit code $LASTEXITCODE"
}

# 5. Verify deployment
Write-Step "Verifying installation..."
& $py.Cmd @($py.Prefix + $commonArgs + @("--verify"))
if ($LASTEXITCODE -ne 0) {
    throw "sync_agents.py --verify reported issues (exit code $LASTEXITCODE)"
}

Write-Ok "FastNavMCP is installed and verified! Restart your AI editor/CLI to activate."
