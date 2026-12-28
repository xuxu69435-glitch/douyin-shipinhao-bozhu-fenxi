import { useEffect, useMemo, useState } from 'react';
import { apiRequest } from './api';
import { useModelCatalog } from './useModelCatalog';

type Model = { slug: string; displayName: string };
type Props = {
  base: string;
  model: string; onModel: (value: string) => void; busy: boolean;
} & ({local: true} | {local?: false; apiKey: string; savedKeyAvailable: boolean; clearing: boolean});

export default function ApiModelPicker(props: Props) {
  const {base, local, model, onModel, busy} = props;
  const [filter, setFilter] = useState('');
  const [manual, setManual] = useState(false);
  const url = base.trim().replace(/\/+$/, '');
  const key = props.local ? '' : props.apiKey.trim();
  const savedKeyAvailable = !props.local && props.savedKeyAvailable;
  const clearing = !props.local && props.clearing;
  const source = local ? '本机服务' : '服务商';
  const reader = useMemo(() => {
    if (!url) return null;
    if (local) return () => apiRequest<Model[]>('/api/settings/models', 'POST', {
      model_provider: 'local', LOCAL_BASE_URL: url,
    });
    if (clearing || (!key && !savedKeyAvailable)) return null;
    return () => apiRequest<Model[]>('/api/settings/models', 'POST', {
      OPENAI_BASE_URL: url, OPENAI_API_KEY: key || null,
    });
  }, [url, key, savedKeyAvailable, clearing, local]);
  const { data, updatedAt, loading, error, refresh, checkOnFocus } = useModelCatalog(reader, key || local ? 900 : 0);
  useEffect(() => { setFilter(''); setManual(false); }, [reader]);
  const models = data ?? [];
  const search = filter.trim().toLowerCase();
  const matches = models.filter(item => !search || (item.slug + ' ' + item.displayName).toLowerCase().includes(search));
  const listed = models.some(item => item.slug === model);
  const choose = models.length > 0 && !manual;
  const help = !url ? '请填写 API 基础地址。' : clearing ? '清除密钥后将停止读取。'
    : !reader ? '输入该地址的密钥后自动读取，无需先保存。'
    : loading ? `正在向${source}读取可选模型…` : '等待同步模型列表。';

  return <section className="wide-field api-catalog" aria-label={source + '模型目录'}>
    <div className="model-picker-heading">
      <strong>{local ? '本地分析模型' : 'API 分析模型'}</strong>
      <button className="plain" disabled={!reader || loading || busy} onClick={refresh}>{loading ? '读取中…' : '刷新模型列表'}</button>
    </div>
    <div className="catalog-status" role="status">
      <span>{data ? `${source}返回 ${models.length} 个模型 · ${updatedAt} 同步` : error ? '本次读取失败' : help}</span>
      {!!models.length && <button className="text-button" disabled={busy} onClick={() => {setManual(!manual);setFilter('');}}>
        {manual ? '从列表选择' : '手动填写 ID'}</button>}
    </div>
    {error && <p className="reason" role="alert">{error}{data && ' 暂时显示上次同步的列表。'}</p>}
    {data && !models.length && <p className="muted">{source}返回了空列表，可以手动填写模型 ID。</p>}
    {choose ? <>
      <div className="api-catalog-fields">
        <label>搜索模型<input type="search" value={filter} placeholder="按名称或 ID 搜索" onChange={e=>setFilter(e.target.value)}/></label>
        <label>{source}模型<select disabled={busy || !matches.length} onFocus={checkOnFocus}
          value={matches.some(item=>item.slug===model) ? model : ''}
          onChange={e=>{onModel(e.target.value);setFilter('');}}>
          <option value="" disabled>{matches.length ? `请选择模型（${matches.length}）` : '没有匹配的模型'}</option>
          {matches.map(item=><option key={item.slug} value={item.slug}>
            {item.displayName === item.slug ? item.slug : item.displayName + ' · ' + item.slug}
          </option>)}
        </select></label>
      </div>
      {model && <p className="muted">当前模型 ID　<code>{model}</code></p>}
    </> : <label>模型名称 <small>{local ? 'LOCAL_MODEL' : 'OPENAI_MODEL'}</small>
      <input disabled={busy} value={model} placeholder="手动填写模型 ID" onChange={e=>onModel(e.target.value)}/>
    </label>}
    {!!models.length && model && !listed && <p className="reason" role="alert">{source}未列出当前模型。已保留原 ID，请确认权限或重新选择。</p>}
    <p className="muted">列表取自该地址的 /models。{local ? '服务需支持 Chat Completions 和 JSON 输出。' : '服务商列出的模型可能仅支持文字或其他任务，选择后可保存并测试。'}</p>
  </section>;
}
