"""物化规划器最小版（阶段 2，见 docs/materialization-planner.md）。

输入：本体定义（对象类型 / 链接类型，结构与 examples/supply-chain/ontology.json 一致）
     + 查询统计（每条链接的查询频率与扇出因子）。
输出：物化推荐清单——物化哪条关系、粒度、预聚合指标（只存可加总半成品）、
     理由与评分。规划器只推荐、不自动建物化；确认后走草稿/发布流程。

评分（与方案 §6 一致）：
    score = queries_per_day × fanout × scan_factor ÷ materialized_factor
其中 scan_factor = scan_rows / 10000（缺省 1.0），
     materialized_factor = materialized_rows / 10000（缺省 1.0，下限 0.01 防除零）。

扇出规避（方案 §5）体现在候选生成规则里：
- one_to_many：子集合先聚合到父粒度，measures 为 count / 数值属性 sum / 日期属性 max；
- many_to_one：按对端（父）粒度聚合本端，measures 同上；
- many_to_many：只许 count_distinct 对端主键，绝不产生可加总量；
- one_to_one：无扇出，不推荐物化。
终值类指标（avg / rate / score）永不进推荐清单——只存半成品，查询时现算。
每件半成品带 reaggregatable 标记：count_distinct 等不可再聚合者为 False，
路由时禁止再向上卷（min_ratio 同理，见方案评审注）。

零依赖：仅标准库。CLI：
    python3 -m ontology_os.materialization \
        --ontology examples/supply-chain/ontology.json \
        --stats query-stats.json [--threshold 100]
query-stats.json 形态：[{"link_id": "po_receipts", "queries_per_day": 500,
                         "fanout": 3.2, "scan_rows": 120000,
                         "materialized_rows": 40000}, ...]
"""

from __future__ import annotations

import argparse
import json
import sys

_NUMERIC_TYPES = {"integer", "number", "float", "decimal"}
_DATE_TYPES = {"date", "datetime", "timestamp"}

DEFAULT_THRESHOLD = 100.0


def _object_index(ontology):
    return {o["id"]: o for o in ontology.get("object_types", [])}


def _measures_for(child_type, objects):
    """子对象可预聚合的半成品清单：count + 数值 sum + 日期 max。"""
    child = objects.get(child_type, {})
    measures = [{"id": f"{child_type}_count", "agg": "count",
                 "reaggregatable": True}]
    for prop in child.get("properties", []):
        ptype = prop.get("type")
        if ptype in _NUMERIC_TYPES:
            measures.append({
                "id": f"{prop['id']}_sum",
                "agg": "sum",
                "property": f"{child_type}.{prop['id']}",
                "reaggregatable": True,
            })
        elif ptype in _DATE_TYPES:
            measures.append({
                "id": f"last_{prop['id']}",
                "agg": "max",
                "property": f"{child_type}.{prop['id']}",
                "reaggregatable": True,
            })
    return measures


def _candidate(link, objects):
    """由一条链接生成物化候选（不含评分）；无扇出返回 None。"""
    cardinality = link.get("cardinality")
    from_type = link["from"]["type"]
    to_type = link["to"]["type"]

    if cardinality == "one_to_many":
        grain_type, child_type = from_type, to_type
        measures = _measures_for(child_type, objects)
        reason_bits = ["一对多子集合先聚合到父粒度，避免 join 扇出放大父行"]
    elif cardinality == "many_to_one":
        grain_type, child_type = to_type, from_type
        measures = _measures_for(child_type, objects)
        reason_bits = ["多对一按对端粒度聚合，避免每次查询全表 group by"]
    elif cardinality == "many_to_many":
        grain_type, child_type = from_type, to_type
        to_pk = objects.get(to_type, {}).get("primary_key")
        measures = [{
            "id": f"{child_type}_count",
            "agg": "count_distinct",
            "reaggregatable": False,
            "property": f"{child_type}.{to_pk}" if to_pk else child_type,
        }]
        reason_bits = ["多对多只存 count_distinct，不产生可加总量，杜绝分摊口径漂移"]
    else:  # one_to_one 或未知基数：无扇出收益，不推荐
        return None

    grain = objects.get(grain_type, {})
    return {
        "link_id": link["id"],
        "materialization_id": f"{grain_type}_rollup_via_{link['id']}",
        "grain": {
            "object_type": grain_type,
            "key": grain.get("primary_key"),
        },
        "measures": measures,
        "_reason_bits": reason_bits,
    }


def _score(stat):
    queries = float(stat.get("queries_per_day") or 0)
    fanout = float(stat.get("fanout") or 1)
    scan_factor = float(stat["scan_rows"]) / 10000 if stat.get("scan_rows") else 1.0
    materialized_factor = (
        max(float(stat["materialized_rows"]) / 10000, 0.01)
        if stat.get("materialized_rows")
        else 1.0
    )
    return queries * fanout * scan_factor / materialized_factor


def recommend_materializations(ontology, query_stats, threshold=DEFAULT_THRESHOLD):
    """返回按评分降序的物化推荐清单（仅 score >= threshold）。

    query_stats: [{link_id, queries_per_day, fanout, scan_rows?,
                   materialized_rows?}, ...]
    未知 link_id 直接抛 ValueError——统计口径错了要显式暴露，不静默吞掉。
    """
    objects = _object_index(ontology)
    links = {link["id"]: link for link in ontology.get("link_types", [])}

    recommendations = []
    for stat in query_stats:
        link_id = stat.get("link_id")
        if link_id not in links:
            raise ValueError(f"查询统计引用了未知链接: {link_id!r}")
        candidate = _candidate(links[link_id], objects)
        if candidate is None:
            continue
        score = _score(stat)
        if score < threshold:
            continue
        queries = stat.get("queries_per_day") or 0
        fanout = stat.get("fanout") or 1
        reasons = candidate.pop("_reason_bits") + [
            f"查询频率 {queries}/天 × 扇出因子 {fanout}，回源重复聚合成本高",
            "只存可加总半成品，比率/分数查询时现算",
        ]
        candidate["score"] = round(score, 2)
        candidate["reason"] = "；".join(reasons)
        recommendations.append(candidate)

    recommendations.sort(key=lambda r: r["score"], reverse=True)
    return recommendations


def main(argv=None):
    parser = argparse.ArgumentParser(description="物化规划器：输出物化推荐清单（JSON）")
    parser.add_argument("--ontology", required=True, help="本体定义 JSON 路径")
    parser.add_argument("--stats", required=True, help="查询统计 JSON 路径")
    parser.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD,
                        help=f"推荐评分阈值（默认 {DEFAULT_THRESHOLD}）")
    args = parser.parse_args(argv)

    with open(args.ontology, encoding="utf-8") as f:
        ontology = json.load(f)
    with open(args.stats, encoding="utf-8") as f:
        query_stats = json.load(f)

    try:
        recommendations = recommend_materializations(
            ontology, query_stats, threshold=args.threshold)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    json.dump(recommendations, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
