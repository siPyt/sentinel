<#
.SYNOPSIS
    Stage and install Sentinel Wi-Fi onto the Raspberry Pi over SSH.

.DESCRIPTION
    Copies the standalone Wi-Fi files (sentinel-wifi helper, sentinel_wifi.py page/monitor,
    systemd unit, desktop launcher, and install-wifi.sh) to ~/sentinel-wifi-bundle on the Pi
    and runs `sudo bash ~/sentinel-wifi-bundle/install-wifi.sh`.

    Safe to re-run. Does not touch sentinel.service, config.yaml, eth0, or eth1.

.PARAMETER TargetHost
    SSH host alias or user@ip for the Pi (defaults to "sentinel").

.PARAMETER StageOnly
    Copy files to ~/sentinel-wifi-bundle without running sudo install-wifi.sh.
#>
[CmdletBinding()]
param(
    [string]$TargetHost = "sentinel",
    [switch]$StageOnly
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot

$Files = @(
    "scripts\sentinel-wifi",
    "scripts\sentinel_wifi.py",
    "scripts\sentinel-wifi-ui.sh",
    "scripts\sentinel-wifi.desktop",
    "scripts\install-wifi.sh",
    "systemd\sentinel-wifi.service"
)

foreach ($rel in $Files) {
    $full = Join-Path $RepoRoot $rel
    if (-not (Test-Path $full)) {
        throw "Missing required file: $full"
    }
}

Write-Host "Checking SSH reachability to '$TargetHost'..."
ssh -o BatchMode=yes -o ConnectTimeout=5 $TargetHost "echo ok" | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "Cannot reach '$TargetHost' over SSH. Plug into the Pi/switch first or check ~/.ssh/config."
}

Write-Host "Staging Wi-Fi files to ${TargetHost}:~/sentinel-wifi-bundle ..."
ssh $TargetHost "mkdir -p ~/sentinel-wifi-bundle"
if ($LASTEXITCODE -ne 0) { throw "Failed to create ~/sentinel-wifi-bundle on $TargetHost" }

$FullPaths = $Files | ForEach-Object { Join-Path $RepoRoot $_ }
scp @FullPaths "${TargetHost}:~/sentinel-wifi-bundle/"
if ($LASTEXITCODE -ne 0) { throw "scp failed" }

ssh $TargetHost "sed -i 's/\r$//' ~/sentinel-wifi-bundle/*"
if ($LASTEXITCODE -ne 0) { throw "Failed to strip CRLF line endings on $TargetHost" }

if ($StageOnly) {
    Write-Host "Staged on $TargetHost. Install later on the Pi with:"
    Write-Host "  sudo bash ~/sentinel-wifi-bundle/install-wifi.sh"
    exit 0
}

Write-Host "Installing Sentinel Wi-Fi on $TargetHost (sudo password prompt may appear)..."
ssh -t $TargetHost "sudo bash ~/sentinel-wifi-bundle/install-wifi.sh"
if ($LASTEXITCODE -ne 0) { throw "Remote install failed (exit $LASTEXITCODE)" }

Write-Host "Done. Check status anytime with: ssh $TargetHost sentinel-wifi-status"
