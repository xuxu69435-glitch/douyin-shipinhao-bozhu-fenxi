import { useEffect, useState } from 'react';
import { apiRequest, type TaskView, type WorkspacePlatform, platformNames } from './api';
import TaskProgress from './TaskProgress';

export type SavedSource = { platform: WorkspacePlatform; title: string } & (
  { kind: 'video'; video_id: string; version: string; frames: number } |
  { kind: 'profile'; task_id: string; count: number }
);

export function useSavedSource(platform: WorkspacePlatform, text: string) {
  const [match, setMatch] = useState<{ key: string; source: SavedSource } | null>(null);
  const key = platform + ':' + text;
  useEffect(() => {
    setMatch(null);
    if (platform === 'local' || !text.includes('https://')) return;
    let active = true;
    const timer = window.setTimeout(() => {
      void apiRequest<SavedSource | null>('/api/saved-source', 'POST', { input_text: text })
        .then(source => {
          if (active && source?.platform === platform) setMatch({key, source});
        }).catch(() => { /* A local lookup must never block a new collection. */ });
    }, 240);
    return () => { active = false; window.clearTimeout(timer); };
  }, [text, key, platform]);
  return match?.key === key ? match.source : null;
}

export type Focus = { task: TaskView; title?: string; frames?: number; since: number };
type Action = 'pause' | 'resume' | 'cancel';
export const phaseNames: Record<string,string> = {
  subtitle_parallel:'同步识别画面字幕和语音',
  music:'区分音乐、歌声与讲话', speech_and_frames:'同步转写语音和提取画面', subtitle_track:'读取原片字幕轨', subtitle_screen:'识别画面字幕', speech_fill:'为缺少字幕的片段提取语音',
  subtitle_merge:'按时间合并字幕', sample_frames:'整理关键画面', model_analysis:'模型分析中',
  waiting_for_collector:'等待采集',collector:'准备任务',resolve_creator:'解析链接',download_media:'收录原片',
  fetch_posts:'读取博主作品列表',fetch_detail:'读取作品详情',download_failed:'原片收录未完成',
  transcribe_and_analyze:'转写与内容分析',transcription:'提取语音',analysis:'核对分析结果',
  local_video_analysis:'分析本地视频',visual_and_caption:'分析画面与文案',creator_report:'汇总博主报告',
  processing_failed:'作品处理未完成',reading_materials:'核查本机材料',propagation_review:'分析作品内容',
  verify_evidence:'核验原片引用',finished:'处理结束',
};

export function canOpen(task: TaskView) {
  return task.status === 'completed' && task.success_count > 0;
}

function workflow(task: TaskView): [string[],number] {
  const phase = task.phase;
  if (task.reused_count && task.reused_count===task.success_count && canOpen(task))
    return [['导入作品','核验已有证据','打开报告'],2];
  if (task.source_kind === 'review') {
    return [['核查材料','分析内容','核验证据','生成报告'],
      phase==='finished'?3:phase==='verify_evidence'?2:phase==='propagation_review'?1:0];
  }
  const stage = ['music','speech_and_frames','subtitle_track','subtitle_parallel','subtitle_screen','speech_fill','subtitle_merge','transcribe_and_analyze','transcription'].includes(phase)?2:
    ['model_analysis','sample_frames','visual_and_caption','verify_evidence','analysis','processing_failed'].includes(phase)?3:
    ['finished','creator_report'].includes(phase)?4:['fetch_detail','fetch_posts','download_media','download_failed'].includes(phase)?1:0;
  if (task.source_kind==='local') return [['导入原片','整理字幕','分析内容','生成报告'],Math.max(0,stage-1)];
  if (task.source_kind==='profile') return [['解析主页','获取作品','逐条分析','汇总报告'],
    stage===4?3:stage>=2||task.active_works?.length||task.success_count||task.failure_count?2:Math.min(stage,1)];
  return [['解析链接','采集作品','字幕与画面','模型分析','生成报告'],stage];
}

export default function TaskFocus({focus, task, close, change, retrySource, open, error}: {
  focus: Focus; task: TaskView; close: () => void; change: (task: TaskView, a: Action) => void;
  retrySource: () => void; open: () => void; error: string;
}) {
  const [clock,setClock] = useState(Date.now);
  const [startedAt,setStartedAt] = useState(focus.since);
  const active=['queued','running','pausing','cancelling'].includes(task.status);
  useEffect(() => {
    if (!active) return;
    const timer=window.setInterval(()=>setClock(Date.now()),1000);
    return ()=>window.clearInterval(timer);
  },[active]);
  const complete=canOpen(task);
  const paused=task.status==='paused';
  const [steps,index]=workflow(task);
  const queued=task.status==='queued';
  const original=task.source_kind!=='review' && task.source_kind!=='local';
  const login=task.error_code==='YUANBAO_LOGIN_EXPIRED';
  const offline=task.error_code==='MODEL_NETWORK_ERROR'||task.error_code==='network_error';
  const stopped=task.status==='failed'||task.status==='blocked';
  const noResult=task.status==='completed'&&!complete;
  const batch=task.source_kind==='profile' && active && task.active_works?.length ? task.active_works : [];
  const seconds=Math.max(0,Math.floor((clock-(queued ? focus.since : startedAt))/1000));
  const stage=batch.length?'正在分析博主作品':phaseNames[task.phase]||'处理作品';
  const title=complete ? ((task.stop_reason==='cached_review'||(task.reused_count===task.success_count && !!task.reused_count))?'已核对已有结果':task.failure_count>0?`已完成 ${task.success_count} 条，${task.failure_count} 条未完成`:'分析完成') :
    queued?'等待执行':task.status==='pausing'?'正在暂停':task.status==='cancelling'?'正在取消':
    paused?'任务已暂停':task.status==='cancelled'?'任务已取消':noResult?'没有可打开的分析结果':
    stopped?(offline?'模型连接中断':login?'请核对元宝登录或访问权限':original&&index<2?'在线采集未完成':'分析未完成'):stage;
  const caption=error || (complete ? '即将打开对应报告' : queued?'已加入队列，轮到此任务时开始处理。':
    noResult?'本次没有成功分析的作品，请检查语音和画面材料。':
    stopped?(offline?'原片材料已保留。请在模型与数据设置中检查连接，恢复后点击重试。':login?'视频号未返回作品。请在采集准备中核对元宝登录后重试。':
      task.error_code==='DOUYIN_RELOGIN_REQUIRED'?'未读到作品。请在采集准备中打开 Edge，核对抖音登录或验证后重试。':
      original&&index<2?'尚未进入模型分析。可以检查采集连接，或查找已收录的材料。':task.error_message||'处理未完成，请核对材料后重试。'):
    !active?'原有分析和材料已保留。':
    task.source_kind==='profile'?[`已完成 ${task.success_count} 条`,batch.length&&`处理中 ${batch.length} 条`,task.failure_count&&`失败 ${task.failure_count} 条`,task.reused_count&&`复用 ${task.reused_count} 条`,task.no_speech_count&&`无可用语音 ${task.no_speech_count} 条`].filter(Boolean).join('　·　'):
    task.phase==='model_analysis'?`${task.active_model || '当前模型'} 正在分析作品材料，随后核验引用并生成报告。`:
    task.phase==='download_media'?(task.force_reanalyze?'从平台重新下载原片，保留历史版本。':'正在收录并校验原片。'):
    task.source_kind==='review'?(focus.frames?`使用本机材料 · ${focus.frames} 张画面`:'使用本机已收录的原片材料'):
    task.phase==='music'?'识别背景音乐和讲话重叠的片段，检查转写内容。':
    task.phase==='subtitle_parallel'?'按原片时间对齐画面字幕和语音，优先保留已有字幕。':
    task.phase==='subtitle_screen'?'从连续画面中查找已有字幕，保留时间位置。':
    task.phase==='speech_and_frames'?'只用语音补充空缺字幕，同时提取关键画面。':
    task.phase==='speech_fill'?'优先保留原片字幕，语音转写只补充未覆盖的部分。':
    original&&index<2?'正在准备原片和作品信息。':'正在处理作品材料，完成后自动打开结果。');
  return <section className={'focus-panel '+(stopped||noResult?'attention':complete?'finished':'')} aria-label="当前任务">
    <div className="focus-subject"><strong>{focus.title || task.work_title?.split('#')[0].trim() || task.creator_name || (task.platform==='local'?task.source_url:platformNames[task.platform??'douyin']+'分析任务')}</strong>
      <button className="text-button" onClick={close}>{active?'转到后台':'返回工作台'}</button></div>
    <div className="focus-status">
      <h2 role="status">{active && <i/>}{title}</h2>
      {active && <time>{queued?'已排队':'本次用时'} {Math.floor(seconds/60)}:{String(seconds%60).padStart(2,'0')}</time>}
    </div>
    <p>{caption}</p>
    <ol className="stage-track" aria-label="处理阶段">{steps.map((step,i)=>
      <li key={step} className={complete||(!queued&&i<index)?'done':!queued&&i===index?'now':''}
        aria-current={!queued&&!complete&&i===index?'step':undefined}><span/>{step}</li>)}</ol>
    {!!batch.length && <div className="batch-progress" aria-label="正在处理的作品">
      {batch.map((item,i)=><div key={i}><span title={item.title}>{item.title.split('#')[0].trim()||item.title||'未命名作品'}</span>
        <b>{phaseNames[item.phase]||'处理中'}</b></div>)}
    </div>}
    {!queued && <TaskProgress taskId={task.id} active={active} onStartedAt={setStartedAt}/>}
    {task.error_message && task.error_message!==caption && !offline && <details><summary>查看详细原因</summary><p>{task.error_message}</p></details>}
    <div className="actions">
      {complete && <button className="primary" onClick={open}>打开报告</button>}
      {offline && stopped && original && task.source_kind==='video' && <button onClick={open}>查看已收录作品</button>}
      {stopped && original && !offline && <button className="primary" onClick={retrySource}>检查链接与已有材料</button>}
      {['queued','running'].includes(task.status)&&<button onClick={()=>change(task,'pause')}>暂停</button>}
      {(paused||stopped)&&<button className={offline?'primary':''} onClick={()=>change(task,'resume')}>{paused?'继续':'重试'}</button>}
      {!['completed','cancelled','cancelling'].includes(task.status)&&<button onClick={()=>change(task,'cancel')}>取消任务</button>}
    </div>
  </section>;
}
