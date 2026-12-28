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

function serviceHost(address: string) {
  try { return new URL(address).host || '待填写服务地址'; }
  catch { return '待填写服务地址'; }
}

export default function SettingsPage({ ready }: { ready: boolean }) {
  const [settings, setSettings] = useState<RuntimeSettingsView | null>(null);
  const [diagnostics, setDiagnostics] = useState<Diagnostics | null>(null);
  const [key, setKey] = useState('');
  const [clearKey, setClearKey] = useState(false);
  const [asrKey, setAsrKey] = useState('');
  const [clearAsrKey, setClearAsrKey] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [original, setOriginal] = useState<RuntimeSettingsView>();
  const addressChanged = !!settings?.api_key_configured && original?.OPENAI_BASE_URL !== settings.OPENAI_BASE_URL.trim().replace(/\/+$/, '');
  const mode = settings?.performance_mode ?? 'auto';
  const lowMemory = mode === 'low_memory' || (mode === 'auto' && settings?.auto_low_memory);
  const linux = diagnostics?.platform === 'linux';
  const unavailableModel = linux && (settings?.model_provider === 'chatgpt' || settings?.model_provider === 'codex');
  const unavailableCollector = linux && ((settings?.enable_live && settings.collector_provider === 'browser')
    || (settings?.enable_wxchannels && settings.wxchannels_provider === 'yuanbao'));
  // Older backends without an explicit speech setting used local Whisper.
  const asrMode = settings?.asr_mode ?? 'local';
  const custom = asrMode === 'custom';
  const localService = settings?.model_provider === 'local';
  const whisper = asrMode === 'local' || (asrMode === 'follow' && !localService && settings?.model_provider !== 'api');
  const asrBase = custom ? settings?.ASR_BASE_URL : localService ? settings?.LOCAL_BASE_URL : settings?.OPENAI_BASE_URL;
  const asrModel = settings?.ASR_MODEL?.trim() || (custom ? '' : localService ? settings?.LOCAL_MODEL : settings?.OPENAI_MODEL);
  const asrChanged = custom && settings?.asr_api_key_configured &&
    original?.ASR_BASE_URL !== asrBase?.trim().replace(/\/+$/, '');
  const needsAsrKey = asrChanged && !asrKey.trim() && !clearAsrKey;
  const cannotSave = busy || unavailableModel || unavailableCollector || needsAsrKey;

  useEffect(() => {
    if (!ready) return;
    let active = true;
    void Promise.all([apiRequest<RuntimeSettingsView>('/api/settings'), apiRequest<Diagnostics>('/api/diagnostics')])
      .then(([configuration, checks]) => { if (active) {
        setSettings(configuration);
        setOriginal(configuration);
        setDiagnostics(checks);
      } })
      .catch(err => { if (active) setError(String(err)); });
    return () => { active = false; };
  }, [ready]);

  const changeAsrMode = (next: RuntimeSettingsView['asr_mode']) => {
    if (!settings) return;
    setAsrKey(''); setClearAsrKey(false); setMessage(''); setError('');
    setSettings({ ...settings, asr_mode: next, ASR_BASE_URL: original?.ASR_BASE_URL ?? '',
      ASR_MODEL: next === 'custom' && original?.asr_mode === 'custom' ? original.ASR_MODEL : '' });
  };

  const save = async (test?: 'model' | 'asr') => {
    if (!settings || !original || cannotSave) return;
    setBusy(true); setMessage(''); setError('');
    try {
      const { api_key_configured: _configured, api_key_encrypted: _encrypted, data_dir: _directory,
        auto_low_memory: _auto, asr_api_key_configured: _speech, ...values } = settings;
      // Preserve hidden endpoints and their saved credentials. Only the selected
      // service may apply a new key or an explicit clear.
      const credentials = settings.model_provider === 'api'
        ? { OPENAI_API_KEY: clearKey ? '' : key || null }
        : { OPENAI_BASE_URL: original.OPENAI_BASE_URL, OPENAI_MODEL: original.OPENAI_MODEL, OPENAI_API_KEY: null };
      const saved = await apiRequest<RuntimeSettingsView>('/api/settings', 'POST', {
        ...values, ...credentials, asr_mode: asrMode,
        ASR_MODEL: whisper ? '' : settings.ASR_MODEL ?? '',
        ASR_BASE_URL: (custom ? settings : original).ASR_BASE_URL ?? '',
        ASR_API_KEY: custom ? (clearAsrKey ? '' : asrKey.trim() || null) : null,
      });
      setOriginal(saved); setSettings(saved);
      setKey(''); setClearKey(false); setAsrKey(''); setClearAsrKey(false);
      if (test) {
        const result = await apiRequest<{ message: string }>(test === 'asr' ? '/api/settings/asr-test' : '/api/settings/test', 'POST');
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
        <a href="#model-connection"><span>01</span>模型连接</a><a href="#speech-connection"><span>02</span>语音识别</a>
        <a href="#collector-connection"><span>03</span>素材采集</a><a href="#local-data"><span>04</span>本机数据</a>
      </nav>
      <div className="settings-content">
      <section className="settings-section" id="model-connection" aria-labelledby="model-title">
        <div className="settings-section-heading"><h2 id="model-title">模型连接</h2><p>{linux ?
          'Linux 支持本地模型和兼容 API。联合分析会将字幕、作品文案和采样画面发送给所选模型。' :
          '联合分析会将字幕、作品文案和采样画面发送给所选模型。旧应用授权仅支持字幕。'}</p></div>
        <div className="settings-form">
        <div className="provider-choices wide-field" role="group" aria-label="模型接入方式">
          {([['codex', 'ChatGPT / Codex', '设备码登录 · 使用套餐额度'], ['api', '兼容 API 服务', 'API Key · 自定义服务地址'],
            ['local', '本地模型', '本机服务 · 无需 API Key'],
            ['chatgpt', 'ChatGPT 应用授权', '保留已有浏览器授权方式']] as const)
            .filter(([id]) => !linux || id === 'api' || id === 'local').map(([id, title, description]) =>
            <button key={id} aria-pressed={settings.model_provider === id} className={settings.model_provider === id ? 'provider-choice selected' : 'provider-choice'}
              disabled={busy} onClick={() => {
                if (id === settings.model_provider) return;
                setMessage(''); setError('');
                setSettings({ ...settings, model_provider: id, ASR_MODEL: asrMode === 'follow' ? '' : settings.ASR_MODEL });
              }}><strong>{title}</strong><small>{description}</small></button>)}
        </div>
        {unavailableModel ? <p className="wide-field reason" role="alert">原模型登录方式只支持 Windows，请手动选择本机可用的模型通道。</p>
        : settings.model_provider === 'codex' ? <CodexConnection model={settings.CODEX_MODEL} effort={settings.CODEX_REASONING_EFFORT}
          onModel={model => setSettings(previous => previous && ({ ...previous, CODEX_MODEL: model }))}
          onEffort={effort => setSettings(previous => previous && ({ ...previous, CODEX_REASONING_EFFORT: effort }))}/>
        : settings.model_provider === 'chatgpt' ? <ChatGPTConnection model={settings.CHATGPT_MODEL}
          onModel={model => setSettings(previous => previous && ({ ...previous, CHATGPT_MODEL: model }))}/>
        : settings.model_provider === 'local' ? <>
        <label>本地服务地址 <small>LOCAL_BASE_URL</small>
          <input type="url" disabled={busy} value={settings.LOCAL_BASE_URL ?? 'http://127.0.0.1:11434/v1'}
            placeholder="http://127.0.0.1:11434/v1" onChange={event => setSettings({ ...settings, LOCAL_BASE_URL: event.target.value })}/>
          <span>请先启动兼容 OpenAI 的本机服务。仅连接后端所在主机，不发送其他通道的密钥。</span>
        </label>
        <label>发送给本地模型的材料
          <select disabled={busy} value={settings.LOCAL_VISION ? 'vision' : 'text'}
            onChange={event => setSettings({ ...settings, LOCAL_VISION: event.target.value === 'vision' })}>
            <option value="text">仅字幕与语音转写</option>
            <option value="vision">字幕、文案与采样画面</option>
          </select>
          <span>{settings.LOCAL_VISION ? '需要支持图片输入的模型。' : '适合纯文本模型。图文作品和附带发布文案的本地视频需要画面模式。'}</span>
        </label>
        <ApiModelPicker local base={settings.LOCAL_BASE_URL ?? 'http://127.0.0.1:11434/v1'}
          busy={busy} model={settings.LOCAL_MODEL ?? ''}
          onModel={model => setSettings(previous => previous && ({ ...previous, LOCAL_MODEL: model }))}/>
        </> : <>
        <label>API 基础地址 <small>OPENAI_BASE_URL</small>
          <input type="url" value={settings.OPENAI_BASE_URL} placeholder="https://你的服务地址/v1"
            disabled={busy} onChange={event => { setSettings({ ...settings, OPENAI_BASE_URL: event.target.value }); setKey(''); }}/>
          <span>通常以 /v1 结尾，不含 /models 或 /chat/completions。</span>
        </label>
        <label>API 密钥 <small>OPENAI_API_KEY</small>
          <input type="password" autoComplete="off" value={key} disabled={busy}
            placeholder={settings.api_key_configured && !addressChanged && !clearKey ? '已配置，留空沿用此地址的密钥' : '粘贴此地址的 API Key'}
            onChange={event => { setKey(event.target.value); setClearKey(false); }}/>
          <span>{linux ? 'Linux 手动保存的密钥以明文写入配置文件，仅当前用户可读写（0600）。' :
            settings.api_key_encrypted ? '保存时使用 Windows 用户加密。' : '仅保存于本机应用数据目录。'}填好后将自动请求此地址的模型列表。</span>
        </label>
        {addressChanged && !key.trim() && !clearKey && <p className="wide-field reason" role="alert">地址已更改。为保护已有密钥，请输入新地址的密钥，或清除旧密钥后再保存。</p>}
        {settings.api_key_configured && <label className="checkbox"><input type="checkbox" disabled={busy} checked={clearKey}
          onChange={event => { setClearKey(event.target.checked); setKey(''); }}/>清除已保存的密钥</label>}
        <ApiModelPicker base={settings.OPENAI_BASE_URL} apiKey={key} savedKeyAvailable={settings.api_key_configured && !addressChanged}
          clearing={clearKey} busy={busy} model={settings.OPENAI_MODEL}
          onModel={model => setSettings(previous => previous && ({ ...previous, OPENAI_MODEL: model }))}/>
        </>}
        </div>
      </section>
      <section className="settings-section" id="speech-connection" aria-labelledby="speech-title">
        <div className="settings-section-heading"><h2 id="speech-title">语音识别</h2>
          <p>优先使用原片字幕，缺少字幕时用语音转写补充。</p>
        </div>
        <div className="settings-form">
        <label>语音识别方式
          <select disabled={busy} value={asrMode} onChange={event => changeAsrMode(event.target.value as RuntimeSettingsView['asr_mode'])}>
            <option value="follow">跟随分析模型</option>
            <option value="custom">独立转写 API</option>
            <option value="local">本地 Whisper</option>
          </select>
        </label>
        <label>分析资源模式
          <select disabled={busy} value={mode}
            onChange={event => setSettings({ ...settings, performance_mode: event.target.value as RuntimeSettingsView['performance_mode'] })}>
            <option value="auto">自动（本机{settings.auto_low_memory ? '轻量' : '标准'}）</option>
            <option value="standard">标准</option>
            <option value="low_memory">轻量（2 核 / 2 GB）</option>
          </select>
          <span>{lowMemory ? (whisper ? '一次处理一条作品，使用 tiny INT8，可能降低转写精度。' : '一次处理一条作品，转写模型由服务端运行。') :
            '自动模式会在 2 核或低内存设备上切换到轻量模式。'}</span>
        </label>
        {whisper ? <>
        <label>本地语音识别模型
          <input disabled={busy || lowMemory} value={lowMemory ? 'tiny' : settings.whisper_model} placeholder="small，或已下载模型的完整目录"
            onChange={event => setSettings({ ...settings, whisper_model: event.target.value })}/>
          <span>{lowMemory ? '首次使用会下载 tiny 权重。切回标准模式可继续使用原模型。' :
            '首次使用模型名称时会下载权重，也可填写本地模型目录。'}</span>
        </label>
        <p className="muted asr-note">{asrMode === 'follow' && '当前套餐授权不提供音频转写接口，使用本地 Whisper。'}
          音频在本机处理。生成的文字会交给所选分析模型。</p>
        </> : <>
        {custom && <>
          <label>转写基础地址 <small>ASR_BASE_URL</small>
            <input type="url" autoComplete="off" disabled={busy} value={settings.ASR_BASE_URL ?? ''}
              placeholder="https://服务地址/v1" onChange={event => {
                setSettings({ ...settings, ASR_BASE_URL: event.target.value }); setAsrKey(''); setClearAsrKey(false);
              }}/>
            <span>使用 HTTPS，本机回环地址也支持 HTTP。</span>
          </label>
          <label>转写密钥 <small>ASR_API_KEY</small>
            <input type="password" autoComplete="off" disabled={busy} value={asrKey}
              placeholder={settings.asr_api_key_configured && !asrChanged && !clearAsrKey ? '已配置，留空沿用此地址的密钥' : '独立密钥，本机免密服务可留空'}
              onChange={event => { setAsrKey(event.target.value); setClearAsrKey(false); }}/>
            <span>与分析密钥分开保存。{linux ? 'Linux 配置文件按 0600 权限明文保存。' : 'Windows 使用当前用户加密。'}</span>
          </label>
          {settings.asr_api_key_configured && <label className="checkbox"><input type="checkbox" disabled={busy} checked={clearAsrKey}
            onChange={event => { setClearAsrKey(event.target.checked); setAsrKey(''); }}/>清除已保存的转写密钥</label>}
          {needsAsrKey && <p className="wide-field reason asr-note" role="alert">转写地址已更改。请填写新地址的密钥，或勾选清除旧转写密钥。</p>}
          <label className="wide-field">转写模型 <small>ASR_MODEL</small>
            <input disabled={busy} value={settings.ASR_MODEL ?? ''} placeholder="填写转写服务提供的模型 ID"
              onChange={event => setSettings({ ...settings, ASR_MODEL: event.target.value })}/>
          </label>
        </>}
        <div className="wide-field asr-destination">
          <strong>{custom ? '独立转写 API' : localService ? '跟随本机服务 · 免密' : '沿用分析 API 地址与密钥'}</strong>
          <span>{serviceHost(asrBase ?? '')}　·　{asrModel || '待选择模型'}</span>
          <p>转写时会向该服务发送从视频提取的音频。模型须支持 /audio/transcriptions 和 verbose_json 分段时间戳，普通对话模型通常不支持。</p>
        </div>
        {!custom && <details className="wide-field asr-advanced" open={!!original?.ASR_MODEL && original.asr_mode === 'follow'}>
          <summary>高级设置 · 单独指定转写模型</summary>
          <label>转写模型 <small>ASR_MODEL</small>
            <input disabled={busy} value={settings.ASR_MODEL ?? ''} placeholder="留空时跟随分析模型"
              onChange={event => setSettings({ ...settings, ASR_MODEL: event.target.value })}/>
            <span>只更换模型 ID，服务地址和认证方式保持不变。</span>
          </label>
        </details>}
        <div className="wide-field asr-probe">
          <button className="plain" disabled={cannotSave || !asrBase?.trim() || !asrModel?.trim()}
            onClick={() => void save('asr')}>保存并测试语音识别</button>
          <span>测试只发送 1 秒合成静音，服务商可能计费。</span>
        </div>
        </>}
        {lowMemory && settings.model_provider === 'local' && <p className="wide-field reason">轻量模式只限制分析程序的资源占用。2 GB 服务器建议将大模型部署在其他机器，通过本机端口转发连接。</p>}
        </div>
      </section>
      <section className="settings-section" id="collector-connection" aria-labelledby="collector-title">
        <div className="settings-section-heading"><h2 id="collector-title">素材采集</h2><p>{linux ?
          'Linux 可配置抖音接口采集和视频号本机服务。平台登录功能仅在 Windows 上可用。' : '按平台设置链接采集和登录方式。'}</p></div>
        <div className="settings-form">
        <details className="collector-settings"><summary>抖音采集设置 <span>{settings.enable_live ? '已启用' : '未启用'}</span></summary>
        <label className="checkbox"><input type="checkbox" checked={settings.enable_live} onChange={event => setSettings({ ...settings, enable_live: event.target.checked })}/>启用真实抖音采集</label>
        <p className="muted">默认关闭。仅在你确认有权访问样本并准备进行真实测试后开启；本地视频分析不需要开启此项。</p>
        <label>采集方式 <select value={settings.collector_provider}
          onChange={event => setSettings({ ...settings, collector_provider: event.target.value as 'f2' | 'browser' })}>
          {linux ? settings.collector_provider === 'browser' && <option disabled value="browser">原配置仅适用于 Windows</option>
            : <option value="browser">浏览器采集（普通 Edge）</option>}
          <option value="f2">接口采集（兼容模式）</option>
        </select><span>{linux ? '需要本机已有 F2 采集组件。' : '先准备登录，随后仅处理所选的 10/30 条样本。需要平台验证时，在登录窗口自行完成。'}</span></label>
        {!linux && <>
        <label className="checkbox"><input type="checkbox" checked={settings.browser_background}
          onChange={event => setSettings({ ...settings, browser_background: event.target.checked })}/>后台采集，不显示 Edge 窗口（推荐）</label>
        <p className="muted">登录窗口仅由你主动打开。后台采集遇到验证会暂停并提示；取消勾选后可显示采集窗口排查。</p>
        <DouyinBrowserLogin ready={ready}/>
        <details className="cookie-help"><summary>高级：手动导入或清除 Cookie</summary><DouyinSession/></details>
        </>}
        <details className="cookie-help"><summary>已有 Cookie 文本文件？</summary>
        <label>抖音 Cookie 文件路径（可选）
          <input value={settings.cookie_file} placeholder="留空，或填写你自行提供的本机文本文件路径"
            onChange={event => setSettings({ ...settings, cookie_file: event.target.value })}/>
          <span>UTF-8 单行 Cookie 请求头。{!linux && '已加密导入的状态优先。'}不会从浏览器自动提取登录状态。</span>
        </label>
        </details>
        </details>
        <details className="collector-settings"><summary>微信视频号采集设置 <span>{settings.enable_wxchannels ? '已启用' : '未启用'}</span></summary>
          <label>视频号采集方式<select value={settings.wxchannels_provider ?? 'service'}
            onChange={event => setSettings({ ...settings, wxchannels_provider: event.target.value as 'yuanbao' | 'service' })}>
            {linux ? settings.wxchannels_provider === 'yuanbao' && <option disabled value="yuanbao">原配置仅适用于 Windows</option>
              : <option value="yuanbao">元宝链接采集（单作品，推荐）</option>}
            <option value="service">本机采集服务（高级）</option></select></label>
          <label className="checkbox"><input type="checkbox" checked={settings.enable_wxchannels ?? false}
            onChange={event => setSettings({ ...settings, enable_wxchannels: event.target.checked })}/>启用视频号采集</label>
          {settings.wxchannels_provider === 'yuanbao' ? !linux && <>
            <p className="muted">先保存配置，再在视频号任务页登录元宝。取得视频后，由所选分析模型处理字幕、文案和画面。当前预览接口未提供原生作者ID及作品列表，只支持单作品分析。</p>
          </> : <><label>本机采集服务地址<input value={settings.wxchannels_api_url ?? 'http://127.0.0.1:2022'}
            onChange={event => setSettings({ ...settings, wxchannels_api_url: event.target.value })}/></label>
          <p className="muted">先独立安装并启动 wx_channels_download v261106，登录微信电脑版并打开视频号页面。该服务需要自行配置本机代理与证书；请按其官方说明操作。本软件不会自动安装证书或修改系统代理。</p>
          <p className="muted">保存配置后检查连接，再粘贴作品分享链接。主页不能分享时，可从已采集作品点击“分析这位博主”。首版支持视频，图集及直播暂不支持。</p>
          <a href="https://github.com/ltaoo/wx_channels_download/releases/tag/v261106" target="_blank" rel="noreferrer">采集服务下载与说明</a></>}
          {(!linux || settings.wxchannels_provider !== 'yuanbao') && <WxChannelsConnection ready={ready}/>}
        </details>
        </div>
      </section>
      <section className="settings-section" id="local-data" aria-labelledby="local-data-title">
      <div className="settings-section-heading"><h2 id="local-data-title">本机数据</h2><p>查看数据目录和本地工具状态。</p></div>
      <div className="settings-form local-settings">
      <StorageSettings directory={settings.data_dir}/>
      <section className="runtime-checks"><h3>本机环境</h3>
        {diagnostics && <p>FFmpeg：{diagnostics.ffmpeg ? '可用' : '缺失'} · FFprobe：{diagnostics.ffprobe ? '可用' : '缺失'} ·
          采集组件：{diagnostics.packages.f2 ?? '未安装'} · 本地 Whisper：{diagnostics.packages['faster-whisper'] ?? '未安装'}</p>}
      </section>
      </div></section>
      <div className="settings-save-bar">
        {unavailableCollector && <p className="warning" role="alert">原采集方式仅支持 Windows，请切换采集方式或关闭该项。</p>}
        {error && <div className="warning" role="alert">{error}</div>}
        {message && <p className="success" role="status">{message}</p>}
        <div className="settings-save-actions"><p>{settings.model_provider === 'local' ?
          '测试仅向本地服务发送示例字幕，不检查图片能力。' : '测试会发送一句示例字幕，并使用少量模型额度。'}</p>
          <div className="actions"><button className="plain" disabled={cannotSave} onClick={() => void save('model')}>{busy ? '正在处理…' : '保存并测试所选模型'}</button>
          <button className="primary" disabled={cannotSave} onClick={() => void save()}><StudioIcon name="check"/>保存配置</button></div>
        </div>
      </div></div>
    </div>}
  </section>;
}
