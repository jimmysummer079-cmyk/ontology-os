import React, { useCallback, useEffect, useState } from 'react';
import { api, post, ok, errText } from '../api.js';
import { Badge, Empty, ErrorBox } from './common.jsx';

// 样例②「设备维护故障工单」种子版：故障队列 + 派工/完工。
// 备件不足时派工会被规则拒绝（制度原文在报错里），拒绝也留审计。
const STATUS_ZH = {
  reported: '已报修', assigned: '已派工', in_progress: '维修中',
  completed: '已完工', cancelled: '已取消',
};
const PRIORITY_ZH = { urgent: '紧急', high: '高', normal: '普通' };
const EQUIPMENT_STATUS_ZH = {
  running: '运行中', fault: '故障', maintenance: '维修中', stopped: '停机',
};

export default function Equipment({ refreshKey, notify }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [query, setQuery] = useState('');
  const [assignees, setAssignees] = useState({});

  const load = useCallback(async (q = '') => {
    const res = await api(
      `/api/equipment-maintenance${q ? `?q=${encodeURIComponent(q)}` : ''}`);
    if (ok(res)) {
      setData(res.data);
      setError(null);
    } else {
      setError(`设备维护加载失败：${errText(res)}`);
      setData({ queue: [], work_orders: [], summary: {} });
    }
  }, []);
  useEffect(() => { load(); }, [load, refreshKey]);

  const act = async (actionId, workOrderNo, params, successText) => {
    const res = await post(`/api/actions/${actionId}`, {
      target_id: workOrderNo, params,
    });
    if (ok(res)) notify(`${workOrderNo} ${successText}（已留审计）`);
    else notify(`被拒绝：${errText(res)}`, 'err');
    await load(query);
  };

  if (data === null) return <p className="hint">正在加载设备维护…</p>;
  const summary = data.summary || {};
  return (
    <div>
      <p className="hint">
        样例②种子版（虚构数据）：故障队列按优先级排序，派工先查备件
        可用量——备件不足会被规则拒绝并留审计；已派工的工单可完工回写。
      </p>
      <ErrorBox error={error} onRetry={() => load(query)} />
      <div className="kpi-row">
        <div className="kpi"><span className="kpi-num">{summary.open ?? '—'}</span><span>未完工单</span></div>
        <div className="kpi"><span className="kpi-num">{summary.reported ?? '—'}</span><span>待派工</span></div>
        <div className="kpi"><span className="kpi-num">{summary.blocked_by_spare ?? '—'}</span><span>备件不足卡住</span></div>
        <div className="kpi"><span className="kpi-num">{summary.completed ?? '—'}</span><span>已完工</span></div>
      </div>
      <div className="btn-row">
        <input value={query} placeholder="工单号 / 设备 / 故障关键词"
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter') load(query); }} />
        <button className="btn primary" onClick={() => load(query)}>查询</button>
        <button className="btn" onClick={() => { setQuery(''); load(''); }}>全部工单</button>
      </div>

      <h3>故障队列（{data.queue.length}）</h3>
      {data.queue.length === 0 && <Empty>暂无未完工单。</Empty>}
      {data.queue.map((row) => {
        const wo = row.work_order;
        const assignee = assignees[wo.work_order_no] ?? wo.assignee ?? '';
        return (
          <div key={wo.work_order_no} className="card">
            <p>
              <strong>{wo.work_order_no}</strong>{' '}
              <Badge tone={wo.priority === 'urgent' ? 'red' : wo.priority === 'high' ? 'amber' : 'grey'}>
                {PRIORITY_ZH[wo.priority] || wo.priority}
              </Badge>{' '}
              <Badge>{STATUS_ZH[wo.status] || wo.status}</Badge>{' '}
              {row.spare_available
                ? <Badge tone="green">备件足量</Badge>
                : <Badge tone="red">备件不足，不能派工</Badge>}
            </p>
            <p>
              {row.equipment?.name}（{wo.equipment_code} · {row.equipment?.location} ·{' '}
              {EQUIPMENT_STATUS_ZH[row.equipment?.status] || row.equipment?.status}）
            </p>
            <p>{wo.fault_description}</p>
            <p className="hint">
              所需备件：{row.spare_part?.name}（{wo.spare_part_code}）需 {wo.required_qty}
              {row.spare_part?.unit}，可用 {row.spare_part?.available_qty}
              {row.spare_part?.unit}（{row.spare_part?.warehouse}）·
              报修 {wo.reported_at} · 要求完成 {wo.due_date}
              {wo.assignee && ` · 维修人 ${wo.assignee}`}
            </p>
            {!row.spare_available && row.spare_rule && (
              <p className="hint">依据规则：{row.spare_rule.prose_zh}</p>
            )}
            <div className="btn-row">
              <input value={assignee} placeholder="维修人，如 张师傅"
                onChange={(e) => setAssignees(
                  (a) => ({ ...a, [wo.work_order_no]: e.target.value }))} />
              <button className="btn primary"
                onClick={() => act('assign_work_order', wo.work_order_no,
                  { assignee: assignee || '张师傅' }, '已派工')}>
                派工
              </button>
              {row.completable && (
                <button className="btn"
                  onClick={() => act('complete_work_order', wo.work_order_no,
                    { completion_note: '维修完成，试运行正常' }, '已完工')}>
                  完工
                </button>
              )}
            </div>
          </div>
        );
      })}

      <h3>全部工单（{data.work_orders.length}）</h3>
      <div className="table-wrap">
        <table>
          <thead>
            <tr><th>工单</th><th>设备</th><th>故障</th><th>优先级</th>
              <th>状态</th><th>维修人</th><th>要求完成</th></tr>
          </thead>
          <tbody>
            {data.work_orders.map((row) => (
              <tr key={row.work_order.work_order_no}>
                <td>{row.work_order.work_order_no}</td>
                <td>{row.equipment?.name}</td>
                <td>{row.work_order.fault_description}</td>
                <td>{PRIORITY_ZH[row.work_order.priority]}</td>
                <td>{STATUS_ZH[row.work_order.status]}</td>
                <td>{row.work_order.assignee || '—'}</td>
                <td>{row.work_order.due_date}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
