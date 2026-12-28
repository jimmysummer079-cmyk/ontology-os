import React, { useState } from 'react';
import { clone } from '../api.js';
import { Badge, Empty, Field } from './common.jsx';

export default function Actions({ ontology, rules, mutate, notify }) {
  const actions = ontology.action_types || [];
  return (
    <div>
      <p className="hint">
        动作是用户面唯一的写入口，运行时按已发布定义执行：先按 target_type 找目标对象，
        再逐条真查提交条件（submission_criteria 引用的规则，全部通过才放行；任一不通过、
        规则缺失或无法求值都会拒绝并写审计），然后按声明式 edit_ops 改状态、写审计。
        没有提交条件的动作不做规则门禁，可直接执行（参数与 edit_ops 校验仍会拦截不合法输入）。
        编辑进草稿，发布后生效。
      </p>
      <div className="action-grid">
        {actions.map((a) => (
          <ActionCard key={a.id} action={a} ontology={ontology} rules={rules}
            mutate={mutate} notify={notify} />
        ))}
        {!actions.length && <Empty>暂无动作定义。</Empty>}
      </div>
    </div>
  );
}

function ActionCard({ action, ontology, rules, mutate, notify }) {
  const [form, setForm] = useState(() => clone(action));
  const [busy, setBusy] = useState(false);
  const [editOpsText, setEditOpsText] = useState(
    () => JSON.stringify(action.edit_ops || [], null, 2));
  const dirty = JSON.stringify(form) !== JSON.stringify(action)
    || editOpsText !== JSON.stringify(action.edit_ops || [], null, 2);
  const set = (patch) => setForm((f) => ({ ...f, ...patch }));
  const setParam = (i, patch) => setForm((f) => ({
    ...f, parameters: f.parameters.map((p, j) => (j === i ? { ...p, ...patch } : p)),
  }));

  const criteria = form.submission_criteria || [];
  const toggleRule = (ruleId, checked) => {
    const ref = `rule:${ruleId}`;
    set({
      submission_criteria: checked
        ? [...criteria.filter((c) => c !== ref), ref]
        : criteria.filter((c) => c !== ref),
    });
  };

  const save = async () => {
    if (!form.display_name?.trim()) { notify('动作显示名不能为空。', 'err'); return; }
    let editOps;
    try {
      editOps = JSON.parse(editOpsText);
      if (!Array.isArray(editOps) || !editOps.length) throw new Error('须为非空数组');
    } catch (e) {
      notify(`edit_ops 不是合法 JSON 数组：${e.message}`, 'err');
      return;
    }
    const payload = { ...form, edit_ops: editOps };
    setBusy(true);
    const done = await mutate(
      { method: 'PUT', path: `/api/draft/action-types/${encodeURIComponent(action.id)}`, body: { action_type: payload } },
      (draft) => {
        const i = draft.ontology.action_types.findIndex((a) => a.id === action.id);
        if (i >= 0) draft.ontology.action_types[i] = clone(payload);
      },
      `动作「${form.display_name}」已保存到草稿`,
    );
    setBusy(false);
  };

  return (
    <div className="card action-card">
      <h3>{form.display_name} <code>{action.id}</code>
        {dirty && <Badge tone="amber">有未保存改动</Badge>}</h3>
      <div className="form-grid">
        <Field label="显示名"><input value={form.display_name || ''}
          onChange={(e) => set({ display_name: e.target.value })} /></Field>
        <Field label="目标对象类型 target_type">
          <select value={form.target_type || ''} onChange={(e) => set({ target_type: e.target.value })}>
            {ontology.object_types.map((o) => (
              <option key={o.id} value={o.id}>{o.display_name}（{o.id}）</option>
            ))}
          </select>
        </Field>
      </div>
      <Field label="状态变更说明 edits（人类可读，运行时执行的是下方 edit_ops）">
        <textarea rows={2} value={form.edits || ''}
          onChange={(e) => set({ edits: e.target.value })} /></Field>
      <Field label="声明式编辑 edit_ops（JSON 数组，发布后按此执行）">
        <textarea rows={6} className="mono" value={editOpsText}
          onChange={(e) => setEditOpsText(e.target.value)} /></Field>
      <p className="hint">每条 edit_op：op=set + property + value / value_from_param /
        value_expr 之一，可带 when 条件与 min/max。property 必须属于 target_type
        的属性，发布校验会拦截不匹配；改 target_type 后目标按新类型查找，
        只读类型会被明确拒绝。</p>
      {form.note && <p className="hint">{form.note}</p>}

      <h4>参数 parameters</h4>
      {(form.parameters || []).map((p, i) => (
        <div className="param-row" key={i}>
          <input className="mono" value={p.id} placeholder="参数 id"
            onChange={(e) => setParam(i, { id: e.target.value })} />
          <select value={p.type} onChange={(e) => setParam(i, { type: e.target.value })}>
            {['string', 'integer', 'number', 'boolean', 'date'].map((t) =>
              <option key={t} value={t}>{t}</option>)}
          </select>
          <label className="check">
            <input type="checkbox" checked={!!p.required}
              onChange={(e) => setParam(i, { required: e.target.checked })} /> 必填
          </label>
          <button className="icon-btn" title="删除参数"
            onClick={() => set({ parameters: form.parameters.filter((_, j) => j !== i) })}>✕</button>
        </div>
      ))}
      <button className="btn small" onClick={() => set({
        parameters: [...(form.parameters || []), { id: 'param', type: 'string', required: false }],
      })}>＋ 添加参数</button>

      <h4>提交条件 submission_criteria（规则引用）</h4>
      {rules.map((r) => (
        <label key={r.id} className="check block">
          <input type="checkbox" checked={criteria.includes(`rule:${r.id}`)}
            onChange={(e) => toggleRule(r.id, e.target.checked)} />
          {r.display_name} <code>rule:{r.id}</code>
        </label>
      ))}
      {criteria.filter((c) => !c.startsWith('rule:')).map((c) => (
        <p key={c} className="hint">其他条件：<code>{c}</code></p>
      ))}
      {!criteria.length && <p className="hint">无提交条件：不做规则门禁，动作可直接执行（仍写审计，参数与 edit_ops 校验照常）。勾选规则并发布后，运行时会逐条真查、不过就拒绝。</p>}

      <Field label="副作用 side_effects（每行一条）">
        <textarea rows={2} value={(form.side_effects || []).join('\n')}
          onChange={(e) => set({ side_effects: e.target.value.split('\n').filter((s) => s.trim()) })} />
      </Field>
      <div className="btn-row">
        <button className="btn primary" disabled={busy} onClick={save}>保存到草稿</button>
      </div>
    </div>
  );
}
