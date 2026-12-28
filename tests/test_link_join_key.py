"""Miller P0：新建链接缺连接键——校验提前到保存草稿，提示可补救。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ontology_os.store import Store, ValidationError  # noqa: E402


def _link(link_id, from_type, to_type, backing=None):
    return {"id": link_id,
            "from": {"type": from_type, "api": f"{link_id}_from",
                     "display": "正向"},
            "to": {"type": to_type, "api": f"{link_id}_to",
                   "display": "反向"},
            "cardinality": "many_to_one",
            "backing": backing or {"kind": "foreign_key"}}


class TestLinkJoinKeyAtDraftSave(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        # 两个互不带对方主键同名属性的新类型：连接键无法推导
        for tid, pk in (("warehouse", "wh_code"), ("carrier", "carrier_code")):
            self.store.add_draft_object_type({
                "id": tid, "display_name": tid, "primary_key": pk,
                "properties": [{"id": pk, "display_name": "编号",
                                "type": "string"},
                               {"id": "ref_code", "display_name": "引用码",
                                "type": "string"}]})

    def test_underivable_link_rejected_at_save_with_remedy(self):
        with self.assertRaises(ValidationError) as cm:
            self.store.add_draft_link_type(
                _link("wh_carrier", "warehouse", "carrier"))
        msg = str(cm.exception)
        self.assertIn("无法推导连接键", msg)
        self.assertIn("补救", msg)
        ids = [l["id"] for l in
               self.store.draft_view()["ontology"]["link_types"]]
        self.assertNotIn("wh_carrier", ids)  # 未进草稿，不拖到发布

    def test_explicit_join_key_saves(self):
        result = self.store.add_draft_link_type(_link(
            "wh_carrier", "warehouse", "carrier",
            {"kind": "foreign_key", "from_property": "ref_code",
             "to_property": "carrier_code"}))
        self.assertTrue(result["ok"])

    def test_half_join_key_and_unknown_property_rejected(self):
        with self.assertRaises(ValidationError) as cm:
            self.store.add_draft_link_type(_link(
                "half_key", "warehouse", "carrier",
                {"kind": "foreign_key", "from_property": "ref_code"}))
        self.assertIn("成对", str(cm.exception))
        with self.assertRaises(ValidationError) as cm:
            self.store.add_draft_link_type(_link(
                "bad_key", "warehouse", "carrier",
                {"kind": "foreign_key", "from_property": "nope",
                 "to_property": "carrier_code"}))
        self.assertIn("不是对象类型", str(cm.exception))

    def test_join_table_missing_columns_rejected_at_save(self):
        with self.assertRaises(ValidationError) as cm:
            self.store.add_draft_link_type(_link(
                "wh_carrier_m2m", "warehouse", "carrier",
                {"kind": "join_table", "table": "wh_carrier_rel"}))
        self.assertIn("from_column", str(cm.exception))
        self.assertIn("补救", str(cm.exception))
        result = self.store.add_draft_link_type(_link(
            "wh_carrier_m2m", "warehouse", "carrier",
            {"kind": "join_table", "table": "wh_carrier_rel",
             "from_column": "wh_code", "to_column": "carrier_code"}))
        self.assertTrue(result["ok"])

    def test_derivable_link_still_saves_without_keys(self):
        # purchase_order 带 supplier_code、supplier 主键 supplier_code：
        # 一侧可推导，留空照常保存
        result = self.store.add_draft_link_type(
            _link("po_supplier_again", "purchase_order", "supplier"))
        self.assertTrue(result["ok"])


if __name__ == "__main__":
    unittest.main()
