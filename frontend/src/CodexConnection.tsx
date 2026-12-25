import { useEffect, useMemo, useRef, useState } from 'react';
import { useModelCatalog } from './useModelCatalog';
import { apiRequest, type RuntimeSettingsView } from './api';

type Device = { authorization_id: string; user_code: string; verification_uri: string; expires_at: number; interval: number };
type Session = { status: string; sharing: boolean; identity?: { email?: string }; device?: Device; error?: { message: string } };
type Model = { slug: string; displayName: string; reasoning_levels: string[] };
type Catalog = { models: Model[]; version: string; update: 'checked' | 'unavailable' | 'fallback' };
type Effort = RuntimeSettingsView['CODEX_REASONING_EFFORT'];
const efforts: Record<string, string> = { minimal: '最低', low: '低', medium: '中', high: '高', xhigh: '最高' };

export default function CodexConnection({ model, effort, onModel, onEffort }: {
  model: string; effort: Effort; onModel: (model: string) => void; onEffort: (effort: Effort) => void;
}) {
  const [session, setSession] = useState<Session | null>(null);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState('');
  const reader = useMemo(() => {
    if (busy || session?.status !== 'connected') return null;
    return (manual: boolean) => apiRequest<Catalog>('/api/codex/catalog', manual ? 'POST' : 'GET');
  }, [session, busy]);
  const { data: catalog, loading: loadingModels, error: modelError, updatedAt, refresh, checkOnFocus } = useModelCatalog(reader);
  const models = catalog?.models ?? [];
  const [copyMessage, setCopyMessage] = useState('');
  const [confirmDisconnect, setConfirmDisconnect] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const mounted = useRef(false);
  const generation = useRef(0);
  const pending = useRef<Device | undefined>();

  const accept = (value: Session) => {
    pending.current = value.device;
    setSession(value);
  };
  useEffect(() => {
    mounted.current = true;
    const version = ++generation.current;
    void apiRequest<Session>('/api/codex/status').then(value => {
      if (mounted.current && version === generation.current) accept(value);
    }).catch(err => { if (mounted.current && version === generation.current) setError(String(err)); })
      .finally(() => { if (mounted.current && version === generation.current) setBusy(false); });
    return () => {
      mounted.current = false;
      generation.current++;
      if (pending.current) void apiRequest('/api/codex/cancel', 'POST', { authorization_id: pending.current.authorization_id }).catch(() => {});
    };
  }, []);

  useEffect(() => {
    const device = session?.device;
    if (!device || session.status !== 'pending') return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    let failures = 0;
    const version = generation.current;
    const current = () => active && mounted.current && version === generation.current;
    const cancel = () => apiRequest('/api/codex/cancel', 'POST', { authorization_id: device.authorization_id });
    const expire = () => {
      if (!current()) return;
      generation.current++;
      pending.current = undefined;
      setSession(previous => previous && { ...previous, status: 'expired', device: undefined });
      setRetrying(false);
      void cancel().catch(err => { if (mounted.current) setError(String(err)); });
    };
    const deadline = setTimeout(expire, Math.max(0, device.expires_at * 1000 - Date.now()));
    const poll = async () => {
      if (!current()) return;
      try {
        const value = await apiRequest<Session>('/api/codex/poll', 'POST', { authorization_id: device.authorization_id });
        if (!current()) return;
        failures = 0;
        setRetrying(false);
        if (value.status !== 'pending') { accept(value); return; }
        timer = setTimeout(poll, Math.max(5, value.device?.interval ?? device.interval) * 1000);
      } catch (err) {
        if (!current()) return;
        if (++failures <= 3 && Date.now() < device.expires_at * 1000) {
          setRetrying(true);
          timer = setTimeout(poll, Math.min(60, device.interval * 2 ** failures) * 1000);
        } else {
          pending.current = undefined;
          setSession(previous => previous && { ...previous, status: 'error', device: undefined });
          setError(String(err));
          setRetrying(false);
          void cancel().catch(() => {});
        }
      }
    };
    timer = setTimeout(poll, Math.max(5, device.interval) * 1000);
    return () => { active = false; clearTimeout(timer); clearTimeout(deadline); };
  }, [session?.device?.authorization_id, session?.status]);

  const action = async (path: 'sign-in' | 'cancel' | 'disconnect') => {
    const version = ++generation.current;
    const previousDevice = pending.current;
    pending.current = undefined;
    setSession(previous => previous && { ...previous, status: previous.sharing ? 'connected' : 'disconnected', device: undefined });
    setBusy(true); setError(''); setCopyMessage(''); setConfirmDisconnect(false); setRetrying(false);
    try {
      const value = await apiRequest<Session>(`/api/codex/${path}`, 'POST', path === 'cancel' ? {
        authorization_id: previousDevice?.authorization_id,
      } : undefined);
      if (!mounted.current || version !== generation.current) {
        if (value.device) await apiRequest('/api/codex/cancel', 'POST', { authorization_id: value.device.authorization_id });
        return;
      }
      accept(value);
    } catch (err) { if (mounted.current && version === generation.current) setError(String(err)); }
    finally { if (mounted.current && version === generation.current) setBusy(false); }
  };
  const copy = async () => {
    if (!session?.device) return;
    try { await navigator.clipboard.writeText(session.device.user_code); setCopyMessage('验证码已复制'); }
    catch { setCopyMessage('无法自动复制，请选中验证码手动复制。'); }
  };
  const selected = models.find(item => item.slug === model);
  const device = session?.device;

  return <div className="chatgpt-connection wide-field">
    <div className="connection-heading"><strong>ChatGPT / Codex 账户</strong>
      <span className="connection-status">{busy ? '正在处理…' : session?.status === 'pending' ? '等待授权' :
        session?.sharing ? '已连接' : session?.status === 'expired' ? '验证码已过期' : '未连接'}</span></div>
    <p className="muted">使用 ChatGPT 套餐，通过设备码授权登录。无需填写 API Key 或回调地址。</p>
    {session?.identity?.email && <p className="account-identity">{session.identity.email}</p>}
    {(error || session?.error) && <p className="reason" role="alert">{error || session?.error?.message}</p>}
    {device && <div className="device-authorization">
      <p>1. 复制验证码，打开 OpenAI 授权页面。</p>
      <div className="device-code-row"><code>{device.user_code}</code><button className="plain" onClick={() => void copy()}>复制验证码</button></div>
      {copyMessage && <p role="status">{copyMessage}</p>}
      <div className="actions"><button className="primary" onClick={() => {
        void apiRequest<{ opened: boolean }>('/api/codex/open', 'POST').then(result => {
          if (!result.opened) setError('未能打开浏览器，请手动访问下方授权地址。');
        }).catch(err => setError(String(err)));
      }}>打开 OpenAI 授权页面</button><button disabled={busy} onClick={() => void action('cancel')}>取消登录</button></div>
      <p className="muted"><code>https://auth.openai.com/codex/device</code></p>
      <p>2. 使用你的账户登录并输入验证码，完成后此处会自动更新。</p>
      <p className="muted" role="status">验证码有效至 {new Date(device.expires_at * 1000).toLocaleTimeString()}。
        {retrying ? '连接暂时中断，正在重试。' : '正在等待授权…'}</p>
    </div>}
    {!device && <div className="actions">
      <button className="plain" disabled={busy} onClick={() => void action('sign-in')}>{session?.sharing ? '重新登录 / 更换账户' : '获取登录验证码'}</button>
      {session?.sharing && <button className="plain" disabled={busy} onClick={() => setConfirmDisconnect(true)}>断开连接</button>}
    </div>}
    {confirmDisconnect && <div className="warning"><p>断开后需要重新授权才能使用此账户分析。已有分析结果会保留。</p>
      <div className="actions"><button onClick={() => void action('disconnect')}>确认断开</button><button onClick={() => setConfirmDisconnect(false)}>取消</button></div></div>}
    <div className="model-picker-heading"><strong>分析模型</strong><button className="plain" disabled={busy || loadingModels || session?.status !== 'connected'}
      onClick={refresh}>{loadingModels ? '读取中…' : '刷新模型列表'}</button></div>
    {session?.status === 'connected' && <div className="catalog-status" role="status">
      {catalog ? <><span>{models.length} 个可用模型 · {updatedAt} 同步</span><span>目录版本 {catalog.version}</span></>
        : <span>{loadingModels ? '正在同步账户模型和推理强度…' : '等待读取账户模型'}</span>}
    </div>}
    {catalog && catalog.update !== 'checked' && <p className="muted">{catalog.update === 'fallback'
      ? '新目录暂不可用，已使用兼容版本读取账户列表。' : '暂时无法检查新版本，已用上次可用的版本读取账户列表。'}</p>}
    {modelError && <p className="reason" role="alert">{modelError}{catalog ? ' 暂时显示上次同步的列表。' : ''}</p>}
    <label>账户可用模型<select value={model} onFocus={checkOnFocus} disabled={session?.status !== 'connected' || !models.length || busy}
      onChange={event => { onModel(event.target.value); onEffort('provider_default'); }}>
      <option value="">{loadingModels ? '正在读取模型…' : models.length ? '请选择分析模型' : '登录后读取可用模型'}</option>
      {model && !selected && <option value={model} disabled>{model}（{catalog ? '当前账户未列出' : '尚未确认可用'}）</option>}
      {models.map(item => <option key={item.slug} value={item.slug}>{item.displayName} · {item.slug}</option>)}
    </select></label>
    {catalog && !models.length && <p className="reason">账户没有返回可用模型，请检查套餐或稍后刷新。</p>}
    {!!models.length && model && !selected && <p className="reason" role="alert">当前账户未列出所选模型。请重新选择并保存，系统不会自动换用其他模型。</p>}
    {selected && effort !== 'provider_default' && !selected.reasoning_levels.includes(effort) &&
      <p className="reason" role="alert">此模型未列出所选推理强度，请重新选择强度或使用模型默认值。</p>}
    <label className="reasoning-field">推理强度<select value={effort} disabled={!selected}
      onChange={event => onEffort(event.target.value as Effort)}>
      <option value="provider_default">模型默认</option>
      {effort !== 'provider_default' && !selected?.reasoning_levels.includes(effort) && <option value={effort}>{efforts[effort]}（尚未确认支持）</option>}
      {selected?.reasoning_levels.map(level => <option key={level} value={level}>{efforts[level]}</option>)}
    </select><span>更高强度通常需要更长时间。可选项来自账户返回的模型能力。</span></label>
    <details className="cookie-help"><summary>无法获取验证码？</summary>
      <p>请在 ChatGPT 的安全设置中启用设备码登录；工作区账户可能需要管理员开放权限，然后重新获取验证码。</p>
    </details>
    <p className="muted">登录或打开设置时自动同步，页面可见时每 15 分钟检查一次。更换模型后请点击“保存配置”。</p>
  </div>;
}
