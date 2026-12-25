import { useEffect, useState } from 'react';
import { apiRequest, type RuntimeSettingsView } from './api';

import BrowserLogin from './DouyinBrowserLogin';

export default function YuanbaoLogin({ready}: {ready:boolean}) {
  const [provider,setProvider] = useState('');
  const [error,setError] = useState('');
  useEffect(()=>{
    if (ready) void apiRequest<RuntimeSettingsView>('/api/settings')
      .then(s=>setProvider(s.wxchannels_provider ?? 'service')).catch(err=>setError(String(err)));
  },[ready]);
  if (error) return <p className="reason" role="alert">{error}</p>;
  if (!provider) return null;
  return provider==='yuanbao' ? <BrowserLogin ready={ready} yuanbao/> :
    <p className="muted">在“模型与数据设置”选择元宝链接采集并保存，即可首次登录后直接粘贴作品链接。</p>;
}
