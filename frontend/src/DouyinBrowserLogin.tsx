import { useEffect, useState } from 'react';
import { apiRequest } from './api';

type Session = { configured: boolean; login_marker_present?: boolean; phase: string; message: string };

export default function BrowserLogin({ ready, yuanbao=false }: { ready: boolean; yuanbao?: boolean }) {
  const path = yuanbao ? '/api/wxchannels/yuanbao-login' : '/api/douyin/browser-login';
  const [session, setSession] = useState<Session | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const active = session && ['opening', 'waiting', 'checking'].includes(session.phase);
  const refresh = () => apiRequest<Session>(path).then(setSession).catch(err => setError(String(err)));
  useEffect(() => {
    if (!ready) return;
    void refresh();
    if (yuanbao) return;
    const update = () => { void refresh(); };
    window.addEventListener('douyin-session-updated', update);
    return () => window.removeEventListener('douyin-session-updated', update);
  }, [ready]);
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => { void refresh(); }, 1500);
    return () => clearInterval(timer);
  }, [active]);
  useEffect(() => { if (!yuanbao && session?.phase === 'saved') window.dispatchEvent(new Event('douyin-session-updated')); }, [session?.phase]);
  const action = async (name: string) => {
    setBusy(true); setError('');
    try { setSession(await apiRequest<Session>(`${path}/${name}`, 'POST')); }
    catch (err) { setError(String(err)); }
    finally { setBusy(false); }
  };
  return <div className="browser-login">
    <div className="browser-login-heading"><strong>{yuanbao?'准备元宝登录':'先准备抖音登录'}</strong>
      <span>{session?.configured && (yuanbao || session.login_marker_present) ? '本机状态已保存' : '尚未准备'}</span></div>
    <p className="muted">{session?.message || '在独立 Edge 窗口完成登录，回到此处保存。后续采集使用本机登录状态。'}</p>
    <div className="actions">
      {active ? <><button disabled={busy || session?.phase !== 'waiting'} onClick={() => void action('finish')}>完成登录并保存</button>
        <button className="plain" disabled={busy} onClick={() => void action('cancel')}>取消登录</button></> :
        <button disabled={!ready || busy} onClick={() => void action('start')}>打开{yuanbao?'元宝':' Edge '}登录 / 更新状态</button>}
    </div>
    {error && <p className="reason" role="alert">{error}</p>}
  </div>;
}
