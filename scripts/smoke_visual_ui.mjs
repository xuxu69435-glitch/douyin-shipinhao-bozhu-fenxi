// test_fixture: built UI, synthetic IPC, an original still and a synthetic H.264 clip.
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { readFile, mkdir, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { dirname, extname, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';
const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const require = createRequire(resolve(root, 'browser-helper/package.json'));
const { chromium } = require('playwright-core');
const dist = resolve(root, 'frontend/dist');
const version = JSON.parse(await readFile(resolve(root, 'frontend/package.json'), 'utf8')).version;
const output = resolve(root, '.media/visual-ui-' + version);
await mkdir(output, { recursive:true });
const moviePath = resolve(output, 'fixture.mp4');
const encoded = spawnSync('ffmpeg', ['-hide_banner','-loglevel','error','-y','-f','lavfi','-i',
  'color=c=0x5d5347:s=320x180:r=12:d=5','-vf',
  'drawbox=x=0:y=119:w=320:h=61:color=0x302925:t=fill,drawbox=x=34:y=24:w=89:h=105:color=0x825844:t=fill,drawbox=x=165:y=14:w=119:h=106:color=0xb18864:t=fill,drawbox=x=184:y=38:w=49:h=79:color=0x332b27:t=fill,drawbox=x=190:y=43:w=36:h=70:color=0xc18050:t=fill,drawbox=x=239:y=37:w=33:h=15:color=0xe6ba81:t=fill,drawbox=x=33:y=130:w=252:h=3:color=0x8f6c58:t=fill',
  '-c:v','libx264','-pix_fmt','yuv420p','-movflags','+faststart',moviePath], {windowsHide:true});
assert.equal(encoded.status, 0);
const movie = await readFile(moviePath);
const picture = 'data:image/svg+xml;base64,' + Buffer.from(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 426 240">
  <rect width="426" height="240" fill="#63594e"/><path fill="#856250" d="M0 12h123v151H0z"/>
  <path fill="#9c775b" d="M307 0h119v163H307z"/><path fill="#d1ae81" d="M314 27h92l8 19H305z"/>
  <path fill="#2e2825" d="M0 157h426v83H0z"/><path fill="#524036" d="M160 71h108v89H160z"/>
  <path fill="#b3855e" d="M168 76h92v81h-92z"/><path fill="#3f3029" d="M182 87h62v70h-62z"/>
  <path fill="#e4b580" d="M188 93h50v39h-50z"/><path stroke="#815c42" stroke-width="2" d="M204 93v39m18-39v39m-34-15h50"/>
  <path stroke="#976a50" d="m43 223 126-54m159 56-64-55m-82 33h69m-73 14h102"/><path fill="#c58962" d="M57 86h29v36H57z"/>
  <path stroke="#a4917d" stroke-width="1" opacity=".65" d="m132 2-6 18m29 11-4 16m119-19-5 15m109 52-6 16M77 148l-7 20m79-51-4 15m149 22-6 19"/>
</svg>`).toString('base64');
const jointTitle = '雨停以后：街巷里的三段声音';
const server = createServer(async (request, response) => {
  if (request.url === '/fixture.mp4') {
    response.setHeader('Content-Type','video/mp4');
    response.setHeader('Accept-Ranges','bytes');
    const range = request.headers.range?.match(/^bytes=(\d+)-(\d*)$/);
    if (range) {
      const start = Number(range[1]), end = range[2] ? Number(range[2]) : movie.length - 1;
      response.writeHead(206, {'Content-Range':`bytes ${start}-${end}/${movie.length}`,'Content-Length':end-start+1});
      response.end(movie.subarray(start,end+1));
    } else response.end(movie);
    return;
  }
  const path = resolve(dist, '.' + new URL(request.url, 'http://localhost').pathname);
  if (path !== dist && !path.startsWith(dist + sep)) { response.writeHead(403).end(); return; }
  try {
    response.setHeader('Content-Type', {'.js':'text/javascript','.css':'text/css','.html':'text/html'}[extname(path)] || 'text/html');
    response.end(await readFile(path === dist ? resolve(dist,'index.html') : path));
  } catch { response.writeHead(404).end(); }
});
await new Promise(done => server.listen(0, '127.0.0.1', done));
let browser;
try {
  browser = await chromium.launch({channel:'msedge',headless:true});
  const page = await browser.newPage({viewport:{width:1280,height:850}});
  const errors=[]; page.on('pageerror',error=>errors.push(error.message));
  await page.addInitScript(({picture,movieUrl,jointTitle}) => {
    const videos=['image','frame','asr','joint'].map(kind=>({id:kind,platform:kind==='joint'?'douyin':'local',platform_video_id:kind,
      author_platform_id:kind==='joint'?'MS4wfixture':'fixture',title:kind==='joint'?jointTitle:'fixture-'+kind,source_url:'fixture://'+kind,processing_status:'analyzed',has_media:kind==='joint',
      source_metadata:kind==='joint'?{author_name:'街巷放映室（演示）'}:undefined}));
    videos.push({id:'wx',platform:'wxchannels',platform_video_id:'18446744073709551615',author_platform_id:'v2_fixture@finder',title:'fixture-wx',source_url:'https://weixin.qq.com/sph/Demo0008xx',processing_status:'analyzed',has_media:false});
    videos.push({id:'wx-preview',platform:'wxchannels',platform_video_id:'preview_'+ 'a'.repeat(64),author_platform_id:'',title:'preview-合成作品',source_url:'https://weixin.qq.com/sph/fixture',processing_status:'analyzed',has_media:false,
      source_metadata:{collector:'yuanbao',identifier_kind:'preview_export',author_name:'预览测试昵称',native_author_id_verified:false,native_work_id_verified:false}});
    let selected='image';
    let yuanbaoPhase='idle', yuanbaoSaved=false;
    let directorySelections=0, migrations=0;
    const parts=()=>selected==='joint'?[
      {video_id:selected,transcript_version:'fixture',segment_id:0,source_kind:'caption',start_ms:null,end_ms:null,text:'雨停以后，街上的声音才刚开始。'},
      {video_id:selected,transcript_version:'fixture',segment_id:1,source_kind:'asr',start_ms:100,end_ms:2000,text:'听，第一声是屋檐上的水。'},
      ...Array.from({length:180},(_,i)=>({video_id:selected,transcript_version:'fixture',segment_id:i+2,source_kind:'frame',
        start_ms:i*20,end_ms:null,asset_id:'fixture-asset',text:i===158?'镜头转向街边暖灯，暗色路面留下反光。':'演示样片的抽样画面。'}))]:[
      ...(selected==='asr'?[]:[{video_id:selected,transcript_version:'fixture',segment_id:0,source_kind:'caption',
        start_ms:null,end_ms:null,text:'test_fixture: 原始文案',model_version:'fixture'}]),
      {video_id:selected,transcript_version:'fixture',segment_id:1,source_kind:selected,
        start_ms:selected==='image'?null:1200,end_ms:selected==='asr'?2000:null,
        asset_id:selected==='asr'?null:'fixture-asset',text:'test_fixture: 来源材料',model_version:'fixture'}];
    window.__TAURI_INTERNALS__={invoke:async(command,args)=>{
      if(command==='select_data_directory')return ++directorySelections===1?null:'E:\\合成目录\\Douyin Analyst Data';
      if(command==='migrate_data_directory'){
        if(args.destination!=='E:\\合成目录\\Douyin Analyst Data')throw new Error('Unexpected destination');
        if(++migrations===1)throw new Error('test_fixture: 请先暂停任务');
        return;
      }
      if(command==='backend_media_url')return args.videoId==='joint'?movieUrl:picture;
      if(command==='save_export'){window.__fixtureExport=args;return true;}
      if(command!=='backend_request')throw new Error('Unexpected command');
      const path=args.path;
      if(path==='/api/health')return {status:'ok'};
      if(path==='/api/settings')return {OPENAI_BASE_URL:'https://example.invalid/v1',OPENAI_MODEL:'fixture',
        model_provider:'api',CHATGPT_MODEL:'',CODEX_MODEL:'',CODEX_REASONING_EFFORT:'medium',
        enable_live:false,collector_provider:'browser',browser_background:true,cookie_file:'',whisper_model:'small',enable_wxchannels:false,wxchannels_api_url:'http://127.0.0.1:2022',wxchannels_provider:window.__fixtureChannelsProvider ?? 'service',
        api_key_configured:false,api_key_encrypted:true,data_dir:'C:\\fixture data'};
      if(path==='/api/wxchannels/status')return {connected:true,page_connected:false,model_called:false};
      if(path==='/api/diagnostics/wxchannels')return {complete:false,model_called:false,creator_name:'合成视频号作者',author_profile_url:'https://channels.weixin.qq.com/web/pages/profile?username=v2_fixture%40finder',steps:[{name:'author',status:'passed',message:'test_fixture: 作者核实'},{name:'media',status:'blocked',message:'test_fixture: 媒体未通过'}]};
      if(path==='/api/diagnostics')return {ffmpeg:true,ffprobe:true,packages:{},data_dir:'C:\\fixture data'};
      if(path==='/api/douyin/session')return {configured:false,cookie_count:0};
      if(path==='/api/saved-source')return args.body.input_text.endsWith('123456789')?
        {platform:'douyin',kind:'video',video_id:'joint',title:jointTitle,frames:180,version:'fixture'}:null;
      if(path==='/api/videos/joint/analyses/fixture/review'){
        window.__active={id:'fixture-review',creator_name:null,source_url:'https://www.douyin.com/video/123456789',
          source_kind:'review',platform:'douyin',platform_id:'joint',max_videos:1,status:'running',
          phase:'propagation_review',success_count:0,failure_count:0,no_speech_count:0,created_at:'2026-11-12T00:00:00Z'};
        return window.__active;
      }
      if(path==='/api/tasks/fixture-review')return window.__active;
      if(path==='/api/tasks'){
        window.__fixtureTaskPolls=(window.__fixtureTaskPolls??0)+1;
        const items = [
        ['creator-a','合成博主甲'],['creator-b','合成博主乙 🐧'],['creator-unknown',null],
      ].map(([id,creator_name])=>({id,creator_name,source_url:'https://www.douyin.com/user/'+id,source_kind:'profile',
        platform_id:id,max_videos:10,status:id==='creator-unknown'?'failed':'completed',phase:'finished',success_count:id==='creator-b'?10:0,failure_count:0,
        no_speech_count:0,stop_reason:'end_of_list',error_code:null,error_message:null,created_at:'2026-11-12T00:00:00Z'}));
        return [...(window.__active?[window.__active]:[]),...items,{...items[0],id:'creator-wx',platform:'wxchannels',creator_name:'视频号测试博主',source_url:'https://channels.weixin.qq.com/web/pages/profile?username=fixture@finder'},
          {...items[0],id:'local-task',platform:'local',source_kind:'local',creator_name:null,source_url:'fixture-local.mp4'}];
      }
      if(path==='/api/tasks/creator-b/reports')return [{id:'fixture-creator-report',report_version:'演示版本 01'}];
      if(/^\/api\/tasks\/creator-[^/]+\/reports$/.test(path))return [];
      if(path==='/api/reports/fixture-creator-report')return {
        provenance:'test_fixture', summary:'用环境声音引出地点，再以固定机位与近景细节组织短片。6 条样本为虚构展示材料。',
        sample:{collected_count:7,analyzed_count:6,visual_analyzed_count:6,multimodal_analyzed_count:5,no_speech_visual_count:1,failed_count:1},
        propagation_coverage:1, propagation_examples:[],
        quality:{total:9,cited:8,rated:0,unrated:9,supported:0,partial:0,unsupported:0,corrected:0,support_rate:null},
        patterns:{domains:[{name:'城市观察',count:4,percentage:66.7,labels:['城市观察','街区观察'],evidence:[{video_id:'joint',transcript_version:'fixture',segment_id:160,source_kind:'frame',start_ms:3160,end_ms:null}]}],
          topics:[{name:'街巷日常',count:3,percentage:50,labels:['街巷日常'],evidence:[]},{name:'灯影',count:1,percentage:16.7,labels:['灯影'],evidence:[]}],formats:[]},
        main_directions:[{name:'城市观察',count:4,percentage:66.7,evidence:[{video_id:'joint',transcript_version:'fixture',segment_id:160,source_kind:'frame',start_ms:3160,end_ms:null}]}],
        topic_tendencies:[{name:'街巷日常',count:3,percentage:50,evidence:[]}], frequently_discussed_entities:[],
        creator_preferences_verified:[], preferences_not_attributed_to_creator:[], business_claim:null
      };
      if(path==='/api/douyin/browser-login')return {phase:'idle',configured:false};
      if(path.startsWith('/api/wxchannels/yuanbao-login')){
        if(path.endsWith('/start'))yuanbaoPhase='waiting';
        if(path.endsWith('/finish')){yuanbaoPhase='saved';yuanbaoSaved=true;}
        if(path.endsWith('/cancel'))yuanbaoPhase='cancelled';
        return {phase:yuanbaoPhase,configured:yuanbaoSaved,message:yuanbaoSaved?'test_fixture: 元宝状态已保存':''};
      }
      if(path.startsWith('/api/library/'))return videos.filter(v=>v.platform===path.split('/')[3]);
      if(path.endsWith('/verification/export'))return {filename:'verification.json',content:'fixture-verify'};
      if(path.endsWith('/verification')){
        window.__labels??={};
        const history=window.__labels[path]??=[];
        if(args.method==='POST')history.push({...args.body,id:history.length+1,created_at:'2026-12-23T12:00:00'});
        return history.slice();
      }
      const match=path.match(/^\/api\/videos\/(image|frame|asr|joint|wx|wx-preview)$/);
      if(match){selected=match[1];return {video:videos.find(v=>v.id===selected),transcript_versions:['fixture'],
        analyses:[{analysis_version:'fixture',transcript_version:'fixture',model_id:'fixture'}]};}
      if(path.includes('/transcripts/'))return parts();
      if(path.endsWith('/runs'))return [{id:'fixture-run',analysis_version:'fixture',model_id:'fixture',status:'completed',error_code:null,
        metrics:{requests:1,prompt_tokens:120,completion_tokens:30,unreported_requests:0,usage_reported:true}}];
      if(path.includes('/analyses/') && path.includes('/export/'))return {filename:'fixture-report.md',content:'test_fixture: 导出合成摘要'};
      if(path.includes('/analyses/'))return {summary:'test_fixture: 合成摘要',summary_evidence:parts(),
        primary_domain:'测试',secondary_topics:selected==='joint'?['雨后街巷']:[],
        topic_evidence:selected==='joint'?[{topic:'雨后街巷',evidence:[parts()[160]]}]:[],
        cross_checks:selected==='joint'?[{dimension:'speech_visual',verdict:'uncertain',text:'口播提到屋檐滴水，画面只展示街道，无法从画面确认声音来源。',evidence:[parts()[1],parts()[30]]}]:[],
        edit_suggestions:selected==='joint'?[{issue:'街巷全貌较晚出现。',action:'先展示路面反光，再切至暖灯。',verification:'比较两个版本的前三秒留存。',evidence:[parts()[160]]}]:[],
        content_format:'fixture',key_claims:[],explicitly_stated_preferences:[],
        analysis_basis:selected==='joint'?'multimodal':selected==='asr'?'speech':'visual_and_caption',
        visual_observations:selected==='joint'?[{category:'composition',text:'test_fixture: 构图观察',evidence:[parts()[160]]}]:[],
        propagation:selected==='joint'?{assessment_basis:'content_hypothesis',thesis:'先让观众听见屋檐的水，再给街巷的全景。声音先抛出问题，画面再交代发生在哪里。',
          mechanisms:[{stage:'hook',moment:'先听见雨滴，再看见街巷',explanation:'开头把声音放在第一位，画面随后才揭示地点，留出一个短暂的悬念。',audience_response:'观众可能会继续看，确认声音来自哪里。',verification:'比较原版与先给全景版本的前三秒留存。',evidence:[parts()[1]]},
            {stage:'payoff',moment:'暖灯和雨后的反光交代拍摄地',explanation:'静止画面提供一个明显的视觉落点。',audience_response:'观众可能会记住这个场景。',verification:'观察看完后是否能复述场景。',evidence:[parts()[160]]}],
          unassessed:['retention','interaction'],reuse:'先交代可辨认的环境声音，再补地点。',tradeoff:'现场声音太弱时，悬念可能没法成立。'}:undefined,
        visual_scope:'合成界面检查',provenance:'test_fixture'};
      throw new Error('Unexpected fixture route: '+path);
    }};
  },{picture,jointTitle,movieUrl:`http://127.0.0.1:${server.address().port}/fixture.mp4`});
  await page.goto(`http://127.0.0.1:${server.address().port}/`);
  assert.equal(await page.title(),'创作者内容分析台');
  await page.locator('.history .task-row').first().waitFor();
  assert.equal(await page.locator('.history .task-row').count(),3);
  await page.locator('#source').fill('https://www.douyin.com/video/123456789');
  const submitLocal=async()=>{
    await page.locator('#source').fill('https://www.douyin.com/video/123456789');
    await page.getByRole('button',{name:'用已有材料分析'}).click();
    await page.getByRole('status').filter({hasText:'分析作品内容'}).waitFor();
  };
  const finishLocal=()=>page.evaluate(()=>Object.assign(window.__active,{status:'completed',phase:'finished',result_version:'fixture',success_count:1}));
  await submitLocal();
  assert.match(await page.locator('.focus-panel').innerText(),/180 张画面/);
  await page.screenshot({path:resolve(output,'active-task.png')});
  await finishLocal();
  await page.locator('.work-header').waitFor({timeout:6500});
  assert.match(await page.locator('.work-header').innerText(),/街巷/);
  await page.getByRole('button',{name:'任务中心',exact:true}).click();
  await submitLocal();
  await page.getByRole('button',{name:'转到后台',exact:true}).click();
  await finishLocal();
  await page.locator('.task-row').filter({hasText:'传播复盘'}).getByText('查看分析').waitFor({timeout:5000});
  await page.waitForTimeout(1450);
  assert.equal(await page.locator('.work-header').count(),0);
  await page.evaluate(()=>{delete window.__active;});
  await page.waitForFunction(()=>document.querySelectorAll('.task-row').length===3);
  await page.screenshot({path:resolve(output,'task-center.png')});
  await page.getByLabel('搜索任务').fill('合成博主乙');
  assert.equal(await page.locator('.task-row').count(),1);
  await page.getByLabel('搜索任务').fill('');
  const taskStates=page.getByRole('group',{name:'任务状态'});
  await taskStates.getByRole('button',{name:/待处理/}).click();
  assert.equal(await page.locator('.history .task-row').count(),1);
  assert.match(await page.locator('.history .task-row').innerText(),/执行失败/);
  await taskStates.getByRole('button',{name:/已完成/}).click();
  assert.equal(await page.locator('.history .task-row').count(),2);
  await page.locator('.task-row').filter({hasText:'合成博主乙'}).getByRole('button',{name:'查看博主报告',exact:true}).click();
  await page.getByRole('heading',{name:'合成博主乙 🐧的内容报告',exact:true}).waitFor();
  await page.getByRole('heading',{name:'报告摘要',exact:true}).waitFor();
  await page.screenshot({path:resolve(output,'creator-report.png')});
  assert.equal(await page.getByText('对照实验',{exact:true}).count(),0);
  await page.locator('.sample-notes summary').click();
  await page.locator('.sample-notes p').filter({hasText:'引用覆盖 8/9 · 待人工核验'}).waitFor();
  await page.getByRole('button',{name:'选题倾向',exact:true}).click();
  assert.equal(await page.locator('.pattern').count(),1);
  await page.getByRole('button',{name:'查看全部 2 组'}).click();
  assert.equal(await page.locator('.pattern').count(),2);
  await page.getByRole('button',{name:'主要领域',exact:true}).click();
  await page.locator('.pattern summary').first().click();
  await page.getByRole('button',{name:/例 1 · 3.2 秒/}).click();
  await page.locator('#evidence-160.focused').waitFor();
  await page.getByRole('button',{name:'任务中心',exact:true}).click();
  await page.locator('#source').fill('抖音草稿');
  await page.getByRole('button',{name:'微信视频号',exact:true}).click();
  assert.equal(await page.locator('#source').inputValue(),'');
  assert.equal(await page.locator('.history .task-row').count(),1);
  assert.equal(await page.getByRole('button',{name:'打开 Edge 登录 / 更新状态',exact:true}).count(),0);
  await page.locator('#source').fill('https://www.douyin.com/video/123456789');
  await page.getByRole('button',{name:/^导入并分析/}).click();
  await page.getByRole('alert').filter({hasText:'请切换到抖音页面后创建任务。'}).waitFor();
  await page.getByRole('button',{name:'博主报告',exact:true}).click();
  await page.getByRole('heading',{name:'视频号测试博主的内容报告',exact:true}).waitFor();
  assert.equal(await page.getByLabel('分析任务',{exact:true}).locator('option').count(),1);
  await page.getByRole('button',{name:'抖音',exact:true}).click();
  assert.equal(await page.locator('#source').inputValue(),'抖音草稿');
  await page.getByRole('button',{name:'博主报告',exact:true}).click();
  await page.getByRole('heading',{name:'合成博主甲的内容报告',exact:true}).waitFor();
  assert.equal(await page.getByText('M2 / CROSS-VIDEO EVIDENCE',{exact:true}).count(),0);
  assert.equal(await page.getByText('统计由程序计算，不把嘉宾、引用对象或身份不清的旁白直接当成博主本人。',{exact:true}).count(),0);
  const creatorSelector=page.getByLabel('分析任务',{exact:true});
  assert.match(await creatorSelector.locator('option').first().innerText(),/^合成博主甲 · \d\d-\d\d \d\d:\d\d$/);
  await creatorSelector.selectOption('creator-b');
  await page.getByRole('heading',{name:'合成博主乙 🐧的内容报告',exact:true}).waitFor();
  await page.screenshot({path:resolve(output,'report-creators.png'),fullPage:true});
  assert.equal(await creatorSelector.locator('option[value="creator-unknown"]').count(),0,'failed jobs stay in history');
  await page.getByRole('button',{name:'本地视频',exact:true}).click();
  assert.equal(await page.locator('.history .task-row').count(),1);
  assert.equal(await page.locator('#source').count(),0);
  assert.equal(await page.getByRole('button',{name:'博主报告',exact:true}).count(),0);
  await page.getByRole('button',{name:'作品库',exact:true}).click();
  for(const kind of ['image','frame']){
    await page.getByRole('button',{name:new RegExp('fixture-'+kind)}).click();
    await page.locator('.library-detail img').waitFor();
    await page.waitForFunction(()=>document.querySelector('.library-detail img')?.naturalWidth>0);
    assert.equal(await page.getByRole('button',{name:'导出SRT',exact:true}).count(),0);
    assert(await page.getByRole('heading',{name:'画面与文案材料'}).isVisible());
    await page.locator('.insight-overview .evidence-links').getByRole('button',{name:kind==='image'?'原图 #1':'画面 00:01.2',exact:true}).click();
    await page.screenshot({path:resolve(output,kind+'.png'),fullPage:true});
  }
  await page.getByRole('button',{name:/fixture-asr/}).click();
  await page.getByRole('button',{name:'导出SRT',exact:true}).waitFor();
  await page.locator('.library-detail img').waitFor({state:'hidden'});
  assert.equal(await page.locator('.library-detail img').count(),0);
  await page.getByRole('button',{name:'抖音',exact:true}).click();
  await page.getByRole('button',{name:'作品库',exact:true}).click();
  assert.equal(await page.getByRole('button',{name:/fixture-image/}).count(),0);
  assert.equal(await page.getByRole('button',{name:/fixture-wx/}).count(),0);
  await page.getByRole('button',{name:new RegExp(jointTitle)}).click();
  const materialTypes=page.getByRole('group',{name:'材料类型'});
  await materialTypes.getByRole('button',{name:'文案',exact:true}).click();
  assert.equal(await page.locator('.transcript-line').count(),1);
  await page.locator('.propagation-review .evidence-links').getByRole('button',{name:'字幕 00:00.1',exact:true}).click();
  await page.locator('#evidence-1.focused').waitFor();
  assert.equal(await materialTypes.getByRole('button',{name:'全部',exact:true}).getAttribute('aria-pressed'),'true');
  await page.waitForFunction(()=>document.querySelector('video')?.readyState>=2);
  await page.evaluate(()=>document.querySelector('main').scrollTop=0);
  await page.screenshot({path:resolve(output,'review-desk.png')});
  await page.getByRole('button',{name:/优先试改/}).click();
  await page.locator('#evidence-160.focused').waitFor();
  await page.waitForFunction(()=>{
    const r=document.querySelector('#edit_suggestions-0')?.getBoundingClientRect();
    return r && r.top>=0 && r.bottom<=window.innerHeight;
  });
  await page.getByRole('button',{name:'创作建议',exact:true}).click();
  await page.locator('.compare-desk').getByText('口播与画面 · 需确认').waitFor();
  await page.locator('.compare-desk .check-entry').last().locator('.evidence-links button').click();
  await page.locator('#evidence-160.focused').waitFor();
  await page.screenshot({path:resolve(output,'comparison.png')});
  await page.getByRole('button',{name:'核验此条 →'}).last().click();
  await page.getByRole('button',{name:'人工修正',exact:true}).click();
  await page.getByRole('button',{name:'关联材料 #160'}).click();
  await page.getByLabel('核验备注').fill('test_fixture: 暖灯');
  await page.getByRole('button',{name:'保存核验'}).click();
  await page.getByText('修订历史 · 1').waitFor();
  await page.locator('.verify-desk summary').filter({hasText:'充分支持率 待核验'}).waitFor();
  await page.getByRole('button',{name:'导出核验 JSON'}).click();
  assert.equal((await page.evaluate(()=>window.__fixtureExport)).content,'fixture-verify');
  await page.getByRole('slider',{name:'多模态时间轴'}).fill('850');
  await page.locator('.live-subtitle').waitFor();
  await page.locator('.related-items button').first().click();
  await page.locator('#evidence-1.playing').waitFor();
  await page.getByRole('button',{name:'内容复盘',exact:true}).click();
  await page.getByText('内容摘要与制作观察',{exact:true}).click();
  await page.getByRole('heading',{name:'画面与制作观察'}).waitFor();
  await page.locator('.work-header .file-panel summary').click();
  await page.getByRole('button',{name:'导出Markdown报告',exact:true}).click();
  assert.equal((await page.evaluate(()=>window.__fixtureExport)).content,'test_fixture: 导出合成摘要');
  assert(await page.getByRole('button',{name:'导出SRT',exact:true}).isVisible());
  await page.getByText('本版本分析用量与执行记录', {exact:true}).click();
  assert(await page.getByText('请求 1 次 · 已报告输入 120 token · 输出 30 token',{exact:true}).isVisible());
  await page.locator('.insight-section').filter({has:page.getByRole('heading',{name:'画面与制作观察'})}).getByRole('button').click();
  await page.locator('#evidence-160.focused').waitFor();
  assert(await page.locator('.material-pagination').getByText('3 / 3').isVisible());
  await page.waitForFunction(()=>document.querySelector('video')?.readyState>=2);
  await page.evaluate(()=>document.querySelector('video').play());
  await page.waitForFunction(()=>document.querySelector('video').currentTime>3.2);
  await page.evaluate(()=>document.querySelector('video').pause());
  await page.screenshot({path:resolve(output,'joint.png'),fullPage:true});
  await page.setViewportSize({width:920,height:640});
  assert.equal(await page.locator('main').evaluate(el=>el.scrollWidth>el.clientWidth),false);
  await page.getByRole('button',{name:'分析这位博主的主页',exact:true}).click();
  assert.equal(await page.locator('#source').inputValue(),'https://www.douyin.com/user/MS4wfixture');
  await page.getByRole('button',{name:'微信视频号',exact:true}).click();
  await page.getByRole('button',{name:'作品库',exact:true}).click();
  await page.getByRole('button',{name:/fixture-wx/}).click();
  assert.equal(await page.getByRole('button',{name:new RegExp(jointTitle)}).count(),0);
  await page.getByRole('link',{name:'打开原作品',exact:true}).waitFor();
  assert.equal(await page.getByRole('link',{name:'打开原作品',exact:true}).getAttribute('href'),'https://weixin.qq.com/sph/Demo0008xx');
  await page.getByRole('button',{name:'分析这位博主',exact:true}).click();
  assert.equal(await page.locator('#source').inputValue(),'https://channels.weixin.qq.com/web/pages/profile?username=v2_fixture%40finder');
  await page.locator('#source').fill('https://weixin.qq.com/sph/Demo0008xx');
  await page.getByText('平台登录与链接检测',{exact:true}).click();
  await page.getByRole('button',{name:'检测此链接的采集能力（不调用模型）',exact:true}).click();
  await page.getByText('test_fixture: 媒体未通过',{exact:false}).waitFor();
  await page.getByRole('button',{name:'分析合成视频号作者的作品',exact:true}).click();
  assert.equal(await page.locator('#source').inputValue(),'https://channels.weixin.qq.com/web/pages/profile?username=v2_fixture%40finder');
  await page.getByRole('button',{name:'作品库',exact:true}).click();
  await page.getByRole('button',{name:/preview-合成作品/}).click();
  await page.getByText('来源信息',{exact:true}).click();
  await page.getByText('原生作品ID与作者ID未提供；本报告仅覆盖当前作品。',{exact:true}).waitFor();
  assert.equal(await page.getByRole('button',{name:'分析这位博主',exact:true}).count(),0);
  assert(await page.getByText(/预览测试昵称 · 微信视频号/).isVisible());
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  await page.screenshot({path:resolve(output,'yuanbao-preview-work.png'),fullPage:true});
  await page.getByRole('button',{name:'抖音',exact:true}).click();
  await page.getByRole('button',{name:'作品库',exact:true}).click();
  assert.equal(await page.locator('.work-header').count(),0);
  assert.equal(await page.getByRole('button',{name:/fixture-wx/}).count(),0);
  await page.screenshot({path:resolve(output,'douyin-workspace.png'),fullPage:true});
  await page.getByRole('button',{name:'微信视频号',exact:true}).click();
  await page.screenshot({path:resolve(output,'wxchannels-workspace.png'),fullPage:true});
  await page.getByRole('button',{name:'模型与数据设置',exact:true}).click();
  await page.locator('summary').filter({hasText:'微信视频号采集设置'}).click();
  await page.getByRole('button',{name:'检查视频号采集状态（不调用模型）',exact:true}).click();
  await page.getByText('采集服务已连接；请在已登录的微信电脑版打开视频号页面，按采集服务说明完成页面连接。',{exact:true}).waitFor();
  await page.screenshot({path:resolve(output,'wxchannels-settings.png'),fullPage:true});
  await page.evaluate(()=>{window.__fixtureChannelsProvider='yuanbao';});
  await page.getByRole('button',{name:'微信视频号',exact:true}).click();
  await page.getByText('平台登录与链接检测',{exact:true}).click();
  await page.getByRole('button',{name:'打开元宝登录 / 更新状态',exact:true}).click();
  await page.getByRole('button',{name:'完成登录并保存',exact:true}).click();
  await page.getByText('test_fixture: 元宝状态已保存',{exact:true}).waitFor();
  assert.equal(await page.getByText('本机状态已保存',{exact:true}).count(),1);
  await page.screenshot({path:resolve(output,'yuanbao-login.png'),fullPage:true});
  await page.getByRole('button',{name:'模型与数据设置',exact:true}).click();

  await page.getByRole('heading',{name:'数据保存位置',exact:true}).waitFor();
  await page.getByRole('button',{name:'选择保存文件夹',exact:true}).click();
  assert.equal(await page.getByRole('button',{name:'迁移数据并重启',exact:true}).count(),0);
  await page.getByRole('button',{name:'选择保存文件夹',exact:true}).click();
  await page.getByText('E:\\合成目录\\Douyin Analyst Data',{exact:true}).waitFor();
  await page.getByRole('button',{name:'迁移数据并重启',exact:true}).click();
  await page.getByText('Error: test_fixture: 请先暂停任务',{exact:true}).waitFor();
  assert.equal(await page.getByRole('button',{name:'迁移数据并重启',exact:true}).isEnabled(),true);
  await page.getByRole('button',{name:'迁移数据并重启',exact:true}).click();
  await page.getByText('迁移完成，正在重启软件…',{exact:true}).waitFor();
  const pollsBeforeRestart=await page.evaluate(()=>window.__fixtureTaskPolls);
  await page.waitForTimeout(2200); // Observe one complete 2s history-poll interval.
  assert.equal(await page.evaluate(()=>window.__fixtureTaskPolls),pollsBeforeRestart);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  await page.screenshot({path:resolve(output,'storage-settings.png'),fullPage:true});
  assert.deepEqual(errors,[]);
  const result={test_type:'VISUAL_EVIDENCE_UI_FIXTURE',version,image_and_frame_preview:true,
    multi_platform_task_and_work_filtering:true,platform_report_filtering:true,
    platform_drafts_preserved:true,cross_platform_input_rejected:true,platform_detail_reset:true,
    renamed_ui:true,comparison_and_edit:true,annotation_export:true,timeline_and_reverse_navigation:true,
    joint_subtitles_export_available:true,production_observation_to_paged_frame:true,synthetic_video_playback_in_edge:true,
    creator_profile_prefill_without_collection:true,
    report_creator_name_and_switching:true,failed_profiles_excluded:true,automatic_review_navigation:true,background_stays_in_place:true,report_explanation_removed:true,
    task_status_filters:true,task_to_creator_report:true,material_type_filters_and_out_of_filter_citation:true,
    storage_picker_cancelled_without_migration:true,storage_destination_review_and_error_retry:true,
    task_polling_paused_during_storage_migration:true,
    wxchannels_settings_and_page_required:true,wxchannels_work_source_and_creator_prefill:true,wxchannels_model_free_probe_and_creator_prefill:true,
    local_usage_without_billing_claim:true,
    single_video_report_export:true,
    yuanbao_login_and_preview_identity:true,
    no_fake_subtitle_export:true,legacy_subtitles_available:true,no_horizontal_overflow:true,uncaught_errors:0,
    real_model_tested:false,real_douyin_tested:false,real_wxchannels_tested:false};
  await writeFile(resolve(root,`docs/testing/visual-ui-${version}.json`),JSON.stringify(result,null,2)+'\n');
  console.log(JSON.stringify(result));
}finally{
  if(browser)await browser.close();
  await new Promise(done=>server.close(done));
}
