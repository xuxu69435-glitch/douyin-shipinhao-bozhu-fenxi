// test_fixture: built UI with synthetic IPC responses; no account or model calls.
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { readFile, mkdir, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { dirname, extname, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const require = createRequire(resolve(root, 'browser-helper/package.json'));
const { chromium } = require('playwright-core');
const dist = resolve(root, process.env.ANALYST_MODEL_UI_DIST || 'frontend/dist');
const version = JSON.parse(await readFile(resolve(root, 'frontend/package.json'), 'utf8')).version;
const output = resolve(root, '.media/model-settings-ui-' + version + '-' + Date.now());
await mkdir(output, { recursive: true });
const server = createServer(async (request, response) => {
  const path = resolve(dist, '.' + new URL(request.url, 'http://localhost').pathname);
  if (path !== dist && !path.startsWith(dist + sep)) { response.writeHead(403).end(); return; }
  try {
    const file = path === dist ? resolve(dist, 'index.html') : path;
    const types = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css' };
    response.setHeader('Content-Type', types[extname(file)] || 'application/octet-stream');
    response.end(await readFile(file));
  } catch { response.writeHead(404).end(); }
});
await new Promise(done => server.listen(0, '127.0.0.1', done));
let browser;
try {
  browser = await chromium.launch({ channel: 'msedge', headless: true });
  const page = await browser.newPage({ viewport: { width: 1280, height: 850 } });
  page.setDefaultTimeout(7000);
  await page.clock.install();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(() => {
    const linux = new URL(location.href).searchParams.get('platform') === 'linux';
    const fixture = window.modelSettingsFixture = {
      state: { status: 'disconnected', sharing: false }, calls: [], polls: 0, modelAttempts: 0,
      models: [{ slug: 'fixture-codex', displayName: 'Fixture Codex', reasoning_levels: ['low', 'high'] }],
      settings: { model_provider: 'chatgpt', CHATGPT_MODEL: 'fixture-legacy', CODEX_MODEL: '', CODEX_REASONING_EFFORT: 'provider_default',
        OPENAI_BASE_URL: 'https://example.invalid/v1', OPENAI_MODEL: 'fixture-api', api_key_configured: true,
        LOCAL_BASE_URL: 'http://127.0.0.1:11434/v1', LOCAL_MODEL: '', LOCAL_VISION: false,
        asr_mode: linux ? 'local' : 'follow', ASR_BASE_URL: '', ASR_MODEL: '', asr_api_key_configured: false,
        performance_mode: 'auto', auto_low_memory: linux,
        api_key_encrypted: true, enable_live: false, collector_provider: 'browser', browser_background: true,
        cookie_file: '', whisper_model: 'small', data_dir: 'test_fixture' },
    };
    window.__TAURI_INTERNALS__ = { invoke: async (command, args) => {
      if (command !== 'backend_request') throw new Error('Unexpected synthetic command');
      const { path, method, body } = args;
      fixture.calls.push({ path, method, body });
      if (path === '/api/health') return { status: 'ok' };
      if (path === '/api/tasks') return [];
      if (path === '/api/settings' && method === 'POST') {
        fixture.settings = { ...fixture.settings, ...body };
        if (body.ASR_API_KEY !== null) fixture.settings.asr_api_key_configured = !!body.ASR_API_KEY;
        delete fixture.settings.ASR_API_KEY;
        delete fixture.settings.OPENAI_API_KEY;
        return fixture.settings;
      }
      if (path === '/api/settings') return fixture.settings;
      if (path === '/api/diagnostics') return { platform: linux ? 'linux' : 'windows', ffmpeg: true, ffprobe: true, packages: {} };
      if (path === '/api/douyin/browser-login') return { status: 'idle', active: false };
      if (path === '/api/douyin/session') return { configured: false };
      if (path === '/api/chatgpt/status') return { status: 'connected', sharing: true };
      if (path === '/api/chatgpt/models') return [{ slug: 'fixture-legacy', displayName: 'Existing model' }];
      if (path === '/api/codex/status') return fixture.state;
      if (path === '/api/codex/sign-in') {
        fixture.state = { status: 'pending', sharing: false, device: { authorization_id: 'fixture-attempt', user_code: 'TEST-1234',
          verification_uri: 'https://auth.openai.com/codex/device', expires_at: Date.now() / 1000 + 300, interval: 5 } };
        return fixture.state;
      }
      if (path === '/api/codex/poll') {
        fixture.polls++;
        if (fixture.polls >= 2) fixture.state = { status: 'connected', sharing: true, identity: { email: 'fixture@example.invalid' } };
        return fixture.state;
      }
      if (path === '/api/codex/cancel' || path === '/api/codex/disconnect') {
        fixture.state = { status: 'disconnected', sharing: false };
        return fixture.state;
      }
      if (path === '/api/codex/catalog') {
        if (++fixture.modelAttempts === 1 || fixture.offline) throw new Error('test_fixture: transient discovery error');
        if (fixture.hold) return new Promise(done => { fixture.release = done; });
        return { models: fixture.models, version: '0.200.0', update: fixture.update ?? 'checked' };
      }
      if (path === '/api/settings/models') {
        if (body?.model_provider === 'local') return [{slug:'test_fixture-local',displayName:'Local'}];
        if (fixture.hold) return new Promise(done => { fixture.apiRelease = done; });
        if (fixture.apiFail) throw new Error('HTTP 404');
        return fixture.apiModels ?? [
          { slug:'fixture-api',displayName:'Saved model' },
          { slug:'fixture-discovered-api',displayName:'Fixture API' }
        ];
      }
      if (path === '/api/settings/test') return { message: 'test_fixture: validation passed' };
      if (path === '/api/settings/asr-test') {
        if (fixture.asrFail) throw new Error('HTTP 400: test_fixture 转写接口不可用');
        return { message: 'test_fixture 转写接口测试成功' };
      }
      throw new Error('Unexpected synthetic route: ' + path);
    } };
  });
  await page.goto(`http://127.0.0.1:${server.address().port}/`);
  await page.getByRole('button', { name: '模型与数据设置', exact: true }).click();
  await page.getByRole('button', { name: /ChatGPT 应用授权/ }).waitFor();
  assert.equal(await page.getByRole('button', { name: /ChatGPT 应用授权/ }).getAttribute('aria-pressed'), 'true');
  assert.equal(await page.getByLabel('套餐模型').inputValue(), 'fixture-legacy');
  const asr = page.getByLabel('语音识别方式');
  const probe = page.getByRole('button', {name:'保存并测试语音识别'});
  const destination = page.locator('.asr-destination');
  const lastSaved = () => page.evaluate(() => window.modelSettingsFixture.calls.filter(c=>c.path==='/api/settings'&&c.method==='POST').at(-1).body);
  assert.equal(await asr.inputValue(),'follow');
  assert.equal(await probe.count(),0);
  await page.getByText(/当前套餐授权不提供音频转写接口/).waitFor();
  await page.getByRole('button', { name: /ChatGPT \/ Codex 设备码登录/ }).click();
  await page.getByRole('button', { name: '获取登录验证码' }).click();
  await page.getByText('TEST-1234', { exact: true }).waitFor();
  await page.screenshot({ path: resolve(output, 'device-login.png'), fullPage: true });
  await page.getByRole('button', { name: '取消登录', exact: true }).click();
  await page.getByRole('button', { name: '获取登录验证码' }).waitFor();
  assert.equal(await page.getByText('TEST-1234', { exact: true }).count(), 0);
  await page.getByRole('button', { name: '获取登录验证码' }).click();
  await page.waitForFunction(() => window.modelSettingsFixture.state.status === 'pending');
  await page.clock.fastForward(5500);
  await page.waitForFunction(() => window.modelSettingsFixture.polls === 1);
  await page.clock.fastForward(5500);
  await page.getByText('fixture@example.invalid', { exact: true }).waitFor({ timeout: 20000 });
  await page.getByText('Error: test_fixture: transient discovery error', { exact: true }).waitFor();
  await page.getByRole('button', { name: '刷新模型列表' }).click();
  await page.getByLabel('账户可用模型').selectOption('fixture-codex');
  await page.getByLabel('推理强度').selectOption('high');
  assert.equal(await page.getByLabel('推理强度').locator('option').count(), 3);
  await page.getByRole('button', { name: '保存配置', exact: true }).click();
  await page.getByText('已保存。新建或恢复的任务将使用新配置，无需重启。', { exact: true }).waitFor();
  const saved = await page.evaluate(() => window.modelSettingsFixture.settings);
  assert.equal(saved.model_provider, 'codex');
  assert.equal(saved.CODEX_MODEL, 'fixture-codex');
  assert.equal(saved.CODEX_REASONING_EFFORT, 'high');
  assert.equal(saved.asr_mode, 'follow');
  assert.equal(await probe.count(),0);
  assert.equal(saved.CHATGPT_MODEL, 'fixture-legacy');
  assert.deepEqual(await page.evaluate(() => window.modelSettingsFixture.calls.filter(c=>c.path==='/api/codex/catalog').map(c=>c.method)), ['GET','POST']);
  await page.getByText('目录版本 0.200.0').waitFor();
  await page.screenshot({ path: resolve(output, 'connected-model.png'), fullPage: true });
  await page.evaluate(() => {
    window.modelSettingsFixture.models = [
      { slug:'fixture-new',displayName:'New model',reasoning_levels:['high'] },
      { slug:'fixture-codex',displayName:'Fixture Codex',reasoning_levels:['low'] }
    ];
  });
  await page.clock.fastForward(16*60*1000);
  await page.getByText(/此模型未列出所选推理强度/).waitFor();
  assert.equal(await page.getByLabel('账户可用模型').inputValue(), 'fixture-codex');
  assert.equal(await page.getByLabel('推理强度').inputValue(), 'high');
  await page.evaluate(() => { window.modelSettingsFixture.offline = true; window.dispatchEvent(new Event('online')); });
  await page.getByText(/暂时显示上次同步的列表/).waitFor();
  assert.equal(await page.getByLabel('账户可用模型').inputValue(), 'fixture-codex');
  await page.evaluate(() => {
    const f=window.modelSettingsFixture; f.offline=false; f.models=f.models.slice(0,1); f.update='fallback';
    window.dispatchEvent(new Event('online'));
  });
  await page.getByText(/当前账户未列出所选模型/).waitFor();
  await page.getByText(/已使用兼容版本/).waitFor();
  assert.equal(await page.getByLabel('账户可用模型').inputValue(), 'fixture-codex');
  assert.equal(await page.evaluate(()=>window.modelSettingsFixture.calls.filter(c=>c.path==='/api/settings'&&c.method==='POST').length),1);
  await page.evaluate(() => {window.modelSettingsFixture.hold=true;});
  await page.getByRole('button', {name:'刷新模型列表'}).click();
  await page.waitForFunction(()=>!!window.modelSettingsFixture.release);
  await page.getByRole('button', {name:'重新登录 / 更换账户'}).click();
  await page.getByText('TEST-1234', { exact: true }).waitFor();
  await page.evaluate(() => {
    const f=window.modelSettingsFixture;
    f.hold=false; f.update='checked';
    f.models=[{slug:'fixture-next-account',displayName:'Next',reasoning_levels:['medium']}];
  });
  await page.clock.fastForward(5500);
  await page.getByLabel('账户可用模型').selectOption('fixture-next-account');
  await page.evaluate(()=>window.modelSettingsFixture.release({models:[{slug:'old-account',displayName:'Old',reasoning_levels:[]}],version:'0.200.0',update:'checked'}));
  await page.clock.fastForward(100);
  assert.equal(await page.getByLabel('账户可用模型').inputValue(), 'fixture-next-account');
  assert.equal(await page.locator('option[value="old-account"]').count(),0);
  await page.getByRole('button', { name: '断开连接', exact: true }).click();
  await page.getByRole('button', { name: '确认断开', exact: true }).click();
  await page.getByRole('button', { name: '获取登录验证码' }).click();
  await page.getByText('TEST-1234', { exact: true }).waitFor();
  await page.getByRole('button', { name: /兼容 API 服务/ }).click();
  await page.waitForFunction(() => window.modelSettingsFixture.state.status === 'disconnected');
  const picker = page.getByRole('combobox', {name:'服务商模型'});
  const apiCount = () => page.evaluate(()=>window.modelSettingsFixture.calls.filter(c=>c.path==='/api/settings/models').length);
  const base = page.getByLabel(/API 基础地址/);
  const keyBox = page.locator('input[type=password]');
  await page.getByText(/服务商返回 2 个模型/).waitFor();
  assert.equal(await apiCount(),1);
  assert.equal(await picker.inputValue(),'fixture-api');
  assert.match(await destination.innerText(), /example.invalid.*fixture-api/);
  await page.getByRole('searchbox',{name:'搜索模型'}).fill('disco');
  assert.equal(await picker.locator('option:not([disabled])').count(),1);
  await picker.selectOption('fixture-discovered-api');
  await page.getByText('fixture-discovered-api',{exact:true}).waitFor();
  await picker.scrollIntoViewIfNeeded();
  await page.screenshot({ path: resolve(output, 'api-models.png') });
  const id = await page.evaluate(() => {
    const id = crypto.randomUUID();
    window.modelSettingsFixture.apiModels=[{slug:id,displayName:'Just published'}];
    return id;
  });
  await page.clock.fastForward(16*60*1000);
  await page.getByText(/服务商未列出当前模型/).waitFor();
  await picker.selectOption(id);
  assert.equal(await picker.inputValue(),id);
  await page.evaluate(()=>{window.modelSettingsFixture.hold=true;});
  await page.getByRole('button',{name:'刷新模型列表'}).click();
  await page.waitForFunction(()=>!!window.modelSettingsFixture.apiRelease);
  const beforeChange = await apiCount();
  await base.fill('https://next.example.invalid/v1');
  await page.getByText(/地址已更改/).waitFor();
  await page.clock.fastForward(1600);
  assert.equal(await apiCount(), beforeChange);
  await page.evaluate(()=>{
    const f=window.modelSettingsFixture;
    f.hold=false; f.apiModels=[{slug:'new-provider',displayName:'New provider'}];
  });
  await keyBox.fill('test_fixture_unsaved');
  await page.clock.fastForward(1300);
  await picker.selectOption('new-provider');
  await page.evaluate(()=>window.modelSettingsFixture.apiRelease([{slug:'late-response',displayName:'Old'}]));
  await page.clock.fastForward(100);
  assert.equal(await picker.inputValue(),'new-provider');
  assert.equal(await page.locator('option[value="late-response"]').count(),0);
  assert.equal(await page.evaluate(()=>window.modelSettingsFixture.calls.filter(c=>c.path==='/api/settings'&&c.method==='POST').length),1);
  await page.evaluate(()=>{window.modelSettingsFixture.apiFail=true;});
  await keyBox.fill('test_fixture_replacement');
  await page.clock.fastForward(1300);
  await page.getByText(/HTTP 404/).waitFor();
  await page.getByPlaceholder('手动填写模型 ID').fill('custom-id');
  await page.evaluate(()=>{window.modelSettingsFixture.apiFail=false;window.dispatchEvent(new Event('online'));});
  await page.getByText(/服务商未列出当前模型/).waitFor();
  await page.getByRole('button',{name:'手动填写 ID'}).click();
  assert.equal(await page.getByPlaceholder('手动填写模型 ID').inputValue(),'custom-id');
  await page.getByRole('button',{name:'从列表选择'}).click();
  await picker.selectOption('new-provider');
  await page.getByRole('button',{name:'保存配置',exact:true}).click();
  await page.waitForFunction(()=>window.modelSettingsFixture.settings.OPENAI_MODEL==='new-provider');
  await page.getByText(/服务商返回 1 个模型/).waitFor();
  assert.match(await destination.innerText(), /next.example.invalid.*new-provider/);
  await page.getByText('高级设置 · 单独指定转写模型').click();
  await page.getByPlaceholder('留空时跟随分析模型').fill('fixture-transcriber');
  assert.match(await destination.innerText(), /next.example.invalid.*fixture-transcriber/);
  await probe.click();
  await page.getByText('test_fixture 转写接口测试成功').waitFor();
  const override = await lastSaved();
  assert.equal(override.ASR_MODEL, 'fixture-transcriber');
  assert.equal(override.OPENAI_MODEL, 'new-provider');
  assert.equal(override.ASR_API_KEY, null);
  assert.equal(override.asr_mode, 'follow');
  assert.equal('asr_api_key_configured' in override, false);
  assert.deepEqual(await page.evaluate(()=>window.modelSettingsFixture.calls.filter(c=>c.path==='/api/settings/asr-test')),
    [{path:'/api/settings/asr-test',method:'POST',body:null}]);
  await page.getByRole('checkbox',{name:'清除已保存的密钥'}).check();
  assert.equal(await picker.count(),0);
  await page.getByRole('button', {name:/本地模型/}).click();
  assert.equal(await keyBox.count(),0);
  const localAddress = page.getByLabel(/本地服务地址/);
  assert.equal(await localAddress.inputValue(),'http://127.0.0.1:11434/v1');
  await localAddress.fill('http://127.0.0.1:1234/v1');
  await page.clock.fastForward(1300);
  await page.getByRole('combobox', {name:'本机服务模型'}).selectOption('test_fixture-local');
  const localRead = await page.evaluate(() => window.modelSettingsFixture.calls.filter(c=>c.path==='/api/settings/models').at(-1).body);
  assert.deepEqual(localRead, {model_provider:'local', LOCAL_BASE_URL:'http://127.0.0.1:1234/v1'});
  await page.getByLabel(/发送给本地模型的材料/).selectOption('vision');
  assert.match(await destination.innerText(), /127\.0\.0\.1:1234.*test_fixture-local/);
  await asr.selectOption('custom');
  const asrBase = page.getByLabel(/ASR_BASE_URL/);
  const asrKey = page.getByLabel(/ASR_API_KEY/);
  await asrBase.fill('https://speech.example.invalid/v1');
  await asrKey.fill('test_fixture_speech');
  await page.getByLabel(/ASR_MODEL/).fill('fixture-independent');
  await probe.click();
  await page.waitForFunction(()=>window.modelSettingsFixture.settings.asr_api_key_configured);
  const independent = await lastSaved();
  assert.equal(independent.ASR_BASE_URL, 'https://speech.example.invalid/v1');
  assert.equal(independent.ASR_MODEL, 'fixture-independent');
  assert.equal(independent.ASR_API_KEY, 'test_fixture_speech');
  assert.equal(independent.OPENAI_API_KEY, null);
  assert.equal(await asrKey.inputValue(), '');
  await page.screenshot({path:resolve(output, 'asr-service.png'), fullPage:true});
  await asrKey.fill('test_fixture_unsaved');
  await asrBase.fill('http://localhost:8181/v1');
  assert.equal(await asrKey.inputValue(), '');
  await page.getByText(/转写地址已更改/).waitFor();
  assert.equal(await probe.isDisabled(), true);
  assert.equal(await page.getByRole('button',{name:'保存配置',exact:true}).isDisabled(),true);
  await page.getByRole('checkbox',{name:'清除已保存的转写密钥'}).check();
  await page.evaluate(()=>{window.modelSettingsFixture.asrFail=true;});
  await probe.click();
  await page.getByText(/test_fixture 转写接口不可用/).waitFor();
  assert.equal((await lastSaved()).ASR_API_KEY,'');
  await page.evaluate(()=>{window.modelSettingsFixture.asrFail=false;});
  await asrBase.fill('https://unsaved.example.invalid/v1');
  await asrKey.fill('test_fixture_discarded');
  await asr.selectOption('follow');
  assert.match(await destination.innerText(), /127\.0\.0\.1:1234.*test_fixture-local/);
  await probe.click();
  await page.getByText('test_fixture 转写接口测试成功').waitFor();
  const linked = await lastSaved();
  assert.equal(linked.ASR_MODEL,'');
  assert.equal(linked.ASR_API_KEY,null);
  assert.equal(linked.ASR_BASE_URL,'http://localhost:8181/v1');
  assert.equal(await keyBox.count(),0);
  await asr.selectOption('local');
  assert.equal(await probe.count(),0);
  const mode = page.getByLabel(/分析资源模式/);
  const speech = page.getByLabel(/本地语音识别模型/);
  await speech.fill('base');
  await mode.selectOption('low_memory');
  assert.equal(await speech.inputValue(),'tiny');
  assert.equal(await speech.isDisabled(),true);
  await page.getByRole('button',{name:'保存并测试所选模型'}).click();
  await page.getByText(/test_fixture: validation passed/).waitFor();
  const localSave = await page.evaluate(() => window.modelSettingsFixture.calls.filter(c=>c.path==='/api/settings'&&c.method==='POST').at(-1).body);
  assert.equal(localSave.model_provider,'local');
  assert.equal(localSave.OPENAI_API_KEY,null);
  assert.equal(localSave.OPENAI_MODEL,'new-provider');
  assert.equal(localSave.LOCAL_MODEL,'test_fixture-local');
  assert.equal(localSave.LOCAL_VISION,true);
  assert.equal(localSave.performance_mode,'low_memory');
  assert.equal(localSave.asr_mode,'local');
  assert.equal(localSave.whisper_model,'base');
  assert.equal('auto_low_memory' in localSave,false);
  await page.screenshot({path:resolve(output,'local-model.png'), fullPage:true});
  await mode.selectOption('standard');
  assert.equal(await speech.inputValue(),'base');
  assert.equal(await speech.isDisabled(),false);
  await page.setViewportSize({ width: 920, height: 640 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
  await page.goto(`http://127.0.0.1:${server.address().port}/?platform=linux`);
  await page.getByRole('button', { name: '模型与数据设置', exact: true }).click();
  await page.getByText(/Linux 支持本地模型/).waitFor();
  assert.equal(await asr.inputValue(),'local');
  assert.equal(await page.getByRole('group',{name:'模型接入方式'}).getByRole('button').count(),2);
  assert.equal(await page.getByRole('button',{name:'保存配置',exact:true}).isDisabled(),true);
  assert.equal(await page.locator('.settings-page').getByText(/Edge|元宝|ChatGPT/).count(),0);
  assert.equal(await speech.inputValue(),'tiny');
  await page.getByRole('button', { name: /兼容 API 服务/ }).click();
  await page.getByText(/明文写入配置文件/).waitFor();
  assert.equal(await page.getByRole('button',{name:'保存配置',exact:true}).isEnabled(),true);
  await page.screenshot({path:resolve(output,'linux-fixture.png'),fullPage:true});
  assert.deepEqual(errors, []);
  const result = { version, provenance: 'test_fixture', viewport: '1280x850 and 920x640',
    local_discovery_no_credentials:true, local_vision_saved:true, low_memory_preserves_speech_model:true,
    linux_settings_simulated:true, asr_follows_api_or_local:true, asr_model_override:true,
    asr_custom_key_isolation:true, asr_probe_error_visible:true, asr_legacy_local_preserved:true,
    api_auto_list:true, api_random_new_model:true, api_filter_select_save:true, api_stale_response_ignored:true,
    api_new_address_requires_key:true, api_manual_id_fallback:true, api_clear_key_resets_list:true,
    periodic_refresh:true, reconnect_refresh:true, stale_account_response_ignored:true,
    unavailable_effort_warning:true, missing_model_warning:true, no_automatic_selection:true,
    legacy_settings_preserved: true, device_code_cancel_and_unmount: true, sequential_authorization_polling: true,
    catalog_failure_then_refresh: true, model_and_reasoning_saved: true, api_model_discovery: true,
    uncaught_browser_errors: errors.length, real_account_tested: false };
  await writeFile(resolve(output, 'result.json'), JSON.stringify(result, null, 2) + '\n');
  console.log(output);
  console.log(JSON.stringify(result, null, 2));
} finally {
  if (browser) await browser.close();
  await new Promise(done => server.close(done));
}
