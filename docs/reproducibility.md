# Windows 独立复现说明

目标是让使用者从自己的空配置开始完成检查。应用不携带开发机 Cookie、账户授权、密钥、模型目录或数据库。平台允许访问、账户授权成功与软件离线运行是不同的验收项目。

## 0.1.25 的本地声音分类

已构建桌面版包含声音事件分类器和许可证，无需单独下载声音分类模型。语音转写仍使用单独的 Whisper 权重。开发者从新工作区构建时，先准备环境，再执行以下命令。首次准备会从固定版本下载三个公开文件，已存在的文件仅校验，不覆盖。

```powershell
.\backend\.venv\Scripts\python.exe scripts\prepare_soundtrack.py
```

脚本将 [YAMNet ONNX 权重、类别表和许可证](https://huggingface.co/mydubber-org/yamnet-onnx/tree/fc1697c7001385c7aead5a7411cf0474a4812a5d) 放在本地 `.media/yamnet/`，核对 SHA-256 并附署名。打包时检查模型摘要，运行时加载前再核对。开发者可以使用同一目录的已校验材料离线构建。关于窗口和步长见 [YAMNet 参数](https://github.com/tensorflow/models/blob/master/research/audioset/yamnet/params.py)。

## 安装版：无需开发工具

环境为 Windows x64，桌面需要 WebView2 Runtime；安装程序按 Tauri 配置检查该组件。当前本机验证 Windows 11，其他 Windows 安装环境仍需分别记录结果。

浏览器采集需要本机安装普通 Microsoft Edge。Playwright 1.65.0 运行库随安装程序提供，Edge 由 Windows/使用者安装，应用不下载或重新分发 Edge，不需要用户另装 Node。设置中须明确选择“浏览器采集”；0.1.7 先通过可见窗口准备登录，采集默认以无头模式运行，不显示窗口。登录失效或需要验证时会提示处理；可取消后台选项显示采集窗口排查。接口兼容模式保留原 F2 行为。

1. 如果使用已构建的安装包，请先核对分发方公布的校验值，再安装到自己选择的目录。
2. 应用内置 Python 后端、FFmpeg/FFprobe、语音运行库与 Node 登录桥接；最终用户无需另装 Python、Node、Rust 或 FFmpeg。Whisper 模型权重在首次使用时独立下载。
3. 运行不读取已有设置的离线自检。切换到你的安装目录后执行：

```powershell
& '.\douyin-analyst-desktop.exe' --self-check --output "$env:TEMP\douyin-check.json"
Get-Content -LiteralPath "$env:TEMP\douyin-check.json"
```

也可在源码目录运行：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\verify-installation.ps1 `
  -InstallDirectory 'C:\Apps\CreatorStudio'
```

自检在新的临时目录中检查运行依赖、合成音视频、真实 PCM 解码、SQLite 重开持久化、合成凭据 DPAPI 加密及无账户的内置登录组件；不联网、不调用模型、不加载权重、不读取已有设置。`offline_checks_passed:true` 只表示这些离线项目通过，不代表抖音和模型验收完成。失败时可提供该 JSON，不要提供登录状态文件。

## 每个人独立接入

- **抖音**：在任务中心点击“打开 Edge 登录 / 更新状态”，自行完成登录后回软件保存，见 [登录说明](douyin-cookie.md)。手动 Cookie 导入作为高级入口保留。软件仅访问本应用新建的登录上下文，不读取其他浏览器资料。密文绑定当前 Windows 用户，不应复制给别人。
- **微信视频号**：在采集设置选择元宝通道并启用、保存，在视频号任务页完成自己的元宝登录。随后直接粘贴作品分享链接，使用所选分析模型处理；见[操作和限制](wechat-channels.md)。本机样本完整流程通过，其他用户仍需独立验收；当前通道不提供原生作者ID及作者分页。
- **分析模型**：按 [模型接入说明](api-setup.md)，选择支持图片的 ChatGPT / Codex 账户模型或自己的兼容 API。原 ChatGPT 应用授权保留字幕分析。三个入口分别保存，首次设备授权需使用者在浏览器完成；新设备仍须独立验收。不能使用开发者的套餐授权或 API Key，失败时不自动切换通道。
- **语音模型**：默认 `small` 固定为 `Systran/faster-whisper-small` 的 `536b0662742c02347bc0e980a01041f333bce120`，公共权重无需 Hugging Face Token。网络不可用时可在另一台有网络的机器准备相同权重目录，再在设置中填写自己的本地目录。其他模型或自定义目录必须另外记录来源、版本及权重，不能认为同名即相同。
- **数据**：每个 Windows 用户使用自己的应用数据目录，界面底部显示实际位置。导入媒体、字幕、报告和凭据均不随源码提供。

## 真实验收顺序

| 阶段 | 操作 | 通过标准 |
| --- | --- | --- |
| 模型 | 保存并测试所选模型 | 完整模型响应、JSON 与证据引用校验通过 |
| 本地视频 | 导入自己的有声 MP4 | 真实时间戳字幕、摘要、可回看证据及字幕导出 |
| 单作品 | 分享文本 → 采集检测 | 真实作者、作品详情、实际下载及 FFprobe 成功 |
| 主页 | 主页分享 → 采集检测 | 真实作品、去重、第二页新增 ID 及实际媒体 |
| 批量 | 分别创建 10/30 条任务 | 成功/失败/无语音计数、停止原因、恢复、报告与证据核对 |

检测 401/403/429 要记录失败阶段，不应无限重试。Cookie 过期、作品下架、账号权限、平台接口或网络环境可能让同一链接结果改变；没有带登录状态的真实通过证据时，不能把“脚本存在”或“匿名解析成功”作为完整采集复现。

## 源码构建

本轮已核对的环境：CPython 3.12.2、Node 22.20.0、Rust 1.99.1 MSVC、FFmpeg/FFprobe 8.0 Windows full build。Python 的 81 项锁定依赖与本机一致。还需安装 Visual Studio C++ 构建工具和 Windows SDK，参考 [Tauri Windows 前置依赖](https://v2.tauri.app/start/prerequisites/)。不同编译器和时间戳不保证安装包逐字节相同，必须记录实际版本与校验值。

在新的检出目录按顺序运行：

```powershell
py -3.12 -m venv backend\.venv
.\backend\.venv\Scripts\python.exe -m pip install -r backend\requirements-windows.lock
.\backend\.venv\Scripts\python.exe -m pip install -e .\backend --no-deps --no-build-isolation
npm.cmd ci --prefix auth-helper --ignore-scripts --no-audit --no-fund
npm.cmd run build --prefix auth-helper
npm.cmd ci --prefix frontend --no-audit --no-fund
Push-Location browser-helper
npm.cmd ci --ignore-scripts --no-audit --no-fund
npm.cmd test
Pop-Location
.\backend\.venv\Scripts\python.exe -m pytest backend\tests -q -o addopts=''
npm.cmd test --prefix auth-helper
npm.cmd run build --prefix frontend
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\build-desktop.ps1 -BundleMediaTools
```

FFmpeg 和 FFprobe 必须在构建机 PATH 中可用，打包脚本会将它们复制到安装资源。前端、登录桥接使用各自 package-lock.json；Rust 使用 Cargo.lock 和 `--locked`；Python 使用 requirements-windows.lock。构建脚本只复制生成运行库，不打包用户设置或模型缓存。

浏览器桥接还使用 browser-helper/package-lock.json，固定 playwright-core 1.65.0（Apache-2.0）；完整 LICENSE、NOTICE 和 ThirdPartyNotices.txt 随运行资源保留。仅使用实际网页响应，不启用隐身补丁或占位安全签名。网页可能预加载更多条目，桥接只保留用户指定的 10/30 条；同一作品最多尝试 3 个实际返回的媒体地址。

源码采集验收可以复用自己在软件中手动导入的加密状态，不加载任何模型配置：

```powershell
.\backend\.venv\Scripts\python.exe scripts\live_douyin_probe.py `
  --collector browser --data-dir "$env:LOCALAPPDATA\com.douyinanalyst.desktop" `
  --profile '你的主页或分享文本' --video '你的作品或分享文本' `
  --output '.media\my-real-r0.json'
```

0.1.5 的离线自检增加浏览器桥接，为七项检查，记录 Edge 是否存在但不启动浏览器。既有 0.1.3 的六项自检记录保留其历史范围。

## 0.1.20 账户目录与兼容 API

模型名称和数量由账户或服务商提供，软件不维护预置的候选模型名称。打开设置、切换到相应通道、网络恢复时查询。如果上次查询已过去一分钟，重新激活窗口或聚焦模型选择框也会重新读取。设置页可见时约每 15 分钟同步，可使用“刷新模型列表”立即更新。切换账号、服务地址或密钥会使上一轮响应失效。列表刷新不会自动改选，切换模型后点“保存配置”生效。

### 兼容 API 服务

1. 打开设置，选择“兼容 API 服务”，先填写服务商提供的基础地址，例如 `https://example.invalid/v1`。填入对应密钥，停止输入约一秒后会直接通过后端请求 `GET <基础地址>/models`。已配置的同一地址可直接使用本机保存的密钥。无需先保存或调用推理接口。修改地址后请重新输入密钥，或者明确清除旧密钥后再保存。
2. 初始列表展示服务端返回的候选项。按名称或 ID 搜索，再在“服务商模型”下拉框里选择。若原模型未列出会单独提示。服务商可能返回文字、图像、语音或向量等不同用途的模型，列出某项并不能证明它支持应用的分析请求。具体能力需另行验证。
3. 兼容常见的 data、models 或直接数组。支持字符串和包含 id、slug、model 或 name 的条目。去重后按 ID 排序。识别 has_more 与 last_id、next_cursor 和页令牌，同一固定地址最多 20 页、合计 8 MiB、35 秒。拒绝跳转，不沿服务端提供的网址传递密钥。分页异常时不以部分结果覆盖上一次列表。
4. 服务不支持列模型、需要额外权限或格式不兼容时，可手动填写 ID。目录和搜索结果只保存在当前界面。密钥不会作为 URL 参数发送。新地址不沿用旧密钥，未保存的输入也不会写入本机配置。只有“保存并测试所选模型”才会发送示例内容做推理测试。

### 复验方法

在仓库根目录运行 `backend\.venv\Scripts\python.exe -m pytest -c backend/pyproject.toml backend/tests/test_api_catalog.py backend/tests/test_codex_catalog.py`。兼容 API 测试启动临时的本机 HTTP 服务，运行时随机生成模型 ID，再移除旧条目并加入新条目，核对第二次读取结果与保存的配置。Codex 使用隔离的模拟目录校验版本选择和凭据隔离。构建前端后可运行 `node scripts/smoke_model_settings.mjs`，验证两种通道的定时同步、搜索选择与旧响应丢弃。用到的 API 密钥和账号均为测试替身。

<a id="codex-catalog"></a>

## 0.1.19 Codex 模型目录自动更新

从 0.1.19 开始，无需单独安装 Codex CLI。目录请求中的 client_version 表示兼容的 Codex 版本，独立于桌面程序版本。使用同一账户核对时，历史固定值 0.163.0 返回 6 项，0.179.0 和 0.180.0 均返回 9 项。目录会随时间、权限、套餐和工作区变化，复验时记录当时的实际结果。更早的历史情况见十链接验收。

1. 在“模型与数据设置”选择 ChatGPT / Codex 并使用本应用自己的设备码登录。打开设置、登录成功、换号、恢复联网或长时间离开后回到页面时会查询目录。页面可见时约每 15 分钟刷新。无需提交分析任务。
2. 后端用独立的 HTTPS 请求读取 npm 公开的 @openai/codex 发行标签，仅接受 latest 的三段稳定版号，不传账户、认证头或作品内容，不下载或执行程序。正常每 6 小时检查一次版本，公开查询失败后间隔 10 分钟再检查。重启后首次请求会重新检查。点击“刷新模型列表”可立即检查。
3. 可选项从当前账户目录读取，并过滤隐藏项和不接受文本的模型。只在得到有效非空目录后将已验证的新协议版号记入数据目录的 codex/catalog-version.txt。公开版号查询失败时使用上次成功版本或内置兼容版本 0.179.0。新版本返回空列表、格式错误或参数不兼容时允许改用已知兼容版本再查询一次。网络错误最多同版本重试一次。每轮账户目录请求总计最多两次，授权拒绝和限流不会触发版本切换。
4. 设置页展示数量、同步时间、所用目录版本和异常提示。同一账户刷新失败会标明旧列表，换账号清空列表并忽略旧响应。当前模型或推理强度消失时请确认新的选择并保存。目录更新不自动修改模型、密钥、分析历史或模型通道。兼容 API 的自动读取见上节，旧应用授权保持原有方式。
