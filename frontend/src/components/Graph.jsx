import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ReactFlow, Background, Controls, MiniMap, Handle, Position,
  applyNodeChanges, MarkerType,
} from '@xyflow/react';
import { CARDINALITY_ZH, PROP_TYPES, clone } from '../api.js';
import { Modal, Field, Badge, Empty } from './common.jsx';

// 样例对象的默认布局（新对象类型自动排到网格空位，拖拽位置在会话内保留）
const DEFAULT_POS = {
  purchase_order: { x: 430, y: 240 }, supplier: { x: 90, y: 60 },
  material: { x: 770, y: 60 }, receipt: { x: 90, y: 420 },
  inventory: { x: 770, y: 420 }, customer_order: { x: 430, y: 470 },
};
const TABLE_POS = {
  erp_po_header: { x: 300, y: 130 }, erp_po_line: { x: 570, y: 130 },
  erp_supplier: { x: 90, y: -60 }, erp_material: { x: 770, y: -60 },
  wms_receipt: { x: 90, y: 540 }, wms_stock: { x: 660, y: 540 },
  erp_material_safety: { x: 880, y: 540 }, crm_sales_order: { x: 640, y: 470 },
};

function ObjectNode({ data, selected }) {
  return (
    <div className={`rf-node obj-node${selected ? ' selected' : ''}`}>
      <Handle type="target" position={Position.Left} id="tl" />
      <Handle type="target" position={Position.Top} id="tt" />
      <div className="rf-node-title">
        {data.display_name}
        {data.readonly && <Badge tone="grey">只读</Badge>}
      </div>
      <div className="rf-node-sub"><code>{data.id}</code> · 主键 {data.primary_key} · {data.propCount} 属性</div>
      {(data.ruleCount > 0 || data.actionCount > 0) && (
        <button type="button" className="attach-badge nodrag"
          title={data.attachExpanded ? '点击折叠规则/动作节点' : '点击展开规则/动作节点'}
          onClick={(e) => { e.stopPropagation(); data.onToggleAttach?.(data.id); }}>
          {data.ruleCount > 0 && <>规则 ×{data.ruleCount}</>}
          {data.ruleCount > 0 && data.actionCount > 0 && ' · '}
          {data.actionCount > 0 && <>动作 ×{data.actionCount}</>}
          {' '}{data.attachExpanded ? '▾ 收起' : '▸ 展开'}
        </button>
      )}
      <Handle type="source" position={Position.Right} id="sr" />
      <Handle type="source" position={Position.Bottom} id="sb" />
    </div>
  );
}
function SmallNode({ data, selected }) {
  return (
    <div className={`rf-node small-node ${data.kind}${selected ? ' selected' : ''}`}>
      <Handle type="target" position={Position.Left} />
      <span className="small-tag">{data.kind === 'action' ? '动作' : '规则'}</span>
      {data.display_name}
      <Handle type="source" position={Position.Right} />
    </div>
  );
}
function TableNode({ data, selected }) {
  return (
    <div className={`rf-node table-node${selected ? ' selected' : ''}`}>
      <Handle type="target" position={Position.Top} />
      <span className="small-tag table">物理表</span><code>{data.id}</code>
      <Handle type="source" position={Position.Bottom} />
    </div>
  );
}
const nodeTypes = { object: ObjectNode, small: SmallNode, table: TableNode };

export default function Graph({ ontology, rules, mutate, notify, onOpenRules, onOpenActions }) {
  const [positions, setPositions] = useState({});
  const [showTables, setShowTables] = useState(false);
  // 默认只显示对象节点与链接，规则/动作折叠成对象节点上的计数标记，
  // 点标记按对象展开；工具栏勾选则全部展开。首屏 fitView 才看得清。
  const [showActions, setShowActions] = useState(false);
  const [showRules, setShowRules] = useState(false);
  const [expandedAttach, setExpandedAttach] = useState(() => new Set());
  const toggleAttach = useCallback((objectId) => {
    setExpandedAttach((prev) => {
      const next = new Set(prev);
      if (next.has(objectId)) next.delete(objectId);
      else next.add(objectId);
      return next;
    });
  }, []);
  const [selected, setSelected] = useState(null); // {kind:'object'|'link'|'table'|'action'|'rule', id}
  const [newObjectOpen, setNewObjectOpen] = useState(false);
  const [linkDraft, setLinkDraft] = useState(null); // onConnect 后弹窗填链接
  const wrapRef = useRef(null);

  const posOf = useCallback((id, i) =>
    positions[id] || DEFAULT_POS[id] || { x: 80 + (i % 4) * 280, y: 640 + Math.floor(i / 4) * 160 },
  [positions]);

  // 规则挂靠目标：output.writes=action.<id>... -> 该动作的 target_type；否则取首个绑定的 object_type
  const ruleTarget = useCallback((rule) => {
    const writes = rule.output?.writes || '';
    const m = writes.match(/^action\.([a-z0-9_]+)/i);
    if (m) {
      const act = ontology.action_types.find((a) => a.id === m[1]);
      if (act) return act.target_type;
    }
    return rule.bindings?.[0]?.object_type || null;
  }, [ontology]);

  const nodes = useMemo(() => {
    const list = [];
    const objPos = {};
    const ruleCounts = {};
    for (const r of rules) {
      const t = ruleTarget(r);
      if (t) ruleCounts[t] = (ruleCounts[t] || 0) + 1;
    }
    const actionCounts = {};
    for (const a of ontology.action_types) {
      actionCounts[a.target_type] = (actionCounts[a.target_type] || 0) + 1;
    }
    ontology.object_types.forEach((ot, i) => {
      const p = posOf(ot.id, i);
      objPos[ot.id] = p;
      list.push({
        id: `obj:${ot.id}`, type: 'object', position: p, deletable: false,
        selected: selected?.kind === 'object' && selected.id === ot.id,
        data: {
          ...ot, propCount: ot.properties?.length || 0,
          ruleCount: ruleCounts[ot.id] || 0,
          actionCount: actionCounts[ot.id] || 0,
          attachExpanded: showRules || showActions || expandedAttach.has(ot.id),
          onToggleAttach: toggleAttach,
        },
      });
    });
    {
      const perTarget = {};
      for (const a of ontology.action_types) {
        if (!showActions && !expandedAttach.has(a.target_type)) continue;
        const base = objPos[a.target_type];
        if (!base) continue;
        const k = (perTarget[a.target_type] = (perTarget[a.target_type] || 0) + 1) - 1;
        list.push({
          id: `act:${a.id}`, type: 'small', deletable: false, draggable: false,
          position: positions[`act:${a.id}`] || { x: base.x + 250, y: base.y - 30 + k * 52 },
          selected: selected?.kind === 'action' && selected.id === a.id,
          data: { kind: 'action', id: a.id, display_name: a.display_name },
        });
      }
    }
    {
      const perTarget = {};
      for (const r of rules) {
        const target = ruleTarget(r);
        if (!showRules && !expandedAttach.has(target)) continue;
        const base = target && objPos[target];
        if (!base) continue;
        const k = (perTarget[target] = (perTarget[target] || 0) + 1) - 1;
        list.push({
          id: `rule:${r.id}`, type: 'small', deletable: false, draggable: false,
          position: positions[`rule:${r.id}`] || { x: base.x - 260, y: base.y - 30 + k * 52 },
          selected: selected?.kind === 'rule' && selected.id === r.id,
          data: { kind: 'rule', id: r.id, display_name: r.display_name },
        });
      }
    }
    if (showTables) {
      ontology.tables.forEach((t, i) => {
        list.push({
          id: `tbl:${t.id}`, type: 'table', deletable: false,
          position: positions[`tbl:${t.id}`] || TABLE_POS[t.id] || { x: 80 + i * 220, y: -140 },
          selected: selected?.kind === 'table' && selected.id === t.id,
          data: { id: t.id },
        });
      });
    }
    return list;
  }, [ontology, rules, showTables, showActions, showRules, expandedAttach,
    toggleAttach, positions, selected, posOf, ruleTarget]);

  const edges = useMemo(() => {
    const list = [];
    for (const l of ontology.link_types) {
      list.push({
        id: `link:${l.id}`, source: `obj:${l.from.type}`, target: `obj:${l.to.type}`,
        sourceHandle: 'sr', targetHandle: 'tl',
        label: `${l.from.display} ↔ ${l.to.display} · ${CARDINALITY_ZH[l.cardinality] || l.cardinality}`,
        markerEnd: { type: MarkerType.ArrowClosed },
        className: 'link-edge',
        selected: selected?.kind === 'link' && selected.id === l.id,
        data: { kind: 'link', link: l },
      });
    }
    for (const a of ontology.action_types) {
      if (!showActions && !expandedAttach.has(a.target_type)) continue;
      if (!ontology.object_types.some((o) => o.id === a.target_type)) continue;
      list.push({
        id: `e-act:${a.id}`, source: `obj:${a.target_type}`, target: `act:${a.id}`,
        sourceHandle: 'sr', className: 'attach-edge action', deletable: false, selectable: false,
      });
    }
    for (const r of rules) {
      const target = ruleTarget(r);
      if (!showRules && !expandedAttach.has(target)) continue;
      if (!target || !ontology.object_types.some((o) => o.id === target)) continue;
      list.push({
        id: `e-rule:${r.id}`, source: `rule:${r.id}`, target: `obj:${target}`,
        targetHandle: 'tl', className: 'attach-edge rule', deletable: false, selectable: false,
      });
    }
    if (showTables) {
      for (const ot of ontology.object_types) {
        for (const t of ot.backing?.tables || []) {
          list.push({
            id: `e-map:${ot.id}:${t}`, source: `obj:${ot.id}`, target: `tbl:${t}`,
            sourceHandle: 'sb', className: 'map-edge', deletable: false, selectable: false,
            label: '映射',
          });
        }
      }
      for (const j of ontology.table_joins) {
        list.push({
          id: `e-join:${j.left}:${j.right}:${j.on}`, source: `tbl:${j.left}`, target: `tbl:${j.right}`,
          className: 'join-edge', deletable: false, selectable: false,
          label: `join: ${j.on}`,
        });
      }
    }
    return list;
  }, [ontology, rules, showTables, showActions, showRules, expandedAttach,
    selected, ruleTarget]);

  const onNodesChange = useCallback((changes) => {
    setPositions((prev) => {
      const next = { ...prev };
      for (const c of changes) {
        if (c.type === 'position' && c.position) {
          next[c.id.replace(/^(obj|tbl):/, '')] = c.position;
          next[c.id] = c.position;
        }
      }
      return next;
    });
  }, []);

  const onConnect = useCallback((conn) => {
    const from = conn.source.replace(/^obj:/, '');
    const to = conn.target.replace(/^obj:/, '');
    if (!conn.source.startsWith('obj:') || !conn.target.startsWith('obj:') || from === to) {
      notify('链接只能建在两个不同的对象类型之间。', 'err');
      return;
    }
    const fromOt = ontology.object_types.find((o) => o.id === from);
    const toOt = ontology.object_types.find((o) => o.id === to);
    setLinkDraft({
      id: `${from}_${to}`, cardinality: 'many_to_one',
      from: { type: from, display: toOt?.display_name || to, api: to },
      to: { type: to, display: fromOt?.display_name || from, api: `${from}s` },
      backing: { kind: 'foreign_key', column: '' },
    });
  }, [ontology, notify]);

  const onNodeClick = (_, node) => {
    const [kind, ...rest] = node.id.split(':');
    const id = rest.join(':');
    setSelected({ kind: { obj: 'object', tbl: 'table', act: 'action', rule: 'rule' }[kind] || kind, id });
  };
  const onEdgeClick = (_, edge) => {
    if (edge.data?.kind === 'link') setSelected({ kind: 'link', id: edge.data.link.id });
  };
  const onEdgesDelete = (deleted) => {
    for (const e of deleted) {
      if (e.data?.kind === 'link') deleteLink(e.data.link);
    }
  };
  const deleteLink = async (link) => {
    if (!window.confirm(`删除链接「${link.id}」（${link.from.display} ↔ ${link.to.display}）？删除只进草稿，发布后生效。`)) return;
    const done = await mutate(
      { method: 'DELETE', path: `/api/draft/link-types/${encodeURIComponent(link.id)}` },
      (draft) => { draft.ontology.link_types = draft.ontology.link_types.filter((l) => l.id !== link.id); },
      `链接 ${link.id} 已从草稿删除`,
    );
    if (done) setSelected(null);
  };

  const selectedOt = selected?.kind === 'object'
    ? ontology.object_types.find((o) => o.id === selected.id) : null;
  const selectedLink = selected?.kind === 'link'
    ? ontology.link_types.find((l) => l.id === selected.id) : null;

  return (
    <div>
      <div className="toolbar">
        <label className="check"><input type="checkbox" checked={showTables} onChange={(e) => setShowTables(e.target.checked)} /> 显示映射层（物理表 + join）</label>
        <label className="check"><input type="checkbox" checked={showActions} onChange={(e) => setShowActions(e.target.checked)} /> 展开全部动作节点</label>
        <label className="check"><input type="checkbox" checked={showRules} onChange={(e) => setShowRules(e.target.checked)} /> 展开全部规则节点</label>
        <button className="btn primary" onClick={() => setNewObjectOpen(true)}>＋ 新增对象类型</button>
        <span className="hint">默认只显示对象与链接，规则/动作折叠在对象节点的计数标记里，点标记展开。拖拽节点排版；从节点右侧端口拖到另一节点新建链接；双击空白处新增对象；点节点/连线在右侧编辑。所有编辑进草稿，发布后用户面生效。</span>
      </div>
      <div className="split graph-split">
        <div
          className="graph-wrap" ref={wrapRef}
          onDoubleClick={(e) => {
            if (e.target.classList?.contains('react-flow__pane')) setNewObjectOpen(true);
          }}
        >
          <ReactFlow
            nodes={nodes} edges={edges} nodeTypes={nodeTypes}
            onNodesChange={onNodesChange}
            onNodeClick={onNodeClick} onEdgeClick={onEdgeClick}
            onConnect={onConnect} onEdgesDelete={onEdgesDelete}
            onPaneClick={() => setSelected(null)}
            deleteKeyCode={['Backspace', 'Delete']}
            colorMode="dark" fitView minZoom={0.25} maxZoom={1.8}
            proOptions={{ hideAttribution: true }}
          >
            <Background gap={22} />
            <Controls />
            <MiniMap pannable zoomable />
          </ReactFlow>
        </div>
        <aside className="detail">
          {selectedOt && (
            <ObjectEditor
              key={selectedOt.id} ot={selectedOt} ontology={ontology}
              mutate={mutate} notify={notify}
              onDeleted={() => setSelected(null)}
            />
          )}
          {selectedLink && (
            <div>
              <h3>链接 <code>{selectedLink.id}</code></h3>
              <p>{selectedLink.from.type}（{selectedLink.from.display} · api <code>{selectedLink.from.api}</code>）
                → {selectedLink.to.type}（{selectedLink.to.display} · api <code>{selectedLink.to.api}</code>）</p>
              <p>基数：{CARDINALITY_ZH[selectedLink.cardinality] || selectedLink.cardinality}
                （<code>{selectedLink.cardinality}</code>）</p>
              <p>物理 backing：<code>{selectedLink.backing?.kind}</code>
                {selectedLink.backing?.column && <> 列 <code>{selectedLink.backing.column}</code></>}
                {selectedLink.backing?.table && <> 中间表 <code>{selectedLink.backing.table}</code>
                  （{selectedLink.backing.from_column} → {selectedLink.backing.to_column}）</>}
                {selectedLink.backing?.references && <> 引用 <code>{selectedLink.backing.references}</code></>}</p>
              <button className="btn danger" onClick={() => deleteLink(selectedLink)}>删除此链接（草稿）</button>
              <p className="hint">也可以选中连线后按 Delete。</p>
            </div>
          )}
          {selected?.kind === 'table' && <TableInfo tableId={selected.id} ontology={ontology} />}
          {selected?.kind === 'action' && (
            <div>
              <h3>动作 <code>{selected.id}</code></h3>
              <p>{ontology.action_types.find((a) => a.id === selected.id)?.display_name}
                · 目标 {ontology.action_types.find((a) => a.id === selected.id)?.target_type}</p>
              <button className="btn" onClick={onOpenActions}>去「动作定义」编辑</button>
            </div>
          )}
          {selected?.kind === 'rule' && (
            <div>
              <h3>规则 <code>{selected.id}</code></h3>
              <p>{rules.find((r) => r.id === selected.id)?.prose_zh}</p>
              <button className="btn" onClick={onOpenRules}>去「规则三联体」编辑</button>
            </div>
          )}
          {!selected && <Empty>← 点一个对象节点，这里编辑它的属性与对象↔表/字段映射；点连线看链接详情。</Empty>}
        </aside>
      </div>

      {newObjectOpen && (
        <NewObjectModal
          ontology={ontology} mutate={mutate}
          onClose={() => setNewObjectOpen(false)}
          onCreated={(id) => { setNewObjectOpen(false); setSelected({ kind: 'object', id }); }}
        />
      )}
      {linkDraft && (
        <LinkModal
          draft={linkDraft} ontology={ontology} mutate={mutate}
          onClose={() => setLinkDraft(null)}
          onCreated={() => setLinkDraft(null)}
        />
      )}
    </div>
  );
}

function TableInfo({ tableId, ontology }) {
  const owners = ontology.object_types.filter((o) => (o.backing?.tables || []).includes(tableId));
  const joins = ontology.table_joins.filter((j) => j.left === tableId || j.right === tableId);
  return (
    <div>
      <h3>物理表 <code>{tableId}</code></h3>
      <p>支撑对象：{owners.map((o) => o.display_name).join('、') || '—'}</p>
      <p>{joins.length
        ? <>join 关系：{joins.map((j, i) => <span key={i}><code>{j.on}</code>（{CARDINALITY_ZH[j.cardinality] || j.cardinality}）{i < joins.length - 1 ? '；' : ''}</span>)}</>
        : '无表间 join。'}</p>
      <p className="hint">字段级映射见所属对象节点的属性编辑表。</p>
    </div>
  );
}

function ObjectEditor({ ot, ontology, mutate, notify, onDeleted }) {
  const [form, setForm] = useState(() => clone(ot));
  const [tablesText, setTablesText] = useState((ot.backing?.tables || []).join(', '));
  const [busy, setBusy] = useState(false);
  useEffect(() => { setForm(clone(ot)); setTablesText((ot.backing?.tables || []).join(', ')); }, [ot.id]); // eslint-disable-line

  const set = (patch) => setForm((f) => ({ ...f, ...patch }));
  const setProp = (i, patch) => setForm((f) => {
    const properties = f.properties.map((p, j) => (j === i ? { ...p, ...patch } : p));
    return { ...f, properties };
  });
  const setPropSource = (i, patch) => setForm((f) => {
    const properties = f.properties.map((p, j) =>
      j === i ? { ...p, source: { ...(p.source || {}), ...patch } } : p);
    return { ...f, properties };
  });

  const save = async () => {
    const payload = clone(form);
    payload.backing = {
      ...(payload.backing || {}),
      tables: tablesText.split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean),
      joins: payload.backing?.joins || [],
      conflict_policy: payload.backing?.conflict_policy || 'most_recent_wins',
    };
    if (!payload.display_name?.trim()) { notify('显示名不能为空。', 'err'); return; }
    const ids = payload.properties.map((p) => p.id);
    if (ids.some((x) => !x?.trim()) || new Set(ids).size !== ids.length) {
      notify('属性 id 不能为空且不能重复。', 'err'); return;
    }
    setBusy(true);
    const done = await mutate(
      { method: 'PUT', path: `/api/draft/object-types/${encodeURIComponent(ot.id)}`, body: { object_type: payload } },
      (draft) => {
        const i = draft.ontology.object_types.findIndex((o) => o.id === ot.id);
        if (i >= 0) draft.ontology.object_types[i] = payload;
      },
      `对象类型「${payload.display_name}」已保存到草稿`,
    );
    setBusy(false);
    if (done) setForm(payload);
  };

  const remove = async () => {
    const linked = ontology.link_types.filter((l) => l.from.type === ot.id || l.to.type === ot.id);
    const warn = linked.length ? `\n注意：还有 ${linked.length} 条链接引用它（${linked.map((l) => l.id).join('、')}），后端可能拒绝或一并处理。` : '';
    if (!window.confirm(`删除对象类型「${ot.display_name}」（${ot.id}）？删除只进草稿，发布后生效。${warn}`)) return;
    const done = await mutate(
      { method: 'DELETE', path: `/api/draft/object-types/${encodeURIComponent(ot.id)}` },
      (draft) => {
        draft.ontology.object_types = draft.ontology.object_types.filter((o) => o.id !== ot.id);
        draft.ontology.link_types = draft.ontology.link_types.filter(
          (l) => l.from.type !== ot.id && l.to.type !== ot.id);
      },
      `对象类型「${ot.display_name}」已从草稿删除`,
    );
    if (done) onDeleted();
  };

  const links = ontology.link_types.filter((l) => l.from.type === ot.id || l.to.type === ot.id);
  return (
    <div>
      <h3>{form.display_name} <code>{ot.id}</code></h3>
      <div className="form-grid">
        <Field label="显示名"><input value={form.display_name || ''} onChange={(e) => set({ display_name: e.target.value })} /></Field>
        <Field label="主键 primary_key"><input value={form.primary_key || ''} onChange={(e) => set({ primary_key: e.target.value })} /></Field>
        <Field label="标题字段 title_key"><input value={form.title_key || ''} onChange={(e) => set({ title_key: e.target.value })} /></Field>
        <label className="check field-check">
          <input type="checkbox" checked={!!form.readonly} onChange={(e) => set({ readonly: e.target.checked })} /> 只读对象
        </label>
      </div>
      <Field label="描述"><textarea rows={2} value={form.description || ''} onChange={(e) => set({ description: e.target.value })} /></Field>

      <h4>属性与对象↔表/字段映射</h4>
      <div className="prop-rows">
        <div className="prop-row prop-head"><span>属性 id</span><span>显示名</span><span>类型</span><span>源表</span><span>源列</span><span /></div>
        {(form.properties || []).map((p, i) => (
          <div className="prop-row" key={i}>
            <input value={p.id} onChange={(e) => setProp(i, { id: e.target.value })} />
            <input value={p.display_name || ''} onChange={(e) => setProp(i, { display_name: e.target.value })} />
            <select value={p.type} onChange={(e) => setProp(i, { type: e.target.value })}>
              {PROP_TYPES.map((t) => <option key={t} value={t}>{t}</option>)}
            </select>
            <input value={p.source?.table || ''} placeholder="物理表" onChange={(e) => setPropSource(i, { table: e.target.value })} />
            <input value={p.source?.column || ''} placeholder="物理列" onChange={(e) => setPropSource(i, { column: e.target.value })} />
            <button className="icon-btn" title="删除属性"
              onClick={() => set({ properties: form.properties.filter((_, j) => j !== i) })}>✕</button>
          </div>
        ))}
      </div>
      <button className="btn small" onClick={() => set({
        properties: [...(form.properties || []),
          { id: `prop_${(form.properties?.length || 0) + 1}`, display_name: '新属性', type: 'string', source: { table: '', column: '' } }],
      })}>＋ 添加属性</button>

      <h4>映射层 backing</h4>
      <Field label="backing 表（逗号分隔）">
        <input value={tablesText} onChange={(e) => setTablesText(e.target.value)} placeholder="erp_xxx, erp_yyy" />
      </Field>
      <p className="hint">
        表↔表 join：{(form.backing?.joins || []).length
          ? form.backing.joins.map((j) => `${j.on}（${CARDINALITY_ZH[j.cardinality] || j.cardinality}）`).join('；')
          : '单表 backing，无 join。'}
      </p>
      <Field label="冲突策略 conflict_policy">
        <select value={form.backing?.conflict_policy || 'most_recent_wins'}
          onChange={(e) => set({ backing: { ...(form.backing || {}), conflict_policy: e.target.value } })}>
          <option value="most_recent_wins">most_recent_wins（最新写入胜）</option>
          <option value="user_edits_win">user_edits_win（用户编辑胜）</option>
          <option value="source_of_truth_wins">source_of_truth_wins（源系统胜）</option>
        </select>
      </Field>

      <h4>链接</h4>
      {links.length ? links.map((l) => (
        <p key={l.id} className="hint"><code>{l.id}</code> {l.from.type} → {l.to.type}
          （{CARDINALITY_ZH[l.cardinality] || l.cardinality}，{l.backing?.kind}
          {l.backing?.column ? ` ${l.backing.column}` : ''}{l.backing?.table ? ` ${l.backing.table}` : ''}）</p>
      )) : <Empty>暂无链接，从节点端口拖一条出来。</Empty>}

      <div className="btn-row">
        <button className="btn primary" disabled={busy} onClick={save}>保存到草稿</button>
        <button className="btn danger" onClick={remove}>删除对象类型</button>
      </div>
    </div>
  );
}

function NewObjectModal({ ontology, mutate, onClose, onCreated }) {
  const [form, setForm] = useState({ id: '', display_name: '', primary_key: 'id', description: '' });
  const [busy, setBusy] = useState(false);
  const create = async () => {
    const id = form.id.trim();
    if (!/^[a-z][a-z0-9_]*$/.test(id)) { alert('对象类型 id 须为小写字母开头的 snake_case。'); return; }
    if (ontology.object_types.some((o) => o.id === id)) { alert(`id 已存在：${id}`); return; }
    const ot = {
      id, display_name: form.display_name.trim() || id, primary_key: form.primary_key.trim() || 'id',
      title_key: form.primary_key.trim() || 'id', description: form.description, readonly: false,
      aliases: [],
      properties: [{
        id: form.primary_key.trim() || 'id', display_name: '编号', type: 'string',
        source: { table: '', column: form.primary_key.trim() || 'id' },
      }],
      backing: { tables: [], joins: [], conflict_policy: 'most_recent_wins' },
    };
    setBusy(true);
    const done = await mutate(
      { method: 'POST', path: '/api/draft/object-types', body: { object_type: ot } },
      (draft) => { draft.ontology.object_types.push(ot); },
      `对象类型「${ot.display_name}」已加入草稿，点节点补属性与映射`,
    );
    setBusy(false);
    if (done) onCreated(id);
  };
  return (
    <Modal title="新增对象类型（草稿）" onClose={onClose}>
      <Field label="id（snake_case）"><input autoFocus value={form.id} placeholder="warehouse"
        onChange={(e) => setForm({ ...form, id: e.target.value })} /></Field>
      <Field label="显示名"><input value={form.display_name} placeholder="仓库"
        onChange={(e) => setForm({ ...form, display_name: e.target.value })} /></Field>
      <Field label="主键 primary_key"><input value={form.primary_key}
        onChange={(e) => setForm({ ...form, primary_key: e.target.value })} /></Field>
      <Field label="描述"><textarea rows={2} value={form.description}
        onChange={(e) => setForm({ ...form, description: e.target.value })} /></Field>
      <div className="btn-row">
        <button className="btn primary" disabled={busy} onClick={create}>创建到草稿</button>
        <button className="btn" onClick={onClose}>取消</button>
      </div>
    </Modal>
  );
}

function LinkModal({ draft, ontology, mutate, onClose, onCreated }) {
  const [form, setForm] = useState(clone(draft));
  const [busy, setBusy] = useState(false);
  const nameOf = (t) => ontology.object_types.find((o) => o.id === t)?.display_name || t;
  const typeOf = (t) => ontology.object_types.find((o) => o.id === t);
  const propsOf = (t) => typeOf(t)?.properties || [];
  // 连接键推导状态：与后端校验同一口径，保存前先告诉用户要不要补
  const joinHint = (() => {
    if (form.backing.kind === 'join_table') {
      return form.backing.table && form.backing.from_column && form.backing.to_column
        ? '中间表与两端列已齐，可保存。'
        : '中间表链接须填中间表名与两端列（from_column / to_column），缺一保存会被拒绝。';
    }
    if (form.backing.from_property && form.backing.to_property) return '已显式声明连接键，可保存。';
    if (form.backing.from_property || form.backing.to_property) return '连接键须成对选择两端属性，只选一端保存会被拒绝。';
    const from = typeOf(form.from.type); const to = typeOf(form.to.type);
    if (!from || !to) return '';
    const fromHas = propsOf(from.id).some((q) => q.id === to.primary_key);
    const toHas = propsOf(to.id).some((q) => q.id === from.primary_key);
    if (from.id === to.id) return '自链接无法自动推导连接键，请在下方选两端连接键属性。';
    if (fromHas && toHas) return '两侧都有对方主键同名属性，连接键歧义，请在下方选两端连接键属性。';
    if (!fromHas && !toHas) return '两侧都没有对方主键同名属性，无法自动推导，请在下方选两端连接键属性。';
    return '连接键可自动推导（外键侧带对方主键同名属性），下方可留空。';
  })();
  const create = async () => {
    if (!/^[a-z][a-z0-9_]*$/.test(form.id.trim())) { alert('链接 id 须为 snake_case。'); return; }
    if (ontology.link_types.some((l) => l.id === form.id.trim())) { alert(`链接 id 已存在：${form.id}`); return; }
    const link = clone(form);
    link.id = link.id.trim();
    if (link.backing.kind === 'foreign_key') {
      delete link.backing.table;
      delete link.backing.from_column;
      delete link.backing.to_column;
      if (!link.backing.from_property) delete link.backing.from_property;
      if (!link.backing.to_property) delete link.backing.to_property;
    } else {
      delete link.backing.column;
      delete link.backing.from_property;
      delete link.backing.to_property;
    }
    setBusy(true);
    const done = await mutate(
      { method: 'POST', path: '/api/draft/link-types', body: { link_type: link } },
      (d) => { d.ontology.link_types.push(link); },
      `链接 ${link.id} 已加入草稿`,
    );
    setBusy(false);
    if (done) onCreated();
  };
  return (
    <Modal title={`新建链接：${nameOf(form.from.type)} → ${nameOf(form.to.type)}（草稿）`} onClose={onClose}>
      <Field label="链接 id"><input autoFocus value={form.id}
        onChange={(e) => setForm({ ...form, id: e.target.value })} /></Field>
      <div className="form-grid">
        <Field label={`正向名（${nameOf(form.from.type)} 看到的）`}>
          <input value={form.from.display} onChange={(e) => setForm({ ...form, from: { ...form.from, display: e.target.value } })} /></Field>
        <Field label="正向 api">
          <input value={form.from.api} onChange={(e) => setForm({ ...form, from: { ...form.from, api: e.target.value } })} /></Field>
        <Field label={`反向名（${nameOf(form.to.type)} 看到的）`}>
          <input value={form.to.display} onChange={(e) => setForm({ ...form, to: { ...form.to, display: e.target.value } })} /></Field>
        <Field label="反向 api">
          <input value={form.to.api} onChange={(e) => setForm({ ...form, to: { ...form.to, api: e.target.value } })} /></Field>
      </div>
      <Field label="基数 cardinality">
        <select value={form.cardinality} onChange={(e) => setForm({ ...form, cardinality: e.target.value })}>
          {Object.entries(CARDINALITY_ZH).map(([v, zh]) => <option key={v} value={v}>{zh}（{v}）</option>)}
        </select>
      </Field>
      <div className="form-grid">
        <Field label="物理 backing 类型">
          <select value={form.backing.kind}
            onChange={(e) => setForm({ ...form, backing: { ...form.backing, kind: e.target.value } })}>
            <option value="foreign_key">foreign_key（外键列）</option>
            <option value="join_table">join_table（中间表）</option>
          </select>
        </Field>
        {form.backing.kind === 'foreign_key'
          ? <Field label="外键列 column"><input value={form.backing.column || ''} placeholder="erp_xxx.yyy_code"
              onChange={(e) => setForm({ ...form, backing: { ...form.backing, column: e.target.value } })} /></Field>
          : <Field label="中间表 table"><input value={form.backing.table || ''} placeholder="erp_allocation"
              onChange={(e) => setForm({ ...form, backing: { ...form.backing, table: e.target.value } })} /></Field>}
      </div>
      {form.backing.kind === 'foreign_key' ? (
        <div className="form-grid">
          <Field label={`${nameOf(form.from.type)} 连接键属性 from_property`}>
            <select value={form.backing.from_property || ''}
              onChange={(e) => setForm({ ...form, backing: { ...form.backing, from_property: e.target.value } })}>
              <option value="">（留空自动推导）</option>
              {propsOf(form.from.type).map((q) => (
                <option key={q.id} value={q.id}>{q.display_name || q.id}（{q.id}）</option>))}
            </select>
          </Field>
          <Field label={`${nameOf(form.to.type)} 连接键属性 to_property`}>
            <select value={form.backing.to_property || ''}
              onChange={(e) => setForm({ ...form, backing: { ...form.backing, to_property: e.target.value } })}>
              <option value="">（留空自动推导）</option>
              {propsOf(form.to.type).map((q) => (
                <option key={q.id} value={q.id}>{q.display_name || q.id}（{q.id}）</option>))}
            </select>
          </Field>
        </div>
      ) : (
        <div className="form-grid">
          <Field label={`${nameOf(form.from.type)} 侧列 from_column`}>
            <input value={form.backing.from_column || ''} placeholder="po_no"
              onChange={(e) => setForm({ ...form, backing: { ...form.backing, from_column: e.target.value } })} />
          </Field>
          <Field label={`${nameOf(form.to.type)} 侧列 to_column`}>
            <input value={form.backing.to_column || ''} placeholder="so_no"
              onChange={(e) => setForm({ ...form, backing: { ...form.backing, to_column: e.target.value } })} />
          </Field>
        </div>
      )}
      {joinHint && <p className="hint">{joinHint}</p>}
      <div className="btn-row">
        <button className="btn primary" disabled={busy} onClick={create}>创建到草稿</button>
        <button className="btn" onClick={onClose}>取消</button>
      </div>
    </Modal>
  );
}
