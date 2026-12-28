"""CSV 数据导入（配置面）：字段映射预览 + 逐行校验 + 错误行明示。

流程分两步，与发布门禁同口径「先看清再落库」：
  preview：解析表头、自动映射（属性 id / 显示名 / 源列名命中）、
           按属性类型逐行转换校验，返回映射、有效行与错误行清单，
           不写任何数据；
  import：只导入有效行（create_only 遇已存在主键转错误行，
           upsert 按主键合并更新），错误行逐条回报不静默丢弃，
           整体写一条审计。

映射形态：{CSV 列名: 属性 id 或 ""（忽略该列）}。未给映射时自动
匹配；给了映射则以映射为准（未列出的列忽略）。主键列必须映射且
每行非空，文件内主键重复的后行报错误。
"""

import csv
import io
from datetime import date, datetime

MAX_CSV_BYTES = 1_000_000
MAX_ROWS = 1000
MAX_COLUMNS = 100

_TRUE = {"true", "1", "yes", "y", "是", "真"}
_FALSE = {"false", "0", "no", "n", "否", "假"}


class CsvImportError(ValueError):
    """整体不可导入（空文件/超限/映射非法），与逐行错误区分。"""


def _auto_mapping(headers, properties):
    by_key = {}
    for prop in properties:
        for key in (prop.get("id"), prop.get("display_name"),
                    (prop.get("source") or {}).get("column")):
            if key:
                by_key.setdefault(str(key).strip().lower(), prop["id"])
    return {h: by_key.get(h.strip().lower(), "") for h in headers}


def _coerce(value, prop):
    """按属性类型转换单元格，返回 (值, 错误或 None)。空值返回 None。"""
    text = value.strip() if isinstance(value, str) else value
    if text is None or text == "":
        return None, None
    ptype = prop.get("type", "string")
    label = prop.get("display_name") or prop["id"]
    try:
        if ptype == "integer":
            return int(text), None
        if ptype == "number":
            number = float(text)
            return (int(number) if number.is_integer() else number), None
        if ptype == "boolean":
            lowered = str(text).lower()
            if lowered in _TRUE:
                return True, None
            if lowered in _FALSE:
                return False, None
            return None, f"{label} 不是布尔值：{value!r}（可用 true/false/是/否）"
        if ptype == "date":
            return date.fromisoformat(str(text)).isoformat(), None
        if ptype == "datetime":
            return datetime.fromisoformat(str(text)).isoformat(), None
        if ptype == "enum":
            dictionary = prop.get("dictionary") or {}
            if text in dictionary:
                return text, None
            for code, display in dictionary.items():
                if text == display:
                    return code, None
            if dictionary:
                return None, (f"{label} 不在枚举内：{value!r}"
                              f"（可选：{', '.join(dictionary)}）")
            return text, None
    except (TypeError, ValueError):
        return None, f"{label} 不是合法的 {ptype}：{value!r}"
    return text, None


def parse_csv(csv_text, object_type, mapping=None):
    """解析 + 映射 + 逐行校验，返回预览结构（不写库）。

    object_type 是已发布对象类型定义。整体问题抛 CsvImportError；
    逐行问题进 rows[].errors，有效行 object 为转换后的对象 dict
    （只含映射到且非空的字段，主键必在）。
    """
    if not isinstance(csv_text, str) or not csv_text.strip():
        raise CsvImportError("CSV 内容为空")
    if len(csv_text.encode("utf-8")) > MAX_CSV_BYTES:
        raise CsvImportError(f"CSV 超过大小上限 {MAX_CSV_BYTES} 字节")
    properties = object_type.get("properties") or []
    prop_by_id = {p["id"]: p for p in properties if p.get("id")}
    pk_field = object_type.get("primary_key")

    reader = csv.reader(io.StringIO(csv_text.lstrip("\ufeff")))
    try:
        raw_rows = [row for row in reader]
    except csv.Error as exc:
        raise CsvImportError(f"CSV 解析失败：{exc}") from exc
    if not raw_rows:
        raise CsvImportError("CSV 内容为空")
    headers = [h.strip() for h in raw_rows[0]]
    if not any(headers):
        raise CsvImportError("CSV 缺表头行")
    if len(headers) > MAX_COLUMNS:
        raise CsvImportError(f"CSV 列数超过上限 {MAX_COLUMNS}")
    if len(set(headers)) != len(headers):
        raise CsvImportError("CSV 表头有重复列名")
    data_rows = raw_rows[1:]
    if len(data_rows) > MAX_ROWS:
        raise CsvImportError(f"CSV 行数超过上限 {MAX_ROWS}")

    if mapping is None:
        effective_mapping = _auto_mapping(headers, properties)
    else:
        if not isinstance(mapping, dict):
            raise CsvImportError("mapping 必须是对象 {CSV列名: 属性id}")
        effective_mapping = {h: str(mapping.get(h) or "") for h in headers}
    unknown = sorted({v for v in effective_mapping.values()
                      if v and v not in prop_by_id})
    if unknown:
        raise CsvImportError(
            f"mapping 指向不存在的属性：{', '.join(unknown)}"
            f"（{object_type.get('id')} 属性：{', '.join(prop_by_id)}）")
    mapped_props = [v for v in effective_mapping.values() if v]
    if len(mapped_props) != len(set(mapped_props)):
        raise CsvImportError("mapping 有多个 CSV 列映射到同一属性")
    if pk_field not in mapped_props:
        raise CsvImportError(
            f"主键 {pk_field} 未映射：请把含主键的 CSV 列映射到 {pk_field}")

    rows, seen_pk = [], {}
    for index, raw in enumerate(data_rows):
        row_number = index + 2  # 表头是第 1 行
        if not any(cell.strip() for cell in raw):
            continue  # 空行跳过，不计错误
        errors = []
        if len(raw) > len(headers):
            errors.append(f"列数 {len(raw)} 超过表头 {len(headers)}")
            raw = raw[:len(headers)]
        cells = dict(zip(headers, list(raw) + [""] * (len(headers) - len(raw))))
        obj = {}
        for header, prop_id in effective_mapping.items():
            if not prop_id:
                continue
            value, error = _coerce(cells.get(header, ""), prop_by_id[prop_id])
            if error:
                errors.append(error)
            elif value is not None:
                obj[prop_id] = value
        pk_value = obj.get(pk_field)
        if pk_value is None or pk_value == "":
            errors.append(f"主键 {pk_field} 为空")
        elif str(pk_value) in seen_pk:
            errors.append(f"主键 {pk_value} 与第 {seen_pk[str(pk_value)]} 行重复")
        else:
            seen_pk[str(pk_value)] = row_number
        rows.append({"row_number": row_number, "object": obj,
                     "errors": errors})
    valid = [r for r in rows if not r["errors"]]
    invalid = [r for r in rows if r["errors"]]
    return {
        "object_type": object_type.get("id"),
        "headers": headers,
        "mapping": effective_mapping,
        "properties": [{"id": p["id"],
                        "display_name": p.get("display_name") or p["id"],
                        "type": p.get("type", "string")}
                       for p in properties],
        "rows": rows,
        "summary": {"total": len(rows), "valid": len(valid),
                    "invalid": len(invalid)},
    }
