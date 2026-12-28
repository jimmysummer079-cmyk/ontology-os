import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { api, post, ok, errText, addDays, STATUS_ZH } from '../api.js';
import { Badge, Empty, ErrorBox, RiskFactors, fmtPct, fmtScore } from './common.jsx';

export default function Workbench({ refreshKey, notify, onOpenObject }) {
  const [rows, setRows] = useState(null);
  const [error, setError] = useState(null);
  const [selectedPo, setSelectedPo] = useState(null);
  const [msg, setMsg] = useState(null); // {ok, text, prose_zh, projection_zh, rule_id}

  const load = useCallback(async () => {
    const res = await api('/api/workbench');
    if (ok(res)) {
      const list = [...(res.data.delayed_orders || [])].sort((a, b) =>
        (b.derived?.delay_risk_score ?? b.po.delay_days * 10)
        - (a.derived?.delay_risk_score ?? a.po.delay_days * 10));
      setRows(list);
      setError(null);
      setSelectedPo((prev) =>
        list.some((r) => r.po.po_no === prev) ? prev : list[0]?.po.po_no || null);
    } else {
      setError(`延期工作台加载失败：${errText(res)}`);
      setRows([]);
    }
  }, []);
  useEffect(() => { load(); }, [load, refreshKey]);

  const kpi = useMemo(() => {
    if (!rows) return null;
    const scores = rows.map((r) => r.derived?.delay_risk_score).filter((v) => v != null);
    return {
      total: rows.length,
      escalation: rows.filter((r) => r.escalation_required).length,
      shortage: rows.filter((r) => r.shortage_risk).length,
      avgRisk: scores.length ? Math.round(scores.reduce((s, v) => s + v, 0) / scores.length) : null,
    };
  }, [rows]);

  const selected = rows?.find((r) => r.po.po_no === selectedPo) || null;

  const runAction = async (actionId, params) => {
    const res = await post(`/api/actions/${actionId}`, {
      target_id: selectedPo, params, actor: 'demo-user',
    });
    if (ok(res)) {
      setMsg({ ok: true, text: `✓ ${res.data.message || '动作已执行'}` });
      notify(res.data.message || '动作已执行');
    } else {
      setMsg({
        ok: false,
        text: `✗ ${errText(res, '动作被拒绝')}`,
        prose_zh: res.data.prose_zh, projection_zh: res.data.projection_zh,
        rule_id: res.data.rule_id,
      });
      notify('动作被规则拒绝，原因见处置面板', 'err');
    }
    await load();
  };

  if (rows === null) return <p className="hint">正在加载延期队列…</p>;
  return (
    <div>
      <p className="hint">
        延期采购订单队列（规则自动标记：须升级 / 缺料风险；风险分与齐套率为派生指标）。
        点选订单后在右侧执行催交、改期（受「改期不得超过 7 天」规则约束，试试 +10 天会被拒）、升级；
        结果与审计即时更新。
      </p>
      <ErrorBox error={error} onRetry={load} />
      <div className="kpi-row">
        <div className="kpi"><span className="kpi-num">{kpi.total}</span><span>延期单数</span></div>
        <div className="kpi danger"><span className="kpi-num">{kpi.escalation}</span><span>规则判定须升级</span></div>
        <div className="kpi warn"><span className="kpi-num">{kpi.shortage}</span><span>缺料风险</span></div>
        <div className="kpi"><span className="kpi-num">{kpi.avgRisk ?? '—'}</span><span>平均延期风险分</span></div>
      </div>
      <div className="split">
        <div>
          {rows.map((r) => (
            <OrderCard key={r.po.po_no} row={r} selected={r.po.po_no === selectedPo}
              onClick={() => { setSelectedPo(r.po.po_no); setMsg(null); }} />
          ))}
          {!rows.length && !error && <Empty>没有延期订单。</Empty>}
        </div>
        <aside className="detail">
          {selected
            ? <ActionPanel row={selected} msg={msg} onRun={runAction}
                onOpenObject={onOpenObject} />
            : <Empty>← 点选一张延期订单。</Empty>}
        </aside>
      </div>
    </div>
  );
}

function derivedOf(row) {
  const received = (row.receipts || []).reduce((s, x) => s + (x.received_qty || 0), 0);
  return {
    score: row.derived?.delay_risk_score ?? null,
    factors: row.derived?.risk_factors || [],
    kitRate: row.derived?.kit_rate ?? (row.po.qty ? received / row.po.qty : null),
    received,
  };
}

function OrderCard({ row, selected, onClick }) {
  const { po, supplier, material } = row;
  const d = derivedOf(row);
  return (
    <div className={`order${selected ? ' selected' : ''}`} onClick={onClick}>
      <h3>{po.po_no} · 延期 {po.delay_days} 天
        {row.escalation_required && <Badge tone="red">规则判定：须升级</Badge>}
        {row.shortage_risk && <Badge tone="amber">缺料风险</Badge>}
        <Badge tone="grey">{STATUS_ZH[po.status] || po.status}</Badge>
        {d.score != null && <span className={`risk-score${d.score >= 70 ? ' high' : d.score >= 40 ? ' mid' : ''}`}>
          风险分 {fmtScore(d.score)}</span>}
      </h3>
      <div className="kit-bar" title={`齐套率 ${fmtPct(d.kitRate)}（已到货 ${d.received}/${po.qty}）`}>
        <div className="kit-fill" style={{ width: `${Math.min(100, (d.kitRate || 0) * 100)}%` }} />
      </div>
      <p>供应商 {supplier?.name}（{supplier?.tier} 级）· 物料 {material?.name}
        · 承诺交期 {po.promise_date} · 订购 {po.qty} {material?.unit}
        · 已到货 {d.received}（齐套率 {fmtPct(d.kitRate)}）
        {row.customer_orders?.length > 0 && <> · 影响客户订单 {row.customer_orders.map((c) =>
          `${c.so_no}（${c.customer_name}，交期 ${c.due_date}）`).join('、')}</>}
        {row.inventory?.length > 0 && <> · 可用库存 {row.inventory.map((i) =>
          `${i.available_qty}/安全 ${i.safety_stock}`).join('、')}</>}
      </p>
    </div>
  );
}

function ActionPanel({ row, msg, onRun, onOpenObject }) {
  const { po } = row;
  const d = derivedOf(row);
  const [newDate, setNewDate] = useState(addDays(po.promise_date, 5));
  const [note, setNote] = useState('');
  const [reason, setReason] = useState('');
  useEffect(() => { setNewDate(addDays(po.promise_date, 5)); }, [po.po_no, po.promise_date]);

  return (
    <div>
      <h3>处置 {po.po_no}</h3>
      <p>状态 <b>{STATUS_ZH[po.status] || po.status}</b> · 承诺交期 {po.promise_date}
        · 延期 {po.delay_days} 天 · 已催交 {po.expedite_count} 次
        {d.score != null && <> · 风险分 <b>{fmtScore(d.score)}</b></>}
        · 齐套率 {fmtPct(d.kitRate)}</p>
      {d.factors.length > 0 && (
        <>
          <h4>风险分拆解</h4>
          <RiskFactors factors={d.factors} />
        </>
      )}
      <div className="btn-row">
        <button className="btn primary" onClick={() => onRun('expedite_po', { note })}>催交</button>
        <button className="btn warn" onClick={() => onRun('escalate_po', { reason })}>升级</button>
        <button className="btn" onClick={() => onOpenObject('purchase_order', po.po_no)}>查看对象详情</button>
      </div>
      <input placeholder="催交备注 note（可选）" value={note} onChange={(e) => setNote(e.target.value)} />
      <input placeholder="升级原因 reason（可选）" value={reason} onChange={(e) => setReason(e.target.value)} />
      <hr />
      <p><b>改期</b>（规则：不得超过 7 天，冻结订单不得改期）</p>
      <div className="btn-row">
        <input type="date" value={newDate} onChange={(e) => setNewDate(e.target.value)} />
        <button className="btn alt" onClick={() => onRun('reschedule_po', { new_date: newDate })}>执行改期</button>
      </div>
      <p className="hint">默认 +5 天应成功；改成 +10 天（{addDays(po.promise_date, 10)}）应被规则拒绝并说明原因。</p>
      {msg && (
        <div className={`msg ${msg.ok ? 'ok' : 'err'}`} role="alert">
          {msg.text}
          {!msg.ok && msg.prose_zh && <p>规则语文原文：{msg.prose_zh}</p>}
          {!msg.ok && msg.projection_zh && <p>中文投影：{msg.projection_zh}</p>}
          {!msg.ok && msg.rule_id && <p className="hint">依据规则 <code>{msg.rule_id}</code>（拒绝也已写入审计）</p>}
        </div>
      )}
    </div>
  );
}
