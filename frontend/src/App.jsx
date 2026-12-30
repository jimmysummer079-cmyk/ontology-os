import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  api, post, ok, errText, clone, normalizeOntology, normalizeRules,
} from './api.js';
import { Badge, ErrorBox, Field, Modal } from './components/common.jsx';
import Graph from './components/Graph.jsx';
import Rules from './components/Rules.jsx';
import Actions from './components/Actions.jsx';
import Derived from './components/Derived.jsx';
import Workbench from './components/Workbench.jsx';
import Cargo from './components/Cargo.jsx';
import InventoryTransfer from './components/InventoryTransfer.jsx';
import Ask from './components/Ask.jsx';
import Equipment from './components/Equipment.jsx';
import Objects from './components/Objects.jsx';
import ObjectSets from './components/ObjectSets.jsx';
import Audit from './components/Audit.jsx';
import GlobalSearch from './components/GlobalSearch.jsx';
import CsvImport from './components/CsvImport.jsx';
import Walkthrough from './components/Walkthrough.jsx';

const TABS = [
  { id: 'graph', group: '配置面', label: '本体图谱' },
  { id: 'rules', group: '配置面', label: '规则三联体' },
  { id: 'actions', group: '配置面', label: '动作定义' },
  { id: 'derived', group: '配置面', label: '派生属性' },
  { id: 'decision-tables', group: '配置面', label: '决策表' },
  { id: 'csv-import', group: '配置面', label: '数据导入' },
  { id: 'work', group: '用户面', label: '延期工作台' },
  { id: 'cargo', group: '用户面', label: '货在哪' },
  { id: 'inventory-transfer', group: '用户面', label: '库存调拨' },
  { id: 'ask', group: '用户面', label: '问数' },
  { id: 'equipment', group: '用户面', label: '设备维护' },
  { id: 'objects', group: '用户面', label: '对象浏览器' },
  { id: 'object-sets', group: '用户面', label: '对象集' },
  { id: 'audit', group: '用户面', label: '审计日志' },
];

export default function App() {
  const [tab, setTab] = useState('graph');
  const [health, setHealth] = useState(null);
  const [published, setPublished] = useState(null); // {ontology, rules}
  const [draft, setDraft] = useState(null); // {ontology, rules}
  const [draftApiReady, setDraftApiReady] = useState(false);
  const [versions, setVersions] = useState(null); // {published_version_id, versions, draft_dirty}
  const [localDirty, setLocalDirty] = useState(false);
  const [loadError, setLoadError] = useState(null);
  const [toasts, setToasts] = useState([]);
  const [publishOpen, setPublishOpen] = useState(false);
  const [versionsOpen, setVersionsOpen] = useState(false);
  const [userRefreshKey, setUserRefreshKey] = useState(0);
  const [objectJump, setObjectJump] = useState(null);
  const [walkthroughSignal, setWalkthroughSignal] = useState(0);
  const toastSeq = useRef(0);

  const notify = useCallback((text, tone = 'ok') => {
    const id = ++toastSeq.current;
    setToasts((t) => [...t.slice(-3), { id, text, tone }]);
    setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), 4500);
  }, []);

  const loadAll = useCallback(async () => {
    const [healthRes, ontRes, rulesRes, versionsRes, draftRes] = await Promise.all([
      api('/api/health'), api('/api/ontology'), api('/api/rules'),
      api('/api/definitions/versions'), api('/api/draft'),
    ]);
    const errors = [];
    if (ok(healthRes)) setHealth(healthRes.data);
    else errors.push(`健康检查失败：${errText(healthRes)}`);

    let pubOntology = null;
    let pubRules = [];
    if (ok(ontRes)) pubOntology = normalizeOntology(ontRes.data);
    else errors.push(`已发布本体加载失败：${errText(ontRes)}`);
    if (ok(rulesRes)) pubRules = normalizeRules(rulesRes.data);
    else errors.push(`已发布规则加载失败：${errText(rulesRes)}`);
    if (pubOntology) setPublished({ ontology: pubOntology, rules: pubRules });

    if (ok(versionsRes)) setVersions(versionsRes.data);
    else setVersions(null);

    if (ok(draftRes) && draftRes.data?.ontology) {
      setDraft({
        ontology: normalizeOntology(draftRes.data.ontology),
        rules: normalizeRules(draftRes.data.rules),
      });
      setDraftApiReady(true);
      setLocalDirty(false);
    } else if (pubOntology) {
      // 草稿 API 未就绪（后端并行开发中）：以已发布定义合成草稿，编辑只在本地预览并明示。
      setDraft((prev) => prev || { ontology: clone(pubOntology), rules: clone(pubRules) });
      setDraftApiReady(false);
    }
    setLoadError(errors.length ? errors.join('；') : null);
  }, []);
  useEffect(() => { loadAll(); }, [loadAll]);

  const draftDirty = draftApiReady ? !!versions?.draft_dirty : localDirty;
  const publishedVersionId = versions?.published_version_id ?? health?.published_version_id;

  // 配置编辑统一入口：有草稿 API 走 API 并刷新草稿；没有则本地应用 + 明示。
  // localApply(draftClone) 必须能把同一改动作用到本地草稿（API 成功后靠重新拉取覆盖）。
  const mutate = useCallback(async ({ method, path, body }, localApply, successText) => {
    if (draftApiReady) {
      const res = await api(path, {
        method, body: body ? JSON.stringify(body) : undefined,
      });
      if (!ok(res)) {
        notify(`保存失败：${errText(res)}`, 'err');
        return false;
      }
      await loadAll();
      notify(successText);
      return true;
    }
    setDraft((prev) => {
      const next = clone(prev);
      localApply(next);
      next.ontology = normalizeOntology(next.ontology);
      return next;
    });
    setLocalDirty(true);
    notify(`${successText}（本地预览：草稿 API 未就绪，未真正保存）`, 'warn');
    return true;
  }, [draftApiReady, loadAll, notify]);

  const publish = async (note, acknowledgeBreaking = false) => {
    const res = await post('/api/definitions/publish',
      { note, acknowledge_breaking: acknowledgeBreaking === true });
    if (ok(res)) {
      setPublishOpen(false);
      await loadAll();
      setUserRefreshKey((k) => k + 1); // 发布后用户面数据刷新
      notify(`已发布${res.data.version_id ? `版本 ${res.data.version_id}` : '新版本'}，用户面已刷新`);
    } else {
      notify(`发布失败：${errText(res)}`, 'err');
    }
  };

  const rollback = async (versionId) => {
    if (!window.confirm(`回滚到版本 ${versionId}？已发布指针切回该版本，用户面随即按该版定义运行。`)) return;
    const res = await post('/api/definitions/rollback', { version_id: versionId });
    if (ok(res)) {
      setVersionsOpen(false);
      await loadAll();
      setUserRefreshKey((k) => k + 1);
      notify(`已回滚到版本 ${versionId}，用户面已刷新`);
    } else {
      notify(`回滚失败：${errText(res)}`, 'err');
    }
  };

  const reset = async () => {
    if (!window.confirm('全重置？定义回 v1、运行态数据回种子、审计清空。')) return;
    const res = await post('/api/reset', {});
    if (ok(res)) {
      setUserRefreshKey((k) => k + 1);
      notify(res.data.message || '已重置为种子数据');
    } else {
      notify(`重置失败：${errText(res)}`, 'err');
    }
  };

  const openObject = (type, id) => {
    setObjectJump({ type, id, at: Date.now() });
    setTab('objects');
  };

  return (
    <div className="app">
      <header>
        <div className="header-main">
          <h1>ontology-os <span className="v">企业本体系统</span></h1>
          <p className="sub">
            样例：供应商交付延期处置（数据全部虚构）·
            {health?.scenario_date && (
              <>演示场景日期：<b>{health.scenario_date}</b>（样例数据时间点，非实时）· </>
            )}
            规则引擎：<b>{health?.rule_engine || published?.ontology?.rule_engine || '…'}</b> ·
            本体：<b>{health?.ontology || published?.ontology?.name || '…'}</b> ·
            已发布版本：<b>{publishedVersionId ?? '（后端未提供）'}</b>
            {draftDirty && <Badge tone="amber">草稿有未发布变更</Badge>}
            {!draftApiReady && draft && <Badge tone="red">草稿 API 未就绪 · 本地预览</Badge>}
          </p>
        </div>
        <GlobalSearch onOpenObject={openObject} />
        <div className="header-actions">
          <button className="btn"
            onClick={() => setWalkthroughSignal((n) => n + 1)}>5分钟走查</button>
          <button className="btn" onClick={() => setVersionsOpen(true)}>版本历史 / 回滚</button>
          <button className="btn primary" onClick={() => setPublishOpen(true)}>
            发布草稿{draftDirty ? '（有变更）' : ''}
          </button>
          <button className="btn ghost" onClick={reset}>重置种子数据</button>
        </div>
      </header>
      <nav>
        {TABS.map((t, i) => (
          <React.Fragment key={t.id}>
            {(i === 0 || TABS[i - 1].group !== t.group) && (
              <span className="nav-group">{t.group}</span>
            )}
            <button className={`tab${tab === t.id ? ' active' : ''}`}
              onClick={() => setTab(t.id)}>{t.label}</button>
          </React.Fragment>
        ))}
      </nav>

      <main>
        <ErrorBox error={loadError} onRetry={loadAll} />
        {!published || !draft ? (
          <p className="hint">{loadError ? '后端数据未加载成功，检查服务后点重试。' : '正在加载本体定义…'}</p>
        ) : (
          <>
            {tab === 'graph' && (
              <Graph ontology={draft.ontology} rules={draft.rules} mutate={mutate}
                notify={notify} onOpenRules={() => setTab('rules')}
                onOpenActions={() => setTab('actions')} />
            )}
            {tab === 'rules' && (
              <Rules draftRules={draft.rules} publishedRules={published.rules}
                ontology={draft.ontology} mutate={mutate} notify={notify} />
            )}
            {tab === 'actions' && (
              <Actions ontology={draft.ontology} rules={draft.rules}
                mutate={mutate} notify={notify} />
            )}
            {tab === 'derived' && (
              <Derived ontology={draft.ontology}
                mutate={mutate} notify={notify} />
            )}
            {tab === 'decision-tables' && (
              <iframe title="决策表试跑" src="/static/decision-tables.html"
                style={{ width: '100%', height: '70vh', border: 'none' }} />
            )}
            {tab === 'csv-import' && (
              <CsvImport ontology={published.ontology} notify={notify} />
            )}
            {tab === 'work' && (
              <Workbench refreshKey={userRefreshKey} notify={notify}
                onOpenObject={openObject} />
            )}
            {tab === 'cargo' && (
              <Cargo refreshKey={userRefreshKey} notify={notify} />
            )}
            {tab === 'inventory-transfer' && (
              <InventoryTransfer refreshKey={userRefreshKey} notify={notify} />
            )}
            {tab === 'ask' && (
              <Ask notify={notify} />
            )}
            {tab === 'equipment' && (
              <Equipment refreshKey={userRefreshKey} notify={notify} />
            )}
            {tab === 'objects' && (
              <Objects ontology={published.ontology} refreshKey={userRefreshKey}
                jumpTarget={objectJump} />
            )}
            {tab === 'object-sets' && (
              <ObjectSets ontology={published.ontology}
                refreshKey={userRefreshKey} notify={notify}
                onOpenObject={openObject} />
            )}
            {tab === 'audit' && (
              <Audit refreshKey={userRefreshKey} notify={notify}
                actionNames={Object.fromEntries(
                  published.ontology.action_types.map((a) => [a.id, a.display_name]))} />
            )}
          </>
        )}
      </main>

      <Walkthrough onGo={setTab} openSignal={walkthroughSignal} />

      <div className="toasts" aria-live="polite">
        {toasts.map((t) => <div key={t.id} className={`toast ${t.tone}`}>{t.text}</div>)}
      </div>

      {publishOpen && (
        <PublishModal draftDirty={draftDirty} draftApiReady={draftApiReady}
          onClose={() => setPublishOpen(false)} onPublish={publish} />
      )}
      {versionsOpen && (
        <VersionsModal versions={versions} publishedVersionId={publishedVersionId}
          onClose={() => setVersionsOpen(false)} onRollback={rollback} />
      )}
    </div>
  );
}

const DIFF_SECTIONS = [
  ['object_types', '对象类型'], ['link_types', '链接类型'],
  ['action_types', '动作定义'], ['derived_properties', '派生属性'],
  ['rules', '规则'],
];

function fmtDiffValue(v) {
  if (v === undefined || v === null) return '（无）';
  const text = typeof v === 'string' ? v : JSON.stringify(v);
  return text.length > 140 ? `${text.slice(0, 140)}…` : text;
}

// 发布前差异：草稿 vs 已发布（GET /api/definitions/diff），
// 新增/删除/字段级变更逐条列出，确认无误再发布。
// breaking_changes（破坏性变更）单列红色标记，只标记不拦截发布。
function DraftDiff({ diff, error }) {
  if (error) return <p className="msg err">差异加载失败：{error}</p>;
  if (!diff) return <p className="hint">正在计算草稿与已发布版的差异…</p>;
  const { summary, sections, meta_changes: metaChanges,
    breaking_changes: breakingChanges = [] } = diff;
  if (!summary.total) {
    return <p className="msg ok">草稿与已发布版本 v{diff.published_version_id} 完全一致，没有待发布变更。</p>;
  }
  return (
    <div className="diff-box">
      <p>
        相对已发布版本 <b>v{diff.published_version_id}</b>：
        <Badge tone="green">新增 {summary.added}</Badge>
        <Badge tone="amber">变更 {summary.changed}</Badge>
        <Badge tone="red">删除 {summary.removed}</Badge>
      </p>
      {breakingChanges.length > 0 && (
        <div className="msg err">
          <b>破坏性变更，需专门评审（{breakingChanges.length} 条）</b>
          <ul className="diff-changes">
            {breakingChanges.map((b, idx) => (
              <li key={idx}>
                <Badge tone="red">破坏性</Badge>{b.reason}
                {' '}<code>{b.path}</code>：
                <span className="diff-before">{fmtDiffValue(b.before)}</span>
                {' → '}<span className="diff-after">{fmtDiffValue(b.after)}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {DIFF_SECTIONS.map(([key, label]) => {
        const s = sections[key];
        if (!s || (!s.added.length && !s.removed.length && !s.changed.length)) return null;
        return (
          <div key={key} className="diff-section">
            <h4>{label}</h4>
            {s.added.map((i) => (
              <p key={`a-${i.id}`} className="diff-line">
                <Badge tone="green">新增</Badge>{i.display_name} <code>{i.id}</code>
              </p>
            ))}
            {s.removed.map((i) => (
              <p key={`r-${i.id}`} className="diff-line">
                <Badge tone="red">删除</Badge>{i.display_name} <code>{i.id}</code>
              </p>
            ))}
            {s.changed.map((i) => (
              <div key={`c-${i.id}`} className="diff-line">
                <Badge tone="amber">变更</Badge>{i.display_name} <code>{i.id}</code>
                <ul className="diff-changes">
                  {i.changes.map((c, idx) => (
                    <li key={idx}>
                      <code>{c.path}</code>：<span className="diff-before">{fmtDiffValue(c.before)}</span>
                      {' → '}<span className="diff-after">{fmtDiffValue(c.after)}</span>
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        );
      })}
      {metaChanges?.length > 0 && (
        <div className="diff-section">
          <h4>本体元信息</h4>
          <ul className="diff-changes">
            {metaChanges.map((c, idx) => (
              <li key={idx}><code>{c.path}</code>：
                <span className="diff-before">{fmtDiffValue(c.before)}</span>
                {' → '}<span className="diff-after">{fmtDiffValue(c.after)}</span></li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

function PublishModal({ draftDirty, draftApiReady, onClose, onPublish }) {
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [diff, setDiff] = useState(null);
  const [diffError, setDiffError] = useState(null);
  const [ackBreaking, setAckBreaking] = useState(false);
  const breakingCount = diff?.breaking_changes?.length || 0;
  useEffect(() => {
    api('/api/definitions/diff').then((res) => {
      if (ok(res)) setDiff(res.data);
      else setDiffError(errText(res));
    });
  }, []);
  return (
    <Modal title="发布草稿 · 发布前差异" onClose={onClose} wide>
      {!draftApiReady && (
        <p className="msg err">草稿 API 未就绪（GET /api/draft 不可用），当前编辑只是本地预览，
          发布请求大概率会失败；等后端草稿接口上线后再发布。</p>
      )}
      <DraftDiff diff={diff} error={diffError} />
      {breakingCount > 0 && (
        <label className="msg err" style={{ display: 'block', cursor: 'pointer' }}>
          <input type="checkbox" checked={ackBreaking}
            onChange={(e) => setAckBreaking(e.target.checked)} />
          {' '}我已确认以上破坏性变更，并已走专门评审
        </label>
      )}
      <p className="hint">发布后配置面草稿成为新的已发布版本，用户面（工作台 / 对象浏览器 / 审计）随即按新定义运行。</p>
      <Field label="发布说明 note">
        <input autoFocus value={note} placeholder="如：新增仓库对象，改期规则收紧到 5 天"
          onChange={(e) => setNote(e.target.value)} />
      </Field>
      <div className="btn-row">
        <button className="btn primary"
          disabled={busy || (draftApiReady && !draftDirty)
            || (breakingCount > 0 && !ackBreaking)}
          onClick={async () => {
            setBusy(true); await onPublish(note, ackBreaking); setBusy(false);
          }}>
          确认发布
        </button>
        <button className="btn" onClick={onClose}>取消</button>
        {draftApiReady && !draftDirty && <span className="hint">无变更，无需发布</span>}
      </div>
    </Modal>
  );
}

function VersionsModal({ versions, publishedVersionId, onClose, onRollback }) {
  const list = versions?.versions || [];
  return (
    <Modal title="版本历史 / 回滚" onClose={onClose} wide>
      {!versions && (
        <p className="msg err">版本接口未就绪（GET /api/definitions/versions 不可用），
          暂无版本历史可看；后端上线后这里会列出每次发布的版本。</p>
      )}
      {versions && !list.length && <p className="hint">暂无历史版本。</p>}
      {list.length > 0 && (
        <div className="table-wrap">
          <table>
            <thead><tr><th>版本</th><th>发布时间</th><th>说明</th><th /></tr></thead>
            <tbody>
              {[...list].reverse().map((v) => (
                <tr key={v.id}>
                  <td><code>{v.id}</code>
                    {String(v.id) === String(publishedVersionId) && <Badge tone="blue">当前已发布</Badge>}</td>
                  <td className="nowrap">{v.created_at || '—'}</td>
                  <td>{v.note || '—'}</td>
                  <td>{String(v.id) !== String(publishedVersionId) && (
                    <button className="btn small warn" onClick={() => onRollback(v.id)}>回滚到此版</button>
                  )}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <div className="btn-row"><button className="btn" onClick={onClose}>关闭</button></div>
    </Modal>
  );
}
