import { useState } from 'react';
import { chooseDataDirectory, migrateDataDirectory } from './api';

export default function StorageSettings({ directory }: { directory: string }) {
  const [destination, setDestination] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const choose = async () => {
    setError('');
    try { setDestination(await chooseDataDirectory()); }
    catch (err) { setError(String(err)); }
  };
  const migrate = async () => {
    if (!destination) return;
    setBusy(true); setError(''); setMessage('正在复制并校验已有数据，请等待完成…');
    try {
      await migrateDataDirectory(destination);
      setMessage('迁移完成，正在重启软件…');
    } catch (err) { setError(String(err)); setMessage(''); setBusy(false); }
  };
  return <section className="runtime-checks storage-settings">
    <h2>数据保存位置</h2>
    <p>当前目录：<code>{directory}</code></p>
    <button className="plain" disabled={busy} onClick={() => void choose()}>选择保存文件夹</button>
    {destination && <>
      <p>新目录：<code>{destination}</code></p>
      <p className="muted">将复制任务、报告、媒体和登录配置，校验成功后重启。原目录保留备份；迁移前请先保存其他设置。</p>
      <button className="primary" disabled={busy} onClick={() => void migrate()}>{busy ? '正在迁移…' : '迁移数据并重启'}</button>
    </>}
    {error && <p className="warning" role="alert">{error}</p>}
    {message && <p className="muted" role="status">{message}</p>}
  </section>;
}
