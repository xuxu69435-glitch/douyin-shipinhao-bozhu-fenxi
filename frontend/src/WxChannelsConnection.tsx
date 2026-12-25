import { useState } from 'react';
import { apiRequest } from './api';

export default function WxChannelsConnection({ ready }: { ready: boolean }) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const check = async () => {
    setBusy(true); setMessage('');
    try {
      const result = await apiRequest<{ connected: boolean; page_connected: boolean; provider?: string; message?: string }>('/api/wxchannels/status');
      setMessage(result.provider === 'yuanbao' ? (result.connected ? '元宝本机登录标记已保存。请检测具体作品链接，核实当前登录与媒体是否可用。' : '请先在视频号任务页完成元宝登录并保存。') : result.page_connected ? '采集服务和微信视频号页面均已连接，可先检测作品链接。'
        : result.connected ? '采集服务已连接；请在已登录的微信电脑版打开视频号页面，按采集服务说明完成页面连接。'
        : result.message || '本机采集服务未连接，请检查地址并启动服务。');
    } catch (error) { setMessage(String(error)); }
    finally { setBusy(false); }
  };
  return <div className="collection-check">
    <button className="plain" disabled={!ready || busy} onClick={() => void check()}>{busy ? '检查连接中…' : '检查视频号采集状态（不调用模型）'}</button>
    {message && <p className="muted" role="status">{message}</p>}
  </div>;
}
