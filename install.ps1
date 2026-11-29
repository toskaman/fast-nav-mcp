<#
.SYNOPSIS
    One-command Windows installer for FastNavMCP + Cross-Agent Token Shield.
.DESCRIPTION
    Builds fast-nav-mcp.exe in release mode, installs it to $HOME\.local\bin\fast-nav-mcp.exe
    (with .old rotation if locked), adds $HOME\.local\bin to User PATH (unless -NoPath),
    optionally installs companion CLI tools (ripgrep, fd, ast-grep, rtk), synchronizes
    MCP configs/rules/skills/hooks across installed AI coding agents, and verifies the deployment.
.EXAMPLE
    .\install.ps1
.EXAMPLE
    .\install.ps1 -InstallCliTools -OnlyInstalled
.EXAMPLE
    .\install.ps1 -NoPath -ScanRoots "D:\Projects","E:\Workspace"
#>
[CmdletBinding()]
param(
    [switch]$InstallCliTools,
    [switch]$OnlyInstalled,
    [switch]$NoPath,
    [string[]]$ScanRoots = @()
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = $PSScriptRoot
$BuiltBinaryPath = Join-Path $RepoRoot "target\release\fast-nav-mcp.exe"
$InstallDir = Join-Path $HOME ".local\bin"
$InstalledBinaryPath = Join-Path $InstallDir "fast-nav-mcp.exe"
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

function Install-BinaryWithRotation([string]$SourceExe, [string]$DestDir, [string]$DestExe) {
    if (-not (Test-Path $DestDir)) {
        New-Item -ItemType Directory -Path $DestDir -Force | Out-Null
    }

    $oldExe = "$DestExe.old"
    if (Test-Path $oldExe) {
        Remove-Item -Path $oldExe -Force -ErrorAction SilentlyContinue
    }

    if (Test-Path $DestExe) {
        try {
            Move-Item -Path $DestExe -Destination $oldExe -Force -ErrorAction Stop
        } catch {
            $fallbackOld = "$DestExe.old.$([DateTimeOffset]::UtcNow.ToUnixTimeSeconds())"
            try {
                Move-Item -Path $DestExe -Destination $fallbackOld -Force -ErrorAction Stop
                Write-WarnMsg "Rotated locked binary to $fallbackOld"
            } catch {
                Write-WarnMsg "Could not rotate existing $DestExe before copy: $($_.Exception.Message)"
            }
        }
    }

    Copy-Item -Path $SourceExe -Destination $DestExe -Force

    if (Test-Path $oldExe) {
        Remove-Item -Path $oldExe -Force -ErrorAction SilentlyContinue
    }
}

function Ensure-UserPathContains([string]$DirPath) {
    $normTarget = $DirPath.Trim().TrimEnd("\")
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    $userSegments = @()
    if (-not [string]::IsNullOrWhiteSpace($userPath)) {
        $userSegments = @($userPath -split ";" | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
    }

    $inUserPath = $false
    foreach ($seg in $userSegments) {
        if ($seg.Trim().TrimEnd("\") -ieq $normTarget) {
            $inUserPath = $true
            break
        }
    }

    if (-not $inUserPath) {
        $newUserPath = ($userSegments + @($DirPath)) -join ";"
        [Environment]::SetEnvironmentVariable("Path", $newUserPath, "User")
        Write-Ok "Added $DirPath to User PATH."
    } else {
        Write-Ok "$DirPath is already present in User PATH."
    }

    $procSegments = @($env:PATH -split ";" | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
    $inProcPath = $false
    foreach ($seg in $procSegments) {
        if ($seg.Trim().TrimEnd("\") -ieq $normTarget) {
            $inProcPath = $true
            break
        }
    }
    if (-not $inProcPath) {
        $env:PATH = "$DirPath;$env:PATH"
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
Get-ChildItem "$BuiltBinaryPath*.old" -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
if (Test-Path $BuiltBinaryPath) {
    try {
        $staleName = "fast-nav-mcp.$([System.Guid]::NewGuid().ToString('N').Substring(0,8)).old"
        Rename-Item -Path $BuiltBinaryPath -NewName $staleName -Force -ErrorAction Stop
        Write-WarnMsg "Moved active target\release\fast-nav-mcp.exe to $staleName so Cargo can emit fresh release binary."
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

if (-not (Test-Path $BuiltBinaryPath)) {
    throw "Expected binary not found at $BuiltBinaryPath"
}

# 3. Install binary to $HOME\.local\bin\fast-nav-mcp.exe & update User PATH
Write-Step "Installing binary to $InstalledBinaryPath..."
Install-BinaryWithRotation -SourceExe $BuiltBinaryPath -DestDir $InstallDir -DestExe $InstalledBinaryPath

if (-not $NoPath) {
    Ensure-UserPathContains -DirPath $InstallDir
} else {
    Write-WarnMsg "Skipped User PATH update (-NoPath)."
}

$versionOut = & $InstalledBinaryPath --version
$schemaOut = & $InstalledBinaryPath --schema-stats
Write-Ok "Installed $versionOut ($schemaOut) at $InstalledBinaryPath"

# 4. Optional companion CLI tools
if ($InstallCliTools) {
    Install-CompanionCliTools
}

# 5. Sync agents (+ optional project scan roots) using installed binary path
$commonArgs = @($SyncScript, "--binary", $InstalledBinaryPath)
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

# 6. Verify deployment
Write-Step "Verifying installation..."
& $py.Cmd @($py.Prefix + $commonArgs + @("--verify"))
if ($LASTEXITCODE -ne 0) {
    throw "sync_agents.py --verify reported issues (exit code $LASTEXITCODE)"
}

Write-Ok "FastNavMCP is installed and verified! Restart your AI editor/CLI to activate."
