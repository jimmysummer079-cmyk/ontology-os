import React, { useState } from 'react';
import { clone } from '../api.js';
import { Badge, Empty, Field } from './common.jsx';

// 派生属性声明化（阶段 1）：声明在本体定义 derived_properties 里，
// 配置面可看可改（显示名/说明/参数/输入声明），保存进草稿、发布后
// 运行时按新声明求值。function_ref 只能选内置注册函数，不写任意代码。
const FUNCTION_REFS = ['delay_risk_score', 'kit_rate'];

export default function Derived({ ontology, mutate, notify }) {
  const items = ontology.derived_properties || [];
  return (
    <div>
      <p className="hint">
        派生属性在定义里声明、运行时求值：延期风险分、齐套率的权重与口径
        都在下方 parameters 里，改完保存到草稿、发布后工作台与对象详情
        立刻按新参数算。inputs 声明求值要读的关联对象（等值匹配），
        function_ref 只能引用内置注册函数。
      </p>
      <div className="action-grid">
        {items.map((d) => (
          <DerivedCard key={d.id} item={d} ontology={ontology}
            mutate={mutate} notify={notify} />
        ))}
        {!items.length && <Empty>暂无派生属性声明。</Empty>}
      </div>
    </div>
  );
}

function DerivedCard({ item, ontology, mutate, notify }) {
  const [form, setForm] = useState(() => clone(item));
  const [busy, setBusy] = useState(false);
  const [inputsText, setInputsText] = useState(
    () => JSON.stringify(item.inputs || [], null, 2));
  const dirty = JSON.stringify(form) !== JSON.stringify(item)
    || inputsText !== JSON.stringify(item.inputs || [], null, 2);
  const set = (patch) => setForm((f) => ({ ...f, ...patch }));
  const setParam = (name, value) => setForm((f) => ({
    ...f, parameters: { ...(f.parameters || {}), [name]: value },
  }));

  const save = async () => {
    if (!form.display_name?.trim()) { notify('派生属性显示名不能为空。', 'err'); return; }
    let inputs;
    try {
      inputs = JSON.parse(inputsText);
      if (!Array.isArray(inputs)) throw new Error('须为数组');
    } catch (e) {
      notify(`inputs 不是合法 JSON 数组：${e.message}`, 'err');
      return;
    }
    const payload = { ...form, inputs };
    setBusy(true);
    await mutate(
      { method: 'PUT', path: `/api/draft/derived-properties/${encodeURIComponent(item.id)}`, body: { derived_property: payload } },
      (draft) => {
        const list = draft.ontology.derived_properties || [];
        const i = list.findIndex((d) => d.id === item.id);
        if (i >= 0) list[i] = clone(payload);
        draft.ontology.derived_properties = list;
      },
      `派生属性「${form.display_name}」已保存到草稿，发布后按新声明求值`,
    );
    setBusy(false);
  };

  const remove = async () => {
    if (!window.confirm(`删除派生属性「${item.display_name}」声明？发布后运行时不再求值。`)) return;
    setBusy(true);
    await mutate(
      { method: 'DELETE', path: `/api/draft/derived-properties/${encodeURIComponent(item.id)}` },
      (draft) => {
        draft.ontology.derived_properties = (draft.ontology.derived_properties || [])
          .filter((d) => d.id !== item.id);
      },
      `派生属性「${item.display_name}」已从草稿删除`,
    );
    setBusy(false);
  };

  return (
    <div className="card action-card">
      <h3>{form.display_name} <code>{item.id}</code>
        {dirty && <Badge tone="amber">有未保存改动</Badge>}</h3>
      <div className="form-grid">
        <Field label="显示名"><input value={form.display_name || ''}
          onChange={(e) => set({ display_name: e.target.value })} /></Field>
        <Field label="目标对象类型 object_type">
          <select value={form.object_type || ''}
            onChange={(e) => set({ object_type: e.target.value })}>
            {ontology.object_types.map((o) => (
              <option key={o.id} value={o.id}>{o.display_name}（{o.id}）</option>
            ))}
          </select>
        </Field>
        <Field label="内置函数 function_ref">
          <select value={form.function_ref || ''}
            onChange={(e) => set({ function_ref: e.target.value })}>
            {FUNCTION_REFS.map((f) => <option key={f} value={f}>{f}</option>)}
          </select>
        </Field>
        <Field label="单位 unit"><input value={form.unit || ''}
          onChange={(e) => set({ unit: e.target.value })} /></Field>
      </div>
      <Field label="说明 description">
        <textarea rows={2} value={form.description || ''}
          onChange={(e) => set({ description: e.target.value })} /></Field>

      <h4>参数 parameters（发布后运行时按此求值）</h4>
      {Object.entries(form.parameters || {}).map(([name, value]) => (
        <div className="param-row" key={name}>
          <code>{name}</code>
          {typeof value === 'boolean' ? (
            <label className="check">
              <input type="checkbox" checked={value}
                onChange={(e) => setParam(name, e.target.checked)} /> 计入
            </label>
          ) : (
            <input type="number" step="any" value={value}
              onChange={(e) => setParam(name, Number(e.target.value))} />
          )}
          <span className="hint">{typeof value === 'boolean' ? '布尔' : '数字'}</span>
          <span />
        </div>
      ))}
      {!Object.keys(form.parameters || {}).length && (
        <p className="hint">无参数声明，运行时用内置默认值。</p>
      )}

      <Field label="输入声明 inputs（JSON：alias/object_type/cardinality/match）">
        <textarea rows={6} className="mono" value={inputsText}
          onChange={(e) => setInputsText(e.target.value)} /></Field>
      <p className="hint">
        match 是 {'{目标字段: 关联字段}'} 等值匹配，cardinality=one 取首个、
        many 取全部；发布校验会查两端字段都是真实属性。拆解键
        breakdown_key：<code>{form.breakdown_key || '—'}</code>
      </p>
      <div className="btn-row">
        <button className="btn primary" disabled={busy} onClick={save}>保存到草稿</button>
        <button className="btn danger" disabled={busy} onClick={remove}>删除声明</button>
      </div>
    </div>
  );
}
