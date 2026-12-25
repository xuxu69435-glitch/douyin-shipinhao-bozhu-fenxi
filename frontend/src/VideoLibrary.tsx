import { useEffect, useMemo, useRef, useState } from 'react';
import {
  apiRequest, exportTextFile, localDate, getDesktopMediaUrl, visualCategoryLabels,
  type VideoView, type VideoDetail, type VideoInsight, type TranscriptSegment,
  type Evidence, type Statement, type AnalysisRun, type WorkspacePlatform, type TaskView, platformNames,
} from './api';
import { Comparison, Timeline, VerificationDesk, observations } from './EvidenceDesk';
import AudioProfile from './AudioProfile';
import PropagationReview from './PropagationReview';
import { StudioIcon } from './StudioIcons';

const materialKinds = [['all', '全部'], ['asr', '字幕'], ['visual', '画面'], ['caption', '文案']] as const;
type MaterialKind = typeof materialKinds[number][0];
const MATERIALS_PER_PAGE = 80;

function materialKind(part: Pick<TranscriptSegment, 'source_kind'>): Exclude<MaterialKind, 'all'> {
  if (part.source_kind === 'frame' || part.source_kind === 'image') return 'visual';
  return part.source_kind === 'caption' ? 'caption' : 'asr';
}

function seconds(ms: number | null): string {
  if (ms === null) return '无时间戳';
  const m = Math.floor(ms / 60000);
  const s = (ms % 60000) / 1000;
  return `${String(m).padStart(2, '0')}:${s.toFixed(1).padStart(4, '0')}`;
}

function evidenceName(ref: Evidence): string {
  return ref.source_kind === 'image' ? `原图 #${ref.segment_id}` : ref.source_kind === 'caption' ? '作品文案'
    : `${ref.source_kind === 'frame' ? '画面' : '字幕'} ${seconds(ref.start_ms)}`;
}

function CollectedMaterials({items, focus, seek}: {
  items: TranscriptSegment[]; focus: number|null; seek:(part:TranscriptSegment)=>void;
}) {
  const frames=useMemo(()=>items.filter(p=>p.asset_id && materialKind(p)==='visual'),[items]);
  const samples=useMemo(()=>frames.length<=6?frames:Array.from({length:6},(_,i)=>frames[Math.round(i*(frames.length-1)/5)]),[frames]);
  const [sources,setSources]=useState<(string|null)[]>([]);
  useEffect(()=>{
    let active=true;
    setSources([]);
    void Promise.all(samples.map(p=>getDesktopMediaUrl(p.asset_id!).catch(()=>''))).then(urls=>{
      if(active)setSources(urls);
    });
    return ()=>{active=false;};
  },[samples]);
  const lines=items.filter(p=>materialKind(p)==='asr');
  return <section className="received-material" aria-label="采集结果">
    <h3>已收录的材料</h3>
    <p className="muted">尚未生成分析报告。可先核对原片，稍后在任务中心继续。</p>
    {frames.length>0 && <>
      <div className="source-heading"><strong>画面取样</strong><span>共 {frames.length} 张</span></div>
      <div className="sample-grid">{samples.map((p,i)=>
        <button key={p.segment_id} aria-pressed={focus===p.segment_id} onClick={()=>seek(p)}>
          {sources[i] && <img src={sources[i]} alt="" />}
          <span>{evidenceName(p)}</span>
        </button>)}</div>
    </>}
    {!frames.length && !!lines.length && <p>已整理 {lines.length} 段字幕，可按时间核对。</p>}
  </section>;
}

export default function VideoLibrary({ ready, targetEvidence, targetVideo, onAnalyzeCreator, platform, targetVersion, onReviewTask }: {
  ready: boolean; targetEvidence: Evidence | null; onAnalyzeCreator: (url: string, fresh?:boolean) => void; platform: WorkspacePlatform;
  targetVideo: string | null; targetVersion?: string; onReviewTask: (task: TaskView, title?:string, frames?:number) => void;
}) {
  const [showList,setShowList]=useState(!(targetVideo || targetEvidence));
  const [videos, setVideos] = useState<VideoView[]>([]);
  const [detail, setDetail] = useState<VideoDetail | null>(null);
  const [segments, setSegments] = useState<TranscriptSegment[]>([]);
  const [insight, setInsight] = useState<VideoInsight | null>(null);
  const [focused, setFocused] = useState<number | null>(null);
  const [chosenVersion, setChosenVersion] = useState<string | null>(null);
  const [chosenAnalysis, setChosenAnalysis] = useState<string | null>(null);
  const [mediaUrl, setMediaUrl] = useState<string | null>(null);
  const [imageUrl, setImageUrl] = useState<string | null>(null);
  const player = useRef<HTMLVideoElement>(null);
  const viewer = useRef<HTMLDivElement>(null);
  const materialList = useRef<HTMLDivElement>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [loadingList, setLoadingList] = useState(true);
  const [materialPage, setMaterialPage] = useState(0);
  const [materialFilter, setMaterialFilter] = useState<MaterialKind>('all');
  const visibleMaterials = useMemo(() => materialFilter === 'all' ? segments : segments.filter(part => materialKind(part) === materialFilter), [segments, materialFilter]);
  const [runs, setRuns] = useState<AnalysisRun[]>([]);
  const [filter, setFilter] = useState('');
  const [reviewBusy, setReviewBusy] = useState(false);
  const alive = useRef(true);
  useEffect(()=>{alive.current=true;return ()=>{alive.current=false;};},[]);
  const [panel,setPanel] = useState<'review'|'compare'|'verify'>('review');
  const [selected,setSelected] = useState('');
  const [time,setTime] = useState(0);
  const [duration,setDuration] = useState(0);
  const [following,setFollowing] = useState(false);
  const entries = useMemo(()=>insight?observations(insight):[],[insight]);
  const frames = useMemo(()=>segments.filter(s=>s.source_kind==='frame'&&s.start_ms!==null),[segments]);
  const nearest = useMemo(()=>frames.reduce<TranscriptSegment|undefined>((best,s)=>
    !best||Math.abs(s.start_ms!-time)<Math.abs(best.start_ms!-time)?s:best,undefined),[time,frames]);
  const currentSpeech = segments.find(s=>materialKind(s)==='asr'&&s.start_ms!<=time&&time<(s.end_ms??0));
  const tracking = materialFilter==='visual'?nearest:materialFilter==='caption'?undefined:currentSpeech??nearest;
  const gotoCheck=(id:string)=>{
    setSelected(id);setPanel('verify');
    document.querySelector('.evidence-nav')?.scrollIntoView({block:'nearest'});
  };
  const seekTime=(ms:number)=>{
    if(player.current) player.current.currentTime=ms/1000;
    setTime(ms);setFollowing(true);
  };
  const requestId = useRef(0);

  useEffect(() => {
    if (!ready || !showList) return;
    let active = true;
    void (async()=>{
      const list:VideoView[]=[];
      for(let page=0;active;page++){
        const data=await apiRequest<VideoView[]>('/api/library/'+platform+'/'+page);
        if(!active)return;
        list.push(...data.filter(v=>v.platform===platform));
        if(data.length<100)break;
      }
      if(active)setVideos(list);
    })().catch(err => { if (active) setError(String(err)); }).finally(() => { if (active) setLoadingList(false); });
    return () => { active = false; };
  }, [ready, platform, showList]);

  const openVideo = async (video: VideoView, destination?: Evidence, analysisVersion?: string, loaded?:VideoDetail) => {
    const request = ++requestId.current;
    setBusy(true);
    setError('');
    setFocused(null); setFollowing(false); setTime(0); setDuration(0); setPanel('review'); setSelected('');
    if (detail?.video.id !== video.id) setDetail(null);
    setInsight(null);
    setChosenAnalysis(null);
    setSegments([]);
    setMediaUrl(null);
    setImageUrl(null);
    setMaterialPage(0);
    setMaterialFilter('all');
    setRuns([]);
    try {
      const data = loaded ?? await apiRequest<VideoDetail>(`/api/videos/${video.id}`);
      if (request !== requestId.current) return;
      setDetail(data);
      if (data.video.has_media !== false) void getDesktopMediaUrl(video.id).then(url => {
        if (request === requestId.current) setMediaUrl(url);
      }).catch(() => {});
      const targetVersion = analysisVersion ?? destination?.analysis_version;
      const selectedAnalysis = targetVersion
        ? data.analyses.find(analysis => analysis.analysis_version === targetVersion)
        : destination?.transcript_version
          ? data.analyses.find(analysis => analysis.transcript_version === destination.transcript_version)
          : data.analyses[0];
      if (targetVersion && !selectedAnalysis) throw new Error('该证据对应的分析版本已不可用。');
      // Before a report exists, show the aligned material set ahead of the unedited speech archive.
      const available = data.transcript_versions;
      const version = destination?.transcript_version ?? selectedAnalysis?.transcript_version
        ?? available.find(v=>v.startsWith('joint-')) ?? available.find(v=>v.startsWith('subs-')) ?? available[0];
      setChosenVersion(version ?? null);
      const key = '/api/videos/'+video.id;
      const [subtitles,result,history] = await Promise.all([
        version ? apiRequest<TranscriptSegment[]>(key+'/transcripts/'+version) : [],
        selectedAnalysis ? apiRequest<VideoInsight>(key+'/analyses/'+selectedAnalysis.analysis_version) : null,
        selectedAnalysis ? apiRequest<AnalysisRun[]>(key+'/runs').catch(()=>[]) : [],
      ]);
      if (request !== requestId.current) return;
      setSegments(subtitles);
      if (destination) setFocused(destination.segment_id);
      if (selectedAnalysis) {
        setInsight(result);
        setChosenAnalysis(selectedAnalysis.analysis_version);
        setRuns(history.filter(run=>run.analysis_version===selectedAnalysis.analysis_version));
      }
    } catch (err) { if (request === requestId.current) setError(String(err)); }
    finally { if (request === requestId.current) setBusy(false); }
  };

  useEffect(() => {
    if (focused !== null) {
      const index = visibleMaterials.findIndex(item => item.segment_id === focused);
      if (index >= 0) setMaterialPage(Math.floor(index / MATERIALS_PER_PAGE));
    }
  }, [focused, visibleMaterials]);

  useEffect(() => {
    const id=targetEvidence?.video_id??targetVideo;
    if (!ready||!id) return;
    const request=++requestId.current;
    void apiRequest<VideoDetail>('/api/videos/'+id).then(data=>{
      if(request!==requestId.current)return;
      if(data.video.platform!==platform)throw new Error('作品来自其他平台');
      return openVideo(data.video,targetEvidence??undefined,targetVersion,data);
    }).catch(err=>{if(request===requestId.current)setError(String(err));});
    return ()=>{requestId.current++;};
  // A new target requests a fresh selection; avoid repeated requests on every render.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [targetEvidence?.video_id, targetEvidence?.segment_id, targetEvidence?.transcript_version, targetEvidence?.analysis_version, targetVideo, targetVersion, ready, platform]);

  useEffect(() => {
    if (focused !== null && segments.length) {
      const line = document.getElementById(`evidence-${focused}`);
      if (line && materialList.current) materialList.current.scrollTop = line.offsetTop;
    }
  }, [focused, materialPage, visibleMaterials]);

  useEffect(() => {
    if (!following && focused !== null) {
      const segment = segments.find(item => item.segment_id === focused);
      if (segment && segment.start_ms !== null && player.current) {
        player.current.currentTime = segment.start_ms / 1000;
      }
    }
  }, [focused, segments, mediaUrl]);

  useEffect(()=>{
    if (following && tracking) setFocused(tracking.segment_id);
  },[following,tracking]);

  useEffect(() => {
    let active = true;
    setImageUrl(null);
    if(following)return ()=>{active=false;};
    const asset = focused === null ? segments.find(item => item.asset_id) : segments.find(item => item.segment_id === focused && item.asset_id);
    if (asset?.asset_id) void getDesktopMediaUrl(asset.asset_id).then(url => { if (active) setImageUrl(url); }).catch(() => {});
    return () => { active = false; };
  }, [focused, segments, following]);

  const seekTo = (reference: Evidence) => {
    if (!detail || reference.video_id !== detail.video.id) {
      setError('该证据来自另一视频，请在相应视频详情中打开。');
      return;
    }
    if (materialFilter !== 'all' && !visibleMaterials.some(part => part.segment_id === reference.segment_id)) {
      setMaterialFilter('all');
    }
    setFollowing(false);
    setFocused(reference.segment_id);
    if (player.current) {
      player.current.pause();
      if(reference.start_ms!==null)player.current.currentTime=reference.start_ms/1000;
    }
    if (viewer.current && window.getComputedStyle(viewer.current).position !== 'sticky') viewer.current.scrollIntoView({block:'start'});
  };

  const showFirstEdit = () => {
    const refs = insight?.edit_suggestions?.[0]?.evidence ?? [];
    const anchor = refs.find(ref=>ref.source_kind==='frame') ?? refs.find(ref=>ref.start_ms!=null) ?? refs[0];
    if (anchor) seekTo(anchor);
    setPanel('compare');
    requestAnimationFrame(()=>document.getElementById('edit_suggestions-0')?.scrollIntoView({block:'center'}));
  };

  const citations = (items: Evidence[]) => {
    const link = (ref: Evidence) => <button key={ref.segment_id} aria-pressed={focused === ref.segment_id} onClick={() => seekTo(ref)}><StudioIcon name={ref.start_ms === null ? 'link' : 'time'}/>{evidenceName(ref)}</button>;
    if (!items.length) return null;
    return <>
      <div className="evidence-links">{items.slice(0, 3).map(link)}</div>
      {items.length > 3 && <details className="more-citations"><summary>其余 {items.length - 3} 条引用</summary><div className="evidence-links">{items.slice(3).map(link)}</div></details>}
    </>;
  };
  const submitReview = async () => {
    if (!detail || !chosenAnalysis) return;
    setReviewBusy(true); setError('');
    try {
      const request=requestId.current;
      const task=await apiRequest<TaskView>(`/api/videos/${detail.video.id}/analyses/${chosenAnalysis}/review`, 'POST');
      if(alive.current && request===requestId.current) onReviewTask(task,detail.video.title,frames.length);
    } catch (err) { setError(String(err)); }
    finally { setReviewBusy(false); }
  };

  const showStatements = (items: Statement[], title: string) => items.length > 0 && <section className="insight-section">
    <h3>{title}</h3>
    {items.map((item, index) => <div className="insight-claim" key={`${title}-${index}`}>
      <div>{item.text}</div>
      <p>表达主体：{item.speaker_role} · {item.creator_identity_verified ? '已核实' : '未核实上传者身份'} · {item.attribution_basis}</p>
      {citations(item.evidence)}
    </div>)}
  </section>;

  const transcriptVersion = chosenVersion;
  const visual = segments.some(item => materialKind(item) !== 'asr');
  const hasSubtitles = segments.some(item => materialKind(item) === 'asr');
  const subtitleCounts = (['embedded','ocr','asr'] as const).map(source => ({
    label:source === 'embedded'?'原片字幕':source==='ocr'?'画面字幕':'语音转写',
    count: segments.filter(s => (s.source_kind??'asr') === source).length
  })).filter(s=>s.count>0);
  const pages = Math.ceil(visibleMaterials.length / MATERIALS_PER_PAGE);
  const currentMaterial = segments.find(part => part.segment_id === focused);
  const related = entries.filter(e=>e.refs.some(r=>following
    ? r.segment_id===currentSpeech?.segment_id||r.segment_id===nearest?.segment_id : r.segment_id===focused));
  const kinds = materialKinds.slice(1).filter(([kind])=>segments.some(s=>materialKind(s)===kind)).map(([,label])=>label).join('、').replace(/、([^、]+)$/,'与$1');
  const legacy = insight?.provenance==='real_model'&&!insight.analysis_policy?.includes('grounding-v1');
  const filteredVideos = videos.filter(video => `${video.title} ${video.source_metadata?.author_name ?? ''} ${video.platform_video_id}`.toLowerCase().includes(filter.trim().toLowerCase()));
  return <section className="library-page">
    {!detail && !targetVideo && !targetEvidence && <header className="workspace-heading"><h1>作品库</h1></header>}
    {error && <div className="warning" role="alert">{error}</div>}
    {(targetVideo||targetEvidence) && <button className="text-button library-toggle" aria-expanded={showList} onClick={()=>setShowList(!showList)}><StudioIcon name="works"/>{showList?'收起目录':'作品目录'}</button>}
    <div className={'library-grid'+(!showList?' reading':'')}>
      <div className="library-list" hidden={!showList}>
        <div className="section-heading"><h2><StudioIcon name="works"/>作品目录</h2><span className="count-label">{videos.length} 条</span></div>
        {!videos.length && <p className="muted">{loadingList ? (ready ? '正在读取作品…' : '等待本地服务连接…') : `暂无${platformNames[platform]}作品。`}</p>}
        {videos.length > 1 && <div className="library-search-wrap"><StudioIcon name="search"/><input type="search" className="library-search" aria-label="搜索作品" placeholder="搜索标题或昵称" value={filter} onChange={e => setFilter(e.target.value)}/></div>}
        {!!videos.length && !filteredVideos.length && <p className="muted">没有匹配的作品。</p>}
        <div className="library-items">{filteredVideos.map(video => <button key={video.id} className={detail?.video.id === video.id ? 'library-item selected' : 'library-item'} onClick={() => void openVideo(video)} aria-pressed={detail?.video.id === video.id}>
          <span className="row-glyph"><StudioIcon name="local"/></span><span><strong title={video.title || video.platform_video_id}>{video.title || video.platform_video_id}</strong><small>{video.source_metadata?.author_name || platformNames[platform]}</small></span>
        </button>)}</div>
      </div>
      <div className="library-detail">
        {!detail && !busy && !targetVideo && !targetEvidence && <div className="work-placeholder empty"><div className="empty-mark"><StudioIcon name="mark"/></div><h2>{videos.length ? '从一条作品开始' : '这里是你的阅片台'}</h2><p>{videos.length ? '选择一条作品，查看分析和对应的原片材料。' : '完成一次素材分析后，就能在这里翻查报告和原片。'}</p>{!!filteredVideos.length && <button className="primary" onClick={() => void openVideo(filteredVideos[0])}>打开第一条作品<StudioIcon name="arrow"/></button>}</div>}
        {busy && <p className="muted work-loading" role="status">正在读取已保存的结果…</p>}
        {detail && <>
          <header className="work-header"><div className="work-meta"><span className="eyebrow">{insight?'单作品报告':'作品材料'}</span><span>{detail.video.source_metadata?.author_name && `${detail.video.source_metadata.author_name} · `}{platformNames[platform]}{insight ? ' · 已分析' : ''}</span></div>
          <h2 title={detail.video.title}>{detail.video.title?.split('#')[0].trim() || detail.video.title || detail.video.platform_video_id}</h2>
          <div className="work-toolbar">
          <details className="work-origin"><summary>来源信息</summary>
            {detail.video.title && <p>{detail.video.title}</p>}
            <p className="muted">{detail.video.source_metadata?.identifier_kind === 'preview_export' ? '预览来源标识' : '作品ID'}：{detail.video.platform_video_id}</p>
            {detail.video.source_metadata?.identifier_kind === 'preview_export' && <p className="muted">原生作品ID与作者ID未提供；本报告仅覆盖当前作品。</p>}
          </details>
          {['douyin', 'wxchannels'].includes(detail.video.platform) && <a className="text-button" href={detail.video.source_url} target="_blank" rel="noreferrer">打开原作品<StudioIcon name="external"/></a>}
          {detail.video.platform === 'wxchannels' && /^[A-Za-z0-9_.-]{1,180}@finder$/.test(detail.video.author_platform_id) && <button className="text-button" onClick={() => onAnalyzeCreator(`https://channels.weixin.qq.com/web/pages/profile?username=${encodeURIComponent(detail.video.author_platform_id)}`)}>分析这位博主</button>}
          {detail.video.platform === 'douyin' && /^MS4w[\w.-]+$/.test(detail.video.author_platform_id) && <button className="text-button" onClick={() => onAnalyzeCreator(`https://www.douyin.com/user/${detail.video.author_platform_id}`)}>分析这位博主的主页</button>}
          {platform!=='local' && detail.video.source_url.startsWith('https://') &&
            <button className="text-button" onClick={()=>onAnalyzeCreator(detail.video.source_url,true)}>强制重新分析<StudioIcon name="arrow"/></button>}
          </div>
          <details className="file-panel" key={detail.video.id}><summary>版本与导出</summary><div className="work-exports">
          {detail.analyses.length > 1 && <label>版本 <select aria-label="分析版本" value={chosenAnalysis ?? ''} onChange={e => void openVideo(detail.video, undefined, e.target.value)}>
            <option hidden value="">请选择</option>{detail.analyses.map((item,i) => <option value={item.analysis_version} key={item.analysis_version}>{i === 0 ? '最新 · ' : ''}{item.model_id} · {item.created_at?localDate(item.created_at):item.analysis_version}</option>)}
          </select></label>}
          {chosenAnalysis && (['md','json'] as const).map(fmt => <button key={fmt} className="plain" onClick={() => void exportTextFile(`/api/videos/${detail.video.id}/analyses/${chosenAnalysis}/export/${fmt}`).catch(err => setError(String(err)))}>导出{fmt === 'md' ? 'Markdown' : 'JSON'}报告</button>)}
          </div></details></header>
          {legacy && <section className="review-upgrade">
            <span>用已有材料补充选题证据和试改建议，保留原版本。</span>
            <button className="primary" disabled={reviewBusy || busy} onClick={() => void submitReview()}>{reviewBusy ? '加入队列中…' : '生成传播复盘'}</button>
          </section>}
          <div className="review-layout"><div className="report-content">
          {!busy && !insight && segments.length>0 && <CollectedMaterials items={segments} focus={focused} seek={seekTo}/>}
          {!busy && !insight && !segments.length && <p className="muted">暂无可核对的字幕或取样画面。</p>}
          {insight && <nav className="evidence-nav" aria-label="分析视图">
            <button aria-pressed={panel==='review'} onClick={()=>setPanel('review')}>内容复盘</button>
            <button aria-pressed={panel==='compare'} onClick={()=>setPanel('compare')}>创作建议</button>
            <button aria-pressed={panel==='verify'} onClick={()=>setPanel('verify')}>核对与修正</button>
          </nav>}
          {panel==='review' && insight?.audio_profile && <AudioProfile audio={insight.audio_profile}/>}
          {panel==='compare' && <Comparison entries={entries} citations={citations} onVerify={gotoCheck}/>}
          {insight&&chosenAnalysis&&<div hidden={panel!=='verify'}><VerificationDesk key={detail.video.id+chosenAnalysis}
            path={'/api/videos/'+detail.video.id+'/analyses/'+chosenAnalysis+'/verification'} entries={entries} segments={segments}
            selected={selected} select={setSelected} focused={focused} citations={citations}/></div>}
          {panel==='review' && insight?.propagation && <PropagationReview review={insight.propagation} citations={citations} suggestion={insight.edit_suggestions?.[0]?.action} compare={showFirstEdit}/>}

          {panel==='review' && insight && <details className="insight-archive" open={!insight.propagation}>
            <summary>内容摘要与制作观察</summary>
          <div className="insight-overview">
            <h3>作品摘要 {insight.provenance === 'test_fixture' && <span>测试替身结果</span>}</h3>
            {(insight.analysis_basis === 'visual_and_caption' || insight.analysis_basis === 'multimodal') && <p className="muted">依据：{kinds} · {insight.visual_scope}</p>}
            {insight.sampling?.base_fps && <p className="muted">基础 {insight.sampling.base_fps} 帧/秒 · 实际 {insight.sampling.selected_frames} 帧 · 连续帧窗口 {insight.sampling.dense_windows} 处</p>}
            <p>{insight.summary}</p>
            <p className="muted">领域：{insight.primary_domain} · 主题：{insight.secondary_topics.join('、') || '未归类'} · 类型：{insight.content_format}</p>
            {citations(insight.summary_evidence)}
          </div>
          {showStatements(insight.key_claims, '重要观点')}
          {showStatements(insight.explicitly_stated_preferences, '偏好表达（主体须核实）')}
          {!!runs.length && <details className="insight-section"><summary>本版本分析用量与执行记录</summary>
            <p className="muted">请求 {runs.reduce((sum, run) => sum + (run.metrics.requests ?? 0), 0)} 次 · 已报告输入 {runs.reduce((sum, run) => sum + (run.metrics.prompt_tokens ?? 0), 0).toLocaleString()} token · 输出 {runs.reduce((sum, run) => sum + (run.metrics.completion_tokens ?? 0), 0).toLocaleString()} token</p>
            <p className="muted">未返回用量的请求 {runs.reduce((sum, run) => sum + (run.metrics.unreported_requests ?? (run.metrics.usage_reported ? 0 : run.metrics.requests ?? 0)), 0)} 次；这些请求不计入已知token小计，实际套餐扣减以官方用量为准。</p>
            {runs.map(run => <p className="muted" key={run.id}>{run.model_id} · {run.status}{run.error_code ? ` · ${run.error_code}` : ''}</p>)}
          </details>}
          {!!insight?.visual_observations?.length && <section className="insight-section"><h3>画面与制作观察</h3>
            {insight.visual_observations.map((item, index) => <div className="insight-claim" key={index}>
              <strong>{visualCategoryLabels[item.category] ?? item.category}</strong><p>{item.text}</p>
              {citations(item.evidence)}
            </div>)}
          </section>}
          </details>}
          </div><aside className="review-source" ref={viewer} aria-label="原片核对">
          <div className="source-heading"><strong><StudioIcon name="monitor"/>原片核对</strong><span>{segments.length} 项材料</span></div>
          {(mediaUrl || imageUrl) && <div className={mediaUrl ? 'source-monitor has-video' : 'source-monitor'}>
          {mediaUrl && <video ref={player} className="video-player" controls preload="metadata" src={mediaUrl}
            onLoadedMetadata={e=>{const v=e.currentTarget;if(Number.isFinite(v.duration))setDuration(Math.round(v.duration*1000));
              if(currentMaterial?.start_ms!=null)v.currentTime=currentMaterial.start_ms/1000;}}
            onPlay={()=>setFollowing(true)} onTimeUpdate={e=>setTime(Math.round(e.currentTarget.currentTime*1000))}
            onSeeked={e=>{const t=e.currentTarget.currentTime*1000;setTime(Math.round(t));
              if(currentMaterial?.start_ms==null||Math.abs(t-currentMaterial.start_ms)>60)setFollowing(true);}} aria-label="本地视频证据播放" />}
          {imageUrl && (mediaUrl?<details className="still-preview"><summary>查看对应静帧</summary><img className="source-image" src={imageUrl} alt="当前引用的画面"/></details>:<img className="source-image" src={imageUrl} alt="当前引用的原图或视频抽样画面"/>)}
          </div>}
          {mediaUrl&&<Timeline segments={segments} time={time} duration={duration} entries={entries} seek={seekTime} related={related} onVerify={gotoCheck}/>}
          {!mediaUrl&&!!related.length&&<div className="study-jump">{related.map(r=><button className="plain" key={r.id} onClick={()=>gotoCheck(r.id)}>{r.title} ↗</button>)}</div>}
          {currentMaterial && <div className="current-material"><strong>{evidenceName(currentMaterial)}</strong><p>{currentMaterial.text}</p></div>}
          {!mediaUrl && !imageUrl && <p className="muted">当前没有可预览的本地媒体。</p>}
          <div className="section-heading transcript-heading"><h2>{visual ? kinds+'材料' : '带时间戳的字幕'}</h2>
            {transcriptVersion && hasSubtitles && <span><button className="plain" onClick={() => void exportTextFile(`/api/videos/${detail.video.id}/subtitles/${transcriptVersion}/srt`).catch(err => setError(String(err)))}>导出SRT</button>
              <button className="plain" onClick={() => void exportTextFile(`/api/videos/${detail.video.id}/subtitles/${transcriptVersion}/vtt`).catch(err => setError(String(err)))}>导出VTT</button></span>}
          </div>
          {hasSubtitles && <div className="subtitle-sources">{subtitleCounts.map(x=><span key={x.label}>{x.label} {x.count} 段</span>)}</div>}
          {visual && <div className="material-filters segmented" role="group" aria-label="材料类型">{materialKinds.filter(([kind]) => kind === 'all' || segments.some(part => materialKind(part) === kind)).map(([kind, label]) => <button key={kind} aria-pressed={kind === materialFilter} onClick={() => { setMaterialFilter(kind); setMaterialPage(0); if (materialList.current) materialList.current.scrollTop = 0; }}>{label}</button>)}</div>}
          <div ref={materialList} className="material-list" tabIndex={visibleMaterials.length ? 0 : undefined} role="region" aria-label="原片材料列表">
          {visibleMaterials.length === 0 ? <p className="muted">暂无可显示的材料。</p> : visibleMaterials.slice(materialPage * MATERIALS_PER_PAGE, (materialPage + 1) * MATERIALS_PER_PAGE).map(part => <div key={part.segment_id} id={`evidence-${part.segment_id}`} className={'transcript-line'+(focused===part.segment_id?' focused':'')+(following&&(currentSpeech===part||nearest===part)?' playing':'')}>
            <button className="text-button" aria-pressed={focused === part.segment_id} onClick={() => seekTo(part)}>{part.source_kind === 'image' ? '原图' : part.source_kind === 'caption' ? '文案' : part.source_kind === 'frame' ? `画面 ${seconds(part.start_ms)}` : `${seconds(part.start_ms)}–${seconds(part.end_ms)}`}</button><p>{part.text}</p><small>{part.source_kind==='ocr'?'画面识别':part.source_kind==='embedded'?'原片字幕':materialKind(part)==='asr'?'语音转写':'#'+part.segment_id}</small>
          </div>)}
          </div>
          {pages > 1 && <div className="material-pagination"><button className="plain icon-button" aria-label="上一页材料" disabled={materialPage === 0} onClick={() => { setMaterialPage(value => value - 1); if (materialList.current) materialList.current.scrollTop = 0; }}><StudioIcon name="chevron"/></button><span>{materialPage + 1} / {pages}</span><button className="plain icon-button" aria-label="下一页材料" disabled={materialPage + 1 >= pages} onClick={() => { setMaterialPage(value => value + 1); if (materialList.current) materialList.current.scrollTop = 0; }}><StudioIcon name="chevron"/></button></div>}
          {transcriptVersion && <details className="version-note"><summary>版本信息</summary>{transcriptVersion}</details>}
          </aside></div>
        </>}
      </div>
    </div>
  </section>;
}
