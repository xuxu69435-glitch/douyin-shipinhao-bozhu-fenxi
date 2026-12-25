// Private stdio helper: scripts/probe_yuanbao.py consumes and encrypts session data.
import { createInterface } from 'node:readline';
import { chromium } from 'playwright-core';
const input = createInterface({ input: process.stdin });
const lines = input[Symbol.asyncIterator]();
const emit = value => process.stdout.write(JSON.stringify(value)+'\n');
let browser;
let stage='opening';
try {
  const { state, url, login, op } = JSON.parse((await lines.next()).value);
  if (op !== 'login' && !/^https:\/\/weixin\.qq\.com\/sph\/[A-Za-z0-9_-]+\/?$/.test(url)) throw new Error('invalid_share_url');
  if (!state && !login) throw new Error('login_required');
  browser = await chromium.launch({ channel:'msedge', headless:!login });
  const context = await browser.newContext(state ? {storageState:state} : {});
  const page = await context.newPage();
  await page.goto('https://yuanbao.tencent.com/',{waitUntil:'domcontentloaded',timeout:45000});
  if (login) {
  emit({event:'login_window_ready'});
  const deadline=Date.now()+300000;
  while (true) {
    let timer;
    const command = await Promise.race([
      lines.next(), new Promise((_,reject)=>{timer=setTimeout(()=>reject(new Error('login_timeout')),Math.max(1,deadline-Date.now()));})
    ]).finally(()=>clearTimeout(timer));
    if (command.done || JSON.parse(command.value).action!=='finish') throw new Error('login_cancelled');
    emit({event:'login_checking'});
    const cookies=await context.cookies('https://yuanbao.tencent.com/');
    if (['hy_token','hy_user'].every(name=>cookies.some(c=>c.name===name && c.value))) break;
    emit({event:'login_not_ready'});
  }
  }
  stage='saving_session';
  const loginState=await context.storageState();
  loginState.cookies=await context.cookies('https://yuanbao.tencent.com/');
  loginState.origins=loginState.origins.filter(item=>item.origin==='https://yuanbao.tencent.com');
  if (op==='login') {
    emit({ok:true,state:loginState,login_marker_checked:true});
    input.close();
  } else {
  emit({event:'session',state:loginState});
  stage='yuanbao_parse';
  if (new URL(page.url()).origin!=='https://yuanbao.tencent.com') throw new Error('login_not_completed');
  const parse = await page.evaluate(async shareUrl => {
    const response = await fetch('/api/weixin/get_parse_result',{method:'POST',credentials:'include',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({type:'video_channel_url',url:shareUrl,scene:1}),
      signal:AbortSignal.timeout(45000)});
    return {status:response.status,text:await response.text()};
  },url);
  let parsed; try {parsed=JSON.parse(parse.text);} catch {throw new Error('invalid_parse_response');}
  const data=parsed.data || {};
  let preview=null;
  if (typeof data.playable_url==='string') {
    stage='preview_url';
    const playable=new URL(data.playable_url);
    if (playable.protocol!=='https:' || playable.hostname!=='channels.weixin.qq.com') throw new Error('unexpected_preview_host');
    const token=playable.searchParams.get('token'), eid=playable.searchParams.get('eid');
    if (token && eid) {
      stage='preview_request';
      const response=await context.request.post('https://channels.weixin.qq.com/finder-preview/api/feed/get_feed_info',{
        headers:{'Origin':'https://channels.weixin.qq.com','Referer':playable.href},
        data:{baseReq:{generalToken:token},exportId:eid},timeout:45000});
      preview={status:response.status(),text:await response.text()};
    }
  }
  const storage=await context.storageState();
  storage.cookies=await context.cookies('https://yuanbao.tencent.com/');
  storage.origins=storage.origins.filter(item=>item.origin==='https://yuanbao.tencent.com');
  emit({ok:true,state:storage,parse,preview});
  }
} catch(error) {emit({ok:false,error:['login_required','invalid_share_url','login_timeout','login_cancelled','login_not_completed','invalid_parse_response','unexpected_preview_host'].includes(error.message)?error.message:'browser_request_failed',stage,error_name:error.name,diagnostic:String(error.message)});}
finally {if(browser)await browser.close();input.close();}
