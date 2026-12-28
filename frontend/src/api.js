// API 层：所有请求走相对路径，由 Python 后端同源托管。
// api() 永不抛错：网络失败返回 {status:0, data:{error}}，调用方统一展示可见错误。
// 带 ?token= 打开时存入 localStorage 并清掉地址栏参数，方便隧道/域名部署分发登录链接。
try {
  const q = new URLSearchParams(location.search);
  if (q.get('token')) {
    localStorage.setItem('ontology_os_token', q.get('token'));
    q.delete('token');
    history.replaceState(null, '', location.pathname + (q.toString() ? `?${q}` : ''));
  }
} catch { /* 非浏览器环境忽略 */ }

export async function api(path, opts = {}) {
  try {
    // 鉴权 token（P0-1）：localStorage 的 ontology_os_token；
    // 回环演示模式无令牌也可跑。actor 由服务端身份决定，前端不自报。
    const token = localStorage.getItem('ontology_os_token');
    const r = await fetch(path, {
      headers: { 'Content-Type': 'application/json',
                 ...(token ? { Authorization: `Bearer ${token}` } : {}) },
      ...opts,
    });
    const data = await r.json().catch(() => ({}));
    return { status: r.status, data };
  } catch (e) {
    return { status: 0, data: { error: `网络请求失败：${e.message}` } };
  }
}

export const post = (path, body) =>
  api(path, { method: 'POST', body: JSON.stringify(body ?? {}) });
export const put = (path, body) =>
  api(path, { method: 'PUT', body: JSON.stringify(body ?? {}) });
export const del = (path) => api(path, { method: 'DELETE' });

// 带 token 下载文件（如审计 CSV）：fetch 拿 blob 再触发浏览器保存，
// 不能用裸链接，否则鉴权头带不上。返回 {ok, error}。
export async function download(path, filename) {
  try {
    const token = localStorage.getItem('ontology_os_token');
    const r = await fetch(path, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!r.ok) {
      const data = await r.json().catch(() => ({}));
      return { ok: false, error: data.error || `下载失败（HTTP ${r.status}）` };
    }
    const url = URL.createObjectURL(await r.blob());
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
    return { ok: true };
  } catch (e) {
    return { ok: false, error: `下载失败：${e.message}` };
  }
}

export const ok = (res) => res.status >= 200 && res.status < 300;
export const errText = (res, fallback = '请求失败') => {
  const base = res?.data?.error || `${fallback}（HTTP ${res?.status ?? '?'}）`;
  const list = res?.data?.errors;
  return Array.isArray(list) && list.length ? `${base}：${list.join('；')}` : base;
};

export const CARDINALITY_ZH = {
  one_to_one: '一对一',
  one_to_many: '一对多',
  many_to_one: '多对一',
  many_to_many: '多对多',
};
export const STATUS_ZH = {
  open: '待处理', expediting: '催交中', rescheduled: '已改期',
  escalated: '已升级', frozen: '已冻结',
};
export const PROP_TYPES = ['string', 'integer', 'number', 'boolean', 'date', 'datetime', 'enum'];

export const clone = (x) => JSON.parse(JSON.stringify(x ?? null));

export function addDays(iso, days) {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}

// 归一化本体定义：草稿 ontology 可能不带 tables/table_joins，从 backing 推导补齐。
export function normalizeOntology(raw) {
  if (!raw) return { object_types: [], link_types: [], action_types: [], derived_properties: [], tables: [], table_joins: [] };
  const ont = clone(raw);
  ont.object_types = ont.object_types || [];
  ont.link_types = ont.link_types || [];
  ont.action_types = ont.action_types || [];
  ont.derived_properties = ont.derived_properties || [];
  if (!ont.tables || !ont.table_joins) {
    const tables = new Map();
    const joins = [];
    for (const ot of ont.object_types) {
      for (const t of ot.backing?.tables || []) {
        if (!tables.has(t)) tables.set(t, { id: t, kind: 'table', object_type: ot.id });
      }
      for (const j of ot.backing?.joins || []) joins.push({ ...j, object_type: ot.id });
    }
    ont.tables = ont.tables || [...tables.values()].sort((a, b) => a.id.localeCompare(b.id));
    ont.table_joins = ont.table_joins || joins;
  }
  return ont;
}

// 草稿 rules 可能是数组，也可能是 {rules:[...]}，两种都认。
export function normalizeRules(raw) {
  if (Array.isArray(raw)) return clone(raw);
  if (Array.isArray(raw?.rules)) return clone(raw.rules);
  return [];
}
