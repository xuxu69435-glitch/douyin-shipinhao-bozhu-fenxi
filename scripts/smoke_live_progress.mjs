// test_fixture: isolated browser, no network, synthetic task events through the IPC boundary.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const { chromium } = createRequire(new URL('../browser-helper/package.json', import.meta.url))('playwright-core');
const { build } = createRequire(new URL('../frontend/package.json', import.meta.url))('esbuild');
const { outputFiles } = await build({
  absWorkingDir: fileURLToPath(new URL('../frontend/', import.meta.url)),
  entryPoints: ['src/main.tsx'], bundle: true, write: false, outfile: 'fixture.js',
  jsx: 'automatic', define: { 'import.meta.env': '{}', 'process.env.NODE_ENV': '"production"' },
});
const browser = await chromium.launch({ channel: process.env.TEST_BROWSER || 'msedge', headless: true });
try {
  const page = await browser.newPage({ viewport: { width: 960, height: 720 }, offline: true });
  page.setDefaultTimeout(6000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.setContent('<html lang="zh"><body><div id="root"></div></body></html>');
  await page.evaluate(() => {
    const task = { id: 'fixture', platform: 'douyin', source_kind: 'profile', creator_name: '合成任务',
      source_url: 'fixture://profile', phase: 'subtitle_parallel', status: 'running', max_videos: 10,
      active_works: ['a', 'b', 'c'].map(title => ({ title, phase: 'subtitle_parallel' })),
      success_count: 0, failure_count: 0, no_speech_count: 0, created_at: '2026-11-20T00:00:00Z' };
    const other = { ...task, id: 'other', creator_name: '另一个任务' };
    const event = (id, kind, text, video_id = 'a') => ({
      id, kind, text, video_id, title: '合成作品 ' + video_id, elapsed_ms: 1200 * id,
      start_ms: kind === 'ocr' ? 63000 : null, end_ms: kind === 'ocr' ? 64200 : null,
    });
    let failed = false;
    window.__fixture = { task, reset: false, finalRead: false };
    window.__TAURI_INTERNALS__ = { invoke: async (command, args) => {
      if (command !== 'backend_request' || args.method !== 'GET') throw Error('Unexpected IPC');
      if (args.path === '/api/health') return { status: 'ok' };
      if (args.path === '/api/tasks') return [task, other];
      if (args.path === '/api/tasks/fixture') return task;
      if (args.path === '/api/tasks/other') return other;
      const match = args.path.match(/^\/api\/tasks\/(fixture|other)\/progress\?after=(\d+)&wait_ms=(\d+)$/);
      if (!match) throw Error('Unexpected path');
      const [, id, after, wait] = match;
      if (id === 'other') return { cursor: 34, events: after === '0' ? [event(34, 'asr', '独立内容')] : [] };
      if (+wait === 0) {
        window.__fixture.finalRead = +after === 30;
        return { cursor: 31, events: [event(31, 'timing', '识别用时 12 秒')] };
      }
      if (+after === 0) return { cursor: 4, elapsed_ms: 138000, reset: true, events: [
        event(1, 'ocr', '<img src=x>'), event(2, 'asr', '第一句'),
        event(3, 'model', '开场'), event(4, 'model', '第二段', 'b'),
      ] };
      if (!failed) { failed = true; throw Error('test_fixture interruption'); }
      if (+after === 4) return { cursor: 9, events: [
        event(5, 'model', '画面'), event(6, 'summary', '阶段完成', 'b'),
        event(7, 'status', '正在重试'), event(8, 'model', '新的草稿'), event(9, 'unknown', '不可见'),
      ] };
      if (window.__fixture.reset && +after < 30) return {
        cursor: 30, reset: true, events: Array.from({ length: 20 }, (_, i) => event(11+i, 'embedded', '新字幕 ' + i)),
      };
      return { cursor: +after, events: [] };
    }};
  });
  await page.addStyleTag({ content: outputFiles.find(item => item.path.endsWith('.css')).text });
  await page.addScriptTag({ content: outputFiles.find(item => item.path.endsWith('.js')).text });
  const click = name => page.getByRole('button', { name }).click();
  await click(/合成任务/);
  const panel = page.locator('.task-progress');
  await panel.getByText(/正在重连/).waitFor();
  assert.match(await page.locator('.focus-status time').innerText(), /本次用时 2:/);
  await panel.getByText('开场画面').waitFor();
  assert.equal(await panel.locator('img').count(), 0);
  assert.match(await panel.innerText(), /1:03[\s\S]*<img src=x>/);
  assert.doesNotMatch(await panel.innerText(), /不可见/);
  assert.equal(await panel.locator('.model').count(), 3);
  await panel.getByLabel('筛选分析作品').selectOption('b');
  assert.match(await panel.innerText(), /第二段/);
  assert.doesNotMatch(await panel.innerText(), /新的草稿/);
  await click('收起');
  await click('展开');
  await page.evaluate(() => { window.__fixture.reset = true; });
  await panel.getByText('新字幕 19').waitFor();
  assert.doesNotMatch(await panel.innerText(), /第二段/);
  assert.ok(await panel.locator('.progress-feed').evaluate(el =>
    el.scrollHeight > el.clientHeight && el.scrollHeight - el.clientHeight - el.scrollTop < 2));
  await panel.locator('.progress-feed').evaluate(el => { el.scrollTop = 0; });
  await click('回到最新');
  assert.ok(await panel.locator('.progress-feed').evaluate(el =>
    el.scrollHeight - el.clientHeight - el.scrollTop < 2));
  await page.evaluate(() => { window.__fixture.task.status = 'failed'; });
  await panel.getByText('识别用时 12 秒').waitFor();
  assert.equal(await page.evaluate(() => window.__fixture.finalRead), true);
  await click('返回工作台');
  await click(/合成任务/);
  await panel.getByRole('button', { name: '展开' }).click();
  await panel.getByText('识别用时 12 秒').waitFor();
  await click(/另一个任务/);
  await panel.getByText('独立内容').waitFor();
  assert.doesNotMatch(await panel.innerText(), /新字幕|识别用时/);
  assert.deepEqual(errors, []);
  console.log('test_fixture: task progress UI passed');
} finally {
  await browser.close();
}
