import React, { useEffect, useRef, useState } from 'react';
import { api, ok, errText } from '../api.js';
import { Badge } from './common.jsx';

// 全局搜索（用户面）：顶栏入口，跨对象类型搜编号/名称/任意字段，
// 结果按类型分组并标注命中字段，点击跳对象浏览器详情。
export default function GlobalSearch({ onOpenObject }) {
  const [q, setQ] = useState('');
  const [result, setResult] = useState(null); // {total, groups}
  const [error, setError] = useState(null);
  const [open, setOpen] = useState(false);
  const boxRef = useRef(null);

  useEffect(() => {
    const needle = q.trim();
    if (!needle) { setResult(null); setError(null); return undefined; }
    const t = setTimeout(async () => {
      const res = await api(`/api/search?q=${encodeURIComponent(needle)}&limit=30`);
      if (ok(res)) { setResult(res.data); setError(null); setOpen(true); }
      else { setError(errText(res)); setResult(null); setOpen(true); }
    }, 250);
    return () => clearTimeout(t);
  }, [q]);

  useEffect(() => {
    const close = (e) => {
      if (boxRef.current && !boxRef.current.contains(e.target)) setOpen(false);
    };
    document.addEventListener('mousedown', close);
    return () => document.removeEventListener('mousedown', close);
  }, []);

  const pick = (type, id) => {
    setOpen(false);
    setQ('');
    setResult(null);
    onOpenObject(type, id);
  };

  const firstHit = result?.groups?.[0]?.results?.[0]
    && { type: result.groups[0].object_type, id: result.groups[0].results[0].id };

  return (
    <div className="global-search" ref={boxRef}>
      <input
        placeholder="全局搜索：订单号 / 物料 / 供应商 / 客户…"
        value={q}
        onChange={(e) => setQ(e.target.value)}
        onFocus={() => result && setOpen(true)}
        onKeyDown={(e) => {
          if (e.key === 'Escape') setOpen(false);
          if (e.key === 'Enter' && firstHit) pick(firstHit.type, firstHit.id);
        }}
        aria-label="全局搜索"
      />
      {open && q.trim() && (
        <div className="search-dropdown">
          {error && <p className="msg err">搜索失败：{error}</p>}
          {result && !result.total && <p className="hint">没有命中「{q.trim()}」的对象。</p>}
          {result?.groups?.map((g) => (
            <div key={g.object_type} className="search-group">
              <p className="search-group-head">
                {g.display_name} <code>{g.object_type}</code>
                <Badge tone="blue">{g.count}</Badge>
              </p>
              {g.results.map((r) => (
                <button key={String(r.id)} className="search-hit"
                  onClick={() => pick(g.object_type, r.id)}>
                  <span className="search-hit-title">{r.title} <code>{r.id}</code></span>
                  <span className="hint">
                    命中：{r.matched_fields
                      .map((m) => `${m.display_name}=${m.value}`).join(' · ')}
                  </span>
                </button>
              ))}
            </div>
          ))}
          {result && result.total > result.returned && (
            <p className="hint">共命中 {result.total} 条，仅显示前 {result.returned} 条，请缩小关键词。</p>
          )}
        </div>
      )}
    </div>
  );
}
