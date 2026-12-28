import React from 'react';

export function Modal({ title, onClose, children, wide }) {
  return (
    <div className="modal-mask" onClick={onClose}>
      <div className={`modal${wide ? ' wide' : ''}`} onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <h3>{title}</h3>
          <button className="icon-btn" onClick={onClose} aria-label="关闭">✕</button>
        </div>
        {children}
      </div>
    </div>
  );
}

export function Field({ label, children, hint }) {
  return (
    <label className="field">
      <span className="field-label">{label}</span>
      {children}
      {hint && <span className="hint">{hint}</span>}
    </label>
  );
}

export function Badge({ tone = 'grey', children }) {
  return <span className={`badge b-${tone}`}>{children}</span>;
}

export function Empty({ children }) {
  return <p className="hint empty">{children}</p>;
}

export function ErrorBox({ error, onRetry }) {
  if (!error) return null;
  return (
    <div className="msg err" role="alert">
      ✗ {error}
      {onRetry && <> <button className="link-btn" onClick={onRetry}>重试</button></>}
    </div>
  );
}

const FACTOR_ZH = {
  delay_days: '延期天数', supplier_tier: '供应商等级',
  inventory_shortage: '库存缺口', receipt_coverage: '到货覆盖',
};

// derived.risk_factors 实际形状为字典 {factor_id:{value,points,max_points,...}}，
// 也兼容字符串/对象数组，统一渲染成拆解清单。
export function RiskFactors({ factors }) {
  if (!factors) return null;
  const entries = Array.isArray(factors)
    ? factors.map((f, i) => [String(i), f])
    : Object.entries(factors);
  if (!entries.length) return null;
  return (
    <ul className="factor-list">
      {entries.map(([key, f]) => {
        if (typeof f === 'string') return <li key={key}>{f}</li>;
        const label = f.label_zh || FACTOR_ZH[key] || f.name || f.factor || key;
        const pts = f.points ?? f.contribution ?? f.score ?? f.weight;
        const detail = f.detail_zh || f.detail || f.description
          || (f.value != null ? `当前值 ${f.value}` : null)
          || (f.worst_available_ratio != null ? `最低库存比 ${f.worst_available_ratio}` : null)
          || (f.coverage != null ? `覆盖率 ${Math.round(f.coverage * 100)}%` : null);
        return (
          <li key={key}>
            {label}
            {pts != null && (
              <span className="factor-pts"> +{fmtScore(pts)}{f.max_points != null ? ` / ${f.max_points}` : ''}</span>
            )}
            {detail && <span className="hint">（{detail}）</span>}
          </li>
        );
      })}
    </ul>
  );
}

export const fmtScore = (v) => {
  if (v == null || Number.isNaN(Number(v))) return '—';
  const n = Math.round(Number(v) * 10) / 10;
  return Number.isInteger(n) ? String(n) : n.toFixed(1);
};

export const fmtPct = (v) =>
  v == null || Number.isNaN(Number(v)) ? '—' : `${Math.round(Number(v) * (Number(v) <= 1 ? 100 : 1))}%`;
