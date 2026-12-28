import React, { useEffect, useState } from 'react';
import { api, post, ok, errText, clone } from '../api.js';
import { Badge, Empty, Field, Modal } from './common.jsx';

const KIND_ZH = { validation: '校验规则', decision: '判定规则', derivation: '派生规则' };

// 与后端 rules.chinese_projection 同口径：投影按当前草稿表单实时拼，
// 不再拿已发布版投影冒充草稿（Miller P0 错位）。
function draftProjection(form) {
  let text = form.expression || '';
  [...(form.bindings || [])].sort((a, b) => b.alias.length - a.alias.length)
    .forEach((b) => { text = text.split(b.alias).join(b.label_zh || b.alias); });
  [['<=', '≤'], ['>=', '≥'], ['!=', '≠'], ['==', '='],
   [' and ', ' 且 '], [' or ', ' 或 '], ['not ', '非 ']]
    .forEach(([src, dst]) => { text = text.split(src).join(dst); });
  return text;
}

const CN_NUM = { 零: 0, 一: 1, 二: 2, 两: 2, 三: 3, 四: 4, 五: 5, 六: 6, 七: 7, 八: 8, 九: 9, 十: 10 };
function numbersIn(text) {
  const nums = new Set();
  ((text || '').match(/\d+(?:\.\d+)?/g) || []).forEach((raw) => nums.add(Number(raw)));
  [...(text || '')].forEach((ch) => { if (ch in CN_NUM) nums.add(CN_NUM[ch]); });
  return nums;
}
// 与后端 prose_projection_check 同口径：原文数字不在投影中 = 原文可能过期。
function proseMismatch(form, projection) {
  const proj = numbersIn(projection);
  return [...numbersIn(form.prose_zh)].filter((n) => !proj.has(n)).sort((a, b) => a - b);
}

export default function Rules({ draftRules, publishedRules, ontology, mutate, notify }) {
  const [selectedId, setSelectedId] = useState(null);
  const [newOpen, setNewOpen] = useState(false);
  useEffect(() => {
    if (!selectedId && draftRules.length) setSelectedId(draftRules[0].id);
    if (selectedId && !draftRules.some((r) => r.id === selectedId)) {
      setSelectedId(draftRules[0]?.id || null);
    }
  }, [draftRules, selectedId]);

  const rule = draftRules.find((r) => r.id === selectedId);
  const published = publishedRules.find((r) => r.id === selectedId);

  return (
    <div>
      <p className="hint">
        每条规则三栏对照：语文原文（人定的制度）｜中文投影（确定性拼句，读到的就是执行的）｜
        表达式 + 字段绑定（机执行）。编辑进草稿，发布后投影由后端按新表达式重算。
      </p>
      <div className="split rules-split">
        <aside className="detail rule-list">
          <div className="btn-row spread">
            <h3>规则（{draftRules.length}）</h3>
            <button className="btn small primary" onClick={() => setNewOpen(true)}>＋ 新增规则</button>
          </div>
          {draftRules.map((r) => (
            <button key={r.id} className={`list-item${r.id === selectedId ? ' active' : ''}`}
              onClick={() => setSelectedId(r.id)}>
              <span className="list-item-title">{r.display_name}</span>
              <span className="hint"><code>{r.id}</code> · {KIND_ZH[r.kind] || r.kind}
                {publishedRules.some((p) => p.id === r.id) ? '' : ' · 草稿新增'}
                {r.prose_check?.mismatch ? ' · ⚠ 语文/投影数字不一致' : ''}</span>
            </button>
          ))}
          {!draftRules.length && <Empty>暂无规则，点「新增规则」建第一条。</Empty>}
          <ValidateCard notify={notify} />
        </aside>
        <div>
          {rule
            ? <RuleEditor key={rule.id} rule={rule} published={published}
                ontology={ontology} mutate={mutate} notify={notify}
                onDeleted={() => setSelectedId(null)} />
            : <div className="card"><Empty>← 选择一条规则编辑。</Empty></div>}
        </div>
      </div>
      {newOpen && (
        <NewRuleModal draftRules={draftRules} mutate={mutate}
          onClose={() => setNewOpen(false)}
          onCreated={(id) => { setNewOpen(false); setSelectedId(id); }} />
      )}
    </div>
  );
}

function RuleEditor({ rule, published, ontology, mutate, notify, onDeleted }) {
  const [form, setForm] = useState(() => clone(rule));
  const [ctxText, setCtxText] = useState(() =>
    JSON.stringify(rule.tests?.[0]?.input ?? {}, null, 2));
  const [tryOut, setTryOut] = useState(null);
  const [sampleTexts, setSampleTexts] = useState(() =>
    (rule.tests || []).map((t) => JSON.stringify(t.input ?? {}, null, 2)));
  const [syncOut, setSyncOut] = useState(null);
  const [validateOut, setValidateOut] = useState(null);
  const [busy, setBusy] = useState(false);
  const dirty = JSON.stringify(form) !== JSON.stringify(rule);

  const set = (patch) => setForm((f) => ({ ...f, ...patch }));
  const setBinding = (i, patch) => setForm((f) => ({
    ...f, bindings: f.bindings.map((b, j) => (j === i ? { ...b, ...patch } : b)),
  }));

  const validate = async (expression) => {
    const res = await post('/api/rules/validate', { expression });
    if (ok(res)) {
      setValidateOut(res.data.ok
        ? { ok: true, text: `✓ 表达式合法（引擎 ${res.data.engine || ''}）` }
        : { ok: false, text: `✗ 诊断：${(res.data.errors || []).join('；')}` });
    } else {
      setValidateOut({ ok: false, text: `✗ 校验请求失败：${errText(res)}` });
    }
    return res;
  };

  const tryRun = async () => {
    let context;
    try { context = JSON.parse(ctxText); }
    catch (e) { setTryOut({ ok: false, text: `上下文 JSON 不合法：${e.message}` }); return; }
    // 草稿优先：把当前表单（未保存也算）发给后端试跑，结果标注来源版。
    const res = await post(`/api/rules/${encodeURIComponent(rule.id)}/try`, {
      context,
      draft_rule: { expression: form.expression, prose_zh: form.prose_zh, bindings: form.bindings },
    });
    if (ok(res)) {
      const d = res.data;
      setTryOut({
        ok: true,
        text: `【跑的是${d.source_label}】试跑结果：${d.result ? '真（命中）' : '假（未命中）'}`
          + `（引擎 ${d.engine || ''}，投影：${d.projection_zh}）`
          + (d.source === 'draft' && d.published_result !== null
            ? `；已发布版同上下文为${d.published_result ? '真' : '假'}`
              + (d.differs_from_published ? '，与草稿结果不同，发布后行为将改变。' : '，与草稿一致。')
            : ''),
      });
    } else {
      setTryOut({ ok: false, text: `✗ 试跑失败：${errText(res)}` });
    }
  };

  const setSample = (i, patch) => setForm((f) => ({
    ...f, tests: (f.tests || []).map((t, j) => (j === i ? { ...t, ...patch } : t)),
  }));
  const parseSamples = () => {
    const tests = [];
    for (let i = 0; i < (form.tests || []).length; i += 1) {
      let input;
      try { input = JSON.parse(sampleTexts[i] || '{}'); }
      catch (e) { notify(`自带样例 #${i + 1} 输入 JSON 不合法：${e.message}`, 'err'); return null; }
      tests.push({ input, expect: !!form.tests[i].expect });
    }
    return tests;
  };
  const syncSamples = async () => {
    const tests = parseSamples();
    if (!tests) return;
    const res = await post('/api/rules/evaluate', {
      expression: form.expression, contexts: tests.map((t) => t.input),
    });
    if (!ok(res)) { setSyncOut({ ok: false, text: `✗ 同步失败：${errText(res)}` }); return; }
    const synced = tests.map((t, i) => ({ ...t, expect: res.data.results[i] }));
    set({ tests: synced });
    const flipped = synced.filter((t, i) => t.expect !== tests[i].expect).length;
    const hasTrue = synced.some((t) => t.expect);
    const hasFalse = synced.some((t) => !t.expect);
    const tail = hasTrue && hasFalse
      ? '；保存草稿后即可发布。'
      : `；但同步后只剩${hasTrue ? '真' : '假'}样例，发布门禁要求真、假各一条，`
        + `请先补一条${hasTrue ? '假' : '真'}样例（改输入使其${hasTrue ? '未命中' : '命中'}）再保存发布。`;
    setSyncOut({ ok: hasTrue && hasFalse, text: `已按当前表达式同步 ${synced.length} 条样例期望`
      + (flipped ? `（${flipped} 条期望被翻转，请确认这正是新规则意图）` : '（期望无变化）')
      + tail });
  };

  const save = async () => {
    if (!form.display_name?.trim() || !form.prose_zh?.trim() || !form.expression?.trim()) {
      notify('显示名、语文原文、表达式都不能为空。', 'err'); return;
    }
    const tests = parseSamples();
    if (!tests) return;
    const toSave = { ...form, tests };
    setBusy(true);
    const done = await mutate(
      { method: 'PUT', path: `/api/draft/rules/${encodeURIComponent(rule.id)}`, body: { rule: toSave } },
      (draft) => {
        const i = draft.rules.findIndex((r) => r.id === rule.id);
        if (i >= 0) draft.rules[i] = clone(toSave);
      },
      `规则「${form.display_name}」已保存到草稿`,
    );
    setBusy(false);
  };

  const remove = async () => {
    if (!window.confirm(`删除规则「${rule.display_name}」（${rule.id}）？删除只进草稿，发布后生效。`)) return;
    const done = await mutate(
      { method: 'DELETE', path: `/api/draft/rules/${encodeURIComponent(rule.id)}` },
      (draft) => { draft.rules = draft.rules.filter((r) => r.id !== rule.id); },
      `规则「${rule.display_name}」已从草稿删除`,
    );
    if (done) onDeleted();
  };

  return (
    <div className="card">
      <div className="btn-row spread">
        <h3>{form.display_name} <code>{rule.id}</code>
          <Badge tone="blue">{KIND_ZH[form.kind] || form.kind}</Badge>
          <Badge tone="grey">{published ? `已发布 v${published.version ?? 1}` : '草稿新增，未发布'}</Badge>
          {dirty && <Badge tone="amber">有未保存改动</Badge>}
        </h3>
      </div>
      <div className="form-grid">
        <Field label="显示名"><input value={form.display_name || ''}
          onChange={(e) => set({ display_name: e.target.value })} /></Field>
        <Field label="规则类型 kind">
          <select value={form.kind || 'validation'} onChange={(e) => set({ kind: e.target.value })}>
            {Object.entries(KIND_ZH).map(([v, zh]) => <option key={v} value={v}>{zh}（{v}）</option>)}
          </select>
        </Field>
      </div>

      <div className="three">
        <div className="col">
          <h4>① 语文原文（可编辑）</h4>
          <textarea rows={6} value={form.prose_zh || ''}
            onChange={(e) => set({ prose_zh: e.target.value })} />
          <p className="hint">出处：{form.provenance?.source_doc || '—'}<br />
            起草：{form.provenance?.drafted_by || '—'}</p>
        </div>
        <div className="col">
          <h4>② 中文投影（只读，读到的 = 执行的）</h4>
          {(() => {
            const proj = draftProjection(form);
            const missing = proseMismatch(form, proj);
            const differs = published && published.projection_zh !== proj;
            return (<>
              <p className="source-banner">下方投影按<strong>当前草稿</strong>实时拼句
                {differs ? '，与已发布版不同（未发布前线上仍跑已发布版）' : ''}。</p>
              <p className="projection">{proj || '（表达式为空）'}</p>
              {missing.length > 0 && (
                <p className="warn-banner">⚠ 语文原文与投影数字不一致：原文含
                  {missing.join('、')}，投影里没有。语文原文可能已过期，
                  请同步修改语文原文（或确认表达式写对了）后再发布。</p>
              )}
              {differs && (
                <p className="hint">已发布版投影：{published.projection_zh}</p>
              )}
            </>);
          })()}
          <p className="hint">输出：<code>{form.output?.writes || '—'}</code>
            {form.output?.hit_policy && <> · hit_policy <code>{form.output.hit_policy}</code></>}</p>
        </div>
        <div className="col">
          <h4>③ 表达式（可编辑）</h4>
          <textarea rows={3} className="mono" value={form.expression || ''}
            onChange={(e) => set({ expression: e.target.value })} />
          <div className="btn-row">
            <button className="btn small" onClick={() => validate(form.expression)}>校验表达式</button>
          </div>
          {validateOut && <p className={validateOut.ok ? 'ok-text' : 'err-text'}>{validateOut.text}</p>}
        </div>
      </div>

      <h4>字段绑定 bindings（表达式别名 ↔ 本体属性 ↔ 物理列）</h4>
      <div className="binding-rows">
        <div className="binding-row binding-head">
          <span>别名 alias</span><span>中文标签</span><span>对象类型</span><span>属性</span><span>物理列</span><span>类型</span><span />
        </div>
        {(form.bindings || []).map((b, i) => (
          <div className="binding-row" key={i}>
            <input className="mono" value={b.alias} onChange={(e) => setBinding(i, { alias: e.target.value })} />
            <input value={b.label_zh || ''} onChange={(e) => setBinding(i, { label_zh: e.target.value })} />
            <select value={b.object_type || ''} onChange={(e) => setBinding(i, { object_type: e.target.value })}>
              <option value="">—</option>
              {ontology.object_types.map((o) => <option key={o.id} value={o.id}>{o.display_name}</option>)}
            </select>
            <input value={b.property || ''} onChange={(e) => setBinding(i, { property: e.target.value })} />
            <input className="mono" value={b.physical || ''} onChange={(e) => setBinding(i, { physical: e.target.value })} />
            <input value={b.type || ''} onChange={(e) => setBinding(i, { type: e.target.value })} />
            <button className="icon-btn" title="删除绑定"
              onClick={() => set({ bindings: form.bindings.filter((_, j) => j !== i) })}>✕</button>
          </div>
        ))}
      </div>
      <button className="btn small" onClick={() => set({
        bindings: [...(form.bindings || []),
          { alias: 'order.field', label_zh: '', object_type: 'purchase_order', property: '', physical: '', type: 'integer' }],
      })}>＋ 添加绑定</button>

      <h4>试跑</h4>
      <p className="hint">上下文 JSON（默认取规则自带 tests[0]，可改）。
        试跑优先跑<strong>当前草稿</strong>（未保存改动也算），结果标注跑的是草稿版还是已发布版，
        并附已发布版同上下文对照。</p>
      <textarea rows={4} className="mono" value={ctxText} onChange={(e) => setCtxText(e.target.value)} />
      <div className="btn-row">
        <button className="btn alt" onClick={tryRun}>试跑</button>
        {tryOut && <span className={tryOut.ok ? 'ok-text' : 'err-text'}>{tryOut.text}</span>}
      </div>
      <h4>自带样例（发布门禁：逐条求值，期望不符拒绝发布）</h4>
      <p className="hint">每条规则至少保留真、假样例各一条，删空/单侧发布会被拒绝。改了表达式必须同步样例：改输入/期望，或点「按当前表达式同步期望」
        一键把期望更新为新表达式的实际结果（翻转的期望请确认是新规则意图），保存草稿后再发布。</p>
      {(form.tests || []).map((t, i) => (
        <div className="card" key={i}>
          <div className="btn-row spread">
            <span>样例 #{i + 1}</span>
            <label>期望
              <select value={t.expect ? 'true' : 'false'}
                onChange={(e) => setSample(i, { expect: e.target.value === 'true' })}>
                <option value="true">真（命中）</option>
                <option value="false">假（未命中）</option>
              </select>
            </label>
            <button className="icon-btn" title="删除样例" onClick={() => {
              set({ tests: form.tests.filter((_, j) => j !== i) });
              setSampleTexts((texts) => texts.filter((_, j) => j !== i));
            }}>✕</button>
          </div>
          <textarea rows={3} className="mono" value={sampleTexts[i] || ''}
            onChange={(e) => setSampleTexts((texts) =>
              texts.map((x, j) => (j === i ? e.target.value : x)))} />
        </div>
      ))}
      <div className="btn-row">
        <button className="btn small" onClick={() => {
          set({ tests: [...(form.tests || []), { input: {}, expect: true }] });
          setSampleTexts((texts) => [...texts, '{}']);
        }}>＋ 添加样例</button>
        <button className="btn small" onClick={syncSamples}>按当前表达式同步期望</button>
        {syncOut && <span className={syncOut.ok ? 'ok-text' : 'err-text'}>{syncOut.text}</span>}
      </div>

      <div className="btn-row">
        <button className="btn primary" disabled={busy} onClick={save}>保存到草稿</button>
        <button className="btn danger" onClick={remove}>删除规则</button>
      </div>
    </div>
  );
}

function ValidateCard({ notify }) {
  const [expr, setExpr] = useState('order.reschedule_days <=');
  const [out, setOut] = useState(null);
  const run = async () => {
    const res = await post('/api/rules/validate', { expression: expr });
    if (ok(res)) {
      setOut(res.data.ok
        ? { ok: true, text: `✓ 合法（${res.data.engine || ''}）` }
        : { ok: false, text: `✗ 诊断：${(res.data.errors || []).join('；')}` });
    } else {
      setOut({ ok: false, text: `✗ ${errText(res)}` });
      notify(`表达式校验失败：${errText(res)}`, 'err');
    }
  };
  return (
    <div className="validate-card">
      <h4>任意表达式校验</h4>
      <input className="mono" value={expr} onChange={(e) => setExpr(e.target.value)}
        placeholder="order.delay_days > 3" />
      <div className="btn-row"><button className="btn small" onClick={run}>校验</button></div>
      {out && <p className={out.ok ? 'ok-text' : 'err-text'}>{out.text}</p>}
    </div>
  );
}

function NewRuleModal({ draftRules, mutate, onClose, onCreated }) {
  const [form, setForm] = useState({
    id: '', display_name: '', kind: 'validation',
    prose_zh: '', expression: 'order.delay_days > 3',
  });
  const [busy, setBusy] = useState(false);
  const create = async () => {
    const id = form.id.trim();
    if (!/^[a-z][a-z0-9_]*$/.test(id)) { alert('规则 id 须为 snake_case。'); return; }
    if (draftRules.some((r) => r.id === id)) { alert(`规则 id 已存在：${id}`); return; }
    const rule = {
      id, display_name: form.display_name.trim() || id, kind: form.kind,
      prose_zh: form.prose_zh.trim(), expression: form.expression.trim(),
      bindings: [], tests: [], status: 'draft', version: 1,
      provenance: { source_doc: '（待补出处）', drafted_by: 'manual（Web 界面）' },
      output: { hit_policy: 'unique', writes: '' },
    };
    setBusy(true);
    const done = await mutate(
      { method: 'POST', path: '/api/draft/rules', body: { rule } },
      (draft) => { draft.rules.push(rule); },
      `规则「${rule.display_name}」已加入草稿，补齐绑定后发布`,
    );
    setBusy(false);
    if (done) onCreated(id);
  };
  return (
    <Modal title="新增规则（草稿）" onClose={onClose} wide>
      <div className="form-grid">
        <Field label="id（snake_case）"><input autoFocus value={form.id} placeholder="delay_over_7d"
          onChange={(e) => setForm({ ...form, id: e.target.value })} /></Field>
        <Field label="显示名"><input value={form.display_name}
          onChange={(e) => setForm({ ...form, display_name: e.target.value })} /></Field>
        <Field label="类型 kind">
          <select value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value })}>
            {Object.entries(KIND_ZH).map(([v, zh]) => <option key={v} value={v}>{zh}（{v}）</option>)}
          </select>
        </Field>
      </div>
      <Field label="① 语文原文"><textarea rows={3} value={form.prose_zh}
        placeholder="制度怎么写的，就怎么录入。"
        onChange={(e) => setForm({ ...form, prose_zh: e.target.value })} /></Field>
      <Field label="③ 表达式"><textarea rows={2} className="mono" value={form.expression}
        onChange={(e) => setForm({ ...form, expression: e.target.value })} /></Field>
      <div className="btn-row">
        <button className="btn primary" disabled={busy} onClick={create}>创建到草稿</button>
        <button className="btn" onClick={onClose}>取消</button>
      </div>
    </Modal>
  );
}
