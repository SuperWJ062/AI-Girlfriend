#requires -Version 5.1
<#
.SYNOPSIS
  启动我们这套改装后的服务：OmniVoice 声音克隆 + DSH 记忆大脑 + WSL 数字人引擎，
  然后启动浏览器 UI。

.DESCRIPTION
  当前整合包的四个组成部分：

    语音识别   Whisper
    语音合成   OmniVoice（参考音频克隆）
    语言模型   外部 API，经 DSH 加入长期记忆
    数字人     WSL2 中的 Duix 发行版

  UI、前端和语音管线通过配置及端口对接：
    - llm-provider.json 指向 dsh-bridge
    - pipeline 配置里 tts 改成 omnivoice，走我们新加的 handler
    - 数字人本来就是 HTTP 调 127.0.0.1:8383，WSL 里那个引擎接口完全一致

  端口分配：
    7860  他的 UI（浏览器打开这个）
    8766  他的实时语音管线（WebSocket）
    8790  DSH bridge（OpenAI 兼容，我们加的）
    8791  OmniVoice 旁挂服务（我们加的）
    8383  数字人引擎（WSL 里）
#>
[CmdletBinding()]
param(
    [string]$Voice = "苏晚-单句",
    [double]$Speed = 0.85,
    [string]$WslDistro = "DuixDistro",
    [switch]$SkipDigitalHuman,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$env:PYTHONIOENCODING = "utf-8"

# ── 代理变量去重 ──────────────────────────────────────────
# Windows 环境变量名不区分大小写，但 .NET 构造子进程环境块时区分：
# 同时存在 HTTPS_PROXY 和 https_proxy 会让下面所有 Start-Process 直接抛
# 「已添加项。字典中的关键字」异常（实测某些宿主终端就有这对重复变量）。
# 这里统一成单个大写变量，小写的删掉。
foreach ($proxyName in @("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY")) {
    $val = [Environment]::GetEnvironmentVariable($proxyName)
    if ([string]::IsNullOrEmpty($val)) {
        $val = [Environment]::GetEnvironmentVariable($proxyName.ToLower())
    }
    [Environment]::SetEnvironmentVariable($proxyName.ToLower(), $null)
    if ([string]::IsNullOrEmpty($val)) {
        [Environment]::SetEnvironmentVariable($proxyName, $null)
    } else {
        [Environment]::SetEnvironmentVariable($proxyName, $val)
    }
}

$appRoot = $PSScriptRoot
$bundleRoot = Split-Path $appRoot -Parent
$python = Join-Path $bundleRoot "runtime\python311\python.exe"
$sitePackages = Join-Path $appRoot ".venv\Lib\site-packages"
$s2sSrc = Join-Path $appRoot "speech-to-speech\src"
$logDir = Join-Path $appRoot "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

# 本项目占用的全部端口（启动前清理、退出兜底都用这一份，避免各处不一致）
$script:ServicePorts = @(7860, 8766, 8790, 8791, 8383)

# OmniVoice 要 transformers 5.x，而 Whisper 所在的主环境是 4.x。以前的办法是
# 另装一整套解释器——代价是第二份 4.2G 的 torch。
#
# 现在换成 overlay：只把真正冲突的那些**纯 Python** 包（transformers 5.x、
# huggingface_hub、omnivoice 本体等纯 Python 包）放一个目录，启动时塞进
# PYTHONPATH 最前面，torch / numpy / scipy 这些大件复用主 venv。省 5.4G，
# 而且两边 torch 本来就是同一个版本，没有折损。
#
# overlay 里不能放带 C 扩展的包：主 venv 是 Python 3.11，那些 .pyd 按解释器
# 版本编译，跨版本直接崩（之前从 3.14 那套复制过来就是这么炸的）。
$omniOverlay = Join-Path $appRoot ".venv-omni-overlay"

# 追踪本脚本直接拉起、却没被 start-ui.ps1 清理逻辑覆盖的孤儿进程
# （OmniVoice / DSH bridge / 数字人）。关闭窗口或 Ctrl+C 时由下方 finally 统一回收。
$script:ownedProcesses = @()
function Stop-ServiceByPort {
    param([int]$Port)
    $killed = 0
    try {
        $conns = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
        foreach ($c in $conns) {
            $proc = Get-Process -Id $c.OwningProcess -ErrorAction SilentlyContinue
            if ($null -eq $proc) { continue }
            # 只清本项目这类进程，避免误杀碰巧占用同端口的其它程序
            if ($proc.ProcessName -in @("python", "pythonw", "wsl", "cmd")) {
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

function Test-Port {
    param([int]$Port)
    try {
        $c = New-Object System.Net.Sockets.TcpClient
        $c.Connect("127.0.0.1", $Port); $c.Close(); return $true
    } catch { return $false }
}

# ── 启动前清空上一次的残留实例 ──────────────────────────────
# 关闭窗口被强杀时，下面的 finally 不一定执行，7860/8766/8790/8791 可能残留。
# 不清掉它们，本次就会「已在运行，跳过」或直接在端口占用处报错。
$staleKilled = 0
foreach ($stalePort in $script:ServicePorts) {
    $staleKilled += Stop-ServiceByPort -Port $stalePort
}
if ($staleKilled -gt 0) {
    Write-Host ("  已清理上一次残留的 {0} 个服务进程" -f $staleKilled) -ForegroundColor DarkGray
    Start-Sleep -Milliseconds 800
}

Write-Host ""
Write-Host "=== 1/4  OmniVoice 声音克隆 (:8791) ===" -ForegroundColor Cyan
if (Test-Port 8791) {
    Write-Host "  已在运行，跳过"
} elseif (-not (Test-Path -LiteralPath $omniOverlay)) {
    Write-Host ("  找不到 OmniVoice 依赖层：{0}" -f $omniOverlay) -ForegroundColor Red
    Write-Host "  这个目录是整合包的一部分，缺了说明包不完整。" -ForegroundColor Red
} else {
    $env:PYTHONPATH = "$omniOverlay;$sitePackages"
    $modelDir  = Join-Path $bundleRoot "AI-Girlfriend-Models\tts\omnivoice"
    $voicesDir = Join-Path $appRoot "voices"
    $omnivoiceProc = Start-Process -FilePath $python `
        -ArgumentList @(
            (Join-Path $appRoot "omnivoice\server.py"),
            "--port", "8791",
            "--model-dir", $modelDir,
            "--voices-dir", $voicesDir,
            "--voice", $Voice,
            "--speed", [string]$Speed
        ) `
        -WorkingDirectory (Join-Path $appRoot "omnivoice") `
        -RedirectStandardOutput (Join-Path $logDir "omnivoice.stdout.log") `
        -RedirectStandardError  (Join-Path $logDir "omnivoice.stderr.log") `
        -NoNewWindow -PassThru
    $script:ownedProcesses += $omnivoiceProc
    Wait-Endpoint -Url "http://127.0.0.1:8791/health" -Label "OmniVoice" | Out-Null
}

Write-Host ""
Write-Host "=== 2/4  DSH 记忆大脑 (:8790) ===" -ForegroundColor Cyan
$dshConfig = Join-Path $appRoot "dsh-bridge\config.json"
if (-not (Test-Path -LiteralPath $dshConfig)) {
    Write-Host "  还没有 dsh-bridge\config.json —— 复制 config.example.json 并填上 api_key。" -ForegroundColor Yellow
}
if (Test-Port 8790) {
    Write-Host "  已在运行，跳过"
} else {
    $env:PYTHONPATH = "$sitePackages;$s2sSrc"
    $dshProc = Start-Process -FilePath $python `
        -ArgumentList @((Join-Path $appRoot "dsh-bridge\server.py"), "--port", "8790") `
        -WorkingDirectory (Join-Path $appRoot "dsh-bridge") `
        -RedirectStandardOutput (Join-Path $logDir "dsh-bridge.stdout.log") `
        -RedirectStandardError  (Join-Path $logDir "dsh-bridge.stderr.log") `
        -NoNewWindow -PassThru
    $script:ownedProcesses += $dshProc
    Wait-Endpoint -Url "http://127.0.0.1:8790/health" -Label "DSH bridge" | Out-Null
}

Write-Host ""
Write-Host "=== 3/4  数字人引擎 (:8383, WSL) ===" -ForegroundColor Cyan
if ($SkipDigitalHuman) {
    Write-Host "  按要求跳过"
} elseif (Test-Port 8383) {
    Write-Host "  已在运行，跳过"
} else {
    # unshare -m：在独立挂载命名空间里把整合包的 heygem-data/output 动态绑到 /code/data、/code/output。
    # 原版镜像里的 /code/start_for_v2.sh 写死了 /mnt/f/ai-girlfriend-v2/app，
    # 换成按当前 $appRoot 动态计算 WSL 路径，避免换盘/换目录后 bind mount 失败。
    # 必须套一层 cmd /c：直接 Start-Process wsl.exe 并重定向输出时，那个进程会
    # 立刻退出，发行版跟着从 Running 掉回 Stopped，引擎根本没机会起来。
    # 套一层之后 cmd 作为父进程留着，wsl 会话才活得下去。
    foreach ($dir in @(
        (Join-Path $appRoot "heygem-data"),
        (Join-Path $appRoot "heygem-data\log"),
        (Join-Path $appRoot "heygem-data\temp"),
        (Join-Path $appRoot "heygem-data\result"),
        (Join-Path $appRoot "output")
    )) {
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
    }
    $wslAppRoot = '/mnt/' + $appRoot.Substring(0, 1).ToLower() + ($appRoot.Substring(2) -replace '\\', '/')
    $engineCmd = ('wsl.exe -d {0} -e bash -lc "unshare -m bash -c ''set -e; mount --bind {1}/heygem-data /code/data; mount --bind {1}/output /code/output; cd /code; exec python -u run_service.py''"' -f $WslDistro, $wslAppRoot)
    $dhProc = Start-Process -FilePath "cmd.exe" `
        -ArgumentList @("/c", $engineCmd) `
        -RedirectStandardOutput (Join-Path $logDir "duix.stdout.log") `
        -RedirectStandardError  (Join-Path $logDir "duix.stderr.log") `
        -NoNewWindow -PassThru
    $script:ownedProcesses += $dhProc
    $digitalHumanReady = Wait-Endpoint `
        -Url "http://127.0.0.1:8383/easy/query?code=chk" `
        -TimeoutSeconds 180 `
        -Label "数字人引擎"
    if (-not $digitalHumanReady) {
        $SkipDigitalHuman = $true
        Write-Host "  本次继续使用纯语音，不再尝试旧 Docker 数字人。" -ForegroundColor Yellow
    }
}

Write-Host ""
Write-Host "=== 4/4  浏览器 UI (:7860) ===" -ForegroundColor Cyan
# 让 s2s 管线知道去哪儿找 OmniVoice。handler 读的就是这几个环境变量。
$env:OMNIVOICE_URL = "http://127.0.0.1:8791"
# 故意留空：handler 一旦拿到 voice 就会每次请求都带上，把旁挂服务的当前音色
# 顶掉，于是界面里换音色不起作用（除非重启整条管线）。留空 = 由旁挂服务说了算，
# 换音色就是一次 HTTP 调用，下一句话就是新声音。
$env:OMNIVOICE_VOICE = ""
$env:OMNIVOICE_SPEED = [string]$Speed
$env:AI_GIRLFRIEND_PYTHON = $python
# 这两个本来是外层 launch.ps1 设的，我们直接调 start-ui.ps1 就得自己补上，
# 否则 UI 进程起不来（No module named uvicorn）。
$env:PYTHONPATH = "$sitePackages;$s2sSrc"

# 必须用哈希表 splat：数组 splat 是按位置传参，"-NoBrowser" 会被当成
# start-ui.ps1 的第一个位置参数（Character）塞进去，然后 ValidateSet 报错。
$uiArgs = @{}
if ($NoBrowser) { $uiArgs["NoBrowser"] = $true }
if ($SkipDigitalHuman) { $uiArgs["SkipHeyGem"] = $true }
$uiArgs["SkipLiveAct"] = $true      # 图片驱动我们用不到，省一份显存
try {
    & (Join-Path $appRoot "start-ui.ps1") @uiArgs
} finally {
    # 回收本脚本直接拉起的孤儿进程（OmniVoice / DSH / 数字人）
    foreach ($p in $script:ownedProcesses) {
        if ($null -ne $p -and -not $p.HasExited) {
            & "$env:SystemRoot\System32\taskkill.exe" /PID $p.Id /T /F 2>$null | Out-Null
        }
    }
    # 端口兜底：覆盖 UI / 管线 / OmniVoice / DSH / 数字人 全部端口，
    # 无论它们是不是本脚本拉起的（UI、管线由 start-ui.ps1 启动）。
    foreach ($port in $script:ServicePorts) { Stop-ServiceByPort -Port $port }
}
