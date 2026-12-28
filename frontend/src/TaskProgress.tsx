import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { readTaskProgress, type ProgressBatch, type ProgressEvent } from './api';

const labels = {
  ocr: '画面字幕', embedded: '内嵌字幕', asr: '语音识别', status: '进度',
  model: '分析草稿', summary: '阶段摘要', timing: '耗时',
};

// Keep a bounded preview in this task's view only. Interleaved videos must not
// interrupt one another's drafts. A status or summary starts a new draft.
function appendBatch(previous: ProgressEvent[], batch: ProgressBatch) {
  const rows = batch.reset ? [] : previous.slice();
  for (const item of batch.events) {
    if (!Object.hasOwn(labels, item.kind) || !item.text) continue;
    let draft = item;
    if (item.kind === 'model') {
      for (let i = rows.length - 1; i >= 0; i--) {
        const row = rows[i];
        if (row.video_id !== item.video_id) continue;
        if (row.kind === 'status' || row.kind === 'summary') break;
        if (row.kind !== 'model') continue;
        rows.splice(i, 1);
        draft = { ...row, text: (row.text + item.text).slice(-8192) };
        break;
      }
    }
    rows.push(draft);
  }
  return rows.slice(-180);
}

function useProgress(taskId: string, active: boolean, onStartedAt?: (time: number) => void) {
  const [rows, setRows] = useState<ProgressEvent[]>([]);
  const [disconnected, setDisconnected] = useState(false);
  const cursor = useRef(0);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    let failures = 0;
    let timer: number;
    async function poll() {
      try {
        // A stopped task gets one final, non-blocking read after the status changes.
        const batch = await readTaskProgress(taskId, cursor.current, active ? 10000 : 0, signal);
        if (signal.aborted) return;
        if (active && (batch.reset || cursor.current === 0) && batch.elapsed_ms != null) {
          onStartedAt?.(Date.now() - batch.elapsed_ms);
        }
        cursor.current = batch.cursor;
        if (batch.reset || batch.events.length) setRows(previous => appendBatch(previous, batch));
        failures = 0;
        setDisconnected(false);
        if (active) timer = window.setTimeout(poll, batch.events.length ? 90 : 350);
      } catch {
        if (signal.aborted) return;
        setDisconnected(true);
        failures++;
        if (active || failures === 1) timer = window.setTimeout(poll, Math.min(8000, 400 * 2 ** failures));
      }
    }
    timer = window.setTimeout(poll, 0);
    return () => {
      // IPC calls already in flight cannot be cancelled, so ignore their results too.
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [taskId, active, onStartedAt]);
  return { rows, disconnected };
}

function timestamp(ms: number) {
  const seconds = Math.max(0, Math.floor(ms / 1000));
  return Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0');
}

function workName(title: string, index: number) {
  return title.split('#')[0].trim() || title || '作品 ' + (index + 1);
}

export default function TaskProgress({ taskId, active, history = false, onStartedAt }: {
  taskId: string; active: boolean; history?: boolean; onStartedAt?: (time: number) => void;
}) {
  const { rows, disconnected } = useProgress(taskId, active, onStartedAt);
  const [expanded, setExpanded] = useState(!history);
  const [filter, setFilter] = useState('');
  const [follow, setFollow] = useState(true);
  const list = useRef<HTMLDivElement>(null);
  const works = new Map<string, string>();
  for (const row of rows) {
    if (row.video_id && !works.has(row.video_id)) works.set(row.video_id, workName(row.title, works.size));
  }
  const selected = works.size > 1 && works.has(filter) ? filter : '';
  const visible = selected ? rows.filter(row => row.video_id === selected) : rows;
  useLayoutEffect(() => {
    if (expanded && follow && list.current) list.current.scrollTop = list.current.scrollHeight;
  }, [rows, expanded, follow, selected]);

  if (!active && !rows.length) return null;
  return <section className="task-progress" aria-label="分析动态">
    <div className="progress-header">
      <h3>{active ? '实时分析' : '本次分析动态'}</h3>
      {expanded && works.size > 1 && <select aria-label="筛选分析作品" value={selected}
        onChange={event => { setFilter(event.target.value); setFollow(true); }}>
        <option value="">全部作品</option>
        {[...works].map(([id, title], i) => <option value={id} key={id}>{i + 1} · {title}</option>)}
      </select>}
      {expanded && !follow && <button className="text-button" onClick={() => setFollow(true)}>回到最新</button>}
      <button className="text-button" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
        {expanded ? '收起' : '展开'}
      </button>
    </div>
    {disconnected && <p role="status">{active ? '动态连接中断，正在重连。' : '未能获取最后的动态。'}</p>}
    {expanded && <>
      {!!visible.length && <div className="progress-feed" ref={list} tabIndex={0} role="region" aria-label="近期动态"
        onScroll={event => {
          const el = event.currentTarget;
          setFollow(el.scrollHeight - el.scrollTop - el.clientHeight < 24);
        }}>
        {visible.map(row => <div key={row.id} className={'progress-event ' + row.kind}>
          <time title={row.start_ms == null ? '任务用时' : '原片时间'}>
            {row.start_ms == null ? '+' + timestamp(row.elapsed_ms) : timestamp(row.start_ms)}
          </time>
          <b>{labels[row.kind]}</b>
          <div>{!selected && works.size > 1 && row.video_id && <small>{works.get(row.video_id)}</small>}
            <span>{row.text}</span></div>
        </div>)}
      </div>}
      {(!disconnected || !!rows.length) && <p>{rows.length
        ? '仅显示近期动态，字幕与草稿可能调整。请以最终报告为准。'
        : '开始提取文字后，这里会逐条显示字幕和分析进度。'}</p>}
    </>}
  </section>;
}
