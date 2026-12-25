# 创作者内容分析台

Windows 桌面客户端，支持抖音单条作品与博主主页、微信视频号单条作品、本地视频。报告中的时间引用可以打开对应的原片位置。

## 使用流程

1. 打开「模型与数据设置」，选择 ChatGPT / Codex 或兼容 API 服务。登录或填写自己的服务配置，从当前账号可用的模型中选择分析模型。首次语音识别可能需要下载 Whisper 权重。
2. 在左侧选择素材来源。抖音和视频号需要在客户端内独立登录，由使用者本人完成平台验证。本地文件可以在「本地视频」中选择。
3. 在「任务中心」粘贴分享文本或链接。对已收录的内容，可以查看历史版本，也可以重新采集和分析。博主任务会显示已完成数量和当前作品的处理阶段。
4. 在「作品库」查看报告、定位原片、核对字幕与画面并导出。博主报告可按选题、领域或形式查看作品分布，点击例子可以回到单作品。

## 数据与权限

原片和分析历史保存在本机。转写和声音分类在本机运行。在线采集会连接对应平台，内容分析会向所选模型服务提交必要的文字和画面。请只分析有权处理的材料。音乐筛选和模型结论可能出现误判，建议结合时间引用复核。

源码不附带账号、密钥、浏览器状态、数据库、真实素材、模型权重或安装包。使用自己的配置和受权访问的素材。测试中的授权字段使用合成样例。

## 开发与验证

项目使用 Tauri 2、React、Python 3.12、FastAPI 和 SQLite。Windows 构建前请按[独立复现说明](docs/reproducibility.md)准备依赖、FFmpeg 和声音分类模型。桌面主程序位于 `frontend/src-tauri`，界面位于 `frontend/src`，服务端位于 `backend/app`。

```powershell
.\backend\.venv\Scripts\python.exe -m pytest backend\tests -q
npm.cmd test --prefix browser-helper
npm.cmd run build --prefix frontend
```

- [版本记录与验收范围](docs/progress.md)
- [模型配置](docs/api-setup.md)
- [抖音登录](docs/douyin-cookie.md)
- [微信视频号接入](docs/wechat-channels.md)
- [证据核验与研究方法](docs/study.md)
