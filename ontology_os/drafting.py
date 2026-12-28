"""规则三联体起草（阶段 2 AI 起草流水线的最小版，手动通道先行）。

流水线（见 docs/ai-drafting.md 与 ROADMAP 阶段 2）：
  语文原文 + 绑定注册表 -> 通道提议表达式与绑定 -> 编译校验
  （诊断回喂、限次重试）-> 样本试跑命中分布 -> 中文投影对照审核
  -> 人工审核发布。LLM 永不直接执行：本模块只产出 status="draft"
  的三联体草稿，发布仍走 store 的草稿/校验/发布流程。

通道是可替换的：ManualChannel（人工录入表达式与绑定）与 MockChannel
（确定性假提议，供测试与演示）先行；企业合规模型 / 本地模型通道
只需实现 DraftChannel.propose 接口即可接入，本模块不发任何网络请求、
不接真实大模型。表达式校验与中文投影复用 rules.py，不另行实现。
"""

import ast
import copy
import hashlib
import json
import re
import sys
from datetime import datetime, timezone

from . import rules as rule_engine

# 表达式里字段引用的形状：别名链，如 order.delay_days（与 rules.py
# 受限求值器允许的属性链一致；zen 引擎下同样是字段访问语法）。
_ALIAS_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+")


class DraftError(ValueError):
    """起草输入不合法（缺语文原文、通道提议形状不对等）。"""


# --------------------------------------------------------------------- 通道
class DraftChannel:
    """起草通道接口：给定请求，提议表达式与字段绑定。

    request: {prose_zh, target_object, registry, diagnostics, attempt}
      registry 是可用绑定清单（绑定注册表），diagnostics 是上一轮编译/
      绑定校验的诊断（首轮为空），attempt 从 1 开始。
    返回: {"expression": str, "bindings": [绑定 dict, ...]}
      绑定 dict 形状与 examples/supply-chain/rules.json 一致：
      {alias, label_zh, object_type, property, type, physical}。
    企业合规 / 本地模型通道实现本接口时，只应把语文原文与注册表
    元数据送模型（数据不出域模式不送业务行数据），且提议必须回到
    本模块的编译校验与人工审核，模型输出永不直接执行。
    """

    name = "abstract"
    model = None

    def propose(self, request):  # pragma: no cover - 接口占位
        raise NotImplementedError


class ManualChannel(DraftChannel):
    """手动录入通道：表达式与绑定由人直接给出，流水线只做校验与组装。"""

    name = "manual"

    def __init__(self, expression, bindings):
        self.expression = expression
        self.bindings = bindings or []

    def propose(self, request):
        return {"expression": self.expression,
                "bindings": copy.deepcopy(self.bindings)}


class MockChannel(DraftChannel):
    """确定性 mock 通道：按序返回预置提议，模拟模型诊断回喂重试。

    proposals 是提议 dict 列表；第 attempt 轮返回第 attempt 个，
    超出后重复最后一个。供测试与离线演示，不模拟真实模型能力。
    """

    name = "mock"

    def __init__(self, proposals):
        if not proposals:
            raise DraftError("MockChannel 需要至少一个预置提议")
        self.proposals = proposals
        self.model = "mock（确定性假提议，非真实模型）"

    def propose(self, request):
        idx = min(request["attempt"] - 1, len(self.proposals) - 1)
        return copy.deepcopy(self.proposals[idx])


class ModelChannel(DraftChannel):
    """企业合规 / 本地模型通道的预留接口（本期不实现、不联网）。

    kind: "enterprise"（企业合规模型）或 "local"（本地模型）。
    接入时在此实现 propose：组装提示（语文原文 + 注册表元数据 +
    上一轮诊断）、调用模型、把返回解析成 {expression, bindings}；
    解析失败应返回空表达式让校验诊断回喂，而不是抛异常中断流水线。
    """

    def __init__(self, kind, model=None, endpoint=None):
        if kind not in ("enterprise", "local"):
            raise DraftError(f"未知模型通道类型：{kind!r}（enterprise/local）")
        self.name = kind
        self.model = model
        self.endpoint = endpoint

    def propose(self, request):
        raise NotImplementedError(
            f"{self.name} 模型通道尚未接入；请先用 manual/mock 通道，"
            "或按 docs/ai-drafting.md 的接口实现 propose")


# ----------------------------------------------------------------- 注册表
def registry_from_rules(rules):
    """从已有三联体收集绑定注册表（按 alias 去重，保留首次出现）。"""
    registry, seen = [], set()
    for rule in rules or []:
        for binding in rule.get("bindings", []):
            alias = binding.get("alias")
            if alias and alias not in seen:
                seen.add(alias)
                registry.append(copy.deepcopy(binding))
    return registry


def registry_from_ontology(ontology, alias_map=None):
    """从本体定义生成绑定注册表：对象类型.属性 -> 一条绑定。

    alias_map 把对象类型 id 映射到表达式别名前缀（如
    {"purchase_order": "order"}，与样例规则的别名一致）；
    未映射的类型直接用类型 id 作前缀。
    """
    alias_map = alias_map or {}
    registry = []
    for ot in (ontology or {}).get("object_types", []):
        prefix = alias_map.get(ot["id"], ot["id"])
        for prop in ot.get("properties", []):
            source = prop.get("source") or {}
            physical = (f"{source['table']}.{source['column']}"
                        if source.get("table") and source.get("column") else "")
            registry.append({
                "alias": f"{prefix}.{prop['id']}",
                "label_zh": f"{ot.get('display_name', ot['id'])}."
                            f"{prop.get('display_name', prop['id'])}",
                "object_type": ot["id"],
                "property": prop["id"],
                "type": prop.get("type", ""),
                "physical": physical,
            })
    return registry


# ------------------------------------------------------------------- 起草
def _normalize_binding(binding):
    if not isinstance(binding, dict) or not binding.get("alias"):
        raise DraftError(f"绑定必须包含 alias：{binding!r}")
    alias = binding["alias"]
    head, _, tail = alias.rpartition(".")
    return {
        "alias": alias,
        "label_zh": binding.get("label_zh") or alias,
        "object_type": binding.get("object_type") or head,
        "property": binding.get("property") or tail,
        "type": binding.get("type") or "",
        "physical": binding.get("physical") or "",
    }


def _referenced_aliases(expression):
    """表达式引用的字段别名链（去重保序）。字符串字面量不算引用。"""
    try:
        tree = ast.parse(expression or "", mode="eval")
    except SyntaxError:
        return list(dict.fromkeys(_ALIAS_RE.findall(expression or "")))
    aliases = []

    def visit(node):
        if isinstance(node, ast.Attribute):
            parts, cur = [], node
            while isinstance(cur, ast.Attribute):
                parts.append(cur.attr)
                cur = cur.value
            if isinstance(cur, ast.Name):
                aliases.append(".".join([cur.id] + parts[::-1]))
                return
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(tree)
    return list(dict.fromkeys(aliases))


def _check_bindings(expression, bindings, registry):
    """绑定完整性检查，返回 (errors, warnings)。

    errors：表达式引用了没有绑定的别名（投影与执行都会落空）；
    绑定不在注册表内（注册表非空时，防模型编造字段）。
    warnings：绑定了但表达式没用上（可能是多余或漏写条件，交人判断）。
    """
    errors, warnings = [], []
    bound = {b["alias"] for b in bindings}
    referenced = _referenced_aliases(expression)
    for alias in referenced:
        if alias not in bound:
            errors.append(f"表达式引用了未绑定的字段：{alias}")
    if registry:
        known = {b["alias"] for b in registry}
        for alias in sorted(bound - known):
            errors.append(f"绑定不在注册表内（疑似编造字段）：{alias}")
    for alias in sorted(bound - set(referenced)):
        warnings.append(f"绑定未被表达式使用：{alias}")
    return errors, warnings


def _trial(expression, samples):
    """样本试跑：逐条求值，汇总命中分布；单条失败记诊断不中断。"""
    results = []
    for sample in samples or []:
        context = sample.get("input", sample) if isinstance(sample, dict) else {}
        try:
            value = rule_engine.evaluate(expression, context)
            results.append({"input": context, "ok": True,
                            "result": bool(value)})
        except Exception as exc:  # 求值诊断回给审核者，不默默当 False
            results.append({"input": context, "ok": False,
                            "error": str(exc)})
    return {
        "total": len(results),
        "hit_true": sum(1 for r in results if r["ok"] and r["result"]),
        "hit_false": sum(1 for r in results if r["ok"] and not r["result"]),
        "errors": sum(1 for r in results if not r["ok"]),
        "results": results,
    }


def draft_rule(prose_zh, target_object, channel, registry=None,
               rule_id=None, display_name=None, kind="validation",
               source_doc="", drafted_by=None, max_retries=2,
               samples=None, created_at=None):
    """起草一条三联体草稿，返回与 rules.json 同形状的规则 dict（草稿态）。

    校验不过时把诊断回喂通道限次重试（max_retries 为重试次数，
    总尝试 = 1 + max_retries）；最终仍不过也返回草稿，validation
    里带 ok=False 与诊断，交人工修正——起草永不直接发布或执行。
    samples 给定时附样本试跑命中分布（trial）。
    """
    if not isinstance(prose_zh, str) or not prose_zh.strip():
        raise DraftError("语文原文 prose_zh 不能为空")
    if not target_object:
        raise DraftError("目标对象 target_object 不能为空")
    registry = registry or []

    diagnostics, proposal, validation = [], None, None
    attempts = 0
    for attempt in range(1, max(0, max_retries) + 2):
        attempts = attempt
        proposal = channel.propose({
            "prose_zh": prose_zh, "target_object": target_object,
            "registry": copy.deepcopy(registry),
            "diagnostics": list(diagnostics), "attempt": attempt,
        })
        if not isinstance(proposal, dict):
            raise DraftError(f"通道提议必须是 dict：{proposal!r}")
        expression = proposal.get("expression") or ""
        bindings = [_normalize_binding(b)
                    for b in proposal.get("bindings") or []]
        diag = rule_engine.validate(expression)
        bind_errors, warnings = _check_bindings(expression, bindings, registry)
        errors = diag["errors"] + bind_errors
        validation = {"ok": not errors, "engine": diag["engine"],
                      "errors": errors, "warnings": warnings}
        diagnostics = errors
        if validation["ok"]:
            break

    rule = {
        "id": rule_id or "draft_" + hashlib.sha1(
            prose_zh.encode("utf-8")).hexdigest()[:8],
        "display_name": display_name or prose_zh.strip()[:30],
        "prose_zh": prose_zh,
        "expression": expression,
        "bindings": bindings,
        "kind": kind,
        "status": "draft",
        "version": 1,
        "target_object": target_object,
        "provenance": {
            "drafted_by": drafted_by or channel.name,
            "channel": channel.name,
            "model": getattr(channel, "model", None),
            "source_doc": source_doc,
            "attempts": attempts,
            "reviewed_by": None,
            "created_at": created_at or datetime.now(timezone.utc).isoformat(),
        },
        "validation": validation,
        "projection_zh": (rule_engine.chinese_projection(
            {"expression": expression, "bindings": bindings})
            if expression else ""),
    }
    if samples is not None:
        rule["trial"] = _trial(expression, samples)
    return rule


# -------------------------------------------------------------------- CLI
def _parse_binding(text):
    """--binding 'alias|label_zh|object_type|property|type|physical'。"""
    parts = [p.strip() for p in text.split("|")]
    if not parts or not parts[0]:
        raise DraftError(f"绑定格式应为 alias|中文标签|对象类型|属性|类型|物理列：{text!r}")
    keys = ["alias", "label_zh", "object_type", "property", "type", "physical"]
    return dict(zip(keys, parts))


def add_cli(parser):
    """给 __main__ 的子命令解析器挂 draft-rule 参数。"""
    parser.add_argument("--input", default=None,
                        help="JSON 输入文件（- 为 stdin）；字段：prose_zh、"
                             "target_object、expression、bindings、samples、"
                             "registry、rule_id、display_name、kind、source_doc")
    parser.add_argument("--prose", default=None, help="语文规则原文")
    parser.add_argument("--target", default=None, help="目标对象类型 id")
    parser.add_argument("--expression", default=None,
                        help="手动录入的表达式（手动通道）")
    parser.add_argument("--binding", action="append", default=[],
                        help="字段绑定 alias|中文标签|对象类型|属性|类型|物理列，"
                             "可重复")
    parser.add_argument("--channel", choices=["manual", "mock"],
                        default="manual", help="起草通道（默认 manual）")
    parser.add_argument("--max-retries", type=int, default=2,
                        help="校验失败时诊断回喂重试次数（默认 2）")
    parser.add_argument("--source-doc", default="", help="出处文档（provenance）")
    parser.add_argument("--rule-id", default=None)
    parser.add_argument("--display-name", default=None)
    parser.add_argument("--kind", default="validation")


def run_cli(args):
    """执行 draft-rule：输出三联体草稿 JSON；校验通过退出 0，否则 2。"""
    payload = {}
    if args.input:
        raw = sys.stdin.read() if args.input == "-" else \
            open(args.input, encoding="utf-8").read()
        payload = json.loads(raw)
    prose = args.prose or payload.get("prose_zh")
    target = args.target or payload.get("target_object")
    expression = args.expression or payload.get("expression")
    bindings = [_parse_binding(b) for b in args.binding] or \
        payload.get("bindings") or []
    if args.channel == "mock":
        channel = MockChannel([{"expression": expression,
                                "bindings": bindings}])
    else:
        channel = ManualChannel(expression, bindings)
    try:
        rule = draft_rule(
            prose, target, channel,
            registry=payload.get("registry"),
            rule_id=args.rule_id or payload.get("rule_id"),
            display_name=args.display_name or payload.get("display_name"),
            kind=args.kind or payload.get("kind") or "validation",
            source_doc=args.source_doc or payload.get("source_doc") or "",
            max_retries=args.max_retries,
            samples=payload.get("samples"),
        )
    except DraftError as exc:
        print(f"起草失败：{exc}", file=sys.stderr)
        return 2
    print(json.dumps(rule, ensure_ascii=False, indent=2))
    return 0 if rule["validation"]["ok"] else 2
