import { useEffect, useRef, useState } from 'react';

type Reader<T> = (force: boolean) => Promise<T>;

// Keep only the current reader's snapshot. A change of account, API URL or key
// replaces the reader and fences off outstanding responses from the old one.
export function useModelCatalog<T>(read: Reader<T> | null, delay = 0) {
  const [snapshot, setSnapshot] = useState<{ reader: Reader<T>; data: T; time: string }>();
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const manual = useRef<() => void>();
  const focus = useRef<() => void>();

  useEffect(() => {
    setSnapshot(undefined); setError(''); setLoading(false);
    if (!read) return;
    let active = true, pending = false, lastAttempt = 0;
    let first: ReturnType<typeof setTimeout>;
    const refresh = async (force = false) => {
      if (!active || pending) return;
      clearTimeout(first);
      pending = true;
      setLoading(true); setError('');
      try {
        const data = await read(force);
        if (active) setSnapshot({ reader: read, data, time: new Date().toLocaleTimeString('zh-CN', { hour12: false }) });
      } catch (err) {
        if (active) setError(String(err));
      } finally {
        lastAttempt = Date.now();
        pending = false;
        if (active) setLoading(false);
      }
    };
    const whenVisible = () => {
      if (!document.hidden && lastAttempt && Date.now() - lastAttempt >= 60_000) void refresh();
    };
    const online = () => { if (!document.hidden && lastAttempt) void refresh(); };
    const timer = setInterval(() => {
      if (!document.hidden && Date.now() - lastAttempt >= 15 * 60_000) void refresh();
    }, 60_000);
    manual.current = () => void refresh(true);
    focus.current = whenVisible;
    window.addEventListener('focus', whenVisible);
    window.addEventListener('online', online);
    document.addEventListener('visibilitychange', whenVisible);
    if (delay) first = setTimeout(() => void refresh(), delay);
    else void refresh();
    return () => {
      active = false; manual.current = undefined; focus.current = undefined;
      clearTimeout(first); clearInterval(timer);
      window.removeEventListener('focus', whenVisible);
      window.removeEventListener('online', online);
      document.removeEventListener('visibilitychange', whenVisible);
    };
  }, [read, delay]);

  const current = snapshot?.reader === read ? snapshot : undefined;
  return {
    data: current?.data, updatedAt: current?.time, loading, error,
    refresh: () => manual.current?.(), checkOnFocus: () => focus.current?.(),
  };
}
