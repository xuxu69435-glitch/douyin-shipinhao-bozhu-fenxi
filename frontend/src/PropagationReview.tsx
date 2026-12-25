import { mechanismLabels, type Evidence, type Propagation } from './api';

export default function PropagationReview({ review, citations, suggestion, compare }: {
  suggestion?: string; compare: () => void;
  review: Propagation; citations: (items: Evidence[]) => React.ReactNode;
}) {
  const stages = Object.keys(mechanismLabels) as (keyof typeof mechanismLabels)[];
  return <section className="propagation-review">
    <div className="review-thesis">
      <div className="eyebrow">核心看点</div>
      <p>{review.thesis}</p>
      {suggestion && <button className="try-edit" onClick={compare}><b>优先试改 ↗</b> {suggestion}</button>}
      <small>根据作品内容推断，未使用播放或互动数据。</small>
    </div>
    <div className="mechanism-track">
      {stages.map((stage, i) => <section className="mechanism-group" key={stage}>
        <div className="mechanism-heading"><span>0{i+1}</span><h3>{mechanismLabels[stage]}</h3></div>
        {review.unassessed.includes(stage) && <p className="muted">现有材料不足以判断。</p>}
        {review.mechanisms.filter(item => item.stage === stage).map((item, index) => <article className="mechanism-card" key={index}>
          <h4>{item.moment}</h4>
          {citations(item.evidence)}
          <details className="verification"><summary>查看分析依据</summary>
          <p>{item.explanation}</p>
          <div className="mechanism-response"><strong>可能的观众反应</strong>{item.audience_response}</div>
          <p>{item.verification}</p></details>
        </article>)}
      </section>)}
    </div>
    <details className="insight-archive"><summary>借鉴方法与适用边界</summary><div className="review-takeaways">
      <section><div className="eyebrow">创作笔记</div><h3>可借鉴的做法</h3><p>{review.reuse}</p></section>
      <section><div className="eyebrow">适用边界</div><h3>哪里可能失效</h3><p>{review.tradeoff}</p></section>
    </div></details>
  </section>;
}
