import React, { useState } from 'react';
import { post, ok, errText } from '../api.js';
import { Badge, Empty, ErrorBox, Field } from './common.jsx';

// CSV 数据导入（配置面）：选对象类型 → 上传/粘贴 CSV → 字段映射预览
// （自动按属性 id/显示名/源列名匹配，可改）→ 逐行校验看错误行 →
// 导入有效行。预览不写库；导入错误行逐条回报，整体写审计。
export default function CsvImport({ ontology, notify }) {
  const types = (ontology.object_types || []).filter((o) => !o.readonly);
  const [typeId, setTypeId] = useState(types[0]?.id || '');
  const [csvText, setCsvText] = useState('');
  const [fileName, setFileName] = useState('');
  const [preview, setPreview] = useState(null);
  const [mapping, setMapping] = useState({});
  const [mode, setMode] = useState('upsert');
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);

  const doPreview = async (nextMapping) => {
    if (!csvText.trim()) { notify('先上传或粘贴 CSV 内容。', 'err'); return; }
    setBusy(true);
    const res = await post('/api/csv-import/preview', {
      object_type: typeId, csv_text: csvText,
      mapping: nextMapping ?? null,
    });
    setBusy(false);
    if (ok(res)) {
      setPreview(res.data);
      setMapping(res.data.mapping || {});
      setResult(null);
      setError(null);
    } else {
      setPreview(null);
      setError(`预览失败：${errText(res)}`);
    }
  };

  const doImport = async () => {
    setBusy(true);
    const res = await post('/api/csv-import', {
      object_type: typeId, csv_text: csvText, mapping, mode,
    });
    setBusy(false);
    if (ok(res)) {
      setResult(res.data);
      setError(null);
      notify(res.data.message);
    } else {
      setResult(null);
      setError(`导入失败：${errText(res)}`);
    }
  };

  const onFile = async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setFileName(file.name);
    setCsvText(await file.text());
    setPreview(null);
    setResult(null);
  };

  const invalidRows = (preview?.rows || []).filter((r) => r.errors.length);
  const validRows = (preview?.rows || []).filter((r) => !r.errors.length);

  return (
    <div>
      <p className="hint">
        按对象类型导入对象：先预览字段映射与逐行校验（类型转换、枚举、
        主键非空/不重复），错误行明示不静默丢弃；确认后只导入有效行，
        upsert 按主键合并更新，create_only 遇已存在主键跳过报错。
      </p>
      <ErrorBox error={error} />
      <div className="form-grid">
        <Field label="对象类型">
          <select value={typeId} onChange={(e) => {
            setTypeId(e.target.value); setPreview(null); setResult(null);
          }}>
            {types.map((o) => (
              <option key={o.id} value={o.id}>
                {o.display_name}（{o.id}，主键 {o.primary_key}）
              </option>
            ))}
          </select>
        </Field>
        <Field label="上传 CSV 文件">
          <input type="file" accept=".csv,text/csv" onChange={onFile} />
          {fileName && <span className="hint">{fileName}</span>}
        </Field>
      </div>
      <Field label="或粘贴 CSV 内容（首行表头）">
        <textarea rows={6} className="mono" value={csvText}
          placeholder={'供应商编码,供应商名称,tier,contact\nSUP-009,新供应商,A,王五'}
          onChange={(e) => {
            setCsvText(e.target.value); setPreview(null); setResult(null);
          }} />
      </Field>
      <div className="btn-row">
        <button className="btn primary" disabled={busy}
          onClick={() => doPreview(null)}>预览映射与校验</button>
      </div>

      {preview && (
        <div className="card">
          <h3>字段映射预览{' '}
            <Badge tone="green">有效 {preview.summary.valid}</Badge>{' '}
            <Badge tone={preview.summary.invalid ? 'red' : 'grey'}>
              错误行 {preview.summary.invalid}
            </Badge>
          </h3>
          <div className="table-wrap">
            <table>
              <thead><tr><th>CSV 列</th><th>映射到属性</th></tr></thead>
              <tbody>
                {preview.headers.map((h) => (
                  <tr key={h}>
                    <td><code>{h}</code></td>
                    <td>
                      <select value={mapping[h] || ''}
                        onChange={(e) => setMapping(
                          (m) => ({ ...m, [h]: e.target.value }))}>
                        <option value="">（忽略此列）</option>
                        {preview.properties.map((p) => (
                          <option key={p.id} value={p.id}>
                            {p.display_name}（{p.id} · {p.type}）
                          </option>
                        ))}
                      </select>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="btn-row">
            <button className="btn" disabled={busy}
              onClick={() => doPreview(mapping)}>按新映射重新预览</button>
            <select value={mode} onChange={(e) => setMode(e.target.value)}>
              <option value="upsert">upsert：主键存在则合并更新</option>
              <option value="create_only">create_only：只新增，已存在跳过报错</option>
            </select>
            <button className="btn primary" disabled={busy || !validRows.length}
              onClick={doImport}>
              导入有效行（{validRows.length}）
            </button>
          </div>

          {invalidRows.length > 0 && (
            <>
              <h4>错误行（不导入）</h4>
              {invalidRows.map((r) => (
                <p key={r.row_number} className="msg err">
                  第 {r.row_number} 行：{r.errors.join('；')}
                </p>
              ))}
            </>
          )}
          <h4>有效行预览（前 10）</h4>
          {validRows.length === 0 && <Empty>暂无有效行。</Empty>}
          {validRows.slice(0, 10).map((r) => (
            <p key={r.row_number} className="hint">
              第 {r.row_number} 行：<code>{JSON.stringify(r.object)}</code>
            </p>
          ))}
        </div>
      )}

      {result && (
        <div className="card">
          <h3>导入结果</h3>
          <p>{result.message}（审计 #{result.audit_seq}）</p>
          {result.imported.length > 0 && (
            <p className="hint">新增：{result.imported.join('、')}</p>
          )}
          {result.updated.length > 0 && (
            <p className="hint">更新：{result.updated.join('、')}</p>
          )}
          {result.errors.map((e) => (
            <p key={e.row_number} className="msg err">
              第 {e.row_number} 行未导入：{e.errors.join('；')}
            </p>
          ))}
        </div>
      )}
    </div>
  );
}
