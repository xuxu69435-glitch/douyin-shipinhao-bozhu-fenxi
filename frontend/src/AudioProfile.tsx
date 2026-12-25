import './study.css';

export type SoundProfile = {
  music_ms:number; speech_ms:number; mixed_ms:number; singing_ms:number; instrument_ms:number;
  duration_ms:number; raw_segments:number; speech_segments:number; excluded:number[][];
  spans:{kind:string;start_ms:number;end_ms:number}[];
};
const colors:Record<string,string> = {讲话:'#287466',混合:'#996336',音乐:'#6372ac',歌声:'#9b537e',其他:'#c7ceca'};
const sec = (ms:number)=>(ms/1000).toFixed(2);
export default function AudioProfile({audio:a}:{audio:SoundProfile}) {
  if (!a.duration_ms) return <p>未找到可分析的音轨。</p>;
  return <details className="track-info">
    <summary>音轨分析　<span>音乐约 {sec(a.music_ms)} 秒　·　与讲话重叠 {sec(a.mixed_ms)} 秒</span></summary>
    <div className="track-band">{a.spans.map(x=><span key={x.start_ms} style={{background:colors[x.kind],flex:x.end_ms-x.start_ms}}
      title={x.kind+' '+sec(x.start_ms)+'–'+sec(x.end_ms)+' 秒'}/>)}</div>
    <div className="track-key">{Object.entries(colors).map(([k,c])=><span key={k}><i style={{background:c}}/>{k}</span>)}</div>
    <p>音轨 {sec(a.duration_ms)} 秒，检测到讲话 {sec(a.speech_ms)} 秒、歌声 {sec(a.singing_ms)} 秒、乐器 {sec(a.instrument_ms)} 秒。类别时长可能重叠。混合区保留讲话。</p>
    <p>排除 {a.excluded.length} 处疑似音乐转写。原始转写 {a.raw_segments} 段，筛选后 {a.speech_segments} 段。筛除词段可能拆句。仅剔除缺乏讲话证据且被音乐覆盖至少 60% 的词或片段。检测结果需人工复核。</p>
    {!!a.excluded.length && <div className="track-list">排除区间（秒） {a.excluded.map(([x,y])=>sec(x)+'–'+sec(y)).join('、')}</div>}
    <details><summary>查看音轨分段</summary><div className="track-list">{a.spans.map(x=><div key={x.start_ms}>{sec(x.start_ms)}–{sec(x.end_ms)} 秒　{x.kind}</div>)}</div></details>
  </details>;
}
