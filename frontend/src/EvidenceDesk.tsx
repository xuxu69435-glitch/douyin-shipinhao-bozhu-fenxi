import { useEffect, useMemo, useState } from 'react';
import { apiRequest, exportTextFile, mechanismLabels, type Evidence, type TranscriptSegment, type VideoInsight } from './api';
import './evidence.css';

const dimensions = {speech_visual:'口播与画面', subtitle:'转写与画面字幕', caption_content:'文案与内容', tone:'措辞与表情', opening_ending:'首尾呼应'};
const states = {aligned:'相互印证', contrast:'存在差异', uncertain:'需确认'};
const grades = {supported:'充分支持', partial:'部分支持', unsupported:'证据不符', corrected:'人工修正', unrated:'待核验'};
type Grade = keyof typeof grades;
type Annotation = { id:number; target:string; verdict:Grade; note:string; segment_ids:number[]; created_at:string };
export type Entry = { id:string; title:string; text:string; refs:Evidence[]; detail?:string; verify?:string; contrast?:boolean };

export function observations(a: VideoInsight): Entry[] {
  const rows:Entry[] = [];
  a.cross_checks?.forEach((x,i)=>rows.push({id:'cross_checks-'+i,title:dimensions[x.dimension]+' · '+states[x.verdict],
    text:x.text, refs:x.evidence,contrast:x.verdict==='contrast'}));
  a.edit_suggestions?.forEach((x,i)=>rows.push({id:'edit_suggestions-'+i,title:'试改方案 '+(i+1),text:x.issue,detail:x.action,verify:x.verification,refs:x.evidence}));
  a.secondary_topics.forEach((t,i)=>rows.push({id:'topic-'+i,title:'选题',text:t,refs:a.topic_evidence?.find(x=>x.topic===t)?.evidence??[]}));
  a.propagation?.mechanisms.forEach((x,i)=>rows.push({id:'mechanisms-'+i,title:mechanismLabels[x.stage],text:x.moment,detail:x.explanation,refs:x.evidence}));
  const groups = {visual_observations:'画面观察',key_claims:'重要观点',explicitly_stated_preferences:'偏好表达',discussed_entities:'讨论对象'};
  for (const key of Object.keys(groups) as (keyof typeof groups)[]) {
    a[key]?.forEach((x,i)=>rows.push({id:key+'-'+i,title:groups[key],text:x.text,refs:x.evidence}));
  }
  rows.push({id:'summary',title:'作品摘要',text:a.summary,refs:a.summary_evidence});
  return rows;
}

type Props = {
  path:string; entries:Entry[]; focused:number|null; segments:TranscriptSegment[];
  citations:(items:Evidence[])=>React.ReactNode; select:(s:string)=>void; selected:string;
};
export function VerificationDesk({path,entries,focused,segments,citations,selected,select}:Props) {
  const [labels,setLabels]=useState<Annotation[]>([]);
  const [ready,setReady]=useState(false);
  const [error,setError]=useState('');
  const [saving,setSaving]=useState(false);
  const [note,setNote]=useState('');
  const [grade,setGrade]=useState<Grade>('unrated');
  const [ids,setIds]=useState<number[]>([]);
  const row=entries.find(x=>x.id===selected)??entries[0];
  useEffect(()=>{
    let current=true;
    void apiRequest<Annotation[]>(path).then(data=>{if(current){setLabels(data);setReady(true);}})
      .catch(err=>{if(current)setError(String(err));});
    return ()=>{current=false;};
  },[path]);
  const latest=useMemo(()=>new Map(labels.map(l=>[l.target,l])),[labels]);
  const prior=latest.get(row.id);
  const done=entries.filter(e=>latest.has(e.id)&&latest.get(e.id)?.verdict!=='unrated').length;
  const count=(grade:Grade)=>entries.filter(e=>latest.get(e.id)?.verdict===grade).length;
  const supported=count('supported'), partial=count('partial'), unsupported=count('unsupported');
  const rated=supported+partial+unsupported;
  const history=labels.filter(x=>x.target===row.id).reverse();
  useEffect(()=>{
    setNote(prior?.note??''); setIds(prior?.segment_ids??[]);
    setGrade(prior?.verdict??'unrated');
  },[row,prior]);
  const save=async()=>{
    setSaving(true); setError('');
    try {
      setLabels(await apiRequest<Annotation[]>(path,'POST',{target:row.id,verdict:grade,note:note.trim(),segment_ids:ids}));
    } catch(err) { setError(String(err)); }
    finally {setSaving(false);}
  };
  const next=entries.find(x=>x.id!==row.id&&(!latest.has(x.id)||latest.get(x.id)?.verdict==='unrated'));
  return <section className="verify-desk">
    <div className="verify-count"><b>已核验 {done} / {entries.length}</b>
      <button className="plain" onClick={()=>void exportTextFile(path+'/export').catch(err=>setError(String(err)))}>导出核验 JSON</button></div>
    <progress value={done} max={entries.length}/>
    {ready&&<details className="sample-notes">
      <summary>引用覆盖 {entries.filter(e=>e.refs.length>0).length}/{entries.length} · 充分支持率 {rated?(100*supported/rated).toFixed(1)+'%':'待核验'}</summary>
      <p>充分支持 {supported} · 部分支持 {partial} · 证据不符 {unsupported} · 人工修正 {count('corrected')}</p>
      <small>分母为前三类的最新判断，共 {rated} 项。修正和未评条目单列。有引用不代表结论正确。</small>
    </details>}
    <label>核验条目<select aria-label="核验条目" value={row.id} onChange={e=>select(e.target.value)}>
      {entries.map((x,i)=><option key={x.id} value={x.id}>{i+1} · {x.title} · {x.text.slice(0,24)} · {grades[latest.get(x.id)?.verdict??'unrated']}</option>)}
    </select></label>
    <article className="check-entry"><strong>{row.title}</strong><p>{row.text}</p>{row.detail&&<p>{row.detail}</p>}
      {row.verify&&<p>{row.verify}</p>}
      {row.refs.length?citations(row.refs):<p className="muted">当前版本没有逐题证据，可在原片中选择材料补充。</p>}
    </article>
    <fieldset disabled={saving||!ready}><legend>你的判断</legend>
      <div className="grade-row">{(Object.keys(grades) as Grade[]).map(x=><button className="plain" key={x} aria-pressed={grade===x} onClick={()=>setGrade(x)}>{grades[x]}</button>)}</div>
      <textarea rows={3} maxLength={1200} aria-label="核验备注" placeholder="记录差异、修改后的描述或判断依据" value={note} onChange={e=>setNote(e.target.value)}/>
      <div className="grade-row">
        {ids.map(n=><button className="plain" key={n} title="移除这条材料" onClick={()=>setIds(ids.filter(x=>x!==n))}>#{n} ×</button>)}
        <button className="plain" disabled={focused===null||ids.includes(focused)||ids.length>=12} onClick={()=>focused!==null&&setIds([...ids,focused])}>
          {focused===null?'先在原片中选择材料':'关联材料 #'+focused}</button>
      </div>
      <div className="verify-count"><button className="primary" disabled={grade==='corrected'&&!note.trim()&&!ids.length} onClick={()=>void save()}>{saving?'保存中…':'保存核验'}</button>
        {next&&<button className="plain" onClick={()=>select(next.id)}>下一条待核验 →</button>}</div>
    </fieldset>
    {error&&<p className="warning" role="alert">{error}</p>}
    <small>核验记录仅存本机，按分析版本保存。切换条目前请先保存。</small>
    {!!history.length&&<section aria-live="polite"><h4>修订历史 · {history.length}</h4>{history.map(item=><article className="annotation" key={item.id}>
      <b>{grades[item.verdict]}</b> · {new Date(item.created_at+'Z').toLocaleString()}<p>{item.note}</p>
      {citations(segments.filter(s=>item.segment_ids.includes(s.segment_id)))}</article>)}</section>}
  </section>;
}

export function Comparison({entries,citations,onVerify}:{entries:Entry[];citations:Props['citations'];onVerify:(s:string)=>void}) {
  return <section className="compare-desk">
    {(['cross_checks','edit_suggestions','topic'] as const).map((group,k)=>{
      const items=entries.filter(r=>r.id.startsWith(group+'-'));
      return <section key={group}><h3>{['内容对照','创作试改','逐题证据'][k]} <small>{items.length}</small></h3>
        {!items.length&&<p className="muted">此版本没有可展示的条目。</p>}
        {items.map(r=><article id={r.id} className={'check-entry'+(r.contrast?' conflict':'')} key={r.id}>
          <strong>{r.title}</strong><p>{r.text}</p>
          {r.detail&&<p><b>试改　</b>{r.detail}</p>}{r.verify&&<p><b>验证　</b>{r.verify}</p>}
          {r.refs.length?citations(r.refs):<small>未提供独立的选题引用</small>}
          <button className="text-button" onClick={()=>onVerify(r.id)}>核验此条 →</button>
        </article>)}</section>;
    })}
  </section>;
}

function timecode(t:number) {
  return Math.floor(t/60000)+':'+(Math.floor(t/100)%600/10).toFixed(1).padStart(4,'0');
}
export function Timeline({segments,entries,time,duration,seek,related,onVerify}:{
  segments:TranscriptSegment[];entries:Entry[];time:number;duration:number;seek:(t:number)=>void; related:Entry[];onVerify:(s:string)=>void;
}) {
  const lanes=useMemo(()=>{
    const markers=(prefix:string)=>entries.filter(e=>e.id.startsWith(prefix)).flatMap(e=>e.refs.map(r=>({...r,text:e.title})));
    return [segments.filter(s=>['asr','embedded','ocr'].includes(s.source_kind??'asr')),segments.filter(s=>s.source_kind==='frame'),
      markers('mechanisms-'),markers('cross_checks-')].map(g=>g.filter(x=>x.start_ms!==null));
  },[entries,segments]);
  if (!duration) return null;
  const pct=(t:number)=>Math.min(100,t*100/duration)+'%';
  const spoken=lanes[0].find(s=>s.start_ms!<=time&&time<(s.end_ms??0));
  return <div className="time-desk">
    <div className="time-row"><time>{timecode(time)}</time><input type="range" aria-label="多模态时间轴" min="0" max={duration} step={1} value={Math.min(time,duration)} onChange={e=>seek(Number(e.target.value))}/><time>{timecode(duration)}</time></div>
    {lanes.map((lane,i)=>!!lane.length&&<div className="track" key={i}><span>{['字幕','画面','结构','对照'][i]}</span>
      <div className={'track-body track-'+i} onClick={e=>{const r=e.currentTarget.getBoundingClientRect();seek((e.clientX-r.left)*duration/r.width);}}>
        {lane.map((r,n)=><i key={n} title={timecode(r.start_ms!)+' '+r.text} style={{left:pct(r.start_ms!),width:r.end_ms?pct(r.end_ms-r.start_ms!):undefined}}
          onClick={e=>{e.stopPropagation();seek(r.start_ms!);}}/>)}<em style={{left:pct(time)}}/></div></div>)}
    {spoken&&<div className="live-subtitle">{spoken.text}</div>}
    {related.length>0&&<div className="related-items">{related.map(r=><button key={r.id} className="plain" title={r.text} onClick={()=>onVerify(r.id)}>{r.title} ↗</button>)}</div>}
  </div>;
}
