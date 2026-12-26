# AI Girlfriend · Windows 原生 Ditto 实时视频数字人

一个运行在 Windows 原生环境下的实时语音视频陪伴系统，基于 **Ditto-TalkingHead** 全脸扩散驱动、**OmniVoice** 零样本声音克隆、**Paraformer-zh** 中文实时语音识别与本地向量长期记忆，无需 WSL2 或 Docker。

---

## 一、安装与快速上手

### 1. 环境要求
- **操作系统**：Windows 10 / 11（64 位）
- **显卡**：NVIDIA 独立显卡 + 较新驱动（建议显存 ≥ 12 GB）
  - 开启「数字人」模式：合计约占 **~9.0 GB** 显存
  - 关闭「数字人」开关（纯语音模式）：自动卸载视频模型，仅占 **~4.5 GB** 显存
- **基础软件**：Python 3.11（若未安装，一键安装脚本会尝试通过 `winget` 自动安装）
- **网络与 API**：需联网并配置支持多模态视觉的 OpenAI 兼容 API Key（推荐 `deepseek-flash` 等）

### 2. 一键自动安装（从 GitHub 克隆源码）
本仓库不含体积庞大的运行环境与模型权重（合计约 7.77 GB），首次使用只需运行一次一键安装脚本即可**全自动部署环境并下载全部开源模型**：

```powershell
git clone https://github.com/SuperWJ062/AI-Girlfriend.git
cd AI-Girlfriend
```

1. **双击根目录下的 `一键安装-环境与模型.cmd`**（或在终端运行 `.\install.ps1`）：
   - 会询问是否开启**国内下载镜像加速**（PyPI 清华源 + HuggingFace `hf-mirror.com`，国内用户直接回车即可）；
   - 自动在 `runtime\python311` 创建独立 Python 3.11 环境（不污染系统环境）；
   - 自动下载并配置 Windows 版 `FFmpeg`、主环境依赖及 `Ditto` / `OmniVoice` 隔离依赖层；
   - 自动下载全部 6 个本地开源模型到 `AI-Girlfriend-Models\`（支持断点续传，已存在的会自动跳过）。
2. **常用安装脚本参数**（可选，PowerShell 中运行）：
   ```powershell
   .\install.ps1 -UseMirror                  # 强制使用国内镜像，免交互
   .\install.ps1 -SkipRuntime -UseMirror     # 已有运行环境，仅自动下载/补齐模型
   .\install.ps1 -CudaVersion cu126          # 指定 PyTorch CUDA 版本（默认 cu124）
   ```
   如需单独检查模型完整性或手动补下某一个模型，可运行：
   ```powershell
   .\runtime\python311\Scripts\python.exe app\scripts\download_models.py --check
   .\runtime\python311\Scripts\python.exe app\scripts\download_models.py --mirror --only ditto
   ```

> **提示**：如果你下载的是已打包好的离线整合包（已包含 `runtime/` 与 `AI-Girlfriend-Models/`），可直接跳过安装步骤，双击启动脚本即可。

### 3. 启动与首次配置
1. 双击根目录下的 **`一键启动-Ditto原生数字人.cmd`**，等待终端依次启动 5 项本地服务并自动打开浏览器（`http://127.0.0.1:7860`）。
2. 点击网页右上角 **「设置」**，完成三项基础配置：
   - **语言模型**：填写你的 API Base URL、模型名和 API Key（点击保存生效）。
   - **声音克隆**：在「声音」面板上传一段 **3～10 秒干净单句人声** 与对应的逐字文本（源码仓库不包含默认私人录音，详见 [app/voices/README.md](app/voices/README.md)）。
   - **角色影像 / 待机影像**：上传你喜欢的人物正面图片或视频。
3. **关闭程序**：直接关闭启动时弹出的终端黑框，脚本会自动清理所有后台服务进程与端口。

### 3. 日常交互方式
- **打字聊天**：在底部输入框输入文字，按 `Enter` 发送。
- **按住说话 / 免提模式**：
  - 按住中间麦克风圆环说话，松开即发送；
  - 打开 **「免提」** 开关后麦克风常开，说完话停顿约 **1.1 秒** 自动断句发送。
- **发送情境图片（视觉理解）**：
  - 点击输入框左侧的 **图片按钮** 选图，或直接 **`Ctrl+V` 粘贴截图**、**拖拽图片**到输入框；
  - 后台会静默理解照片中的环境与氛围（不会像机器人一样把图片内容念出来），随后直接开口说话或打字，她就会自然把画面融入对话；点预览条右侧 `×` 可随时移除。
- **数字人开关（显存控制）**：
  - 开启：实时渲染自然口型、眨眼与头部微动，双缓冲无缝连播；
  - 关闭：切回低延迟纯语音模式，并**自动卸载 Ditto 视频模型释放 ~4.5 GB 显存**；重新打开时自动后台重新加载预热。
- **人物视频素材建议**：
  - 网页右侧为竖屏全高裁切展示区，**首选竖屏 `1080 × 1920`（9:16）或 `1080 × 1440`（3:4）**；横屏素材建议至少 `1920 × 1080`（1080p）或 2K，避免 576p/720p 低清横屏。
  - **构图**：头肩中近景、正脸、光线均匀、头发不遮嘴；**角色影像第 1 帧保持清晰且自然闭嘴**（Ditto 取首帧作为驱动底板）；待机影像建议 5～15 秒轻柔循环。

---

## 二、项目用到的所有模型

### 1. 本地离线模型（由 `一键安装-环境与模型.cmd` 自动下载至 `AI-Girlfriend-Models/`，合计约 **7.77 GB**）

| 模块 | 模型名称 | 上游开源仓库 | 作用 | 运行设备 | 磁盘大小 | 显存占用（参考） |
| :--- | :--- | :--- | :--- | :---: | ---: | ---: |
| **声音克隆 (TTS)** | `omnivoice` | [k2-fsa/OmniVoice](https://huggingface.co/k2-fsa/OmniVoice) | 文字转语音与音色克隆，内置多音字纠偏（`:8791`） | GPU | 3.04 GB | ~2.5 GB |
| **数字人驱动 (Lipsync)** | `ditto-talkinghead` | [digital-avatar/ditto-talkinghead](https://huggingface.co/digital-avatar/ditto-talkinghead) | Windows 原生口型、眨眼与头部微动（`:8383`） | GPU | 2.16 GB | ~4.5 GB（关开关自动释放） |
| **语音识别 (STT)** | `paraformer-zh` | [ModelScope Paraformer-zh](https://modelscope.cn/models/iic/speech_seaco_paraformer_large_asr_nat-zh-cn-16k-common-vocab8404-pytorch) | 阿里达摩院中文实时语音转文字（`:8766`） | GPU | 1.00 GB | ~1.5 GB |
| **标点恢复 (Punc)** | `ct-punc` | [ModelScope CT-Punc](https://modelscope.cn/models/iic/punc_ct-transformer_cn-en-common-vocab471067-large) | 中文实时标点恢复（`:8766`） | GPU | 1.10 GB | ~0.5 GB |
| **长期记忆向量 (Memory)** | `multilingual-e5-small` | [intfloat/multilingual-e5-small](https://huggingface.co/intfloat/multilingual-e5-small) | 历史对话语义检索（`:8790`） | CPU | 470 MB | 0 |
| **语音活动检测 (VAD)** | `silero-vad` | [snakers4/silero-vad](https://github.com/snakers4/silero-vad) | 检测开口与静音停顿断句（`:8766`） | CPU | 12 MB | 0 |

### 2. 云端 API 模型（不占本地磁盘与显存）
- **对话大脑 + 情境看图 + 角色外貌识别 + 长期事实抽取**：通过你在网页设置里配置的 OpenAI 兼容 API 调用（当前默认适配 `deepseek-flash`，也可切换为其他支持视觉的大模型）。

---

## 三、文件目录结构说明

```text
项目根目录/
├── 一键安装-环境与模型.cmd          # 首次使用双击入口（自动装环境 + 下载全部 6 个开源模型）
├── install.ps1                      # 自动安装编排脚本（Python 3.11、FFmpeg、隔离依赖层与模型下载）
├── 一键启动-Ditto原生数字人.cmd      # 日常启动入口（双击运行）
├── launch-ditto.ps1                 # 启动编排脚本（管理 5 个本地服务端口与退出清理）
├── README.md                        # 本说明文档
├── AI-Girlfriend-Models/             # 所有本地离线 AI 模型权重（7.77 GB）
│   ├── lipsync/ditto-talkinghead/    # Ditto 数字人模型权重与配置
│   ├── tts/omnivoice/                # OmniVoice 声音克隆模型
│   ├── stt/paraformer-zh/            # 阿里 Paraformer-zh 中文语音识别模型
│   ├── stt/ct-punc/                  # 阿里 CT-Punc 标点恢复模型
│   ├── memory/multilingual-e5-small/ # 长期记忆向量嵌入模型
│   └── vad/silero-vad/               # Silero VAD 语音断句模型
├── runtime/                          # 便携式运行环境（免安装，含全部 Python 依赖）
│   ├── python311/                    # 内置 Python 3.11 解释器及主依赖（PyTorch CUDA、FunASR 等）
│   ├── ditto-overlay/                # Ditto 专用依赖覆盖层（onnxruntime-gpu、mediapipe 等）
│   ├── omni-overlay/                 # OmniVoice 专用依赖覆盖层
│   └── ffmpeg/                       # 内置 FFmpeg（音视频转码与合成）
└── app/                              # 纯程序代码与运行数据（不含依赖环境）
    ├── config/                       # 【配置目录】人设、外貌档案与管线参数
    │   ├── characters.json           # 角色人设与说话风格提示词
    │   ├── characters.json.bak-*     # 历史人设备份文件
    │   ├── avatar_appearance.txt     # 角色自身外貌与身体档案（换视频自动更新外貌段，按需触发读取）
    │   └── pipeline-realtime.json    # 语音管线配置（VAD 静音断句时长、检测阈值、并发数）
    ├── heygem-data/                  # 【运行状态与素材目录】
    │   ├── llm-provider.json         # ⚠️ 敏感：保存你的大模型 API Key、Base URL 与模型名
    │   ├── state.json                # 当前角色视频/待机视频绑定、数字人开关、人脸焦点与外貌缓存
    │   ├── affinity.json             # 好感度分数、互动天数与轮次记录
    │   ├── input/                    # 上传并转码后的角色视频与待机视频
    │   └── temp/                     # Ditto 渲染临时目录与首帧底板缓存（自动滚动清理）
    ├── dsh-bridge/                   # 【记忆与大脑桥接服务 :8790】
    │   ├── server.py                 # 对话转发、多模态看图、按需外貌读取、实时时间天气注入
    │   ├── config.json               # 默认天气城市（天津市）与桥接基础配置
    │   ├── realtime_context.py       # 本地时间、实时天气缓存与时段生活节律
    │   ├── long_term_memory.py       # SQLite 长期事实抽取与语义检索
    │   ├── session.json              # DSH 当前会话检查点索引
    │   └── dsh-home/                 # ⚠️ 敏感：完整对话历史与长期记忆数据库
    │       ├── long-term-memory.sqlite   # 长期事实记忆与历史语义索引库
    │       ├── companion-history.json    # DSH 会话事件历史
    │       └── sessions/                 # DSH 底层会话缓存
    ├── ditto-server/                 # 【Windows 原生数字人服务 :8383】
    │   └── server.py                 # 兼容 HeyGem 接口的 Ditto 渲染队列与显存动态加载/卸载
    ├── ditto-talkinghead/            # Ditto 推理源码（已优化 NVENC 硬件编码、ROI 贴回与底板缓存）
    ├── omnivoice/                    # 【声音克隆服务 :8791】
    │   ├── server.py                 # 启动预热、流式合成与多音字替换
    │   └── polyphone_rules.json      # 多音字发音纠偏词典（热重载，改完即生效）
    ├── speech-to-speech/             # 【实时语音管线 :8766】VAD + Paraformer-zh + 流式标点切句
    ├── ui/                           # 【Web UI 服务 :7860】
    │   ├── server.py                 # 前端接口、情境图压缩上传、自动外貌识别、临时媒体滚动清理
    │   ├── affinity.py               # 好感度等级计算
    │   └── static/                   # 网页前端（双缓冲视频连播、情境图预览、设置抽屉）
    ├── voices/                       # 声音克隆参考音频与文本（如 苏晚-单句）
    ├── output/                       # 临时生成的回复音频与口型视频碎片（自动滚动清理，仅留近期供重播）
    └── logs/                         # 各服务运行日志（排查报错用）
```

---

## 四、重要隐私与敏感文件清单（分享/备份前必看）

如果你要将本项目打包发给别人，或上传到网盘/Git，**以下文件包含个人隐私与密钥，务必先清理或脱敏**：

| 敏感级别 | 文件 / 目录路径 | 包含的隐私内容 | 分享给别人前的处理方式 |
| :---: | :--- | :--- | :--- |
| **极高（密钥）** | `app/heygem-data/llm-provider.json` | **你的大模型 API Key**（明文保存） | **必须清空 `api_key` 字段**，否则他人可直接消费你的额度 |
| **高（对话记录）** | `app/dsh-bridge/dsh-home/long-term-memory.sqlite` | 你的所有历史聊天记录、个人事实记忆（称呼、偏好、经历） | 删除该文件（下次启动自动重建空库） |
| **高（对话记录）** | `app/dsh-bridge/dsh-home/companion-history.json`<br>`app/dsh-bridge/dsh-home/sessions/`<br>`app/dsh-bridge/session.json` | 完整对话流水与会话缓存 | 删除或通过 `POST http://127.0.0.1:8790/reset` 重置 |
| **中（互动状态）** | `app/heygem-data/affinity.json` | 你们的互动天数、轮次与好感度进度 | 删除该文件即可归零 |
| **中（私人素材）** | `app/heygem-data/input/`<br>`app/heygem-data/state.json`<br>`app/config/avatar_appearance.txt` | 你私人上传的人物视频、待机视频及其外貌描述 | 删掉私人视频（保留 `avatar-demo.mp4`），并清理 `state.json` 中对应记录 |
| **低（临时缓存）** | `app/output/`、`app/heygem-data/temp/`、`app/logs/` | 最近几轮的回复语音/视频碎片与运行日志 | 打包前清空即可 |

---

## 五、常用自定义配置速查

| 想改什么 | 修改哪个文件 | 说明 |
| :--- | :--- | :--- |
| 角色性格、称呼与说话风格 | `app/config/characters.json` | 编辑 `xiaoman.system_prompt` |
| 她的身高、体重、身材等身体档案 | `app/config/avatar_appearance.txt` | 编辑 `【基础身体档案】` 段，保存即生效，换视频不覆盖 |
| 某句多音字读错（如 `白干`） | `app/omnivoice/polyphone_rules.json` | 添加替换词条，热重载无需重启 |
| 免提说话停顿多久自动发送 | `app/config/pipeline-realtime.json` | 调整 `min_silence_ms`（默认 `1100` 毫秒）与 `thresh`（默认 `0.45`） |
| 实时天气查询城市 | `app/dsh-bridge/config.json` | 修改 `weather_city` 及经纬度（默认天津市） |
| 切换声音克隆音色 | `launch-ditto.ps1` / `app/voices/` | 放入参考音频并在启动脚本指定 `-Voice` |

---

## 六、服务端口一览（全部仅监听本机 `127.0.0.1`）

| 端口 | 服务 | 作用 |
| :--- | :--- | :--- |
| `7860` | Web UI 网关 | 浏览器交互界面、情境图处理与媒体服务 |
| `8766` | Realtime 语音管线 | Silero VAD + Paraformer-zh STT + 标点流式调度 |
| `8790` | DSH Bridge | 大模型转发、长期记忆、时间天气与多模态视觉理解 |
| `8791` | OmniVoice | 本地声音克隆 TTS 服务 |
| `8383` | Ditto 数字人引擎 | Windows 原生对口型渲染与显存按需加载/卸载 |
