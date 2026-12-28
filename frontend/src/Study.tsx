import {useEffect,useState} from 'react';
import {apiRequest,exportTextFile,localDate} from './api';
import AudioProfile, {type SoundProfile} from './AudioProfile';

const arms=['A','F','M'] as const;
type Arm=typeof arms[number];
type Entry={id:string;utc:string;status:string};
type Pair={pp:number|null;p_exact:number|null;gain:number;loss:number};
type Count={n:number;correct:Record<Arm,number>;pct:Record<Arm,number>;AM:Pair;FM:Pair;AF:Pair};
type Answer={choice:number;hit:boolean;reason:string};
type Run=Entry & {
  phase:string;done:number;error?:string;settings?:{model:string};
  samples:{code:string;title:string;platform:string;frames:number;source:number;answer:number;options:number[]}[];
  results:({code:string;audio?:SoundProfile}&Partial<Record<Arm,Answer>>)[];
  stats?:Record<string,Count>;excluded:{reason:string;source:number}[];
  sources:{source:number;collected:number;kind:string;platform:string}[];
};
const active=['queued','running','pausing','cancelling'];
const state:Record<string,string>={running:'运行中',queued:'排队中',blocked:'需要处理',failed:'执行失败',completed:'已完成',paused:'已暂停',pausing:'正在暂停',cancelling:'正在取消',cancelled:'已取消'};
const stage:Record<string,string>={audio:'重转写与音乐检测',A:'原始转写匹配',F:'筛选后匹配',M:'多模态匹配',saved:'保存配对数据',finished:'统计完成'};
const groups:Record<string,string>={all:'全部作品',raw_nonempty:'原始转写非空',kept_nonempty:'筛选后非空',empty_raw:'原始转写为空',music:'检测到音乐 ≥ 0.96 秒',speech_detected:'检测讲话 ≥ 0.96 秒且筛后非空'};
const delta=(n:number|null)=>n===null?'—':(n>0?'+':'')+n.toFixed(2);
const platform=(p:string)=>p==='douyin'?'抖音':'视频号';

function Scores({stats}:{stats:Record<string,Count>}) {
  const {n,pct,correct,AM}=stats.all;
  return <>
    <div className="study-metrics">
      {arms.map((k,i)=><div key={k}><span>{['A　原始转写','F　音乐筛选后','M　筛选后加画面'][i]}</span>
        <strong>{pct[k].toFixed(2)}%</strong><small>命中 {correct[k]} / {n}</small></div>)}
      <div><span>M 相对 A</span><strong>{delta(AM.pp)}</strong><small>个百分点</small></div>
    </div>
    <p>从错到对 {AM.gain} 条，从对到错 {AM.loss} 条。双侧精确 McNemar 检验 p = {AM.p_exact}。同一博主作品相关，结果仅供探索。</p>
    <table><thead><tr><th>作品分组</th><th>数量</th><th>A 对</th><th>F 对</th><th>M 对</th><th>M−A</th><th>M−F</th></tr></thead>
      <tbody>{Object.entries(stats).map(([k,r])=><tr key={k}><td>{groups[k]}</td><td>{r.n}</td>
        {arms.map(a=><td key={a}>{r.n?r.correct[a]:'—'}</td>)}<td>{delta(r.AM.pp)}</td><td>{delta(r.FM.pp)}</td></tr>)}</tbody></table>
    <p>差值单位为百分点。各子组可以重叠。标题匹配只测内容辨识，无法代表摘要事实准确率或转写字错率。</p>
  </>;
}

function Samples({run:d}:{run:Run}){
  return <section className="study-block">
    <h3>逐条复核</h3>
    <p>{d.sources.map(x=>platform(x.platform)+(x.kind==='profile'?'主页':'作品')+' '+x.collected+' 条').join('　·　')}　排除 {d.excluded.length} 条</p>
    {d.excluded.map((x,i)=><p key={i}>来源 {x.source}　{x.reason}</p>)}
    {d.samples.map((s,i)=>{
      const r=d.results[i];
      return <details className="study-row" key={s.code}>
        <summary><span>{s.code} · {platform(s.platform)}</span><b>{s.title}</b>
          {arms.map(k=><span key={k} className={r?.[k]?.hit?'study-hit':''}>{k} {r?.[k]?(r[k]?.hit?'对':r[k]?.choice?'错':'弃答'):'—'}</span>)}</summary>
        <p>来源 {s.source}　·　画面 {s.frames} 帧　·　正确选项 {s.answer}　·　{s.title}</p>
        {arms.map(k=>{const a=r?.[k];return a?<p key={k}>{k} 组　{a.reason}　{a.choice>0 && a.choice+' · '+d.samples[s.options[a.choice-1]].title}</p>:null;})}
        {r?.audio && <AudioProfile audio={r.audio}/>}
      </details>;
    })}
  </section>;
}

export default function Study({ready}:{ready:boolean}){
  const [history,setHistory]=useState<Entry[]>([]);
  const [id,select]=useState('');
  const [doc,setDoc]=useState<Run>();
  const [links,edit]=useState('');
  const [error,warn]=useState('');
  const [busy,lock]=useState(false);
  const [tick,refresh]=useState(0);
  useEffect(()=>{
    if(!ready)return;
    let current=true;
    apiRequest<Entry[]>('/api/study').then(rows=>{
      if(!current)return;
      setHistory(rows);
      if(!tick && rows.length)select(rows[0].id);
    }).catch(e=>{if(current)warn(String(e))});
    return ()=>{current=false};
  },[ready,tick]);
  useEffect(()=>{
    if(!ready||!id)return;
    let current=true,timer=0;
    async function update(){
      try{
        const d=await apiRequest<Run>('/api/study/'+id);
        if(!current)return;
        setDoc(d);
        setHistory(h=>h.map(x=>x.id===id?{...x,status:d.status}:x));
        if(active.includes(d.status))timer=window.setTimeout(update,1500);
      } catch(e){if(current)warn(String(e))}
    }
    void update();
    return ()=>{current=false;window.clearTimeout(timer)};
  },[ready,id,tick]);
  const run=doc?.id===id?doc:undefined;
  async function act(command:string){
    warn('');lock(true);
    try {
      if(command==='new'){
        const next=await apiRequest<Entry>('/api/study','POST',{links:links.trim().split(/\r?\n/).map(s=>s.trim()).filter(Boolean)});
        select(next.id);
      }else if(['md','csv','json','svg'].includes(command)){
        await exportTextFile('/api/study/'+id+'/export/'+command);
      }else if(command!=='refresh')await apiRequest('/api/tasks/'+id+'/'+command,'POST');
      refresh(n=>n+1);
    }catch(e){warn(String(e))}finally{lock(false)}
  }
  const running=run && active.includes(run.status);
  return <div className="study">
    <div className="study-tools"><h2>作品标题匹配实验</h2>
      <select aria-label="实验记录" value={id} disabled={busy} onChange={e=>{select(e.target.value);warn('')}}>
        <option value="">新建实验</option>{history.map(x=><option value={x.id} key={x.id}>{localDate(x.utc)} · {state[x.status]}</option>)}
      </select>
      {id && <button disabled={busy} className="plain" onClick={()=>{select('');warn('')}}>新建实验</button>}
    </div>
    {error && <div role="alert" className="warning">{error} <button className="text-button" onClick={()=>void act('refresh')}>刷新</button></div>}
    {!id && <section className="study-block">
      <h3>从已采集作品中选样</h3>
      <p>每行粘贴一个已完成分析的抖音作品、主页或微信视频号链接，最多 5 个。按最近成功批次取原片，去重后需 2 至 30 个不同标题。</p>
      <textarea aria-label="实验来源链接" rows={5} placeholder="每行一个链接" value={links} onChange={e=>edit(e.target.value)}/>
      <p>A 仅原始语音转写　·　F 筛除疑似音乐转写　·　M 在 F 基础上加入画面</p>
      <p>按语音设置重新转写，使用 API 时会分段发送音轨。本机筛选音乐后，将候选标题及各组材料交给分析模型匹配，每条最多 6 次分析请求。没有转写的语音组按弃答计错。历史分析保持原样。</p>
      <button className="primary" disabled={!ready||busy||!links.trim()} onClick={()=>void act('new')}>开始配对实验</button>
    </section>}
    {run && <>
      <section className="study-block">
        <div className="study-tools">
          <h3>{state[run.status]}　{run.done} / {run.samples.length} 条</h3>
          {run.status==='completed' && run.stats && (['md','csv','json','svg'] as const).map((x,i)=>
            <button disabled={busy} key={x} className={i?'plain':'primary'} onClick={()=>void act(x)}>{['导出实验报告','导出 CSV','导出 JSON','导出论文图'][i]}</button>)}
          {['running','queued','blocked','paused','failed'].includes(run.status) && <>
            <button disabled={busy} className="plain" onClick={()=>void act(running?'pause':'resume')}>{running?'暂停':'恢复实验'}</button>
            <button disabled={busy} className="text-button" onClick={()=>void act('cancel')}>取消实验</button>
          </>}
        </div>
        <p aria-live="polite">{run.settings?.model}　{running && (stage[run.phase]||'等待实验开始')}　{localDate(run.utc)}</p>
        {running && <progress value={run.done} max={run.samples.length}/>}
        {run.error && <div className="warning">{run.error}</div>}
        {run.status==='completed' && run.stats && <Scores stats={run.stats}/>}
      </section>
      <Samples run={run}/>
    </>}
  </div>;
}
