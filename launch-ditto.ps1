#requires -Version 5.1
<#
.SYNOPSIS
  一键启动（Windows 原生 Ditto 数字人版）：完全独立于 WSL2，保留原有 launch.ps1 和 start-ours.ps1 不动。

.DESCRIPTION
  端口分配（全部仅监听 127.0.0.1）：
    7860  浏览器 UI
    8766  实时语音管线（WebSocket）
    8790  DSH 桥接（大模型 + 长期记忆 + 实时时间天气）
    8791  OmniVoice（声音克隆）
    8383  Windows 原生 Ditto-TalkingHead 数字人引擎（免 WSL2）
#>
[CmdletBinding()]
param(
    [string]$Voice = "苏晚-单句",
    [double]$Speed = 0.85,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$env:PYTHONIOENCODING = "utf-8"

foreach ($proxyName in @("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY")) {
    $val = [Environment]::GetEnvironmentVariable($proxyName)
    if ([string]::IsNullOrEmpty($val)) { $val = [Environment]::GetEnvironmentVariable($proxyName.ToLower()) }
    [Environment]::SetEnvironmentVariable($proxyName.ToLower(), $null)
    if ([string]::IsNullOrEmpty($val)) { [Environment]::SetEnvironmentVariable($proxyName, $null) }
    else { [Environment]::SetEnvironmentVariable($proxyName, $val) }
}

$bundleRoot    = $PSScriptRoot
$appRoot       = Join-Path $bundleRoot "app"
$pythonHome    = Join-Path $bundleRoot "runtime\python311"
$ffmpegHome    = Join-Path $bundleRoot "runtime\ffmpeg"
$python        = Join-Path $pythonHome "python.exe"
$sitePackages  = Join-Path $appRoot ".venv\Lib\site-packages"
$omniOverlay   = Join-Path $appRoot ".venv-omni-overlay"
$s2sSrc        = Join-Path $appRoot "speech-to-speech\src"
$logDir        = Join-Path $appRoot "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

$env:PATH               = "$ffmpegHome;$pythonHome;$env:PATH"
$env:PYTHONNOUSERSITE   = "1"
$env:HF_HUB_OFFLINE     = "1"
$env:TRANSFORMERS_OFFLINE = "1"
$env:AI_GIRLFRIEND_PYTHON = $python
$localBypass = @($env:NO_PROXY -split ',' | Where-Object { $_ }) + @('127.0.0.1', 'localhost', '::1')
$env:NO_PROXY = ($localBypass | Select-Object -Unique) -join ','

$script:ServicePorts = @(7860, 8766, 8790, 8791, 8383)
$script:ownedProcesses = @()

function Stop-ServiceByPort {
    param([int]$Port)
    $killed = 0
    try {
        $conns = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
        foreach ($c in $conns) {
            $proc = Get-Process -Id $c.OwningProcess -ErrorAction SilentlyContinue
            if ($null -eq $proc) { continue }
            if ($proc.ProcessName -in @("python", "pythonw", "wsl", "cmd", "powershell")) {
                & "$env:SystemRoot\System32\taskkill.exe" /PID $c.OwningProcess /T /F 2>$null | Out-Null
                $killed++
            }
        }
    } catch { }
    return $killed
}

function Wait-Endpoint {
    param([string]$Url, [int]$TimeoutSeconds = 120, [string]$Label)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        try {
            Invoke-WebRequest -Uri $Url -TimeoutSec 3 -UseBasicParsing | Out-Null
            Write-Host ("  {0} 就绪" -f $Label) -ForegroundColor Green
            return $true
        } catch {
            Start-Sleep -Milliseconds 800
        }
    }
    Write-Host ("  {0} 等待超时：{1}" -f $Label, $Url) -ForegroundColor Yellow
    return $false
}

Write-Host ""
Write-Host "  AI GIRLFRIEND · Windows 原生 Ditto 数字人版" -ForegroundColor DarkYellow
Write-Host ""

$staleKilled = 0
foreach ($p in $script:ServicePorts) { $staleKilled += Stop-ServiceByPort -Port $p }
if ($staleKilled -gt 0) {
    Write-Host ("  已清理上一次残留的 {0} 个服务进程" -f $staleKilled) -ForegroundColor DarkGray
    Start-Sleep -Milliseconds 800
}

try {
    Write-Host ""
    Write-Host "=== 1/4  OmniVoice 声音克隆 (:8791) ===" -ForegroundColor Cyan
    $env:PYTHONPATH = "$omniOverlay;$sitePackages"
    $omnivoiceProc = Start-Process -FilePath $python `
        -ArgumentList @(
            (Join-Path $appRoot "omnivoice\server.py"),
            "--port", "8791",
            "--model-dir", (Join-Path $bundleRoot "AI-Girlfriend-Models\tts\omnivoice"),
            "--voices-dir", (Join-Path $appRoot "voices"),
            "--voice", $Voice,
            "--speed", [string]$Speed
        ) `
        -WorkingDirectory (Join-Path $appRoot "omnivoice") `
        -RedirectStandardOutput (Join-Path $logDir "omnivoice.stdout.log") `
        -RedirectStandardError  (Join-Path $logDir "omnivoice.stderr.log") `
        -NoNewWindow -PassThru
    $script:ownedProcesses += $omnivoiceProc
    Wait-Endpoint -Url "http://127.0.0.1:8791/health" -Label "OmniVoice" | Out-Null

    Write-Host ""
    Write-Host "=== 2/4  DSH 记忆大脑 (:8790) ===" -ForegroundColor Cyan
    $env:PYTHONPATH = "$sitePackages;$s2sSrc"
    $dshProc = Start-Process -FilePath $python `
        -ArgumentList @((Join-Path $appRoot "dsh-bridge\server.py"), "--port", "8790") `
        -WorkingDirectory (Join-Path $appRoot "dsh-bridge") `
        -RedirectStandardOutput (Join-Path $logDir "dsh-bridge.stdout.log") `
        -RedirectStandardError  (Join-Path $logDir "dsh-bridge.stderr.log") `
        -NoNewWindow -PassThru
    $script:ownedProcesses += $dshProc
    Wait-Endpoint -Url "http://127.0.0.1:8790/health" -Label "DSH bridge" | Out-Null

    Write-Host ""
    Write-Host "=== 3/4  Windows 原生 Ditto 数字人引擎 (:8383) ===" -ForegroundColor Cyan
    $dittoProc = Start-Process -FilePath "powershell.exe" `
        -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", (Join-Path $appRoot "start-ditto.ps1"), "-Port", "8383") `
        -RedirectStandardOutput (Join-Path $logDir "ditto.stdout.log") `
        -RedirectStandardError  (Join-Path $logDir "ditto.stderr.log") `
        -NoNewWindow -PassThru
    $script:ownedProcesses += $dittoProc
    $dittoReady = Wait-Endpoint -Url "http://127.0.0.1:8383/health" -TimeoutSeconds 60 -Label "Ditto 数字人"

    Write-Host ""
    Write-Host "=== 4/4  浏览器 UI (:7860) ===" -ForegroundColor Cyan
    $env:OMNIVOICE_URL = "http://127.0.0.1:8791"
    $env:OMNIVOICE_VOICE = ""
    $env:OMNIVOICE_SPEED = [string]$Speed
    $env:CYBER_STREAM_SEGMENTS = "1"
    $env:CYBER_SEGMENT_SECONDS = "3.2"
    $env:PYTHONPATH = "$sitePackages;$s2sSrc"

    $uiArgs = @{ SkipLiveAct = $true }
    if ($NoBrowser) { $uiArgs["NoBrowser"] = $true }
    if (-not $dittoReady) { $uiArgs["SkipHeyGem"] = $true }
    & (Join-Path $appRoot "start-ui.ps1") @uiArgs
} finally {
    foreach ($p in $script:ownedProcesses) {
        if ($null -ne $p -and -not $p.HasExited) {
            & "$env:SystemRoot\System32\taskkill.exe" /PID $p.Id /T /F 2>$null | Out-Null
        }
    }
    foreach ($port in $script:ServicePorts) { Stop-ServiceByPort -Port $port }
}
