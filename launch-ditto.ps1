#requires -Version 5.1
<#
.SYNOPSIS
  AI Girlfriend 一键启动脚本（Windows 原生 Ditto 数字人版）。

.DESCRIPTION
  端口分配（全部仅监听 127.0.0.1）：
    8791  OmniVoice 声音克隆（TTS）
    8790  DSH 记忆大脑（大模型转发 + 长期记忆 + 视觉 + 时间/天气）
    8383  Ditto-TalkingHead 数字人渲染引擎
    7860  Web UI 后端与前端界面
    8766  实时语音管线（Silero VAD + Whisper STT）
#>
[CmdletBinding()]
param(
    [ValidateSet("xiaoman", "linlin")]
    [string]$Character = "xiaoman",
    [string]$Voice = "苏晚-单句",
    [double]$Speed = 0.85,
    [switch]$NoBrowser,
    [switch]$KeepConsole
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$env:PYTHONIOENCODING = "utf-8"

# 规范代理环境变量（避免大小写重复导致 httpx/requests 报错）
foreach ($proxyName in @("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY")) {
    $val = [Environment]::GetEnvironmentVariable($proxyName)
    if ([string]::IsNullOrEmpty($val)) { $val = [Environment]::GetEnvironmentVariable($proxyName.ToLower()) }
    [Environment]::SetEnvironmentVariable($proxyName.ToLower(), $null)
    if ([string]::IsNullOrEmpty($val)) { [Environment]::SetEnvironmentVariable($proxyName, $null) }
    else { [Environment]::SetEnvironmentVariable($proxyName, $val) }
}
$localBypass = @($env:NO_PROXY -split ',' | Where-Object { $_ }) + @('127.0.0.1', 'localhost', '::1')
$env:NO_PROXY = ($localBypass | Select-Object -Unique) -join ','

$bundleRoot    = $PSScriptRoot
$appRoot       = Join-Path $bundleRoot "app"
$modelsRoot    = Join-Path $bundleRoot "AI-Girlfriend-Models"
$pythonHome    = Join-Path $bundleRoot "runtime\python311"
$ffmpegHome    = Join-Path $bundleRoot "runtime\ffmpeg"
$python        = if (Test-Path -LiteralPath (Join-Path $pythonHome "python.exe")) {
    Join-Path $pythonHome "python.exe"
} else {
    Join-Path $pythonHome "Scripts\python.exe"
}
if (-not (Test-Path -LiteralPath $python)) {
    throw "未找到运行环境 ($python)。如果你是从 GitHub 下载的源码，请先双击运行根目录下的「一键安装-环境与模型.cmd」。"
}
if (-not (Test-Path -LiteralPath (Join-Path $modelsRoot "lipsync\ditto-talkinghead\ditto_pytorch"))) {
    throw "未检测到本地模型文件 ($modelsRoot)。请先双击运行「一键安装-环境与模型.cmd」自动下载模型。"
}
$sitePackages  = Join-Path $pythonHome "Lib\site-packages"
$torchLib      = Join-Path $sitePackages "torch\lib"
$omniOverlay   = Join-Path $bundleRoot "runtime\omni-overlay"
$dittoOverlay  = Join-Path $bundleRoot "runtime\ditto-overlay"
$dittoSrc      = Join-Path $appRoot "ditto-talkinghead"
$s2sSrc        = Join-Path $appRoot "speech-to-speech\src"
$logDir        = Join-Path $appRoot "logs"
$vadModel      = Join-Path $modelsRoot "vad\silero-vad"
$sttModel      = Join-Path $modelsRoot "stt\whisper-large-v3-turbo"
$paraformerModel     = Join-Path $modelsRoot "stt\paraformer-zh"
$paraformerPuncModel = Join-Path $modelsRoot "stt\ct-punc"
$omniModel     = Join-Path $modelsRoot "tts\omnivoice"

New-Item -ItemType Directory -Force -Path $logDir | Out-Null

$pythonScripts = Join-Path $pythonHome "Scripts"
$env:PATH                 = "$torchLib;$ffmpegHome;$pythonHome;$pythonScripts;$env:PATH"
$env:PYTHONNOUSERSITE     = "1"
$env:HF_HUB_OFFLINE       = "1"
$env:TRANSFORMERS_OFFLINE = "1"
$env:AI_GIRLFRIEND_PYTHON = $python

$UiPort       = 7860
$RealtimePort = 8766
$DshPort      = 8790
$OmniPort     = 8791
$DittoPort    = 8383

$script:ServicePorts   = @($UiPort, $RealtimePort, $DshPort, $OmniPort, $DittoPort)
$script:ownedProcesses = @()
$launchSucceeded       = $false

function Stop-ServiceByPort {
    param([int]$Port)
    $killed = 0
    try {
        $conns = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
        foreach ($c in $conns) {
            $proc = Get-Process -Id $c.OwningProcess -ErrorAction SilentlyContinue
            if ($null -eq $proc) { continue }
            if ($proc.ProcessName -in @("python", "pythonw")) {
                & "$env:SystemRoot\System32\taskkill.exe" /PID $c.OwningProcess /T /F 2>$null | Out-Null
                $killed++
            }
        }
    } catch { }
    return $killed
}

function Test-TcpPort {
    param([int]$Port)
    $client = [System.Net.Sockets.TcpClient]::new()
    try {
        $conn = $client.ConnectAsync("127.0.0.1", $Port)
        if (-not $conn.Wait(350)) { return $false }
        return $client.Connected
    } catch {
        return $false
    } finally {
        $client.Dispose()
    }
}

function Wait-HttpReady {
    param(
        [string]$Url,
        [System.Diagnostics.Process]$Process,
        [int]$TimeoutSeconds = 120,
        [string]$Label,
        [string]$LogHint
    )
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if ($null -ne $Process -and $Process.HasExited) {
            Write-Host ("  {0} 启动失败（进程已退出），请查看：{1}" -f $Label, $LogHint) -ForegroundColor Red
            return $false
        }
        try {
            Invoke-WebRequest -Uri $Url -TimeoutSec 3 -UseBasicParsing | Out-Null
            Write-Host ("  {0} 就绪" -f $Label) -ForegroundColor Green
            return $true
        } catch {
            Start-Sleep -Milliseconds 600
        }
    }
    Write-Host ("  {0} 等待超时：{1}" -f $Label, $Url) -ForegroundColor Yellow
    return $false
}

function Wait-PortReady {
    param(
        [int]$Port,
        [System.Diagnostics.Process]$Process,
        [int]$TimeoutSeconds = 180,
        [string]$Label,
        [string]$LogHint
    )
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if ($null -ne $Process -and $Process.HasExited) {
            throw ("{0} 启动失败，请查看：{1}" -f $Label, $LogHint)
        }
        if (Test-TcpPort -Port $Port) {
            Write-Host ("  {0} 就绪" -f $Label) -ForegroundColor Green
            return
        }
        Start-Sleep -Milliseconds 400
    }
    throw ("等待 {0} 启动超时（{1} 秒），请查看：{2}" -f $Label, $TimeoutSeconds, $LogHint)
}

Write-Host ""
Write-Host "  AI GIRLFRIEND · Windows 原生 Ditto 数字人版" -ForegroundColor DarkYellow
Write-Host ""

$staleKilled = 0
foreach ($p in $script:ServicePorts) { $staleKilled += Stop-ServiceByPort -Port $p }
if ($staleKilled -gt 0) {
    Write-Host ("  已清理上一次残留的 {0} 个服务进程" -f $staleKilled) -ForegroundColor DarkGray
    Start-Sleep -Milliseconds 600
}

try {
    # 1/5 OmniVoice 声音克隆
    Write-Host "=== 1/5  OmniVoice 声音克隆 (:$OmniPort) ===" -ForegroundColor Cyan
    $env:PYTHONPATH = "$omniOverlay;$sitePackages"
    $omnivoiceProc = Start-Process -FilePath $python `
        -ArgumentList @(
            (Join-Path $appRoot "omnivoice\server.py"),
            "--port", [string]$OmniPort,
            "--model-dir", $omniModel,
            "--voices-dir", (Join-Path $appRoot "voices"),
            "--voice", $Voice,
            "--speed", [string]$Speed
        ) `
        -WorkingDirectory (Join-Path $appRoot "omnivoice") `
        -RedirectStandardOutput (Join-Path $logDir "omnivoice.stdout.log") `
        -RedirectStandardError  (Join-Path $logDir "omnivoice.stderr.log") `
        -WindowStyle Hidden -PassThru
    $script:ownedProcesses += $omnivoiceProc
    Wait-HttpReady -Url "http://127.0.0.1:$OmniPort/health" -Process $omnivoiceProc `
        -Label "OmniVoice" -LogHint "app\logs\omnivoice.stderr.log" | Out-Null

    # 2/5 DSH 记忆大脑
    Write-Host ""
    Write-Host "=== 2/5  DSH 记忆大脑 (:$DshPort) ===" -ForegroundColor Cyan
    $env:PYTHONPATH = "$sitePackages;$s2sSrc"
    $dshProc = Start-Process -FilePath $python `
        -ArgumentList @((Join-Path $appRoot "dsh-bridge\server.py"), "--port", [string]$DshPort) `
        -WorkingDirectory (Join-Path $appRoot "dsh-bridge") `
        -RedirectStandardOutput (Join-Path $logDir "dsh-bridge.stdout.log") `
        -RedirectStandardError  (Join-Path $logDir "dsh-bridge.stderr.log") `
        -WindowStyle Hidden -PassThru
    $script:ownedProcesses += $dshProc
    Wait-HttpReady -Url "http://127.0.0.1:$DshPort/health" -Process $dshProc `
        -Label "DSH Bridge" -LogHint "app\logs\dsh-bridge.stderr.log" | Out-Null

    # 3/5 Ditto 数字人引擎
    Write-Host ""
    Write-Host "=== 3/5  Ditto 数字人引擎 (:$DittoPort) ===" -ForegroundColor Cyan
    $env:PYTHONPATH = "$dittoOverlay;$sitePackages;$dittoSrc"
    # Probe the bundled encoder before selecting low-latency fragmented MP4.
    if (-not $env:DITTO_FRAGMENT_MP4) {
        $env:DITTO_FRAGMENT_MP4 = "0"
        try {
            & (Join-Path $ffmpegHome "ffmpeg.exe") -v quiet -f lavfi -i "color=s=256x256" -frames:v 1 -c:v h264_nvenc -preset p4 -tune ll -f null -
            if ($LASTEXITCODE -eq 0) { $env:DITTO_FRAGMENT_MP4 = "1" }
        } catch { Write-Warning "NVENC probe failed. Using regular MP4." }
    }
    $dittoProc = Start-Process -FilePath $python `
        -ArgumentList @((Join-Path $appRoot "ditto-server\server.py"), "--port", [string]$DittoPort) `
        -WorkingDirectory (Join-Path $appRoot "ditto-server") `
        -RedirectStandardOutput (Join-Path $logDir "ditto.stdout.log") `
        -RedirectStandardError  (Join-Path $logDir "ditto.stderr.log") `
        -WindowStyle Hidden -PassThru
    $script:ownedProcesses += $dittoProc
    $dittoReady = Wait-HttpReady -Url "http://127.0.0.1:$DittoPort/health" -Process $dittoProc `
        -TimeoutSeconds 60 -Label "Ditto 数字人" -LogHint "app\logs\ditto.stderr.log"

    # 生成运行时语音管线配置
    $pipelineConfig = if ($Character -eq "xiaoman") {
        Join-Path $appRoot "config\pipeline-realtime.json"
    } else {
        Join-Path $appRoot "config\pipeline-realtime-linlin.json"
    }
    $characters = [System.IO.File]::ReadAllText(
        (Join-Path $appRoot "config\characters.json"),
        [System.Text.Encoding]::UTF8
    ) | ConvertFrom-Json
    $activeCharacterId = $Character
    $stateFilePath = Join-Path $appRoot "heygem-data\state.json"
    if (Test-Path -LiteralPath $stateFilePath) {
        try {
            $savedState = [System.IO.File]::ReadAllText($stateFilePath, [System.Text.Encoding]::UTF8) | ConvertFrom-Json
            $savedCharId = [string]$savedState.active_character
            if (-not [string]::IsNullOrWhiteSpace($savedCharId) -and $null -ne $characters.$savedCharId) {
                $activeCharacterId = $savedCharId
            }
        } catch { }
    }
    $characterSettings = $characters.$activeCharacterId
    if ($null -eq $characterSettings -or [string]::IsNullOrWhiteSpace([string]$characterSettings.system_prompt)) {
        throw "角色 $activeCharacterId 没有可用的 system_prompt，请检查 app\config\characters.json。"
    }
    $pipelineSettings = [System.IO.File]::ReadAllText($pipelineConfig, [System.Text.Encoding]::UTF8) | ConvertFrom-Json
    $pipelineSettings | Add-Member -NotePropertyName "init_chat_prompt" `
        -NotePropertyValue ([string]$characterSettings.system_prompt) -Force
    $pipelineSettings.vad_model_repo         = $vadModel
    $pipelineSettings.stt_model_name         = $sttModel
    $pipelineSettings | Add-Member -NotePropertyName "paraformer_stt_model_name" -NotePropertyValue $paraformerModel -Force
    if (Test-Path -LiteralPath $paraformerPuncModel) {
        $pipelineSettings | Add-Member -NotePropertyName "paraformer_stt_punc_model" -NotePropertyValue $paraformerPuncModel -Force
    }
    $pipelineSettings.ws_port                = $RealtimePort
    $pipelineSettings.responses_api_api_key  = "local-gateway"
    $pipelineSettings.responses_api_base_url = "http://127.0.0.1:$UiPort/api/llm/v1"

    $runtimeConfigDir = Join-Path $appRoot "heygem-data\runtime"
    New-Item -ItemType Directory -Force -Path $runtimeConfigDir | Out-Null
    $runtimePipelineConfig = Join-Path $runtimeConfigDir "pipeline-$Character.json"
    [System.IO.File]::WriteAllText(
        $runtimePipelineConfig,
        ($pipelineSettings | ConvertTo-Json -Depth 20),
        [System.Text.UTF8Encoding]::new($false)
    )

    # 4/5 浏览器 UI
    Write-Host ""
    Write-Host "=== 4/5  浏览器 UI (:$UiPort) ===" -ForegroundColor Cyan
    $env:PYTHONPATH            = "$sitePackages;$s2sSrc"
    $env:OMNIVOICE_URL         = "http://127.0.0.1:$OmniPort"
    $env:OMNIVOICE_VOICE       = ""
    $env:OMNIVOICE_SPEED       = [string]$Speed
    $env:CYBER_CHARACTER       = $Character
    $env:CYBER_HEYGEM_ENABLED  = if ($dittoReady) { "1" } else { "0" }
    $env:CYBER_HEYGEM_URL      = "http://127.0.0.1:$DittoPort"
    $env:CYBER_HEYGEM_PORT     = [string]$DittoPort
    $env:CYBER_REALTIME_URL    = "ws://127.0.0.1:$RealtimePort/v1/realtime"
    $env:CYBER_REALTIME_PORT   = [string]$RealtimePort
    if (-not $env:CYBER_STREAM_SEGMENTS) { $env:CYBER_STREAM_SEGMENTS = "1" }
    $env:CYBER_SEGMENT_SECONDS          = "3.2"
    $env:CYBER_SHUTDOWN_ON_CLOSE        = if ($KeepConsole) { "0" } else { "1" }
    $env:AI_GIRLFRIEND_ASR_CORRECT      = "1"
    $env:AI_GIRLFRIEND_ASR_CORRECT_URL  = "http://127.0.0.1:$UiPort/api/asr-correct"

    $uiProc = Start-Process -FilePath $python `
        -ArgumentList @("-m", "uvicorn", "ui.server:app", "--host", "127.0.0.1", "--port", [string]$UiPort) `
        -WorkingDirectory $appRoot `
        -RedirectStandardOutput (Join-Path $logDir "ui-server.stdout.log") `
        -RedirectStandardError  (Join-Path $logDir "ui-server.stderr.log") `
        -WindowStyle Hidden -PassThru
    $script:ownedProcesses += $uiProc
    Wait-PortReady -Port $UiPort -Process $uiProc -TimeoutSeconds 120 `
        -Label "Web UI" -LogHint "app\logs\ui-server.stderr.log"

    # 5/5 实时语音管线（Paraformer-zh / Whisper + Silero VAD）
    $sttLabel = if ([string]$pipelineSettings.stt -eq "paraformer") { "Paraformer-zh" } else { "Whisper" }
    Write-Host ""
    Write-Host "=== 5/5  实时语音管线 $sttLabel + VAD (:$RealtimePort) ===" -ForegroundColor Cyan
    $pipelineProc = Start-Process -FilePath $python `
        -ArgumentList @("-m", "speech_to_speech.s2s_pipeline", $runtimePipelineConfig) `
        -WorkingDirectory $appRoot `
        -RedirectStandardOutput (Join-Path $logDir "ui-pipeline.stdout.log") `
        -RedirectStandardError  (Join-Path $logDir "ui-pipeline.stderr.log") `
        -WindowStyle Hidden -PassThru
    $script:ownedProcesses += $pipelineProc
    Wait-PortReady -Port $RealtimePort -Process $pipelineProc -TimeoutSeconds 180 `
        -Label "语音管线" -LogHint "app\logs\ui-pipeline.stderr.log"

    # 记录后台服务 PID，供 Web UI 在浏览器关闭时一键回收全部进程
    $managedPidsFile = Join-Path $runtimeConfigDir "managed-pids.json"
    $siblingPids = @($omnivoiceProc.Id, $dshProc.Id, $dittoProc.Id, $pipelineProc.Id)
    [System.IO.File]::WriteAllText(
        $managedPidsFile,
        (@{ pids = $siblingPids; ui_pid = $uiProc.Id; ports = $script:ServicePorts } | ConvertTo-Json -Compress),
        [System.Text.UTF8Encoding]::new($false)
    )

    Write-Host ""
    Write-Host "  全部服务已就绪：http://127.0.0.1:$UiPort" -ForegroundColor Green
    Write-Host "  端口：UI=$UiPort  语音=$RealtimePort  DSH=$DshPort  TTS=$OmniPort  Ditto=$DittoPort" -ForegroundColor DarkGray
    if ($KeepConsole) {
        Write-Host "  关闭此窗口或按 Ctrl+C 可停止全部服务。" -ForegroundColor DarkGray
    } else {
        Write-Host "  正在打开浏览器，本窗口即将自动关闭（关闭浏览器标签页即可退出全部服务）。" -ForegroundColor DarkGray
    }
    Write-Host ""

    if (-not $NoBrowser) {
        $ts = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
        Start-Process "http://127.0.0.1:$UiPort/?startup=$ts"
    }

    $launchSucceeded = $true
    if ($KeepConsole) {
        Wait-Process -Id $uiProc.Id
    } else {
        Start-Sleep -Milliseconds 1200
    }
} finally {
    if (-not $launchSucceeded -or $KeepConsole) {
        foreach ($p in $script:ownedProcesses) {
            if ($null -ne $p -and -not $p.HasExited) {
                & "$env:SystemRoot\System32\taskkill.exe" /PID $p.Id /T /F 2>$null | Out-Null
            }
        }
        foreach ($port in $script:ServicePorts) { Stop-ServiceByPort -Port $port | Out-Null }
    }
}
