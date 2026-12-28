import React, { useCallback, useEffect, useState } from 'react';
import { api, post, ok, errText } from '../api.js';
import { Badge, Empty, ErrorBox } from './common.jsx';

// 样例③「库存调拨多仓平衡」种子版：看各仓库存与缺口，按建议或自选
// 发起调拨（建 draft 草稿 -> execute_transfer 动作规则门禁 -> 同事务
// 回写两仓库存并留审计）。source_available/dest_gap 服务端现算。
const STATUS_ZH = { draft: '草稿', completed: '已完成', cancelled: '已取消' };

export default function InventoryTransfer({ refreshKey, notify }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [form, setForm] = useState({
    material_code: 'MAT-001', from_warehouse: 'WH-DG',
    to_warehouse: 'WH-SZ', qty: 160, reason: '',
  });

  const load = useCallback(async () => {
    const res = await api('/api/inventory-balance');
    if (ok(res)) {
      setData(res.data);
      setError(null);
    } else {
      setError(`库存调拨加载失败：${errText(res)}`);
      setData({ materials: [], suggestions: [], transfers: [] });
    }
  }, []);
  useEffect(() => { load(); }, [load, refreshKey]);

  const execute = async (transferNo, idempotencyKey) => {
    const res = await post('/api/actions/execute_transfer', {
      target_id: transferNo,
      params: idempotencyKey ? { idempotency_key: idempotencyKey } : {},
    });
    if (ok(res)) {
      const t = res.data.transfer;
      notify(t
        ? `${transferNo} 调拨完成：${t.from_warehouse} ${t.source_available_before}->${t.source_available_after}，${t.to_warehouse} ${t.dest_available_before}->${t.dest_available_after}（已留审计）`
        : `${transferNo} 调拨完成（已留审计）`);
    } else {
      notify(`调拨被拒绝：${errText(res)}`, 'err');
    }
    await load();
  };

  const cancel = async (transferNo) => {
    const res = await post('/api/actions/cancel_transfer', {
      target_id: transferNo, params: {},
    });
    notify(ok(res) ? `${transferNo} 已取消` : `取消被拒绝：${errText(res)}`,
      ok(res) ? 'ok' : 'err');
    await load();
  };

  const createAndExecute = async (payload) => {
    if (busy) return; // 防双击重复扣加库存
    setBusy(true);
    try {
      const key = (window.crypto?.randomUUID
        ? window.crypto.randomUUID()
        : `transfer-${Date.now()}-${Math.random()}`);
      const created = await post('/api/inventory-balance/transfers',
        { ...payload, idempotency_key: key });
      if (!ok(created)) {
        notify(`发起调拨失败：${errText(created)}`, 'err');
        await load();
        return;
      }
      await execute(created.data.object.transfer_no, key);
    } finally {
      setBusy(false);
    }
  };

  if (data === null) return <p className="hint">正在加载库存调拨…</p>;
  const materials = data.materials.map((m) => m.material.material_code);
  const warehouses = (data.warehouses || []).map((w) => w.warehouse_code);

  return (
    <div>
      <p className="hint">
        样例③种子版（虚构数据）：各仓可用/安全库存/缺口/富余一目了然；
        调拨先建草稿，再经规则门禁执行（调出仓可用不足、超过调入仓缺口
        都会被拦截并展示规则原文），成功同事务回写两仓库存并留审计。
      </p>
      <ErrorBox error={error} onRetry={load} />

      <h3>各仓库存与缺口</h3>
      {data.materials.map((m) => (
        <div key={m.material.material_code} className="card">
          <strong>{m.material.material_code} {m.material.name}</strong>{' '}
          <Badge>总可用 {m.total_available}</Badge>{' '}
          <Badge tone={m.total_gap ? 'amber' : 'green'}>
            总缺口 {m.total_gap}
          </Badge>{' '}
          <Badge>总富余 {m.total_surplus}</Badge>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>仓库</th><th>可用</th><th>安全库存</th>
                  <th>缺口</th><th>富余</th><th>状态</th>
                </tr>
              </thead>
              <tbody>
                {m.rows.map((r) => (
                  <tr key={r.inventory_id}>
                    <td>{r.warehouse} {r.warehouse_name || ''}</td>
                    <td>{r.available_qty}</td>
                    <td>{r.safety_stock}</td>
                    <td>{r.gap}</td>
                    <td>{r.surplus}</td>
                    <td>{r.shortage
                      ? <Badge tone="amber">缺料风险</Badge>
                      : <Badge tone="green">充足</Badge>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ))}

      <h3>调拨建议（{data.suggestions.length}）</h3>
      {data.suggestions.length === 0
        ? <Empty>暂无缺口，无需调拨。</Empty>
        : data.suggestions.map((s, i) => (
          <div key={i} className="card">
            <strong>{s.material_code}</strong>{' '}
            {s.from_warehouse} → {s.to_warehouse}，建议调{' '}
            <strong>{s.suggested_qty}</strong>
            （调入缺口 {s.dest_gap}，调出富余 {s.source_surplus}）
            <div className="btn-row">
              <button className="btn primary" disabled={busy} onClick={() => createAndExecute({
                material_code: s.material_code,
                from_warehouse: s.from_warehouse,
                to_warehouse: s.to_warehouse,
                qty: s.suggested_qty,
                reason: '按库存调拨建议发起',
              })}>
                按建议发起并执行
              </button>
            </div>
          </div>
        ))}

      <h3>自选发起调拨</h3>
      <div className="btn-row">
        <select value={form.material_code}
          onChange={(e) => setForm({ ...form, material_code: e.target.value })}>
          {materials.map((c) => <option key={c} value={c}>{c}</option>)}
        </select>
        <select value={form.from_warehouse}
          onChange={(e) => setForm({ ...form, from_warehouse: e.target.value })}>
          {warehouses.map((c) => <option key={c} value={c}>{c}</option>)}
        </select>
        <span>→</span>
        <select value={form.to_warehouse}
          onChange={(e) => setForm({ ...form, to_warehouse: e.target.value })}>
          {warehouses.map((c) => <option key={c} value={c}>{c}</option>)}
        </select>
        <input type="number" min="1" step="1" value={form.qty}
          onChange={(e) => setForm({ ...form, qty: Number(e.target.value) })} />
        <input placeholder="原因（可选）" value={form.reason}
          onChange={(e) => setForm({ ...form, reason: e.target.value })} />
        <button className="btn primary" disabled={busy}
          onClick={() => createAndExecute(form)}>
          发起并执行调拨
        </button>
      </div>

      <h3>调拨单（{data.transfers.length}）</h3>
      {data.transfers.length === 0
        ? <Empty>暂无调拨单。</Empty>
        : data.transfers.map((t) => (
          <div key={t.transfer_no} className="card">
            <strong>{t.transfer_no}</strong>{' '}
            <Badge tone={t.status === 'draft' ? 'amber' : 'green'}>
              {STATUS_ZH[t.status] || t.status}
            </Badge>{' '}
            {t.material_code} {t.from_warehouse} → {t.to_warehouse} x{t.qty}
            {t.reason && <p className="hint">{t.reason}</p>}
            {t.status === 'draft' && (
              <div className="btn-row">
                <button className="btn primary"
                  onClick={() => execute(t.transfer_no)}>
                  执行调拨
                </button>
                <button className="btn"
                  onClick={() => cancel(t.transfer_no)}>
                  取消
                </button>
              </div>
            )}
          </div>
        ))}
    </div>
  );
}
