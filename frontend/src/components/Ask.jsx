import React, { useState } from 'react';
import { post, ok, errText } from '../api.js';
import { Badge, ErrorBox } from './common.jsx';

// 智能问数（用户面）：自然语言问题 -> 后端规则解析（对象/字段/筛选/聚合）
// -> 带出处回答。不依赖外部大模型；解析不了后端明确说不懂并给示例。
const EXAMPLES = [
  '延期采购订单有多少？',
  '按供应商统计延期采购订单数量',
  '采购订单订购数量总和是多少？',
  '平均延期天数是多少？',
  '哪些库存低于安全库存？',
  '海运中的货物有几票？',
  '按仓库统计可用库存总和',
  'A级供应商有几家？',
];

export default function Ask({ notify }) {
  const [question, setQuestion] = useState('');
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);
  const [history, setHistory] = useState([]);

  const ask = async (q) => {
    const text = (q ?? question).trim();
    if (!text) return;
    setQuestion(text);
    const res = await post('/api/ask', { question: text });
    if (ok(res)) {
      setResult(res.data);
      setError(null);
      setHistory((h) => [{ q: text, a: res.data.answer }, ...h].slice(0, 8));
    } else {
      setError(`问数失败：${errText(res)}`);
      notify(`问数失败：${errText(res)}`, 'err');
    }
  };

  const rows = result?.rows || [];
  const rowKeys = rows.length ? Object.keys(rows[0]) : [];

  return (
    <div>
      <h2>智能问数</h2>
      <p className="hint">
        用一句话问数：按本体对象/字段解析，支持计数、求和、平均、最大/最小、
        按供应商/仓库等分组、延期/冻结/低于安全库存等筛选。
        回答带口径与出处对象；听不懂会明说，不编数。
      </p>
      <div className="btn-row">
        <input className="search" style={{ flex: '1 1 420px', maxWidth: 640 }}
          placeholder="例如：延期采购订单有多少？"
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter') ask(); }} />
        <button className="btn primary" onClick={() => ask()}>问数</button>
      </div>
      <div className="btn-row">
        {EXAMPLES.map((ex) => (
          <button key={ex} className="chip" onClick={() => ask(ex)}>{ex}</button>
        ))}
      </div>
      <ErrorBox error={error} />
      {result && (
        <div className="card">
          <div className="btn-row spread">
            <strong>{result.question}</strong>
            <Badge tone={result.understood ? 'green' : 'amber'}>
              {result.understood ? '已解析' : '没听懂'}
            </Badge>
          </div>
          <p style={{ fontSize: 16 }}>{result.answer}</p>
          {rows.length > 0 && (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>{rowKeys.map((k) => <th key={k}>{k}</th>)}</tr>
                </thead>
                <tbody>
                  {rows.map((r, i) => (
                    <tr key={i}>
                      {rowKeys.map((k) => (
                        <td key={k}>
                          {Array.isArray(r[k]) ? r[k].join('、')
                            : String(r[k] ?? '')}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {result.provenance && (
            <p className="hint">
              口径：{result.provenance.caliber}；出处对象：
              {result.provenance.source_ids.join('、') || '无'}
              （对象浏览器按主键可复核）
            </p>
          )}
          {!result.understood && (
            <p className="hint">试试上面的示例问法，或把对象类型说清楚（如采购订单、库存、货物）。</p>
          )}
        </div>
      )}
      {history.length > 1 && (
        <div className="card">
          <strong>最近问答</strong>
          {history.slice(1).map((h, i) => (
            <p key={i} className="hint">{h.q} → {h.a}</p>
          ))}
        </div>
      )}
    </div>
  );
}
