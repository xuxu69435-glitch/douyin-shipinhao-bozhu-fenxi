import { useEffect, useState } from 'react';
import { apiRequest, type RuntimeSettingsView, type Diagnostics } from './api';
import ChatGPTConnection from './ChatGPTConnection';
import ApiModelPicker from './ApiModelPicker';
import CodexConnection from './CodexConnection';
import DouyinSession from './DouyinSession';
import DouyinBrowserLogin from './DouyinBrowserLogin';
import StorageSettings from './StorageSettings';
import WxChannelsConnection from './WxChannelsConnection';
import { StudioIcon } from './StudioIcons';

export default function SettingsPage({ ready }: { ready: boolean }) {
  const [settings, setSettings] = useState<RuntimeSettingsView | null>(null);
  const [diagnostics, setDiagnostics] = useState<Diagnostics | null>(null);
  const [key, setKey] = useState('');
  const [clearKey, setClearKey] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [savedBase, setSavedBase] = useState('');
  const addressChanged = !!settings?.api_key_configured && savedBase !== settings.OPENAI_BASE_URL.trim().replace(/\/+$/, '');

  useEffect(() => {
    if (!ready) return;
    let active = true;
    void Promise.all([apiRequest<RuntimeSettingsView>('/api/settings'), apiRequest<Diagnostics>('/api/diagnostics')])
      .then(([configuration, checks]) => { if (active) { setSettings(configuration); setSavedBase(configuration.OPENAI_BASE_URL); setDiagnostics(checks); } })
      .catch(err => { if (active) setError(String(err)); });
    return () => { active = false; };
  }, [ready]);

  const save = async (test = false) => {
    if (!settings) return;
    setBusy(true); setMessage(''); setError('');
    try {
      const { api_key_configured: _configured, api_key_encrypted: _encrypted, data_dir: _directory, ...values } = settings;
      const saved = await apiRequest<RuntimeSettingsView>('/api/settings', 'POST', {
        ...values, OPENAI_API_KEY: clearKey ? '' : key || null,
      });
      setSettings(saved); setSavedBase(saved.OPENAI_BASE_URL); setKey(''); setClearKey(false);
      if (test) {
        const result = await apiRequest<{ message: string }>('/api/settings/test', 'POST');
        setMessage(result.message);
      } else setMessage('已保存。新建或恢复的任务将使用新配置，无需重启。');
    } catch (err) { setError(String(err)); }
    finally { setBusy(false); }
  };

  return <section className="settings-page">
    <header className="workspace-heading"><div className="heading-kicker"><span/>工作台偏好</div><h1>模型与数据设置</h1>
    <p>选择分析模型和采集方式，管理这台电脑上的素材与报告。</p></header>
    {!settings ? (error ? <div className="warning" role="alert">{error}</div> : <p className="muted">{ready ? '正在读取配置…' : '请等待本地后端连接。'}</p>) : <div className="settings-layout">
      <nav className="settings-index" aria-label="设置目录">
        <a href="#model-connection"><span>01</span>模型连接</a><a href="#collector-connection"><span>02</span>素材采集</a><a href="#local-data"><span>03</span>本机数据</a>
      </nav>
      <div className="settings-content">
      <section className="settings-section" id="model-connection" aria-labelledby="model-title">
        <div className="settings-section-heading"><h2 id="model-title">模型连接</h2><p>联合分析会将字幕、作品文案和采样画面发送给所选模型。旧应用授权仅支持字幕。</p></div>
        <div className="settings-form">
        <div className="provider-choices wide-field" role="group" aria-label="模型接入方式">
          {([['codex', 'ChatGPT / Codex', '设备码登录 · 使用套餐额度'], ['api', '兼容 API 服务', 'API Key · 自定义服务地址'],
            ['chatgpt', 'ChatGPT 应用授权', '保留已有浏览器授权方式']] as const).map(([id, title, description]) =>
            <button key={id} aria-pressed={settings.model_provider === id} className={settings.model_provider === id ? 'provider-choice selected' : 'provider-choice'}
              disabled={busy} onClick={() => setSettings({ ...settings, model_provider: id })}><strong>{title}</strong><small>{description}</small></button>)}
        </div>
        {settings.model_provider === 'codex' ? <CodexConnection model={settings.CODEX_MODEL} effort={settings.CODEX_REASONING_EFFORT}
          onModel={model => setSettings(previous => previous && ({ ...previous, CODEX_MODEL: model }))}
          onEffort={effort => setSettings(previous => previous && ({ ...previous, CODEX_REASONING_EFFORT: effort }))}/>
        : settings.model_provider === 'chatgpt' ? <ChatGPTConnection model={settings.CHATGPT_MODEL}
          onModel={model => setSettings(previous => previous && ({ ...previous, CHATGPT_MODEL: model }))}/> : <>
        <label>API 基础地址 <small>OPENAI_BASE_URL</small>
          <input type="url" value={settings.OPENAI_BASE_URL} placeholder="https://你的服务地址/v1"
            disabled={busy} onChange={event => { setSettings({ ...settings, OPENAI_BASE_URL: event.target.value }); setKey(''); }}/>
          <span>通常以 /v1 结尾，不含 /models 或 /chat/completions。</span>
        </label>
        <label>API 密钥 <small>OPENAI_API_KEY</small>
          <input type="password" autoComplete="off" value={key} disabled={busy}
            placeholder={settings.api_key_configured && !addressChanged && !clearKey ? '已配置，留空沿用此地址的密钥' : '粘贴此地址的 API Key'}
            onChange={event => { setKey(event.target.value); setClearKey(false); }}/>
          <span>{settings.api_key_encrypted ? '保存时使用 Windows 用户加密。' : '仅保存于本机应用数据目录。'}填好后将自动请求此地址的模型列表。</span>
        </label>
        {addressChanged && !key.trim() && !clearKey && <p className="wide-field reason" role="alert">地址已更改。为保护已有密钥，请输入新地址的密钥，或清除旧密钥后再保存。</p>}
        {settings.api_key_configured && <label className="checkbox"><input type="checkbox" disabled={busy} checked={clearKey}
          onChange={event => { setClearKey(event.target.checked); setKey(''); }}/>清除已保存的密钥</label>}
        <ApiModelPicker base={settings.OPENAI_BASE_URL} apiKey={key} savedKeyAvailable={settings.api_key_configured && !addressChanged}
          clearing={clearKey} busy={busy} model={settings.OPENAI_MODEL}
          onModel={model => setSettings(previous => previous && ({ ...previous, OPENAI_MODEL: model }))}/>
        </>}
        <label className="wide-field">本地语音识别模型
          <input value={settings.whisper_model} placeholder="small，或已下载模型的完整目录"
            onChange={event => setSettings({ ...settings, whisper_model: event.target.value })}/>
          <span>语音识别在本机运行。首次使用模型名称时会下载权重，也可填写本地模型目录。</span>
        </label>
        </div>
      </section>
      <section className="settings-section" id="collector-connection" aria-labelledby="collector-title">
        <div className="settings-section-heading"><h2 id="collector-title">素材采集</h2><p>按平台设置链接采集和登录方式。</p></div>
        <div className="settings-form">
        <details className="collector-settings"><summary>抖音采集设置 <span>{settings.enable_live ? '已启用' : '未启用'}</span></summary>
        <label className="checkbox"><input type="checkbox" checked={settings.enable_live} onChange={event => setSettings({ ...settings, enable_live: event.target.checked })}/>启用真实抖音采集</label>
        <p className="muted">默认关闭。仅在你确认有权访问样本并准备进行真实测试后开启；本地视频分析不需要开启此项。</p>
        <label>采集方式 <select value={settings.collector_provider}
          onChange={event => setSettings({ ...settings, collector_provider: event.target.value as 'f2' | 'browser' })}>
          <option value="browser">浏览器采集（普通 Edge）</option>
          <option value="f2">接口采集（兼容模式）</option>
        </select><span>先准备登录，随后仅处理所选的 10/30 条样本。需要平台验证时，在登录窗口自行完成。</span></label>
        <label className="checkbox"><input type="checkbox" checked={settings.browser_background}
          onChange={event => setSettings({ ...settings, browser_background: event.target.checked })}/>后台采集，不显示 Edge 窗口（推荐）</label>
        <p className="muted">登录窗口仅由你主动打开。后台采集遇到验证会暂停并提示；取消勾选后可显示采集窗口排查。</p>
        <DouyinBrowserLogin ready={ready}/>
        <details className="cookie-help"><summary>高级：手动导入或清除 Cookie</summary><DouyinSession/></details>
        <details className="cookie-help"><summary>已有 Cookie 文本文件？</summary>
        <label>抖音 Cookie 文件路径（可选）
          <input value={settings.cookie_file} placeholder="留空，或填写你自行提供的本机文本文件路径"
            onChange={event => setSettings({ ...settings, cookie_file: event.target.value })}/>
          <span>UTF-8 单行 Cookie 请求头；已加密导入的状态优先。不会从浏览器自动提取登录状态。</span>
        </label>
        </details>
        </details>
        <details className="collector-settings"><summary>微信视频号采集设置 <span>{settings.enable_wxchannels ? '已启用' : '未启用'}</span></summary>
          <label>视频号采集方式<select value={settings.wxchannels_provider ?? 'service'}
            onChange={event => setSettings({ ...settings, wxchannels_provider: event.target.value as 'yuanbao' | 'service' })}>
            <option value="yuanbao">元宝链接采集（单作品，推荐）</option><option value="service">本机采集服务（高级）</option></select></label>
          <label className="checkbox"><input type="checkbox" checked={settings.enable_wxchannels ?? false}
            onChange={event => setSettings({ ...settings, enable_wxchannels: event.target.checked })}/>启用视频号采集</label>
          {settings.wxchannels_provider === 'yuanbao' ? <>
            <p className="muted">先保存配置，再在视频号任务页登录元宝。取得视频后，由所选分析模型处理字幕、文案和画面。当前预览接口未提供原生作者ID及作品列表，只支持单作品分析。</p>
          </> : <><label>本机采集服务地址<input value={settings.wxchannels_api_url ?? 'http://127.0.0.1:2022'}
            onChange={event => setSettings({ ...settings, wxchannels_api_url: event.target.value })}/></label>
          <p className="muted">先独立安装并启动 wx_channels_download v261106，登录微信电脑版并打开视频号页面。该服务需要自行配置本机代理与证书；请按其官方说明操作。本软件不会自动安装证书或修改系统代理。</p>
          <p className="muted">保存配置后检查连接，再粘贴作品分享链接。主页不能分享时，可从已采集作品点击“分析这位博主”。首版支持视频，图集及直播暂不支持。</p>
          <a href="https://github.com/ltaoo/wx_channels_download/releases/tag/v261106" target="_blank" rel="noreferrer">采集服务下载与说明</a></>}
          <WxChannelsConnection ready={ready}/>
        </details>
        </div>
      </section>
      <section className="settings-section" id="local-data" aria-labelledby="local-data-title">
      <div className="settings-section-heading"><h2 id="local-data-title">本机数据</h2><p>查看数据目录和本地工具状态。</p></div>
      <div className="settings-form local-settings">
      <StorageSettings directory={settings.data_dir}/>
      <section className="runtime-checks"><h3>本机环境</h3>
        {diagnostics && <p>FFmpeg：{diagnostics.ffmpeg ? '可用' : '缺失'} · FFprobe：{diagnostics.ffprobe ? '可用' : '缺失'} ·
          采集组件：{diagnostics.packages.f2 ?? '未安装'} · 语音组件：{diagnostics.packages['faster-whisper'] ?? '未安装'}</p>}
      </section>
      </div></section>
      <div className="settings-save-bar">
        {error && <div className="warning" role="alert">{error}</div>}
        {message && <p className="success" role="status">{message}</p>}
        <div className="settings-save-actions"><p>测试会发送一句示例字幕，并使用少量模型额度。</p>
          <div className="actions"><button className="plain" disabled={busy} onClick={() => void save(true)}>{busy ? '正在处理…' : '保存并测试所选模型'}</button>
          <button className="primary" disabled={busy} onClick={() => void save()}><StudioIcon name="check"/>保存配置</button></div>
        </div>
      </div></div>
    </div>}
  </section>;
}
