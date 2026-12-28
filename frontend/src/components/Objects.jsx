import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { api, ok, errText, STATUS_ZH } from '../api.js';
import { Badge, Empty, ErrorBox, RiskFactors, fmtScore } from './common.jsx';

// linked 的键是链接 api 名；从 link_types 反查目标类型，查不到用已知兜底。
const FALLBACK_LINK_TYPE = {
  supplier: 'supplier', material: 'material', receipts: 'receipt',
  inventory: 'inventory', customer_orders: 'customer_order',
  purchase_orders: 'purchase_order', purchase_order: 'purchase_order',
};

export default function Objects({ ontology, refreshKey, jumpTarget }) {
  const types = ontology.object_types || [];
  const [type, setType] = useState(types[0]?.id || 'purchase_order');
  const [q, setQ] = useState('');
  const [objects, setObjects] = useState(null);
  const [error, setError] = useState(null);
  const [detail, setDetail] = useState(null); // {object_type, object, linked, derived?}
  const [stack, setStack] = useState([]); // 跳转历史 [{type,id,label}]

  const otOf = useCallback((id) => types.find((t) => t.id === id), [types]);
  const apiToType = useMemo(() => {
    const map = { ...FALLBACK_LINK_TYPE };
    for (const l of ontology.link_types || []) {
      map[l.from.api] = l.to.type;
      map[l.to.api] = l.from.type;
    }
    return map;
  }, [ontology]);

  const loadList = useCallback(async () => {
    if (!type) return;
    const res = await api(`/api/objects?type=${encodeURIComponent(type)}&q=${encodeURIComponent(q)}`);
    if (ok(res)) {
      // 后端若未实现 q 过滤，前端再兜底过滤一遍
      const all = res.data.objects || [];
      const needle = q.trim().toLowerCase();
      setObjects(needle
        ? all.filter((o) => JSON.stringify(o).toLowerCase().includes(needle))
        : all);
      setError(null);
    } else {
      setError(`对象列表加载失败：${errText(res)}`);
      setObjects([]);
    }
  }, [type, q]);
  useEffect(() => {
    const t = setTimeout(loadList, q ? 250 : 0);
    return () => clearTimeout(t);
  }, [loadList, refreshKey]); // eslint-disable-line

  const openDetail = useCallback(async (typeId, id, push = true) => {
    const res = await api(`/api/objects/${encodeURIComponent(typeId)}/${encodeURIComponent(id)}`);
    if (ok(res)) {
      setDetail(res.data);
      setError(null);
      if (push) setStack((s) => [...s, { type: typeId, id, label: `${otOf(typeId)?.display_name || typeId} ${id}` }]);
    } else {
      setError(`对象详情加载失败：${errText(res)}`);
    }
  }, [otOf]);

  // 从工作台跳过来
  useEffect(() => {
    if (jumpTarget) {
      setType(jumpTarget.type);
      setStack([]);
      openDetail(jumpTarget.type, jumpTarget.id);
    }
  }, [jumpTarget]); // eslint-disable-line

  const goBack = () => {
    const next = stack.slice(0, -1);
    setStack(next);
    const prev = next[next.length - 1];
    if (prev) openDetail(prev.type, prev.id, false);
    else setDetail(null);
  };

  const ot = otOf(type);
  const pkOf = (typeId, obj) => {
    const t = otOf(typeId);
    if (t && obj[t.primary_key] != null) return obj[t.primary_key];
    const key = Object.keys(obj).find((k) => /(_no|_code|_id|^id)$/.test(k));
    return key ? obj[key] : null;
  };
  const titleOf = (typeId, obj) => {
    const t = otOf(typeId);
    return (t?.title_key && obj[t.title_key]) || pkOf(typeId, obj) || JSON.stringify(obj);
  };

  return (
    <div>
      <p className="hint">按已发布本体浏览运行态对象：属性、派生指标拆解、沿链接跳转关联对象。</p>
      <div className="toolbar">
        <div className="type-tabs">
          {types.map((t) => (
            <button key={t.id} className={`chip${t.id === type ? ' active' : ''}`}
              onClick={() => { setType(t.id); setDetail(null); setStack([]); }}>
              {t.display_name}{t.readonly ? '（只读）' : ''}
            </button>
          ))}
        </div>
        <input className="search" placeholder={`搜索${ot?.display_name || ''}（编号/名称/任意字段）`}
          value={q} onChange={(e) => setQ(e.target.value)} />
      </div>
      <ErrorBox error={error} onRetry={loadList} />
      <div className="split">
        <div>
          {objects === null && <p className="hint">正在加载对象…</p>}
          {objects?.map((o) => {
            const pk = pkOf(type, o);
            const active = detail?.object_type === type && String(pkOf(type, detail.object)) === String(pk);
            return (
              <div key={String(pk)} className={`order${active ? ' selected' : ''}`}
                onClick={() => { setStack([]); openDetail(type, pk); }}>
                <h3>{titleOf(type, o)} <code>{pk}</code>
                  {o.status && <Badge tone="grey">{STATUS_ZH[o.status] || o.status}</Badge>}</h3>
                <p className="hint">{(ot?.properties || []).slice(0, 5)
                  .map((p) => `${p.display_name}：${o[p.id] ?? '—'}`).join(' · ')}</p>
              </div>
            );
          })}
          {objects && !objects.length && <Empty>没有匹配的对象。</Empty>}
        </div>
        <aside className="detail">
          {detail ? (
            <ObjectDetail detail={detail} otOf={otOf} apiToType={apiToType}
              stack={stack} onBack={goBack} pkOf={pkOf} titleOf={titleOf}
              onJump={(t, id) => openDetail(t, id)} />
          ) : <Empty>← 点选一个对象看详情与关联。</Empty>}
        </aside>
      </div>
    </div>
  );
}

function ObjectDetail({ detail, otOf, apiToType, stack, onBack, pkOf, titleOf, onJump }) {
  const ot = otOf(detail.object_type);
  const obj = detail.object || {};
  const derived = detail.derived;
  return (
    <div>
      {stack.length > 1 && <button className="btn small" onClick={onBack}>← 返回上一个</button>}
      <h3>{ot?.display_name || detail.object_type} <code>{pkOf(detail.object_type, obj)}</code></h3>
      <table>
        <tbody>
          {(ot?.properties || Object.keys(obj).map((id) => ({ id, display_name: id }))).map((p) => (
            <tr key={p.id}>
              <td>{p.display_name} <code>{p.id}</code></td>
              <td>{p.dictionary?.[obj[p.id]] || String(obj[p.id] ?? '—')}
                {p.source && <span className="hint"> ← {p.source.table}.{p.source.column}</span>}</td>
            </tr>
          ))}
        </tbody>
      </table>

      {derived && (
        <>
          <h4>派生指标 derived</h4>
          {derived.delay_risk_score != null && <p>延期风险分：<b>{fmtScore(derived.delay_risk_score)}</b></p>}
          {derived.kit_rate != null && <p>齐套率：<b>{Math.round(derived.kit_rate * (derived.kit_rate <= 1 ? 100 : 1))}%</b></p>}
          <RiskFactors factors={derived.risk_factors} />
          {derived.kit_breakdown && (
            <p className="hint">齐套拆解：订购 {derived.kit_breakdown.qty} · 已到货 {derived.kit_breakdown.received_qty}
              · 可用库存 {derived.kit_breakdown.available_qty} · 已覆盖 {derived.kit_breakdown.covered_qty}
              · 缺口 {derived.kit_breakdown.shortage_qty}</p>
          )}
          {Object.entries(derived)
            .filter(([k]) => !['delay_risk_score', 'kit_rate', 'risk_factors', 'kit_breakdown'].includes(k))
            .map(([k, v]) => (
              <p key={k} className="hint"><code>{k}</code>：{typeof v === 'object' ? JSON.stringify(v) : String(v)}</p>
            ))}
        </>
      )}

      <h4>关联对象（点击跳转）</h4>
      {Object.entries(detail.linked || {}).map(([apiName, list]) => {
        const targetType = apiToType[apiName];
        return (
          <div key={apiName} className="linked-group">
            <p className="hint"><code>{apiName}</code>
              {targetType && <> → {otOf(targetType)?.display_name || targetType}</>}
              （{list?.length || 0}）</p>
            <div className="btn-row">
              {(list || []).map((o, i) => {
                const pk = targetType ? pkOf(targetType, o) : null;
                return (
                  <button key={i} className="chip" disabled={!targetType || pk == null}
                    title={JSON.stringify(o)}
                    onClick={() => onJump(targetType, pk)}>
                    {targetType ? titleOf(targetType, o) : JSON.stringify(o)}
                  </button>
                );
              })}
              {!list?.length && <span className="hint">无</span>}
            </div>
          </div>
        );
      })}
      {!Object.keys(detail.linked || {}).length && <Empty>无关联对象。</Empty>}
    </div>
  );
}
