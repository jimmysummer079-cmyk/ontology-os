import React, { useCallback, useEffect, useState } from 'react';
import { api, post, ok, errText } from '../api.js';
import { Badge, Empty, ErrorBox } from './common.jsx';

// 样例④「货在哪 / 箱单追踪」种子版：按箱单号查位置/方式/ETA/时间线，
// 外部事件+预警规则进待决策队列，人决策经动作引擎回写审计。
const NODE_ZH = {
  booked: '已订舱', picked_up: '已提货', loaded: '已装箱',
  land_transit: '陆运中', on_vessel: '海上航行', arrived_port: '已到港',
  customs: '清关中', delivering: '派送中', delivered: '已签收',
  settled: '已结算',
};
const MODE_ZH = { sea: '海运', land: '陆运', warehouse: '在仓/港区' };
const DECISION_ZH = {
  pending: '待决策', none: '无需决策', rerouted: '已改路径',
  customer_notified: '已通知客户', escalated: '已升级异常',
};

export default function Cargo({ refreshKey, notify }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [query, setQuery] = useState('');
  const [selected, setSelected] = useState(null);

  const load = useCallback(async (q = '') => {
    const res = await api(`/api/cargo-tracking${q ? `?q=${encodeURIComponent(q)}` : ''}`);
    if (ok(res)) {
      setData(res.data);
      setError(null);
      setSelected((prev) => (res.data.shipments.some(
        (s) => s.cargo.shipment_no === prev)
        ? prev : res.data.shipments[0]?.cargo.shipment_no || null));
    } else {
      setError(`货在哪加载失败：${errText(res)}`);
      setData({ shipments: [], decision_queue: [] });
    }
  }, []);
  useEffect(() => { load(); }, [load, refreshKey]);

  const decide = async (shipmentNo, decision) => {
    const res = await post('/api/actions/cargo_decision', {
      target_id: shipmentNo,
      params: { decision, note: '货在哪待决策队列人工决策' },
    });
    if (ok(res)) notify(`${shipmentNo} 已决策：${DECISION_ZH[decision]}（已留审计）`);
    else notify(`决策被拒绝：${errText(res)}`, 'err');
    await load(query);
  };

  if (data === null) return <p className="hint">正在加载货物追踪…</p>;
  const current = data.shipments.find(
    (s) => s.cargo.shipment_no === selected) || null;

  return (
    <div>
      <p className="hint">
        样例④种子版（虚构数据，外部事件为模拟）：搜箱单号立刻看货在哪、
        陆运/海运/在仓、ETA 与偏差、全生命周期时间线；
        天气/港口拥堵命中预警规则进待决策队列，人决策后回写审计。
      </p>
      <ErrorBox error={error} onRetry={() => load(query)} />
      <div className="btn-row">
        <input value={query} placeholder="箱单号，如 BL-2026-001"
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter') load(query); }} />
        <button className="btn primary" onClick={() => load(query)}>查货在哪</button>
        <button className="btn" onClick={() => { setQuery(''); load(''); }}>全部货物</button>
      </div>

      <h3>待决策队列（{data.decision_queue.length}）</h3>
      {data.decision_queue.length === 0
        ? <Empty>暂无待决策货物。</Empty>
        : data.decision_queue.map((item) => (
          <div key={item.shipment_no} className="card">
            <strong>{item.shipment_no}</strong>{' '}
            <Badge tone="amber">ETA {item.eta}（偏差 {item.eta_delay_days} 天）</Badge>
            <p className="hint">依据规则：{item.rule_prose_zh}</p>
            {item.external_events.map((e) => (
              <p key={e.event_id} className="hint">
                外部事件：{e.description}（严重程度 {e.severity}）
              </p>
            ))}
            <div className="btn-row">
              {item.suggested_decisions.map((d) => (
                <button key={d} className="btn"
                  onClick={() => decide(item.shipment_no, d)}>
                  {DECISION_ZH[d]}
                </button>
              ))}
            </div>
          </div>
        ))}

      <h3>货物（{data.shipments.length}）</h3>
      <div className="btn-row">
        {data.shipments.map((s) => (
          <button key={s.cargo.shipment_no}
            className={`btn${s.cargo.shipment_no === selected ? ' primary' : ''}`}
            onClick={() => setSelected(s.cargo.shipment_no)}>
            {s.cargo.shipment_no}
          </button>
        ))}
      </div>
      {current && (
        <div className="card">
          <p>
            <strong>{current.cargo.shipment_no}</strong>{' '}
            <Badge>{MODE_ZH[current.cargo.transport_mode] || current.cargo.transport_mode}</Badge>{' '}
            <Badge tone={current.eta_warning ? 'amber' : 'green'}>
              {NODE_ZH[current.cargo.status] || current.cargo.status}
            </Badge>{' '}
            <Badge>{DECISION_ZH[current.cargo.decision_status] || current.cargo.decision_status}</Badge>
          </p>
          <p>当前位置：{current.cargo.current_location}</p>
          <p>
            ETA {current.cargo.eta}（计划 {current.cargo.planned_arrival}，
            偏差 {current.cargo.eta_delay_days} 天，客户需求日 {current.cargo.required_date}）
            {current.eta_warning && ' · 已触发 ETA 预警规则'}
          </p>
          <p className="hint">
            集装箱 {current.container?.container_no}（{current.container?.size}）·
            承运商 {current.carrier?.name} · 目的港 {current.destination?.name}
            （拥堵 {current.destination?.congestion_level}）
          </p>
          {current.external_events.map((e) => (
            <p key={e.event_id} className="hint">外部事件：{e.description}</p>
          ))}
          <h4>全生命周期时间线</h4>
          <ol>
            {current.timeline.map((node) => (
              <li key={node.node}>
                {node.state === 'done' ? '✓' : node.state === 'current' ? '●' : '○'}{' '}
                {NODE_ZH[node.node] || node.node}
                {node.occurred_at && ` · ${node.occurred_at}`}
                {node.location && ` · ${node.location}`}
                {node.source && <span className="hint">（{node.source}）</span>}
              </li>
            ))}
          </ol>
        </div>
      )}
    </div>
  );
}
