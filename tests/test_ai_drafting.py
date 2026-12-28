"""AI 起草最小版测试（手动/mock 通道）：python3 -m unittest discover -s tests -v

覆盖：手动通道产出同形状三联体草稿、编译校验复用 rules.validate、
未绑定/编造字段被拦、诊断回喂限次重试、样本试跑命中分布、
注册表生成、模型通道预留接口、CLI 入口。
"""

import io
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ontology_os import drafting  # noqa: E402
from ontology_os.store import Store  # noqa: E402

BINDINGS = [
    {"alias": "order.delay_days", "label_zh": "采购订单.延期天数",
     "object_type": "purchase_order", "property": "delay_days",
     "type": "integer", "physical": "erp_po_line.delay_days"},
    {"alias": "supplier.tier", "label_zh": "供应商.等级",
     "object_type": "supplier", "property": "tier",
     "type": "enum", "physical": "erp_supplier.tier"},
]
PROSE = "延期超过 3 天且为 A 级供应商的采购订单须升级处理。"
EXPR = "order.delay_days > 3 and supplier.tier == 'A'"


class TestManualDraft(unittest.TestCase):
    def test_manual_channel_produces_triplet_draft(self):
        rule = drafting.draft_rule(
            PROSE, "purchase_order",
            drafting.ManualChannel(EXPR, BINDINGS),
            source_doc="样例 §2.1", created_at="2026-12-28T00:00:00+00:00")
        # 与 rules.json 同形状：三联体 + 草稿态，永不直接发布
        self.assertEqual(rule["prose_zh"], PROSE)
        self.assertEqual(rule["expression"], EXPR)
        self.assertEqual(rule["bindings"], BINDINGS)
        self.assertEqual(rule["status"], "draft")
        self.assertTrue(rule["validation"]["ok"], rule["validation"])
        self.assertIn("采购订单.延期天数", rule["projection_zh"])
        self.assertIn("且", rule["projection_zh"])
        prov = rule["provenance"]
        self.assertEqual((prov["channel"], prov["attempts"],
                          prov["source_doc"], prov["reviewed_by"]),
                         ("manual", 1, "样例 §2.1", None))

    def test_draft_fits_store_draft_flow(self):
        # 草稿可直接进 store 草稿区（发布仍走原校验/发布流程）
        store = Store()
        rule = drafting.draft_rule(
            PROSE, "purchase_order",
            drafting.ManualChannel(EXPR, BINDINGS), rule_id="draft_escalation")
        added = store.add_draft_rule(rule)
        self.assertTrue(added["ok"])
        self.assertEqual(added["rule"]["status"], "draft")
        self.assertIn("采购订单.延期天数", added["rule"]["projection_zh"])

    def test_broken_expression_returns_diagnosis_not_exception(self):
        rule = drafting.draft_rule(
            PROSE, "purchase_order",
            drafting.ManualChannel("order.delay_days >", BINDINGS),
            max_retries=0)
        self.assertFalse(rule["validation"]["ok"])
        self.assertTrue(rule["validation"]["errors"])
        self.assertEqual(rule["status"], "draft")

    def test_unbound_and_invented_fields_rejected(self):
        # 引用未绑定字段
        rule = drafting.draft_rule(
            PROSE, "purchase_order",
            drafting.ManualChannel("order.delay_days > 3", BINDINGS[:0]),
            max_retries=0)
        self.assertFalse(rule["validation"]["ok"])
        self.assertIn("未绑定", "；".join(rule["validation"]["errors"]))
        # 绑定不在注册表内 = 疑似编造字段
        invented = BINDINGS + [{"alias": "order.secret_score",
                                "label_zh": "采购订单.秘密分"}]
        rule = drafting.draft_rule(
            PROSE, "purchase_order",
            drafting.ManualChannel(EXPR, invented),
            registry=BINDINGS, max_retries=0)
        self.assertFalse(rule["validation"]["ok"])
        self.assertIn("编造", "；".join(rule["validation"]["errors"]))

    def test_unused_binding_is_warning_only(self):
        rule = drafting.draft_rule(
            PROSE, "purchase_order",
            drafting.ManualChannel("order.delay_days > 3", BINDINGS),
            max_retries=0)
        self.assertTrue(rule["validation"]["ok"], rule["validation"])
        self.assertTrue(rule["validation"]["warnings"])

    def test_empty_inputs_rejected(self):
        with self.assertRaises(drafting.DraftError):
            drafting.draft_rule("", "purchase_order",
                                drafting.ManualChannel(EXPR, BINDINGS))
        with self.assertRaises(drafting.DraftError):
            drafting.draft_rule(PROSE, "",
                                drafting.ManualChannel(EXPR, BINDINGS))


class TestMockRetryAndTrial(unittest.TestCase):
    def test_diagnostics_fed_back_until_valid(self):
        seen = []

        class SpyChannel(drafting.MockChannel):
            def propose(self, request):
                seen.append(list(request["diagnostics"]))
                return super().propose(request)

        channel = SpyChannel([
            {"expression": "order.delay_days >>", "bindings": BINDINGS},
            {"expression": EXPR, "bindings": BINDINGS},
        ])
        rule = drafting.draft_rule(PROSE, "purchase_order", channel)
        self.assertTrue(rule["validation"]["ok"], rule["validation"])
        self.assertEqual(rule["provenance"]["attempts"], 2)
        self.assertEqual(seen[0], [])          # 首轮无诊断
        self.assertTrue(seen[1])               # 次轮带回上一轮诊断

    def test_retries_are_capped(self):
        channel = drafting.MockChannel(
            [{"expression": "order.delay_days >", "bindings": BINDINGS}])
        rule = drafting.draft_rule(PROSE, "purchase_order", channel,
                                   max_retries=2)
        self.assertFalse(rule["validation"]["ok"])
        self.assertEqual(rule["provenance"]["attempts"], 3)

    def test_sample_trial_hit_distribution(self):
        samples = [
            {"order": {"delay_days": 5}, "supplier": {"tier": "A"}},
            {"order": {"delay_days": 5}, "supplier": {"tier": "B"}},
            {"order": {"delay_days": 2}, "supplier": {"tier": "A"}},
            {"order": {}},  # 缺字段：记诊断，不默默当 False
        ]
        rule = drafting.draft_rule(
            PROSE, "purchase_order",
            drafting.ManualChannel(EXPR, BINDINGS), samples=samples)
        trial = rule["trial"]
        self.assertEqual((trial["total"], trial["hit_true"],
                          trial["hit_false"], trial["errors"]),
                         (4, 1, 2, 1))


class TestRegistryAndChannels(unittest.TestCase):
    def test_registry_from_rules_and_ontology(self):
        store = Store()
        registry = drafting.registry_from_rules(store.rules)
        aliases = {b["alias"] for b in registry}
        self.assertIn("order.delay_days", aliases)
        self.assertEqual(len(aliases), len(registry))  # 已去重

        onto_registry = drafting.registry_from_ontology(
            store.ontology, alias_map={"purchase_order": "order",
                                       "supplier": "supplier"})
        by_alias = {b["alias"]: b for b in onto_registry}
        self.assertEqual(by_alias["order.delay_days"]["physical"],
                         "erp_po_line.delay_days")
        self.assertEqual(by_alias["supplier.tier"]["label_zh"],
                         "供应商.供应商等级")

    def test_model_channel_is_reserved_not_wired(self):
        for kind in ("enterprise", "local"):
            channel = drafting.ModelChannel(kind, model="placeholder")
            with self.assertRaises(NotImplementedError):
                channel.propose({})
        with self.assertRaises(drafting.DraftError):
            drafting.ModelChannel("public-cloud")


class TestCli(unittest.TestCase):
    def _run(self, argv, stdin=""):
        import argparse
        parser = argparse.ArgumentParser()
        drafting.add_cli(parser)
        args = parser.parse_args(argv)
        out, err = io.StringIO(), io.StringIO()
        old_stdin = sys.stdin
        sys.stdin = io.StringIO(stdin)
        try:
            with redirect_stdout(out), redirect_stderr(err):
                code = drafting.run_cli(args)
        finally:
            sys.stdin = old_stdin
        return code, out.getvalue(), err.getvalue()

    def test_cli_manual_flags(self):
        code, out, _ = self._run([
            "--prose", PROSE, "--target", "purchase_order",
            "--expression", EXPR,
            "--binding", "order.delay_days|采购订单.延期天数|purchase_order|"
                         "delay_days|integer|erp_po_line.delay_days",
            "--binding", "supplier.tier|供应商.等级|supplier|tier|enum|"
                         "erp_supplier.tier",
        ])
        self.assertEqual(code, 0)
        rule = json.loads(out)
        self.assertTrue(rule["validation"]["ok"])
        self.assertEqual(rule["status"], "draft")

    def test_cli_json_input_and_invalid_exit_code(self):
        payload = json.dumps({
            "prose_zh": PROSE, "target_object": "purchase_order",
            "expression": "order.delay_days >",
            "bindings": BINDINGS,
            "samples": [{"order": {"delay_days": 5},
                         "supplier": {"tier": "A"}}],
        }, ensure_ascii=False)
        code, out, _ = self._run(["--input", "-"], stdin=payload)
        self.assertEqual(code, 2)  # 校验不过：仍输出草稿与诊断，退出码 2
        rule = json.loads(out)
        self.assertFalse(rule["validation"]["ok"])
        self.assertEqual(rule["trial"]["errors"], 1)


if __name__ == "__main__":
    unittest.main()
