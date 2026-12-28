import { useEffect, useRef, useState } from 'react';
import { apiRequest, localDate, connectBackend, isStorageMigrationActive, selectLocalVideo, platformNames, type Diagnostics, type WorkspacePlatform, type Evidence, type TaskStatus, type TaskView } from './api';
import VideoLibrary from './VideoLibrary';
import ReportPage from './ReportPage';
import SettingsPage from './SettingsPage';
import CollectionCheck from './CollectionCheck';
import DouyinBrowserLogin from './DouyinBrowserLogin';
import YuanbaoLogin from './YuanbaoLogin';
import TaskFocus, { canOpen, phaseNames, useSavedSource, type Focus } from './TaskFocus';
import TaskProgress from './TaskProgress';
import { StudioIcon } from './StudioIcons';

type View = 'tasks' | 'videos' | 'reports' | 'settings';
const workspaceViews = [['tasks','任务中心','tasks'], ['videos','作品库','works'], ['reports','博主报告','report']] as const;
const taskFilters = [['all','全部'], ['active','进行中'], ['completed','已完成'], ['attention','待处理']] as const;
type TaskFilter = typeof taskFilters[number][0];
const taskKinds: Record<TaskView['source_kind'], string> = {
  review: '传播复盘', profile: '博主分析', video: '单视频分析', local: '本地视频分析', short: '分享短链解析',
};

function taskGroup(status: TaskStatus): TaskFilter {
  if (status === 'completed') return 'completed';
  if (['queued', 'running', 'pausing', 'cancelling'].includes(status)) return 'active';
  if (['paused', 'blocked', 'failed'].includes(status)) return 'attention';
  return 'all';
}

const statusText: Record<TaskStatus, string> = {
  queued: '排队中', running: '执行中', pausing: '准备暂停', paused: '已暂停',
  blocked: '需要处理', failed: '执行失败', cancelling: '准备取消', cancelled: '已取消', completed: '已完成'
};

export default function App() {
  const [view, setView] = useState<View>('tasks');
  const [platform, setPlatform] = useState<WorkspacePlatform>('douyin');
  const [linux, setLinux] = useState(false);
  const draftStarted = useRef(false);
  const [drafts, setDrafts] = useState<Record<WorkspacePlatform, string>>({douyin:'',wxchannels:'',local:''});
  const input = drafts[platform];
  const setInput = (value: string) => {
    draftStarted.current = true;
    setDrafts(previous => ({...previous,[platform]:value}));
  };
  const [force, setForce] = useState(false);
  const [limit, setLimit] = useState<10 | 30>(10);
  const [tasks, setTasks] = useState<TaskView[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [targetEvidence, setTargetEvidence] = useState<Evidence | null>(null);
  const [targetVideo, setTargetVideo] = useState<string | null>(null);
  const [targetCreator, setTargetCreator] = useState('');
  const [ready, setReady] = useState(false);
  const [warning, setWarning] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [query,setQuery] = useState('');
  const [historyPage, setHistoryPage] = useState(0);
  const [taskFilter, setTaskFilter] = useState<TaskFilter>('all');
  const [focus,setFocus] = useState<Focus|null>(null);
  const [targetVersion,setTargetVersion] = useState<string>();
  const [openError,setOpenError] = useState('');
  const generation = useRef(0);
  const request = useRef(0);
  const saved = useSavedSource(platform,view==='tasks'&&!focus&&!force?input:'');
  const workspace = useRef<HTMLElement>(null);

  useEffect(() => { if (workspace.current) workspace.current.scrollTop = 0; }, [view, platform, focus?.task.id]);

  const refresh = async () => {
    const id = ++request.current;
    const data = await apiRequest<TaskView[]>('/api/tasks');
    if (id === request.current) setTasks(data);
  };

  useEffect(() => {
    let alive = true;
    void connectBackend().then(async () => {
      if (!alive) return;
      const info = await apiRequest<Diagnostics>('/api/diagnostics').catch(() => null);
      if (!alive) return;
      if (info?.platform === 'linux') {
        setLinux(true);
        // Keep any navigation or draft the user started while the backend loaded.
        if (!generation.current && !draftStarted.current) setPlatform('local');
      }
      setReady(true);
    }).catch(e => { if (alive) setWarning(String(e)); });
    return ()=>{alive=false;};
  }, []);

  const focusedId = focus?.task.id;
  useEffect(() => {
    if (!ready) return;
    let active = true;
    let timer: number;
    const poll = async () => {
      try {
        if (!isStorageMigrationActive()) {
          if (!focusedId) await refresh();
          else {
            const task = await apiRequest<TaskView>('/api/tasks/'+focusedId);
            if (active) setTasks(rows=>rows.map(row=>row.id===task.id?task:row));
          }
        }
      } catch (err) { if (active) setWarning(String(err)); }
      if (active) timer=window.setTimeout(poll,focusedId?500:2500);
    };
    void poll();
    return () => { active=false; window.clearTimeout(timer); };
  }, [ready,focusedId]);

  const clearFocus = () => {
    generation.current++;
    setFocus(null); setOpenError(''); setWarning('');
  };
  const navigate = (next:View) => { clearFocus(); setView(next); };
  const follow = (task:TaskView, title?:string, frames?:number) => {
    if (task.platform && task.platform!==platform) return;
    clearFocus(); setSelected(null); setView('tasks');
    setTaskFilter('all'); setQuery(''); setHistoryPage(0);
    request.current++;
    setTasks(previous=>[task,...previous.filter(t=>t.id!==task.id)]);
    setFocus({task,title,frames,since:Date.now()});
  };
  const showVideo = (id:string, version?:string) => {
    setTargetEvidence(null); setTargetVideo(id); setTargetVersion(version); navigate('videos');
  };
  const showReport = (id:string) => {setTargetCreator(id); navigate('reports');};
  const submit = async (kind:'link'|'local'|'materials') => {
    if (submitting) return;
    const epoch=generation.current;
    setSubmitting(true); setWarning('');
    try {
      let task:TaskView;
      if (kind==='materials') {
        if (saved?.kind!=='video') return;
        task=await apiRequest<TaskView>('/api/videos/'+saved.video_id+'/analyses/'+saved.version+'/review','POST');
      } else if (kind==='local') {
        const path=await selectLocalVideo();
        if (!path || epoch!==generation.current) return;
        task=await apiRequest<TaskView>('/api/local-videos','POST',{path,caption:input.trim(),force_reanalyze:force});
      } else {
        task=await apiRequest<TaskView>('/api/tasks','POST',{input_text:input,max_videos:limit,force_reanalyze:force});
      }
      if (epoch!==generation.current) return;
      setInput(''); setForce(false);
      const match=kind==='materials' && saved?.kind==='video'?saved:null;
      follow(task,match?.title,match?.frames);
    } catch (err) { if(epoch===generation.current)setWarning(String(err)); }
    finally {setSubmitting(false);}
  };
  const createTask = async () => {
    const isWx = /https:\/\/(?:weixin\.qq\.com\/sph\/|channels\.weixin\.qq\.com\/)/.test(input);
    const isDouyin = /https?:\/\/(?:www\.|v\.|ies\.)?douyin\.com\//.test(input);
    if ((platform === 'douyin' && isWx) || (platform === 'wxchannels' && isDouyin)) {
      setWarning(`请切换到${isWx ? '微信视频号' : '抖音'}页面后创建任务。`);
      return;
    }
    await submit('link');
  };

  const change = async (task: TaskView, action: 'pause' | 'resume' | 'cancel') => {
    try {
      setWarning('');
      const epoch=generation.current;
      const updated=await apiRequest<TaskView>(`/api/tasks/${task.id}/${action}`, 'POST');
      if(epoch===generation.current && action==='resume') follow(updated,focus?.title,focus?.frames);
      await refresh();
    } catch (error) {
      setWarning(String(error));
    }
  };

  const forceOption = <label className="force-option">
    <input type="checkbox" checked={force} disabled={submitting} onChange={e=>setForce(e.target.checked)}/>
    {platform==='local'?'重新分析':'重新采集并分析'}
  </label>;
  const workspaceTasks = tasks.filter(task => (task.platform ?? (task.source_kind === 'local' ? 'local' : 'douyin')) === platform);
  const counts = { all: workspaceTasks.length, active: 0, completed: 0, attention: 0 };
  for (const task of workspaceTasks) {
    const group = taskGroup(task.status);
    if (group !== 'all') counts[group]++;
  }
  const needle = query.trim().toLocaleLowerCase();
  const filteredTasks = workspaceTasks.filter(task =>
    (taskFilter==='all' || taskGroup(task.status)===taskFilter) &&
    (!needle || [task.work_title,task.creator_name,task.source_url,taskKinds[task.source_kind]]
        .some(v=>v?.toLocaleLowerCase().includes(needle))));
  const pageCount = Math.max(1, Math.ceil(filteredTasks.length / 8));
  const page = Math.min(historyPage, pageCount - 1);
  const visibleTasks = filteredTasks.slice(page * 8, (page + 1) * 8);
  const switchPlatform = (next: WorkspacePlatform) => {
    clearFocus(); setForce(false); setTargetVersion(undefined); setPlatform(next); setView('tasks'); setSelected(null); setTargetEvidence(null); setTargetVideo(null); setTargetCreator(''); setTaskFilter('all'); setQuery(''); setHistoryPage(0); setWarning('');
  };
  const current = focus && (workspaceTasks.find(t=>t.id===focus.task.id)??focus.task);
  const openResult = async (task:TaskView) => {
    const epoch=++generation.current;
    if(task.source_kind==='profile') {showReport(task.id);return;}
    if(task.source_kind==='review' && task.platform_id) {showVideo(task.platform_id,task.result_version??undefined);return;}
    try {
      const items=await apiRequest<{id:string;platform:string}[]>('/api/tasks/'+task.id+'/videos');
      if (epoch!==generation.current) return;
      const item=items.find(v=>v.platform===platform);
      if(!item) throw new Error('没有可打开的作品，请查看任务详情。');
      showVideo(item.id,task.result_version??undefined);
    } catch (err) {
      if(epoch===generation.current) (focus?setOpenError:setWarning)(String(err));
    }
  };
  const completed = current && canOpen(current) ? current.id : null;
  useEffect(()=>{
    if(!completed||!current||openError||view!=='tasks') return;
    const epoch=generation.current;
    const timer=window.setTimeout(()=>{if(epoch===generation.current) void openResult(current);},1100);
    return ()=>window.clearTimeout(timer);
  },[completed,view,openError]);
  const platformName = platformNames[platform];
  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand"><span className="brand-mark"><StudioIcon name="mark"/></span><div><strong>内容分析台</strong><small>创作者工作区</small></div></div>
        <p className="nav-label">素材来源</p>
        <nav aria-label="主导航">
          {(['douyin','wxchannels','local'] as const).map(item => <button key={item} className="nav" aria-current={platform === item && view !== 'settings' ? 'true' : undefined} onClick={() => switchPlatform(item)}><StudioIcon name={item}/><span>{platformNames[item]}</span>{platform === item && view !== 'settings' && <StudioIcon name="chevron"/>}</button>)}
        </nav>
        <div className="sidebar-bottom">
          <button className="nav" aria-current={view === 'settings' ? 'page' : undefined} onClick={() => navigate('settings')}><StudioIcon name="settings"/>模型与数据设置</button>
          <div className="local-status"><span className={ready ? 'dot online' : 'dot'} />{ready ? '本地服务已连接' : '等待本地服务'}</div>
        </div>
      </aside>
      <main ref={workspace}>
        <header className="appbar"><div className="appbar-inner">
          <div className="breadcrumbs"><span>工作区</span><StudioIcon name="chevron"/><strong>{view === 'settings' ? '通用设置' : platformName}</strong></div>
          {view !== 'settings' && <nav className="workspace-tabs" aria-label={`${platformName}页面`}>
            {workspaceViews.filter(([id]) => id !== 'reports' || platform !== 'local').map(([id, label, icon]) => <button key={id} aria-current={view === id ? 'page' : undefined} onClick={() => navigate(id)}><StudioIcon name={icon}/>{label}</button>)}
          </nav>}
        </div></header>
        <div className="work-area">
        {warning && <div className="warning" role="alert">{warning}</div>}
        {view === 'tasks' ? <>
          {focus && current ? <TaskFocus key={current.id + ':' + focus.since} focus={focus} task={current} close={clearFocus} change={change}
            error={openError} open={()=>{setOpenError('');void openResult(current);}}
            retrySource={()=>{setInput(current.source_url);clearFocus();}}/> : <>
          <header className="workspace-heading task-heading"><h1>{platformName}{platform==='local'?'工作台':'内容工作台'}</h1></header>
          <div className="ingest">
          <section className="create-panel">
            {platform === 'local' ? <div className="local-ingest">
              <div className="local-file-icon"><StudioIcon name="local"/></div>
              <label htmlFor="local-caption">标题与发布文案（可选）</label>
              <textarea id="local-caption" value={drafts.local} rows={2} maxLength={2000} disabled={submitting}
                placeholder="填入作品文案，和原片对照。留空时不会把文件名当成文案。" onChange={e=>setInput(e.target.value)}/>
              <small>使用语音 API 时，音轨会发给所选转写服务。填写文案需使用支持图片的分析模型，同时发送抽样画面。</small>
              {forceOption}
              <button className="primary" disabled={!ready || submitting} onClick={() => void submit('local')}>选择本地视频分析<StudioIcon name="arrow"/></button>
            </div> : <>
              <div className="source-heading-line"><label htmlFor="source"><StudioIcon name="link"/>{platform==='douyin'?'作品或博主主页':'视频号作品'}</label>
                {input && <button className="text-button" disabled={submitting} onClick={()=>{setInput('');setForce(false);setWarning('')}}>清空</button>}</div>
              <textarea id="source" value={input} disabled={submitting} maxLength={5000} onChange={event => setInput(event.target.value)} placeholder={platform === 'douyin' ? '粘贴抖音链接或复制的分享文本' : '粘贴视频号链接或复制的分享文本'} rows={2} />
              {saved && <div className="source-match">
                <div><span>{saved.kind==='profile'?'已收录 '+saved.count+' 条作品':'本机已收录'}</span><strong>{saved.title}</strong></div>
                {saved.kind==='profile' ?
                  <button className="primary" onClick={()=>showReport(saved.task_id)}>打开博主报告<StudioIcon name="arrow"/></button> :
                  <div className="actions"><button className="plain" onClick={()=>showVideo(saved.video_id,saved.version)}>查看结果</button>
                    <button className="primary" disabled={submitting} onClick={()=>void submit('materials')}>用已有材料分析<StudioIcon name="arrow"/></button></div>}
              </div>}
              <div className="create-controls">
                {forceOption}
                {(input.includes('/user/')||input.includes('/pages/profile')||(input.includes('v.douyin.com/')&&!input.includes('的作品】'))) && <div className="limit-group" role="group" aria-label="主页取样数量"><span>若为博主主页</span><div className="segmented">
                  <button aria-pressed={limit === 10} onClick={() => setLimit(10)}>最近 10 条</button><button aria-pressed={limit === 30} onClick={() => setLimit(30)}>最近 30 条</button>
                </div></div>}
                <button className={saved?'plain':'primary'} disabled={!ready || submitting || !input.trim()} onClick={() => void createTask()}>{submitting ? '正在创建…' : force?'开始重新分析':saved?'重新导入':'导入并分析'}<StudioIcon name="arrow"/></button>
              </div>
            </>}
            {force && <p className="force-note">{platform==='local'?'重新处理视频':'从平台重新获取原片'}，重新整理字幕与画面，历史报告会保留。</p>}
            {linux && platform !== 'local' && <p className="muted">
              Linux 暂不支持{platform === 'douyin' ? '使用 Edge 登录抖音' : '元宝登录'}。可查看历史任务、复用已有材料，或从「本地视频」导入原片。
            </p>}
            {platform!=='local' && <div className="ingest-utility">
              <details className="ingest-options" key={platform}>
                <summary>{linux ? '链接检测' : '平台登录与链接检测'}</summary>
                {ready && !linux && (platform === 'douyin' ? <DouyinBrowserLogin ready/> : <YuanbaoLogin ready/>)}
                <CollectionCheck input={input} ready={ready && !submitting} onAnalyzeCreator={url => { setInput(url); setLimit(10); }}/>
                <p className="muted">分析时会将原片保存在本机，检测链接时只临时读取。</p>
              </details>
            </div>}
          </section>
          </div>
          <section className="history"><div className="history-heading">
            <div className="section-heading"><h2>任务记录</h2><input type="search" className="task-query" placeholder="搜作品、博主或链接" aria-label="搜索任务" value={query} onChange={e=>{setQuery(e.target.value);setHistoryPage(0);}}/></div>
            <div className="status-filters" role="group" aria-label="任务状态">{taskFilters.map(([id, label]) => <button key={id} aria-pressed={taskFilter === id} onClick={() => { setTaskFilter(id); setHistoryPage(0); }}>{label}<span>{counts[id]}</span></button>)}</div>
          </div>
            {filteredTasks.length === 0 ? <div className="empty"><StudioIcon name="tasks"/><strong>{needle?'未找到相关任务':taskFilter === 'all' ? `暂无${platformName}任务` : '没有符合此状态的任务'}</strong><p>{needle?'换个关键词或清空搜索。':taskFilter === 'all' ? '从上方导入素材，分析进度和结果会出现在这里。' : '切换到“全部”可以查看其他记录。'}</p></div> : <div className="task-list">
              <div className="task-columns" aria-hidden="true"><span>任务</span><span>创建时间</span><span>状态</span><span/></div>
              {visibleTasks.map(task => {
                const kind = taskKinds[task.source_kind] ?? '分享短链解析';
                const title = task.work_title?.split('#')[0].trim() || task.creator_name || (platform === 'local' ? task.source_url.split(/[\\/]/).at(-1) : null) || kind;
                return <article key={task.id} className={selected === task.id ? 'task-row expanded' : 'task-row'}>
                <button className="task-title" aria-expanded={selected === task.id} onClick={() => taskGroup(task.status)==='active'?follow(task):setSelected(selected === task.id ? null : task.id)}>
                  <span className="task-name"><span className="row-glyph"><StudioIcon name={task.source_kind === 'profile' ? 'report' : 'works'}/></span><span><strong title={title}>{title}</strong><small title={task.source_url}>{title===kind?task.source_url:[kind,task.creator_name!==title&&task.creator_name,task.source_kind==='profile'&&task.success_count>0&&task.success_count+' 条作品'].filter(Boolean).join(' · ')}</small></span></span>
                  <time dateTime={task.created_at}>{localDate(task.created_at).slice(5)}</time><span className={`task-status status-${task.status}`}><i/>{task.status==='running'?phaseNames[task.phase]||statusText.running:statusText[task.status]}</span><StudioIcon name={selected === task.id ? 'down' : 'chevron'}/>
                </button>
                {canOpen(task) && <button className="text-button row-open" onClick={()=>void openResult(task)}>{task.source_kind==='profile'?'查看博主报告':'查看分析'}<StudioIcon name="arrow"/></button>}
                {selected === task.id && <div className="task-detail">{platform === 'local' ? <span>{task.source_url}</span> : <a href={task.source_url} target="_blank" rel="noreferrer">{task.source_url}</a>}<p>{task.force_reanalyze?'强制重新分析 · ':''}{phaseNames[task.phase]??'处理任务'} · 成功 {task.success_count}{!!task.reused_count && `（复用 ${task.reused_count}）`} · 失败 {task.failure_count}{task.no_speech_count>0 && ' · 无语音 '+task.no_speech_count}</p>
                  {task.error_message && <p className="reason">{task.error_message}</p>}
                  <TaskProgress taskId={task.id} active={false} history/>
                  <div className="actions">{['failed','blocked'].includes(task.status) && platform!=='local' && task.source_kind!=='review' && <button onClick={()=>{setInput(task.source_url);workspace.current?.scrollTo(0,0);}}>检查已有材料</button>}{['queued','running','blocked'].includes(task.status) && <button onClick={() => void change(task, 'pause')}>暂停</button>}
                    {['paused', 'blocked', 'failed'].includes(task.status) && <button onClick={() => void change(task, 'resume')}>恢复</button>}
                    {!['cancelled','completed','cancelling'].includes(task.status) && <button onClick={() => void change(task, 'cancel')}>取消</button>}</div>
                </div>}
              </article>})}
            </div>}
            {pageCount > 1 && <div className="history-pagination"><button className="plain" disabled={page === 0} onClick={() => setHistoryPage(page - 1)}>上一页</button><span>{page + 1} / {pageCount}</span><button className="plain" disabled={page === pageCount - 1} onClick={() => setHistoryPage(page + 1)}>下一页</button></div>}
          </section></>}
        </> : view === 'videos' ? <VideoLibrary key={platform} platform={platform} ready={ready} targetEvidence={targetEvidence} targetVideo={targetVideo} targetVersion={targetVersion} onReviewTask={follow} onAnalyzeCreator={(url, fresh=false) => { setInput(url); setForce(fresh); setLimit(10); setTargetEvidence(null); setTargetVideo(null); setTaskFilter('completed'); setHistoryPage(0); navigate('tasks'); }} /> : view === 'settings' ? <SettingsPage ready={ready} /> : <ReportPage key={platform} ready={ready} tasks={workspaceTasks} initialTaskId={targetCreator} onEvidence={(ref) => { setTargetEvidence(ref); setTargetVersion(undefined); setTargetVideo(null); navigate('videos'); }} />}
        </div>
      </main>
    </div>
  );
}
