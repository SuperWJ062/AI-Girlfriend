#requires -Version 5.1
<#
.SYNOPSIS
  独立启动 Windows 原生 Ditto-TalkingHead 数字人引擎（127.0.0.1:8383）。
  不影响原有 WSL2 Duix 脚本。
#>
[CmdletBinding()]
param(
    [int]$Port = 8383
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)

foreach ($proxyName in @("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY")) {
    $val = [Environment]::GetEnvironmentVariable($proxyName)
    if ([string]::IsNullOrEmpty($val)) { $val = [Environment]::GetEnvironmentVariable($proxyName.ToLower()) }
    [Environment]::SetEnvironmentVariable($proxyName.ToLower(), $null)
    if ([string]::IsNullOrEmpty($val)) { [Environment]::SetEnvironmentVariable($proxyName, $null) }
    else { [Environment]::SetEnvironmentVariable($proxyName, $val) }
}

$appRoot = $PSScriptRoot
$bundleRoot = Split-Path $appRoot -Parent
$python = Join-Path $bundleRoot "runtime\python311\python.exe"
$ffmpegHome = Join-Path $bundleRoot "runtime\ffmpeg"
$torchLib = Join-Path $appRoot ".venv\Lib\site-packages\torch\lib"
$dittoOverlay = Join-Path $appRoot ".venv-ditto-overlay"
$sitePackages = Join-Path $appRoot ".venv\Lib\site-packages"
$dittoSrc = Join-Path $appRoot "ditto-talkinghead"

$env:PATH = "$torchLib;$ffmpegHome;$env:PATH"
$env:PYTHONPATH = "$dittoOverlay;$sitePackages;$dittoSrc"
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONNOUSERSITE = "1"
$env:HF_HUB_OFFLINE = "1"
$env:TRANSFORMERS_OFFLINE = "1"

Set-Location (Join-Path $appRoot "ditto-server")
& $python (Join-Path $appRoot "ditto-server\server.py") --port $Port
