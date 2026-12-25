import assert from 'node:assert/strict';
import test from 'node:test';
import { targetUrl, importedCookies, material, loginPresent, cookieHeader, unavailableDetail } from './main.mjs';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

test('status entry point loads packaged modules without opening a browser', () => {
  const answer = spawnSync(process.execPath, [fileURLToPath(new URL('./main.mjs', import.meta.url))],
    { input: '{"op":"status"}', encoding: 'utf8' });
  assert.equal(answer.status, 0);
  const status = JSON.parse(answer.stdout);
  assert.equal(status.ok, true);
  assert.equal(status.result.playwright, '1.65.0');
  assert.equal(typeof status.result.edge_available, 'boolean');
});

test('canonical targets keep authentication off other sites', () => {
  assert.equal(targetUrl('https://www.douyin.com/video/7100000000000000004?tracking=fixture').href,
    'https://www.douyin.com/video/7100000000000000004');
  assert.equal(targetUrl('https://www.douyin.com/note/7100000000000000004').href,
    'https://www.douyin.com/video/7100000000000000004');
  for (const value of ['http://www.douyin.com/video/7100000000000000004',
    'https://www.douyin.com.evil.invalid/video/7100000000000000004', 'https://user:pass@www.douyin.com/user/MS4wfixture']) {
    assert.throws(() => targetUrl(value));
  }
});

test('a platform-filtered work is not classified as expired login', () => {
  assert.equal(unavailableDetail({aweme_detail:null,filter_detail:{aweme_id:'7100000000000000004',filter_reason:'status_self_see'}},'7100000000000000004'),true);
  assert.equal(unavailableDetail({aweme_detail:null,filter_detail:{aweme_id:'7100000000000000003'}},'7100000000000000004'),false);
  assert.equal(unavailableDetail({aweme_detail:{aweme_id:'7100000000000000004'},filter_detail:{aweme_id:'7100000000000000004'}},'7100000000000000004'),false);
});

test('only manually supplied cookies are mapped to the target host', () => {
  const items = importedCookies('sessionid=fixture==; nameless-fixture; prefs={"v":1}');
  assert.equal(items[0].value, 'fixture==');
  assert.equal(items[1].name, '');
  assert.equal(items[1].value, 'nameless-fixture');
  assert.ok(items.every(item => item.url === 'https://www.douyin.com/' && item.secure));
});

test('only required public material crosses the private bridge', () => {
  const item = material({ aweme_id: '7100000000000000004', desc: 'fixture', author: {sec_uid:'MS4wfixture'},
    viewer_private_field:'must-not-forward', video: {play_addr:{url_list:['https://v1.douyinvod.com/fixture','file:///forbidden']}} });
  assert.equal(item.viewer_private_field, undefined);
  assert.equal(item.video.play_addr.url_list.length, 1);
  assert.equal(material({aweme_id:'not-a-video'}), null);
  const image = material({aweme_id:'7100000000000000004',aweme_type:68,author:{sec_uid:'MS4wfixture'},
    images:[{url_list:['https://p3-pc-sign.douyinpic.com/fixture.jpg','file:///private']} ]});
  assert.equal(image.aweme_type, 68);
  assert.equal(image.image_count, 1);
  assert.deepEqual(image.images[0].url_list, ['https://p3-pc-sign.douyinpic.com/fixture.jpg']);
});

test('login completion requires a webpage marker as well as a session credential', () => {
  assert.equal(loginPresent([{name:'sessionid',value:'fixture'}]), false);
  assert.equal(loginPresent([{name:'LOGIN_STATUS',value:'1'}]), false);
  assert.equal(loginPresent([{name:'sessionid',value:'fixture'}], true), true);
  assert.equal(loginPresent([{name:'sessionid_ss',value:'fixture'}, {name:'LOGIN_STATUS',value:'1'}]), true);
});

test('browser cookies retain nameless and opaque values for the existing vault', () => {
  assert.equal(cookieHeader([{name:'sessionid',value:'fixture=='},{name:'',value:'nameless'}]), 'sessionid=fixture==; nameless');
});
