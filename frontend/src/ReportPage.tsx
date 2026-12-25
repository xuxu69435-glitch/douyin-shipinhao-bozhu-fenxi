import { useEffect, useState } from 'react';
import {
  apiRequest, exportTextFile, localDate, visualCategoryLabels, mechanismLabels,
  type CreatorReport, type Evidence, type ReportMeta, type ReportRow, type TaskView,
} from './api';
import { StudioIcon } from './StudioIcons';

function Breakdown({ title, items, onEvidence }: { title: string; items: ReportRow[]; onEvidence: (ref: Evidence) => void }) {
  const [all,setAll] = useState(false);
  const shown = all ? items : items.slice(0,4);
  return <section className="report-section">
    <h2>{title}</h2>
    {items.length === 0 ? <p className="muted">暂无可支持的结论。</p> : shown.map(item => <div className="metric-row" key={item.name}>
      <strong>{item.name}</strong><div className="metric-bar"><span style={{ width: `${Math.min(item.percentage, 100)}%` }} /></div>
      <span>{item.count}条 · {item.percentage}%</span>
      {title==='选题倾向' && <small className="muted">{item.supported_works === undefined ? '旧版使用摘要举例，请生成新版报告核对逐题证据。' : '逐题引用覆盖 '+item.supported_works+'/'+item.count+' 条作品'+(item.supported_works < item.count ? ' · 其余需从单作品升级分析' : '')}</small>}
      <div className="metric-evidence">{(title==='选题倾向' && item.supported_works === undefined ? [] : item.evidence.slice(0,1)).map((ref: Evidence, i) =>
        <button className="plain" key={`${ref.video_id}-${i}`} onClick={() => onEvidence(ref)}>查看{ref.source_kind === 'image' ? '原图' : ref.source_kind === 'caption' ? '文案' : ref.source_kind === 'frame' ? '画面' : '字幕'}证据 {i + 1}{ref.start_ms !== null ? `（${(ref.start_ms / 1000).toFixed(2)}秒）` : ''}</button>
      )}
        {item.evidence.length>1 && !(title==='选题倾向' && item.supported_works===undefined) &&
          <details><summary>另 {item.evidence.length-1} 处</summary>
            {item.evidence.slice(1).map((ref,i)=><button className="plain" key={i} onClick={()=>onEvidence(ref)}>
              {ref.source_kind==='caption'?'文案':['asr','embedded','ocr'].includes(ref.source_kind??'asr')?'字幕':'画面'} {i+2}{ref.start_ms!==null?' · '+(ref.start_ms/1000).toFixed(2)+'秒':''}
            </button>)}
          </details>}
      </div>
    </div>)}
    {items.length>4 && <button className="text-button" onClick={()=>setAll(!all)}>{all?'收起':'查看全部 '+items.length+' 项'}</button>}
  </section>;
}

type Jump = (ref: Evidence) => void;
function Patterns({title,rows,original,onEvidence}:{title:string;rows:ReportRow[];original?:ReportRow[];onEvidence:Jump}) {
  const [all, setAll] = useState(false);
  const repeated = rows.filter(x=>x.count>1);
  const top = repeated.length ? repeated : rows;
  const visible = all ? rows : top.slice(0,4);
  return <section className="patterns">
    {title==='选题倾向' && <p className="muted">按作品统计，同一条作品可以涉及多个选题。</p>}
    {visible.map(row=><details className="pattern" key={row.name}>
      <summary><b>{row.name}</b><span>{row.count} 条 · {row.percentage}%</span>
        <i><i style={{width:row.percentage+'%'}}/></i></summary>
      <p>{row.labels?.join('、')}</p>
      <div className="evidence-links">{row.evidence.map((ref,i)=>
        <button key={ref.video_id} onClick={()=>onEvidence(ref)}>例 {i+1} · {ref.start_ms!=null?(ref.start_ms/1000).toFixed(1)+' 秒':ref.source_kind==='image'?'原图':'文案'}</button>)}
      </div>
      {title==='选题倾向' && row.evidence.length<row.count && <small>其中 {row.count-row.evidence.length} 条缺少逐题证据。</small>}
    </details>)}
    {(all || rows.length>visible.length) && <button className="text-button" onClick={()=>setAll(!all)}>{all?'收起分组':`查看全部 ${rows.length} 组`}</button>}
    {!!original?.length && <details className="raw-labels"><summary>原始标签与逐条引用 · {original.length} 项</summary>
      <Breakdown title={title} items={original} onEvidence={onEvidence}/></details>}
  </section>;
}

function Sample({report:r}:{report:CreatorReport}) {
  const q=r.quality, d=r.published_range, s=r.sample;
  return <details className="sample-notes">
    <summary>分析范围 · {s.analyzed_count} 条作品</summary>
    {q && <p>引用覆盖 {q.cited}/{q.total} · {q.rated?'人工充分支持率 '+((q.support_rate??0)*100).toFixed(1)+'%':'待人工核验'}</p>}
    <p>采集 {s.collected_count} 条 · 有效 {s.analyzed_count} 条 · 失败 {s.failed_count} 条
    {d&&` · ${d.dated} 条有发布日期（${d.first} 至 ${d.last}）`}</p>
    {!!s.visual_analyzed_count&&<p>共分析 {s.visual_analyzed_count} 条画面，其中 {s.multimodal_analyzed_count??0} 条结合字幕，{s.no_speech_visual_count??0} 条无有效语音，由画面补充。</p>}
    {q&&<><p>充分支持 {q.supported} · 部分支持 {q.partial} · 证据不符 {q.unsupported} · 人工修正 {q.corrected} · 待核验 {q.unrated}</p>
      <small>有引用不等于结论正确。充分支持率只统计前三类最新判断，共 {q.rated} 项。可在单作品的「核对与修正」中逐项核对。</small></>}
  </details>;
}

export default function ReportPage({ ready, tasks, initialTaskId, onEvidence }: { ready: boolean; tasks: TaskView[]; initialTaskId: string; onEvidence: (ref: Evidence) => void }) {
  const [taskId, setTaskId] = useState(initialTaskId);
  const [reportList, setReportList] = useState<ReportMeta[]>([]);
  const [reportId, setReportId] = useState<string>('');
  const [report, setReport] = useState<CreatorReport | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [section,setSection] = useState('主要领域');
  const creators = tasks.filter(task => task.source_kind === 'profile' && task.status==='completed');
  const selectedCreator = creators.find(task => task.id === taskId);

  useEffect(() => {
    if (!taskId && creators.length) setTaskId(creators[0].id);
  }, [taskId, creators]);

  useEffect(() => {
    if (!ready || !taskId) return;
    let active = true;
    setSection('主要领域');
    setReport(null);
    setReportList([]);
    setReportId('');
    setError('');
    setLoading(true);
    void apiRequest<ReportMeta[]>(`/api/tasks/${taskId}/reports`).then(items => {
      if (!active) return;
      setReportList(items);
      setReportId(items[0]?.id ?? '');
    }).catch(err => { if (active) setError(String(err)); }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [ready, taskId]);

  useEffect(() => {
    if (!ready || !reportId) { setReport(null); return; }
    let active = true;
    setReport(null);
    setError('');
    void apiRequest<CreatorReport>(`/api/reports/${reportId}`).then(data => {
      if (active) setReport(data);
    }).catch(err => { if (active) setError(String(err)); });
    return () => { active = false; };
  }, [ready, reportId]);

  const build = async () => {
    if (!taskId) return;
    setBusy(true);
    setError('');
    try {
      const built = await apiRequest<ReportMeta>(`/api/tasks/${taskId}/reports/build`, 'POST');
      if (built.id === reportId) {
        setReport(await apiRequest<CreatorReport>(`/api/reports/${built.id}`));
      } else {
        setReportId(built.id);
        setReportList(await apiRequest<ReportMeta[]>(`/api/tasks/${taskId}/reports`));
      }
    } catch (err) { setError(String(err)); }
    finally { setBusy(false); }
  };

  return <section className="report-page">
    <header className="workspace-heading">
    <h1>{selectedCreator?.creator_name ? `${selectedCreator.creator_name}的内容报告` : '博主内容报告'}</h1></header>
    <div className="report-controls">
      <label>分析任务 <select disabled={busy} aria-label="分析任务" value={taskId} onChange={event => setTaskId(event.target.value)}>
        {creators.length === 0 && <option value="">暂无博主任务</option>}
        {creators.map(task => <option key={task.id} value={task.id} title={task.source_url}>{task.creator_name || task.source_url.slice(0, 50)} · {localDate(task.created_at).slice(5)}</option>)}
      </select></label>
      <button className={report?'text-button':'primary'} disabled={!taskId || busy || !ready} onClick={() => void build()}>{busy ? '核查证据中…' : report?'更新报告':'从已有视频生成报告'}</button>
      {reportList.length > 1 && <label>历史版本 <select disabled={busy} value={reportId} onChange={event => setReportId(event.target.value)}>
        {reportList.map(meta => <option key={meta.id} value={meta.id}>{meta.created_at?localDate(meta.created_at):meta.report_version}</option>)}
      </select></label>}
      {report && <details className="file-panel"><summary>导出报告</summary>
        <div className="work-exports">{(['md','json'] as const).map(fmt=><button className="plain" key={fmt} onClick={()=>void exportTextFile('/api/reports/'+reportId+'/export/'+fmt).catch(err=>setError(String(err)))}>{fmt==='md'?'Markdown':'JSON'}</button>)}</div>
      </details>}
    </div>
    {error && <div className="warning" role="alert">{error}</div>}
    {!report && !error && <div className="empty report-empty"><StudioIcon name="report"/><strong>{loading || reportId || busy ? '正在读取报告…' : '还没有可查看的报告'}</strong>
      {!loading && !reportId && !busy && <p>{creators.length ? '选定博主后，可以从已有且通过证据核查的作品分析生成报告。' : '先在任务中心完成一次博主主页分析。'}</p>}</div>}
    {report && <>
      {report.provenance==='test_fixture' && <div className="warning">测试数据 · 不代表真实分析</div>}
      <section className="report-summary"><h2>报告摘要</h2><p>{report.summary}</p>
        {report.sample.failed_count>0 && <b>另有 {report.sample.failed_count} 条处理失败，未计入样本。</b>}
        <Sample report={report}/>
      </section>
      {report.patterns && <div className="creator-overview">
        {([['主要领域',report.patterns.domains],['选题倾向',report.patterns.topics],['内容形式',report.patterns.formats]] as const).map(([title,items])=>{
          const row=items[0];
          return <button key={title} aria-label={title} aria-pressed={section===title} onClick={()=>setSection(title)}>
            <span>{title}<StudioIcon name="arrow"/></span><strong title={row?.name}>{row?.name || '暂无数据'}</strong>
            <small>{row?.count ?? 0} / {report.sample.analyzed_count} 条作品</small></button>;
        })}
      </div>}
      <nav className="evidence-nav breakdown-nav" aria-label="报告内容">
        {report.patterns && <strong>{section}</strong>}
        {[...(report.patterns?[]:['主要领域','选题倾向']),'传播复盘','更多观察'].map(name=><button key={name} aria-pressed={section===name} onClick={()=>setSection(name)}>{name}</button>)}
      </nav>
      {section==='传播复盘' && !report.propagation_coverage && <p className="muted">这批作品还没有传播复盘。</p>}
      {section==='传播复盘' && !!report.propagation_coverage && <section className="report-section">
        <h2>传播复盘与例证</h2><p className="muted">覆盖 {report.propagation_coverage} / {report.sample.analyzed_count} 条有效作品。下列计数表示有材料线索的作品数；实际效果仍待数据核实。</p>
        {report.propagation_examples?.map(group => <details className="creator-mechanisms" key={group.stage}>
          <summary>{mechanismLabels[group.stage]} · {group.work_count} 条有线索</summary>
          {group.examples.map((item,i) => <article className="insight-claim" key={i}>
            <strong>{item.title || '作品'}</strong><div>{item.moment}</div><p>{item.explanation}</p>
            <details><summary>如何验证</summary><p>{item.verification}</p></details>
            <div className="evidence-links">{item.evidence.map(ref => <button key={ref.segment_id} onClick={() => onEvidence(ref)}>材料 #{ref.segment_id}{ref.start_ms !== null ? ` · ${(ref.start_ms / 1000).toFixed(1)} 秒` : ''}</button>)}</div>
          </article>)}
        </details>)}
      </section>}
      {['主要领域','选题倾向','内容形式'].includes(section) && (report.patterns ?
        <Patterns key={reportId+section} title={section} onEvidence={onEvidence}
          rows={section==='主要领域'?report.patterns.domains:section==='选题倾向'?report.patterns.topics:report.patterns.formats}
          original={section==='主要领域'?report.main_directions:section==='选题倾向'?report.topic_tendencies:undefined}/>
        : <Breakdown key={section} title={section} items={section==='主要领域'?report.main_directions:report.topic_tendencies} onEvidence={onEvidence}/>)}
      {section==='更多观察' && <>
      <Breakdown title="高频讨论对象" items={report.frequently_discussed_entities} onEvidence={onEvidence}/>
      {!!report.visual_observations?.length && <details className="report-section"><summary>画面与制作观察（{report.visual_observations.length}条，按作品）</summary>
        <div style={{maxHeight: 480, overflowY: 'auto'}}>{report.visual_observations.map((item, i) => <div className="insight-claim" key={i}>
          <strong>{visualCategoryLabels[item.category] ?? item.category}</strong><p>{item.text}</p>
          <div className="evidence-links">{item.evidence.map((ref, index) => <button key={index} onClick={() => onEvidence(ref)}>查看{ref.source_kind === 'image' ? '原图' : '画面'} {ref.start_ms !== null ? `${(ref.start_ms / 1000).toFixed(2)}秒` : ''}</button>)}</div>
        </div>)}</div>
      </details>}
      <section className="report-section"><h2>公开表达的偏好</h2>
        {report.creator_preferences_verified.length === 0 && <p className="muted">当前没有经过独立身份核实、可归属于博主本人的偏好证据。</p>}
        {report.creator_preferences_verified.map((value, i) => <p key={i}>{value.text}</p>)}
        <p className="muted">其他主体或身份不明的偏好表达：{report.preferences_not_attributed_to_creator.length}条。完整来源见JSON报告。</p>
      </section>
      <section className="report-section"><h2>主营业务</h2><p className="muted">{report.business_claim ?? '公开证据不足，暂不推断。'}</p></section>
      </>}
    </>}
  </section>;
}
