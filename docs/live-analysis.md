# 实时视频分析与服务器部署

## 在桌面上使用

1. 先在「模型与数据设置」选择模型。现有通道沿用原来的独立配置。「本地模型」连接后端所在主机的 OpenAI 兼容服务，默认地址为 `http://127.0.0.1:11434/v1`。服务须已启动并已加载模型。可读取模型列表，也能手填模型 ID。
2. 纯文本模型选择「仅字幕与语音转写」。支持图片的模型可选择「字幕、文案与采样画面」。图文或带发布文案的本地任务需要画面模式。连接测试只发送示例字幕，需另用已获授权的短片确认图片能力。
3. 选择「自动」「标准」或「轻量」并保存。在「任务中心」提交作品，或打开正在运行的任务。「实时分析」可筛选作品，向上滚动暂停跟随，点「回到最新」恢复。任务历史可展开近期动态。
4. 草稿可能因音乐筛除、字幕去重或引用纠正而改变。模型草稿只取输出中的摘要、观点、画面、对照、传播结构、判断依据和试改等公开字段。隐藏推理、授权信息和原始响应不进入面板。模型只返回普通 JSON 时，界面显示阶段提示和校验后的摘要。

## 选择语音识别方式

在「模型与数据设置 → 语音识别」中核对接收音轨的主机和模型。新配置默认跟随分析模型。已有配置没有语音模式时先沿用本地 Whisper，需要手动切换。服务商提供单独的语音模型时，在高级设置中填入该模型 ID 即可复用分析地址和密钥。也可选择「独立转写 API」或「本地 Whisper」。ChatGPT / Codex 套餐登录不提供转写 API，跟随模式使用本地 Whisper。详见[接口要求和测试方法](api-setup.md)。

即使最终报告只采用部分语音，远程识别也可能需要发送整段音轨。程序会将 FFmpeg 提取的单声道 16 kHz PCM16 音频封装为 WAV，每片最多 5 分钟，约 9.6 MB。语音请求不包含视频文件、原文件名、画面或文案。最长支持 30 分钟，允许 5 秒音轨尾差，上限 7 次请求。每片响应限 2 MiB，网络读取超时 180 秒，不自动重试或跟随重定向。每次发送前检查暂停和取消，已发送的请求可能完成并收费。中途失败或暂停后恢复，未完成的转写可能重新请求。

语音请求和画面识别、音乐筛选可并行执行。任务中心在每片返回后逐段展示转写，按原片位置合并。分片边界可能断词。服务缺少有效分段时间戳且画面字幕不完整时任务会停止，检查设置后可恢复。更换语音服务或模型时单独保存新版本，历史证据仍可用。

## 2 核 2 GB 的取舍

建议先用无桌面的 Linux 进程和轻量模式，每次处理一条短片。将语音转写和大语言模型推理放在远程服务上，本机保留解码、画面文字识别、音乐筛选和证据校验。原来默认的 small 在 [faster-whisper 官方 CPU 基准](https://github.com/SYSTRAN/faster-whisper#small-model-on-cpu)中使用 INT8 和 5 路束搜索，内存约 1477 MB。这个数字来自 8 线程的 i7-12700K。系统、数据库、解码器、OCR、音轨分类和推理服务还要另外占用资源。

| 项目 | 标准 | 轻量 |
| --- | --- | --- |
| 语音 API | 使用所选服务，按片上传 | 模型不变，本机不加载 Whisper |
| 本地 Whisper | 配置的模型，默认 small，INT8，beam 5 | tiny，CPU INT8，1 线程，beam 1，每块 60 秒 |
| 同一批次 | 最多 3 条作品 | 1 条作品 |
| 画面字幕 | 每秒 3 帧，必要时补读斜体字幕 | 每秒 3 帧，30 秒一批，跳过斜体补读 |
| 关键帧 | 与 OCR、音轨处理并行 | 等字幕与音轨处理结束再抽帧 |

自动档在逻辑 CPU 不超过 2 或检测的物理内存不超过 3 GiB 时使用轻量设置，也检查 Linux CPU 亲和性及常见 cgroup v1/v2 限额文件。容器限额不可见时可手动选轻量模式。切回标准模式可恢复之前填写的模型。tiny 会牺牲部分识别精度，分块边界可能断词。首次使用模型名称通常需要下载权重，离线机器须提前准备相同用户的模型缓存。

两个档位都优先使用内嵌字幕，覆盖完整时跳过 OCR 和语音转写。画面识别只对连续、字节相同的裁剪去重，并保留每个时间位置。合并时依次优先采用内嵌字幕、稳定画面字幕、缺口处的语音。原始语音版本单独保留。没有中文 OCR 环境时会提示，继续使用可用的内嵌字幕和语音。

## Linux 命令行

需要 Python 3.12 或 3.13、含 FFmpeg 与 FFprobe 的可执行环境、Tesseract 和 `chi_sim` 语言包。可用 `tesseract --list-langs` 核对。识别使用[批量 TSV 输出](https://tesseract-ocr.github.io/tessdoc/Command-Line-Usage.html)。Windows 直接使用本机中文 WinRT OCR。以下命令在仓库根目录执行，准备依赖和声音分类权重需要联网。

```bash
python3.12 -m venv backend/.venv
source backend/.venv/bin/activate
python -m pip install -e './backend[asr-api]'
python scripts/prepare_soundtrack.py
```

上面的依赖适合语音 API，仍包括本机音乐分类所需的运行库。若需要本地 Whisper，改用 `./backend[asr]`。给服务准备独立的数据目录。下面的示例要求本机回环端口已有可用的分析服务，或已由管理员转发到自己的推理主机。转写使用独立的 HTTPS 服务，须通过进程环境安全注入 `ASR_API_KEY`。替换地址、模型 ID 和视频路径。程序不会自动创建转发或安装大模型。

```bash
export ANALYST_PERFORMANCE_MODE=low_memory
export ANALYST_MODEL_PROVIDER=local
export LOCAL_BASE_URL=http://127.0.0.1:11434/v1
export LOCAL_MODEL='替换为服务实际提供的模型ID'
export LOCAL_VISION=0
export ASR_MODE=custom
export ASR_BASE_URL=https://speech.example.com/v1
export ASR_MODEL='替换为支持分段时间戳的模型ID'
python scripts/analyze_local_video.py /srv/input/example.mp4 \
  --data-dir "$HOME/.local/share/analyst-server" --progress --report
```

共用分析端点时使用 `ASR_MODE=follow`，无需提供独立地址和密钥，`ASR_MODEL` 为空时使用分析模型。仅支持对话的模型无法用于这种转写。要让音频留在本机，选择 `ASR_MODE=local`，或为单次命令添加 `--whisper-model small`。

`--progress` 将临时字幕和模型预览作为逐行 JSON 写到标准错误，可能包含私有内容，避免转发到公共日志。`--report` 将已校验的报告加到标准输出。命令行直接引用原片，后续查看证据需要保留该文件。桌面本地导入则会在数据目录保存副本。

模型服务要支持 `/chat/completions`、JSON 输出和 `max_tokens`。设置 `LOCAL_VISION=1` 还需支持图片输入。本地入口仅接受 `127.0.0.1`、`localhost` 或 `[::1]`，不使用代理、重定向或其他通道密钥。如需连接独立 HTTPS 服务，选择 `ANALYST_MODEL_PROVIDER=api`，通过安全的运行环境提供 `OPENAI_BASE_URL`、`OPENAI_MODEL`、`OPENAI_API_KEY`，该通道默认按视觉模型发送图片。已有 `model-settings.json` 时，以已保存的模型与资源设置为准。Linux 手动保存 API 密钥会以明文写入权限为 0600 的配置文件。Windows 沿用 DPAPI。

## 单 Worker 服务与进度接口

需要排队和恢复时可直接运行 `python backend/sidecar.py`。先通过进程环境注入随机的 `ANALYST_BACKEND_TOKEN`（至少 16 字符），设置独立的 `ANALYST_DATA_DIR`。默认监听 `127.0.0.1:18763`，可用 `ANALYST_BACKEND_PORT` 改端口。服务按服务器本机路径读文件，保持回环访问。勿与桌面或另一进程共用运行中的数据库。

- 所有请求都需 `X-Analyst-Token` 请求头。凭据不放入 URL。桌面继续由 Rust 代理。
- `POST /api/settings/asr-test` 使用已保存的语音设置，只发送一秒合成静音，可能产生费用。无需传入文件或密钥。
- `POST /api/local-videos` 接收 `{"path":"/srv/input/example.mp4"}` 并返回任务 ID。`GET /api/tasks/{id}` 查询任务状态。
- `GET /api/tasks/{id}/progress?after=0&wait_ms=10000` 读取事件。下一次将 `after` 设为返回的 `cursor`。等待时间为 0 至 15000 毫秒。`reset=true` 时清空旧预览。任务结束再用 `wait_ms=0` 读取一次。最多保留最近 8 个任务各 320 条事件，单条预览最多 600 字符。重启后预览清空，SQLite 报告仍保留。
- 通过 `GET /api/tasks/{id}/videos` 读取作品 ID，配合任务的 `result_version` 调用 `GET /api/videos/{video_id}/analyses/{version}`。

## Linux 桌面构建

在已配置 Rust、Node、Tauri 2 的 Linux 构建机上准备 WebKitGTK 4.1、GTK 3 等开发库。完成上面的 Python 准备后运行以下命令。脚本生成与当前 Rust 主机三元组一致的单文件后端，通过离线自检后构建 deb 包。桌面端通过进程组管理 Linux 后端。Windows 继续使用 Job 对象和 NSIS，步骤见 [Windows 复现说明](reproducibility.md)。

```bash
python -m pip install -e './backend[asr,packaging]'
npm ci --prefix frontend
bash scripts/build-linux.sh
```

Linux 默认打开本地视频，使用本地模型或兼容 API。依赖 Windows 登录和加密的 Codex、ChatGPT 应用授权、Edge 登录、元宝登录不可用。F2 为可选依赖，视频号本机服务须自行准备。Linux 安装包和 2 核 2 GB 的真实完整流程均待实机验收。

## 判断耗时

先在同一台机器、同一模型和同一条已授权素材上比较。把首次下载和加载权重单独计时。桌面勾选「强制重新分析」会重做材料并调用模型，可能产生费用。只回看报告无需重算。查看「材料准备合计」和「模型分析」，并行阶段耗时有重叠，不能直接相加。若等待主要发生在模型分析，可改用纯文本本地模型测试，代价是缺少构图和运镜等画面依据。
