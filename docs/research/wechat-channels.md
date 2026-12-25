# 微信视频号采集选型与验证（2026-11-12）

更新：用户随后已授权本软件独立元宝登录，分享链接真实视频下载及无窗口会话复用通过，见0.1.14复现与边界。以下本机服务未通过与方案比较保留为历史依据；元宝试验不代表作者分页或桌面任务集成已通过。

本轮扩展为抖音与微信视频号。已实现**可配置的独立本机采集服务原型**，通过其 REST 接口接入现有单 Worker、字幕/文案/画面联合分析、证据与报告流程。原型支持视频作品和作者作品分页，图集与直播明确阻塞；真实微信采集未通过。用户已明确要求最终流程为“粘贴链接自动出报告”，不接受逐条手动打开微信作品页，现有页面连接方案不能作为最终客户流程。

## 方案与来源

| 项目 | 固定版本/commit | 许可证及限制 | 核查文件与实际能力 | 依赖、验证与选择 |
| --- | --- | --- | --- | --- |
| [ltaoo/wx_channels_download](https://github.com/ltaoo/wx_channels_download/tree/v261106) | v261106，`83ef4b634d7996695d66f432fb39e851956bd3a2` | [MIT + Commons Clause v1.0](https://github.com/ltaoo/wx_channels_download/blob/v261106/LICENSE)，并非无附加条件的 MIT；限制以收费产品/服务提供其主要功能 | `internal/adapter/wxchannels/routes.go` 的页面状态、详情、作者列表、`/play`；`pkg/scraper/wxchannels/types.go` 的 ID/原始分页结构；`client.go` 的页面请求；`inject/channels.ws.js` 的分享链接处理；`cmd/server.go` 的无代理服务模式 | Go 1.20 声明、Gin、WebSocket、代理组件及微信已登录页面。克隆后固定标签，校验并实际运行 Windows 发布包的 **server 模式**。本项目独立编写 HTTP 客户端，只使用接口契约；不复制/内置其源码、二进制、注入脚本、解密实现、根证书或密钥。普通采集模式的真实页面接入另验 |
| [putyy/res-downloader](https://github.com/putyy/res-downloader/tree/f8ac4d9c85baf28322106e40ea3fdea9867e2f74) | `f8ac4d9c85baf28322106e40ea3fdea9867e2f74` | 文件为 Apache-2.0；README 另有学习研究/商业用途限制表述，不能省略其分发说明 | `README.md`、`core/proxy.go`、`core/http.go`、`core/middleware.go`、`go.mod`。客户端通过代理发现媒体资源，提供视频号媒体处理 | Go 1.22 / toolchain 1.23.2、Wails 2.12.0、goproxy。已克隆并核查源码，**未安装运行**。本轮不采用：侧重通用资源嗅探，未在已读接口中确认可直接复用的作者身份及分页协议 |
| [MediaCrawler](https://github.com/NanmiCoder/MediaCrawler) | 本轮只复核公开平台清单，具体旧 commit 见 github-review.md 的原记录 | 仍按原调研的许可证边界处理 | 项目公开平台清单包含抖音、快手、小红书、B站、微博、贴吧、知乎；不能由“多平台”名称推导出微信视频号支持 | 未作为本轮视频号采集依赖，也未复制代码 |

以上不是对整个第三方项目全部依赖许可证的分发审计；本项目不随安装包分发视频号采集服务。独立安装也不取消上游使用限制。后续若计划捆绑或收费提供依赖该软件的服务，须重新核对许可及取得所需授权。

## 接口适配

- `GET /api/channels/status`：区分本机服务可达与微信页面 `available`。
- `GET /api/channels/feed/profile`：分享短链通过 `url` 交给用户连接的页面；完整作品链接保留 `oid/nid/eid`，不是把短链码当稳定作品ID。不读取元宝 Cookie、不部署分享解析 Worker。
- `GET /api/channels/contact/feed/list`：作者用平台返回的 `username@finder`；保留字符串作品ID，拒绝浮点ID，避免 uint64 精度损失。`lastBuffer` 原样作为下一页 `next_marker`，不解码游标。去重、作者一致性、重复游标、最多10页和10/30条限制。
- `GET /play`：仅本次采集实例已核实媒体句柄可调用。上游腾讯视频CDN地址先核查，服务固定为字面量回环地址、关闭环境代理及重定向；200MB流量限制，暂停检查、临时文件、FFprobe成功后原子替换。本项目接收独立服务提供的可播放字节。
- 明确拒绝直播/图集、未知分页状态、无作者ID、跨作者返回、异常响应与非白名单媒体。失败不是“空列表成功”。页面权限或验证失败不尝试绕过。

## 当前支持范围

桌面端通过独立元宝登录处理单条分享链接。服务路径、配置条件和限制见[视频号使用说明](../wechat-channels.md)。不附带测试链接、授权状态及采集输出。
