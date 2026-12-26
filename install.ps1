#requires -Version 5.1
<#
.SYNOPSIS
  AI Girlfriend Windows 一键自动安装脚本（Python 环境 + 依赖 + FFmpeg + 全部本地开源模型）。

.DESCRIPTION
  面向从 GitHub 克隆源码的用户：
    1. 在 runtime\python311 创建独立的 Python 3.11 虚拟环境（不污染系统 Python）
    2. 自动下载 Windows 版 FFmpeg 到 runtime\ffmpeg
    3. 安装主环境依赖、runtime\ditto-overlay 与 runtime\omni-overlay 隔离依赖层
    4. 自动下载全部 6 个本地开源模型到 AI-Girlfriend-Models\（合计约 7.77 GB，支持断点续传）
    5. 初始化默认配置文件

.EXAMPLE
  .\install.ps1
  .\install.ps1 -UseMirror
  .\install.ps1 -SkipRuntime
  .\install.ps1 -CudaVersion cu124 -UseMirror
#>
[CmdletBinding()]
param(
    [switch]$UseMirror,
    [switch]$NoPrompt,
    [switch]$SkipRuntime,
    [switch]$SkipModels,
    [ValidateSet("cu124", "cu126", "cu128", "cu130")]
    [string]$CudaVersion = "cu124"
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$env:PYTHONIOENCODING = "utf-8"

$RootDir      = $PSScriptRoot
$AppDir       = Join-Path $RootDir "app"
$RuntimeDir   = Join-Path $RootDir "runtime"
$PythonHome   = Join-Path $RuntimeDir "python311"
$FfmpegDir    = Join-Path $RuntimeDir "ffmpeg"
$DittoOverlay = Join-Path $RuntimeDir "ditto-overlay"
$OmniOverlay  = Join-Path $RuntimeDir "omni-overlay"

function Write-Step([string]$Msg) {
    Write-Host ""
    Write-Host "=== $Msg ===" -ForegroundColor Cyan
}

function Resolve-VenvPython {
    param([string]$HomeDir)
    $candidates = @(
        (Join-Path $HomeDir "python.exe"),
        (Join-Path $HomeDir "Scripts\python.exe")
    )
    foreach ($c in $candidates) {
        if (Test-Path -LiteralPath $c) { return $c }
    }
    return $null
}

function Find-SystemPython311 {
    # 优先通过 py launcher 查找 Python 3.11
    if (Get-Command py -ErrorAction SilentlyContinue) {
        try {
            $exe = (& py -3.11 -c "import sys; print(sys.executable)" 2>$null | Select-Object -First 1)
            if ($exe -and (Test-Path -LiteralPath $exe.Trim())) {
                return $exe.Trim()
            }
        } catch { }
    }
    # 其次检查 PATH 中的 python
    foreach ($cmd in @("python", "python3")) {
        if (Get-Command $cmd -ErrorAction SilentlyContinue) {
            try {
                $ver = (& $cmd -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>$null | Select-Object -First 1)
                if ($ver -and $ver.Trim() -eq "3.11") {
                    $exe = (& $cmd -c "import sys; print(sys.executable)" 2>$null | Select-Object -First 1)
                    if ($exe -and (Test-Path -LiteralPath $exe.Trim())) {
                        return $exe.Trim()
                    }
                }
            } catch { }
        }
    }
    return $null
}

# 询问是否启用国内镜像加速
if (-not $UseMirror -and -not $NoPrompt) {
    Write-Host "是否启用国内下载镜像加速？（PyPI 清华镜像 + HuggingFace hf-mirror.com）" -ForegroundColor Yellow
    $ans = Read-Host "输入 Y 启用国内镜像，直接回车使用官方源 [Y/n]"
    if ([string]::IsNullOrWhiteSpace($ans) -or $ans.Trim().ToLower() -in @("y", "yes")) {
        $UseMirror = $true
    }
}

$PipIndexArgs = @()
if ($UseMirror) {
    $env:HF_ENDPOINT = "https://hf-mirror.com"
    $PipIndexArgs = @("-i", "https://pypi.tuna.tsinghua.edu.cn/simple", "--trusted-host", "pypi.tuna.tsinghua.edu.cn")
    Write-Host "  已启用国内加速镜像（PyPI 清华源 + hf-mirror.com）" -ForegroundColor Green
}

# 检测 NVIDIA 显卡
Write-Step "1/5 检查硬件与基础环境"
$hasNvidia = $false
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
    try {
        $gpuInfo = (& nvidia-smi --query-gpu=name,memory.total --format=csv,noheader 2>$null | Select-Object -First 1)
        if ($gpuInfo) {
            Write-Host "  检测到 NVIDIA 显卡: $gpuInfo" -ForegroundColor Green
            $hasNvidia = $true
        }
    } catch { }
}
if (-not $hasNvidia) {
    Write-Warning "未检测到 nvidia-smi。本项目需要 NVIDIA 独立显卡（建议显存 >= 12 GB）才能流畅运行数字人与声音克隆。"
}

# 创建或复用 runtime\python311
$VenvPython = Resolve-VenvPython -HomeDir $PythonHome
if (-not $SkipRuntime) {
    Write-Step "2/5 准备 Python 3.11 独立运行环境"
    if ($null -eq $VenvPython) {
        $sysPy311 = Find-SystemPython311
        if (-not $sysPy311) {
            Write-Host "  未检测到本机 Python 3.11。" -ForegroundColor Yellow
            if (Get-Command winget -ErrorAction SilentlyContinue) {
                Write-Host "  正在尝试通过 winget 自动安装 Python 3.11..." -ForegroundColor Cyan
                & winget install -e --id Python.Python.3.11 --accept-package-agreements --accept-source-agreements
                $env:PATH = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path", "User")
                $sysPy311 = Find-SystemPython311
            }
            if (-not $sysPy311) {
                throw "请先安装 Python 3.11（64位）：https://www.python.org/downloads/release/python-3119/ ，安装时勾选 Add python.exe to PATH，然后重新运行本脚本。"
            }
        }
        Write-Host "  使用系统 Python 3.11: $sysPy311" -ForegroundColor Gray
        New-Item -ItemType Directory -Force -Path $RuntimeDir | Out-Null
        & $sysPy311 -m venv $PythonHome
        if ($LASTEXITCODE -ne 0) { throw "创建虚拟环境失败：$PythonHome" }
        $VenvPython = Resolve-VenvPython -HomeDir $PythonHome
    } else {
        Write-Host "  已存在 Python 环境，复用: $VenvPython" -ForegroundColor Green
    }

    # 准备 FFmpeg
    Write-Step "3/5 准备 FFmpeg"
    $ffmpegExe = Join-Path $FfmpegDir "ffmpeg.exe"
    if (Test-Path -LiteralPath $ffmpegExe) {
        Write-Host "  已存在 FFmpeg，跳过: $ffmpegExe" -ForegroundColor Green
    } else {
        New-Item -ItemType Directory -Force -Path $FfmpegDir | Out-Null
        $sysFfmpeg = Get-Command ffmpeg.exe -ErrorAction SilentlyContinue
        if ($sysFfmpeg) {
            Write-Host "  复用系统 FFmpeg: $($sysFfmpeg.Source)" -ForegroundColor Green
            Copy-Item -LiteralPath $sysFfmpeg.Source -Destination $ffmpegExe -Force
            $sysFfprobe = Get-Command ffprobe.exe -ErrorAction SilentlyContinue
            if ($sysFfprobe) {
                Copy-Item -LiteralPath $sysFfprobe.Source -Destination (Join-Path $FfmpegDir "ffprobe.exe") -Force
            }
        } else {
            Write-Host "  正在下载 Windows 版 FFmpeg..." -ForegroundColor Gray
            $ffUrls = if ($UseMirror) {
                @(
                    "https://ghfast.top/https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
                    "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
                )
            } else {
                @(
                    "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
                    "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
                )
            }
            $tmpZip = Join-Path $env:TEMP "ai-girlfriend-ffmpeg.zip"
            $tmpDir = Join-Path $env:TEMP "ai-girlfriend-ffmpeg-extract"
            $downloaded = $false
            foreach ($u in $ffUrls) {
                try {
                    Write-Host "    下载: $u" -ForegroundColor DarkGray
                    Invoke-WebRequest -Uri $u -OutFile $tmpZip -UseBasicParsing
                    $downloaded = $true
                    break
                } catch {
                    Write-Warning "下载失败，尝试备用地址..."
                }
            }
            if (-not $downloaded) {
                throw "自动下载 FFmpeg 失败。请手动下载 Windows 版 ffmpeg.exe 放到 runtime\ffmpeg\ffmpeg.exe 后重试。"
            }
            if (Test-Path $tmpDir) { Remove-Item -Recurse -Force $tmpDir }
            Expand-Archive -Path $tmpZip -DestinationPath $tmpDir -Force
            $foundFfmpeg = Get-ChildItem -Path $tmpDir -Filter "ffmpeg.exe" -Recurse | Select-Object -First 1
            $foundFfprobe = Get-ChildItem -Path $tmpDir -Filter "ffprobe.exe" -Recurse | Select-Object -First 1
            if (-not $foundFfmpeg) { throw "解压后的压缩包中未找到 ffmpeg.exe" }
            Copy-Item -LiteralPath $foundFfmpeg.FullName -Destination $ffmpegExe -Force
            if ($foundFfprobe) {
                Copy-Item -LiteralPath $foundFfprobe.FullName -Destination (Join-Path $FfmpegDir "ffprobe.exe") -Force
            }
            Remove-Item -Force $tmpZip -ErrorAction SilentlyContinue
            Remove-Item -Recurse -Force $tmpDir -ErrorAction SilentlyContinue
            Write-Host "  FFmpeg 安装完成: $ffmpegExe" -ForegroundColor Green
        }
    }

    # 安装 Python 依赖（主环境 + Ditto 覆盖层 + OmniVoice 覆盖层）
    Write-Step "4/5 安装 Python 依赖（主环境 + Ditto / OmniVoice 隔离层）"
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $VenvPython -m pip install --upgrade pip @PipIndexArgs

        # 4.1 PyTorch CUDA（避免在未安装 torch 时写 stderr）
        $torchCheck = & $VenvPython -c "import importlib.util; print('has_torch' if importlib.util.find_spec('torch') else 'no_torch')" 2>$null
        $hasCudaTorch = $false
        if ($torchCheck -eq "has_torch") {
            $cudaCheck = & $VenvPython -c "import torch; print('cuda' if torch.cuda.is_available() else 'cpu')" 2>$null
            if ($cudaCheck -eq "cuda") { $hasCudaTorch = $true }
        }
        if (-not $hasCudaTorch) {
            $torchIndex = "https://download.pytorch.org/whl/$CudaVersion"
            Write-Host "  [1/4] 安装 PyTorch ($CudaVersion)..." -ForegroundColor Gray
            & $VenvPython -m pip install torch torchaudio torchvision --index-url $torchIndex
            if ($LASTEXITCODE -ne 0) { throw "PyTorch 安装失败，可尝试指定 -CudaVersion cu124 / cu126 / cu128 重试。" }
        } else {
            Write-Host "  [1/4] PyTorch CUDA 已就绪，跳过" -ForegroundColor Green
        }

        # 4.2 主环境核心依赖
        Write-Host "  [2/4] 安装主环境核心依赖（FunASR、FastAPI、Transformers 4.57 等）..." -ForegroundColor Gray
        $mainPackages = @(
            "transformers==4.57.3",
            "huggingface_hub>=0.26.0,<1.0.0",
            "funasr>=1.2.0",
            "modelscope>=1.20.0",
            "fastapi>=0.115.0",
            "uvicorn[standard]>=0.30.0",
            "httpx>=0.27.0",
            "pydantic>=2.8.0",
            "websockets>=13.0",
            "python-multipart>=0.0.9",
            "numpy>=1.26.0",
            "scipy>=1.13.0",
            "pillow>=10.0.0",
            "opencv-python-headless>=4.10.0",
            "soundfile>=0.12.1",
            "librosa>=0.10.2",
            "jieba>=0.42.1",
            "PyYAML>=6.0.1",
            "requests>=2.31.0",
            "rich>=13.7.0",
            "nltk>=3.8.1",
            "einops>=0.8.0",
            "safetensors>=0.4.3",
            "sentencepiece>=0.2.0",
            "accelerate>=0.34.0",
            "onnxruntime>=1.19.0",
            "sounddevice>=0.5.0",
            "openai>=2.0.0",
            "lingua-language-detector>=2.0.2",
            "pydub>=0.25.1",
            "truststore>=0.9.0"
        )
        & $VenvPython -m pip install @mainPackages @PipIndexArgs
        if ($LASTEXITCODE -ne 0) { throw "主环境依赖安装失败" }

        # 安装本地 speech-to-speech 管线包（不覆盖已锁定的核心依赖）
        $s2sDir = Join-Path $AppDir "speech-to-speech"
        if ((Test-Path -LiteralPath (Join-Path $s2sDir "setup.py")) -or (Test-Path -LiteralPath (Join-Path $s2sDir "pyproject.toml"))) {
            & $VenvPython -m pip install --no-deps -e $s2sDir
            if ($LASTEXITCODE -ne 0) { throw "本地 speech-to-speech 安装失败" }
        }

        # 4.3 Ditto 独立覆盖层
        Write-Host "  [3/4] 安装 Ditto 数字人覆盖层 (runtime\ditto-overlay)..." -ForegroundColor Gray
        New-Item -ItemType Directory -Force -Path $DittoOverlay | Out-Null
        $dittoPackages = @(
            "onnxruntime-gpu",
            "mediapipe",
            "scikit-image",
            "imageio",
            "imageio-ffmpeg",
            "colored",
            "filetype",
            "matplotlib",
            "sounddevice"
        )
        & $VenvPython -m pip install --upgrade --target $DittoOverlay @dittoPackages @PipIndexArgs
        if ($LASTEXITCODE -ne 0) { throw "Ditto 覆盖层依赖安装失败" }

        # 4.4 OmniVoice 独立覆盖层（需 transformers 5.x，与主环境 4.57.3 严格隔离，但复用主环境 CUDA PyTorch）
        Write-Host "  [4/4] 安装 OmniVoice 声音克隆覆盖层 (runtime\omni-overlay)..." -ForegroundColor Gray
        if (Test-Path -LiteralPath $OmniOverlay) { Remove-Item -Recurse -Force $OmniOverlay }
        New-Item -ItemType Directory -Force -Path $OmniOverlay | Out-Null
        $omniDeps = @(
            "transformers==5.15.1",
            "huggingface_hub>=1.0.0",
            "hydra-core",
            "omegaconf",
            "webdataset",
            "jamo",
            "jaconv",
            "kaldiio",
            "tensorboardx",
            "umap-learn",
            "pynndescent",
            "torch-complex",
            "cloudpickle",
            "braceexpand",
            "jieba",
            "librosa",
            "soundfile"
        )
        & $VenvPython -m pip install --upgrade --target $OmniOverlay @omniDeps @PipIndexArgs
        if ($LASTEXITCODE -ne 0) { throw "OmniVoice 覆盖层依赖安装失败" }
        & $VenvPython -m pip install --no-deps --upgrade --target $OmniOverlay omnivoice @PipIndexArgs
        if ($LASTEXITCODE -ne 0) { throw "OmniVoice 包安装失败" }
        # 清理可能被间接拉入的 CPU 版 torch/numpy 及联网 kernels 包，确保始终复用主环境的 CUDA PyTorch 且完全离线可用
        foreach ($conflict in @("torch", "torchaudio", "torchvision", "torch-*.dist-info", "torchaudio-*.dist-info", "torchvision-*.dist-info", "numpy", "numpy-*.dist-info", "numpy.libs", "kernels", "kernels-*.dist-info")) {
            Get-ChildItem -Path $OmniOverlay -Filter $conflict -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
        }
    } finally {
        $ErrorActionPreference = $prevEap
    }
}

# 初始化默认配置文件
$dshCfgExample = Join-Path $AppDir "dsh-bridge\config.example.json"
$dshCfg        = Join-Path $AppDir "dsh-bridge\config.json"
if ((Test-Path -LiteralPath $dshCfgExample) -and -not (Test-Path -LiteralPath $dshCfg)) {
    Copy-Item -LiteralPath $dshCfgExample -Destination $dshCfg
    Write-Host "  已初始化默认配置: app\dsh-bridge\config.json" -ForegroundColor Gray
}

# 下载模型
if (-not $SkipModels) {
    Write-Step "5/5 自动下载全部本地开源模型（约 7.77 GB，已存在会自动跳过）"
    if ($null -eq $VenvPython) {
        $VenvPython = Resolve-VenvPython -HomeDir $PythonHome
    }
    if ($null -eq $VenvPython) {
        throw "未找到 runtime\python311 中的 Python，请先不带 -SkipRuntime 运行安装。"
    }
    $dlScript = Join-Path $AppDir "scripts\download_models.py"
    $dlArgs = @($dlScript)
    if ($UseMirror) { $dlArgs += "--mirror" }
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $VenvPython @dlArgs
        $dlExit = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
    }
    if ($dlExit -ne 0) {
        throw "部分模型下载失败，可重新运行 一键安装-环境与模型.cmd 继续（支持断点续传）。"
    }
}

Write-Host ""
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  安装完成！接下来只需两步即可开始使用：" -ForegroundColor Green
Write-Host "  1. 双击运行「一键启动-Ditto原生数字人.cmd」" -ForegroundColor White
Write-Host "  2. 浏览器打开后，点击右上角「设置」：" -ForegroundColor White
Write-Host "     - 填入你的大模型 API Key（支持视觉的 OpenAI 兼容接口）" -ForegroundColor White
Write-Host "     - 上传一段 3~10 秒参考录音与文本（设置声音克隆音色）" -ForegroundColor White
Write-Host "     - 上传一张正面人像图片或视频作为角色形象" -ForegroundColor White
Write-Host "============================================================" -ForegroundColor Green
