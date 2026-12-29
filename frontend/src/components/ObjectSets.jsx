import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { api, post, put, del, ok, errText, STATUS_ZH } from '../api.js';
import { Badge, Empty, ErrorBox, Field } from './common.jsx';

// 对象集用户面（阶段 1）：列表/新建、预览命中、批量预检、批量执行。
// 定义与求值语义见 docs/object-sets.md；批量处置走后端 batch-action，
// 预检按执行守卫链真查（规则/累计上限/状态机），执行逐条报 applied/rejected，部分成功明示。

const OPS = [
  ['eq', '等于'], ['ne', '不等于'], ['gt', '大于'], ['gte', '大于等于'],
  ['lt', '小于'], ['lte', '小于等于'], ['in', '在列表中'], ['not_in', '不在列表中'],
  ['contains', '包含'], ['exists', '有值'], ['not_exists', '无值'],
  ['between', '介于（下限,上限）'],
];

const emptyForm = (typeId) => ({
  id: '', display_name: '', object_type: typeId || 'purchase_order',
  kind: 'dynamic',
  conditions: [{ property: '', op: 'eq', value: '' }],
  staticIds: '',
});

// 演示预置：延期采购订单，点开新建即可预览/保存，免得演示时手敲条件。
const demoForm = () => ({
  id: 'delayed_po', display_name: '延期采购订单',
  object_type: 'purchase_order', kind: 'dynamic',
  conditions: [{ property: 'delay_days', op: 'gt', value: '0' }],
  staticIds: '',
});

function parseValue(raw, propType, op) {
  const one = (v) => {
    const s = String(v).trim();
    if (propType === 'integer' || propType === 'number') return Number(s);
    if (propType === 'boolean') return s === 'true';
    return s;
  };
  if (op === 'in' || op === 'not_in' || op === 'between') {
    return String(raw).split(',').map(one).filter((v) => v !== '');
  }
  return one(raw);
}

function formToDefinition(form, ontology) {
  const ot = ontology.object_types.find((t) => t.id === form.object_type);
  const propType = (pid) =>
    (ot?.properties || []).find((p) => p.id === pid)?.type;
  const definition = {
    id: form.id.trim(), display_name: form.display_name.trim() || form.id.trim(),
    object_type: form.object_type, kind: form.kind,
  };
  if (form.kind === 'static') {
    definition.object_ids = form.staticIds.split(/[\s,，]+/).filter(Boolean);
  } else {
    definition.filter = {
      all: form.conditions
        .filter((c) => c.property)
        .map((c) => (c.op === 'exists' || c.op === 'not_exists'
          ? { property: c.property, op: c.op }
          : { property: c.property, op: c.op,
              value: parseValue(c.value, propType(c.property), c.op) })),
    };
  }
  return definition;
}

// 已保存定义回填表单：只展开扁平 all 条件；嵌套定义提示用 API/CLI 改。
function definitionToForm(def) {
  const leaves = Array.isArray(def.filter) ? def.filter
    : (def.filter?.all || []);
  const flat = leaves.every((c) => c && c.property && c.op);
  return {
    form: {
      id: def.id, display_name: def.display_name || '',
      object_type: def.object_type, kind: def.kind || 'dynamic',
      conditions: flat && leaves.length
        ? leaves.map((c) => ({
            property: c.property, op: c.op,
            value: Array.isArray(c.value) ? c.value.join(',') : String(c.value ?? ''),
          }))
        : [{ property: '', op: 'eq', value: '' }],
      staticIds: (def.object_ids || []).join('\n'),
    },
    flat,
  };
}

export default function ObjectSets({ ontology, refreshKey, notify, onOpenObject }) {
  const types = ontology.object_types || [];
  const [sets, setSets] = useState(null);
  const [selectedId, setSelectedId] = useState(null);
  const [evaluation, setEvaluation] = useState(null);
  const [error, setError] = useState(null);
  const [form, setForm] = useState(null); // null=不编辑；{...} 新建/编辑中
  const [editingId, setEditingId] = useState(null);
  const [preview, setPreview] = useState(null);
  const [actionId, setActionId] = useState('');
  const [params, setParams] = useState({});
  const [precheck, setPrecheck] = useState(null);
  const [batchResult, setBatchResult] = useState(null);
  const [busy, setBusy] = useState(false);

  const otOf = useCallback(
    (id) => types.find((t) => t.id === id), [types]);
  const selected = (sets || []).find((s) => s.id === selectedId) || null;
  const batchActions = useMemo(
    () => (ontology.action_types || []).filter(
      (a) => selected && a.target_type === selected.object_type),
    [ontology, selected]);
  const batchAction = batchActions.find((a) => a.id === actionId)
    || batchActions[0] || null;

  const evaluate = useCallback(async (setId) => {
    const res = await api(`/api/object-sets/${encodeURIComponent(setId)}`);
    if (ok(res)) { setEvaluation(res.data); setError(null); }
    else setError(`对象集求值失败：${errText(res)}`);
  }, []);

  const load = useCallback(async (keepId) => {
    const res = await api('/api/object-sets');
    if (!ok(res)) {
      setError(`对象集列表加载失败：${errText(res)}`);
      setSets([]);
      return;
    }
    const list = res.data.object_sets || [];
    setSets(list);
    setError(null);
    const next = list.some((s) => s.id === keepId) ? keepId
      : list[0]?.id || null;
    setSelectedId(next);
    if (next) await evaluate(next);
    else setEvaluation(null);
  }, [evaluate]);
  useEffect(() => { load(selectedId); }, [refreshKey]); // eslint-disable-line

  const select = async (setId) => {
    setSelectedId(setId);
    setPrecheck(null);
    setBatchResult(null);
    setActionId('');
    setParams({});
    await evaluate(setId);
  };

  const runPreview = async () => {
    setBusy(true);
    const res = await post('/api/object-sets/preview', {
      object_set: formToDefinition(form, ontology),
    });
    setBusy(false);
    if (ok(res)) { setPreview(res.data); setError(null); }
    else { setPreview(null); setError(`预览失败：${errText(res)}`); }
  };

  const save = async () => {
    setBusy(true);
    const definition = formToDefinition(form, ontology);
    const res = editingId
      ? await put(`/api/object-sets/${encodeURIComponent(editingId)}`,
                  { object_set: definition })
      : await post('/api/object-sets', { object_set: definition });
    setBusy(false);
    if (!ok(res)) { setError(`保存失败：${errText(res)}`); return; }
    notify(editingId ? `对象集 ${editingId} 已更新` : `对象集 ${definition.id} 已保存`);
    setForm(null);
    setEditingId(null);
    setPreview(null);
    await load(definition.id);
  };

  const remove = async (setId) => {
    if (!window.confirm(`删除对象集 ${setId}？只删定义，不影响对象数据。`)) return;
    const res = await del(`/api/object-sets/${encodeURIComponent(setId)}`);
    if (!ok(res)) { setError(`删除失败：${errText(res)}`); return; }
    notify(`对象集 ${setId} 已删除`);
    setPrecheck(null);
    setBatchResult(null);
    await load(null);
  };

  const batchParams = () => Object.fromEntries(
    Object.entries(params).filter(([, v]) => v !== '' && v != null));

  const runPrecheck = async () => {
    if (!selected || !batchAction) return;
    setBusy(true);
    const res = await post(
      `/api/object-sets/${encodeURIComponent(selected.id)}/batch-action`,
      { action_id: batchAction.id, params: batchParams(), dry_run: true });
    setBusy(false);
    if (ok(res)) { setPrecheck(res.data); setBatchResult(null); setError(null); }
    else setError(`批量预检失败：${errText(res)}`);
  };

  const runBatch = async () => {
    if (!selected || !batchAction) return;
    const count = evaluation?.count ?? 0;
    if (!window.confirm(
      `对对象集「${selected.display_name}」命中的 ${count} 个对象批量执行`
      + `「${batchAction.display_name}」？被规则拒绝的会逐条明示，不影响其余对象。`)) return;
    setBusy(true);
    const res = await post(
      `/api/object-sets/${encodeURIComponent(selected.id)}/batch-action`,
      { action_id: batchAction.id, params: batchParams(), dry_run: false });
    setBusy(false);
    if (!ok(res)) { setError(`批量执行失败：${errText(res)}`); return; }
    setBatchResult(res.data);
    setPrecheck(null);
    notify(`批量${batchAction.display_name}完成：成功 ${res.data.applied}，`
      + `被拒 ${res.data.rejected}`,
      res.data.rejected ? 'warn' : 'ok');
    await evaluate(selected.id); // 命中随处置结果刷新（dynamic 持续命中）
  };

  if (sets === null) return <p className="hint">正在加载对象集…</p>;
  return (
    <div>
      <p className="hint">
        对象集按「类型 + 过滤条件」圈一组对象，保存后复用：
        dynamic 每次按当前数据持续命中，static 是固定主键名单。
        选中对象集后可批量预检（真查规则与状态机）和批量执行，部分成功逐条明示。
      </p>
      <ErrorBox error={error} onRetry={() => load(selectedId)} />
      <div className="split rules-split">
        <div>
          <div className="btn-row">
            <button className="btn primary" onClick={() => {
              setForm(demoForm()); setEditingId(null); setPreview(null);
            }}>＋ 新建对象集</button>
          </div>
          <div className="rule-list">
            {sets.map((s) => (
              <button key={s.id}
                className={`list-item${s.id === selectedId ? ' active' : ''}`}
                onClick={() => select(s.id)}>
                <span className="list-item-title">{s.display_name}
                  <Badge tone={s.kind === 'static' ? 'amber' : 'blue'}>
                    {s.kind === 'static' ? 'static 名单' : 'dynamic 条件'}
                  </Badge>
                </span>
                <span className="hint"><code>{s.id}</code> ·{' '}
                  {otOf(s.object_type)?.display_name || s.object_type}</span>
              </button>
            ))}
            {!sets.length && (
              <Empty>还没有对象集。点「新建对象集」，已预置「延期采购订单」示例，
                预览命中后保存即可批量处置。</Empty>
            )}
          </div>
        </div>

        <div>
          {form && (
            <SetForm form={form} setForm={setForm} ontology={ontology}
              editingId={editingId} preview={preview} busy={busy}
              onPreview={runPreview} onSave={save}
              onCancel={() => { setForm(null); setEditingId(null); setPreview(null); }}
              onOpenObject={onOpenObject} />
          )}

          {selected && evaluation && (
            <div className="card">
              <div className="btn-row spread">
                <h3>{selected.display_name} <code>{selected.id}</code>
                  <Badge tone="grey">命中 {evaluation.count}</Badge>
                  {evaluation.missing_ids?.length > 0 && (
                    <Badge tone="red">失效主键 {evaluation.missing_ids.length}</Badge>)}
                </h3>
                <span className="btn-row">
                  <button className="btn small" onClick={() => {
                    const { form: f, flat } = definitionToForm(selected);
                    if (!flat) {
                      setError('该对象集含嵌套过滤，界面只支持扁平条件编辑；'
                        + '请用 API/CLI 修改，或新建一个扁平条件对象集。');
                      return;
                    }
                    setForm(f); setEditingId(selected.id); setPreview(null);
                  }}>编辑定义</button>
                  <button className="btn small danger"
                    onClick={() => remove(selected.id)}>删除</button>
                </span>
              </div>
              <p className="hint">
                {selected.kind === 'static'
                  ? `static 名单：${(selected.object_ids || []).join('、')}`
                  : `dynamic 条件：${describeFilter(selected.filter, otOf(selected.object_type))}`}
                {selected.created_by && <> · 保存者 {selected.created_by}</>}
              </p>
              <HitTable evaluation={evaluation} ot={otOf(selected.object_type)}
                onOpenObject={onOpenObject} />

              <h4>批量处置</h4>
              {!batchActions.length && (
                <Empty>没有以「{otOf(selected.object_type)?.display_name
                  || selected.object_type}」为目标的动作，无法批量处置。</Empty>
              )}
              {batchAction && (
                <>
                  <div className="btn-row">
                    <select aria-label="批量动作" value={batchAction.id}
                      onChange={(e) => {
                        setActionId(e.target.value);
                        setParams({}); setPrecheck(null); setBatchResult(null);
                      }}>
                      {batchActions.map((a) => (
                        <option key={a.id} value={a.id}>{a.display_name}</option>
                      ))}
                    </select>
                    {(batchAction.parameters || []).map((p) => (
                      <input key={p.id} className="search"
                        type={p.type === 'date' ? 'date' : 'text'}
                        placeholder={`${p.id}${p.required ? '（必填）' : '（可选）'}`}
                        value={params[p.id] || ''}
                        onChange={(e) => setParams(
                          { ...params, [p.id]: e.target.value })} />
                    ))}
                  </div>
                  <div className="btn-row">
                    <button className="btn" disabled={busy || !evaluation.count}
                      onClick={runPrecheck}>批量预检（查规则+状态机）</button>
                    <button className="btn primary"
                      disabled={busy || !evaluation.count} onClick={runBatch}>
                      批量执行{batchAction.display_name}（{evaluation.count} 个）
                    </button>
                  </div>
                  {precheck && <PrecheckTable result={precheck} />}
                  {batchResult && <BatchResultTable result={batchResult} />}
                </>
              )}
            </div>
          )}
          {!selected && !form && <Empty>← 新建或选择一个对象集。</Empty>}
        </div>
      </div>
    </div>
  );
}

function describeFilter(filter, ot) {
  const leaves = Array.isArray(filter) ? filter : (filter?.all || []);
  if (!leaves.length) return '全部对象（无过滤）';
  const opZh = Object.fromEntries(OPS);
  return leaves.map((c) => {
    const prop = (ot?.properties || []).find((p) => p.id === c.property);
    const label = prop?.display_name || c.property;
    return c.value == null
      ? `${label} ${opZh[c.op] || c.op}`
      : `${label} ${opZh[c.op] || c.op} ${Array.isArray(c.value)
          ? c.value.join(',') : c.value}`;
  }).join(' 且 ');
}

function HitTable({ evaluation, ot, onOpenObject }) {
  const props = (ot?.properties || []).slice(0, 5);
  if (!evaluation.objects?.length) {
    return <Empty>当前没有命中对象{evaluation.missing_ids?.length
      ? `（失效主键：${evaluation.missing_ids.join('、')}）` : ''}。</Empty>;
  }
  return (
    <div className="table-wrap">
      <table>
        <thead><tr>
          <th>{ot?.primary_key || '主键'}</th>
          {props.filter((p) => p.id !== ot?.primary_key)
            .map((p) => <th key={p.id}>{p.display_name}</th>)}
          <th />
        </tr></thead>
        <tbody>
          {evaluation.objects.map((obj) => {
            const pk = obj[ot?.primary_key];
            return (
              <tr key={String(pk)}>
                <td><code>{pk}</code>
                  {obj.status && <Badge tone="grey">
                    {STATUS_ZH[obj.status] || obj.status}</Badge>}</td>
                {props.filter((p) => p.id !== ot?.primary_key).map((p) => (
                  <td key={p.id}>{p.dictionary?.[obj[p.id]]
                    || String(obj[p.id] ?? '—')}</td>
                ))}
                <td><button className="btn small"
                  onClick={() => onOpenObject(evaluation.object_type, pk)}>
                  详情</button></td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {evaluation.truncated && (
        <p className="hint">明细已截断，命中总数 {evaluation.count}。</p>)}
      {evaluation.missing_ids?.length > 0 && (
        <p className="hint err-text">失效主键（对象不存在）：
          {evaluation.missing_ids.join('、')}</p>)}
    </div>
  );
}

function PrecheckTable({ result }) {
  return (
    <div>
      <p className={`msg ${result.eligible === result.count ? 'ok' : 'err'}`}>
        预检：{result.count} 个目标中 {result.eligible} 个可处置，
        {result.count - result.eligible} 个会被规则拒绝（未改数据、未写审计）。
      </p>
      <div className="table-wrap"><table>
        <thead><tr><th>目标</th><th>预检</th><th>原因</th></tr></thead>
        <tbody>
          {result.targets.map((r) => (
            <tr key={r.target_id}>
              <td><code>{r.target_id}</code></td>
              <td>{r.eligible
                ? <Badge tone="blue">可处置</Badge>
                : <Badge tone="red">会被拒绝</Badge>}</td>
              <td>{r.eligible ? '提交条件通过'
                : <>{r.reason}{r.rule_id && <>（规则 <code>{r.rule_id}</code>）</>}</>}</td>
            </tr>
          ))}
        </tbody>
      </table></div>
    </div>
  );
}

function BatchResultTable({ result }) {
  const partial = result.applied > 0 && result.rejected > 0;
  return (
    <div>
      <p className={`msg ${result.rejected ? 'err' : 'ok'}`} role="alert">
        {partial
          ? `部分成功：成功 ${result.applied} 个，被拒 ${result.rejected} 个`
            + '（被拒原因逐条见下，成功与拒绝都已写审计）。'
          : result.rejected
            ? `全部被拒：${result.rejected} 个（原因逐条见下，拒绝已写审计）。`
            : `全部成功：${result.applied} 个对象已处置并写审计。`}
      </p>
      <div className="table-wrap"><table>
        <thead><tr><th>目标</th><th>结果</th><th>说明</th></tr></thead>
        <tbody>
          {result.results.map((r) => (
            <tr key={r.target_id}>
              <td><code>{r.target_id}</code></td>
              <td>{r.outcome === 'applied'
                ? <Badge tone="blue">已执行</Badge>
                : <Badge tone="red">被拒绝</Badge>}</td>
              <td>{r.message}{r.rule_id && <>（规则 <code>{r.rule_id}</code>）</>}</td>
            </tr>
          ))}
        </tbody>
      </table></div>
    </div>
  );
}

function SetForm({ form, setForm, ontology, editingId, preview, busy,
                   onPreview, onSave, onCancel, onOpenObject }) {
  const types = ontology.object_types || [];
  const ot = types.find((t) => t.id === form.object_type);
  const set = (patch) => setForm({ ...form, ...patch });
  const setCondition = (i, patch) => set({
    conditions: form.conditions.map((c, j) => (j === i ? { ...c, ...patch } : c)),
  });
  return (
    <div className="card">
      <h3>{editingId ? `编辑对象集 ${editingId}` : '新建对象集'}</h3>
      <div className="form-grid">
        <Field label="对象集 id（小写蛇形）">
          <input value={form.id} disabled={!!editingId}
            placeholder="如 delayed_po"
            onChange={(e) => set({ id: e.target.value })} />
        </Field>
        <Field label="显示名">
          <input value={form.display_name} placeholder="如 延期采购订单"
            onChange={(e) => set({ display_name: e.target.value })} />
        </Field>
        <Field label="对象类型">
          <select value={form.object_type} onChange={(e) => set({
            object_type: e.target.value,
            conditions: [{ property: '', op: 'eq', value: '' }],
          })}>
            {types.map((t) => (
              <option key={t.id} value={t.id}>
                {t.display_name}（{t.id}）</option>
            ))}
          </select>
        </Field>
        <Field label="形态">
          <select value={form.kind} onChange={(e) => set({ kind: e.target.value })}>
            <option value="dynamic">dynamic 条件圈选（持续命中）</option>
            <option value="static">static 主键名单（固定成员）</option>
          </select>
        </Field>
      </div>

      {form.kind === 'dynamic' ? (
        <>
          <h4>过滤条件（全部满足）</h4>
          {form.conditions.map((c, i) => (
            <div key={i} className="btn-row">
              <select aria-label="属性" value={c.property}
                onChange={(e) => setCondition(i, { property: e.target.value })}>
                <option value="">选择属性…</option>
                {(ot?.properties || []).map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.display_name}（{p.id}）</option>
                ))}
              </select>
              <select aria-label="运算符" value={c.op}
                onChange={(e) => setCondition(i, { op: e.target.value })}>
                {OPS.map(([op, label]) => (
                  <option key={op} value={op}>{label}</option>
                ))}
              </select>
              {c.op !== 'exists' && c.op !== 'not_exists' && (
                <input className="search" value={c.value}
                  placeholder={['in', 'not_in', 'between'].includes(c.op)
                    ? '逗号分隔，如 1,5' : '条件值'}
                  onChange={(e) => setCondition(i, { value: e.target.value })} />
              )}
              <button className="icon-btn" aria-label="删除条件"
                onClick={() => set({
                  conditions: form.conditions.filter((_, j) => j !== i),
                })}>✕</button>
            </div>
          ))}
          <button className="btn small" onClick={() => set({
            conditions: [...form.conditions,
                         { property: '', op: 'eq', value: '' }],
          })}>＋ 加条件</button>
        </>
      ) : (
        <Field label="主键列表（每行一个，或逗号分隔）">
          <textarea rows={4} value={form.staticIds}
            placeholder={'PO-2026-001\nPO-2026-002'}
            onChange={(e) => set({ staticIds: e.target.value })} />
        </Field>
      )}

      <div className="btn-row">
        <button className="btn" disabled={busy} onClick={onPreview}>
          预览命中</button>
        <button className="btn primary" disabled={busy || !form.id.trim()}
          onClick={onSave}>{editingId ? '保存更新' : '保存对象集'}</button>
        <button className="btn ghost" onClick={onCancel}>取消</button>
      </div>
      {preview && (
        <>
          <p className="msg ok">预览命中 {preview.count} 个
            {preview.missing_ids?.length > 0
              && `，失效主键 ${preview.missing_ids.length} 个`}（尚未保存）</p>
          <HitTable evaluation={preview} ot={ot} onOpenObject={onOpenObject} />
        </>
      )}
    </div>
  );
}
