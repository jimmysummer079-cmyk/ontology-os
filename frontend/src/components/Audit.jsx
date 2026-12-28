import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { api, ok, errText, download } from '../api.js';
import { Badge, Empty, ErrorBox } from './common.jsx';

export default function Audit({ refreshKey, actionNames, notify }) {
  const [audit, setAudit] = useState(null);
  const [error, setError] = useState(null);
  const [actionFilter, setActionFilter] = useState('');
  const [outcomeFilter, setOutcomeFilter] = useState('');
  const [exporting, setExporting] = useState(false);

  // 导出 CSV 与当前筛选同口径（动作/结果），后端 /api/audit.csv 生成。
  const exportCsv = async () => {
    const params = new URLSearchParams();
    if (actionFilter) params.set('action', actionFilter);
    if (outcomeFilter) params.set('outcome', outcomeFilter);
    setExporting(true);
    const res = await download(
      `/api/audit.csv${params.toString() ? `?${params}` : ''}`,
      'ontology-os-audit.csv');
    setExporting(false);
    if (res.ok) notify?.(`审计 CSV 已导出（${filtered.length} 条，当前筛选）`);
    else notify?.(`导出失败：${res.error}`, 'err');
  };

  const load = useCallback(async () => {
    const res = await api('/api/audit');
    if (ok(res)) { setAudit(res.data.audit || []); setError(null); }
    else { setError(`审计日志加载失败：${errText(res)}`); setAudit([]); }
  }, []);
  useEffect(() => { load(); }, [load, refreshKey]);

  const actions = useMemo(
    () => [...new Set((audit || []).map((a) => a.action))], [audit]);
  const filtered = (audit || []).filter((a) =>
    (!actionFilter || a.action === actionFilter)
    && (!outcomeFilter || a.outcome === outcomeFilter));

  return (
    <div>
      <p className="hint">一切状态变更必经动作引擎并写审计；被规则拒绝的动作也留痕（outcome=rejected）。每条审计绑定写入当时的已发布定义版本，旧记录无版本时显示「—」。</p>
      <div className="toolbar">
        <label>动作
          <select value={actionFilter} onChange={(e) => setActionFilter(e.target.value)}>
            <option value="">全部</option>
            {actions.map((a) => (
              <option key={a} value={a}>{actionNames?.[a] || a}（{a}）</option>
            ))}
          </select>
        </label>
        <label>结果
          <select value={outcomeFilter} onChange={(e) => setOutcomeFilter(e.target.value)}>
            <option value="">全部</option>
            <option value="applied">已执行 applied</option>
            <option value="rejected">被拒绝 rejected</option>
            <option value="denied">鉴权拒绝 denied</option>
          </select>
        </label>
        <button className="btn small" onClick={load}>刷新</button>
        <button className="btn small primary" onClick={exportCsv} disabled={exporting}>
          {exporting ? '导出中…' : '导出 CSV'}
        </button>
        <span className="hint">共 {filtered.length} / {audit?.length ?? 0} 条</span>
      </div>
      <ErrorBox error={error} onRetry={load} />
      {audit === null && <p className="hint">正在加载审计…</p>}
      {audit && filtered.length > 0 && (
        <div className="card table-wrap">
          <table>
            <thead>
              <tr><th>#</th><th>时间 (UTC)</th><th>操作者</th><th>动作</th><th>对象</th>
                <th>结果</th><th>定义版本</th><th>变更 / 说明</th><th>依据规则</th></tr>
            </thead>
            <tbody>
              {[...filtered].reverse().map((a) => (
                <tr key={a.seq}>
                  <td>{a.seq}</td><td className="nowrap">{a.at}</td><td>{a.actor}</td>
                  <td>{actionNames?.[a.action] || ''} <code>{a.action}</code></td>
                  <td>{a.target}</td>
                  <td>{a.outcome === 'applied'
                    ? <Badge tone="blue">已执行</Badge>
                    : <Badge tone="red">被拒绝</Badge>}</td>
                  <td>{a.definition_version != null
                    ? <code>v{a.definition_version}</code> : '—'}</td>
                  <td>
                    {Object.entries(a.changes || {})
                      .map(([k, v]) => `${k}: ${v.from} → ${v.to}`).join('；')}
                    {a.message && <><br />{a.message}</>}
                  </td>
                  <td>{a.rule_ref ? <code>{a.rule_ref}</code> : '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {audit && !filtered.length && (
        <Empty>{audit.length ? '没有符合筛选条件的审计记录。' : '暂无审计记录——去工作台执行一个动作再回来。'}</Empty>
      )}
    </div>
  );
}
