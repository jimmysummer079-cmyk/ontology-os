"""SDK 生成测试（阶段 3 最小版）：生成结果与已发布定义一致、
定义改了重跑跟上、生成客户端真调服务端、仓库内生成物不漂移。
TypeScript 客户端同口径：interface/方法与定义一致、重名确定性
跳过、恶意 display_name 不逃逸注释注入。"""

import copy
import importlib.util
import inspect
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ontology_os import sdk_gen, server  # noqa: E402
from ontology_os.store import Store  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def load_client_module(path):
    spec = importlib.util.spec_from_file_location("generated_client", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestSdkConsistency(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.ontology = self.store.ontology

    def test_openapi_matches_definition(self):
        spec = sdk_gen.generate_openapi(
            self.ontology, self.store.published_version_id)
        self.assertEqual(spec["openapi"], "3.0.3")
        self.assertEqual(spec["info"]["version"],
                         str(self.store.published_version_id))
        schemas = spec["components"]["schemas"]
        for ot in self.ontology["object_types"]:
            schema = schemas[sdk_gen._class_name(ot["id"])]
            self.assertEqual(set(schema["properties"]),
                             {p["id"] for p in ot["properties"]},
                             ot["id"])
            self.assertEqual(schema["required"], [ot["primary_key"]])
            for prop in ot["properties"]:
                prop_schema = schema["properties"][prop["id"]]
                if prop["type"] == "enum" and prop.get("dictionary"):
                    self.assertEqual(prop_schema["enum"],
                                     sorted(prop["dictionary"]))
                if prop["type"] == "integer":
                    self.assertEqual(prop_schema["type"], "integer")
                if prop["type"] == "date":
                    self.assertEqual(prop_schema["format"], "date")
        for action in self.ontology["action_types"]:
            request = schemas[f"{sdk_gen._class_name(action['id'])}Request"]
            params = request["properties"]["params"]
            self.assertEqual(
                set(params["properties"]),
                {p["id"] for p in action.get("parameters") or []},
                action["id"])
            self.assertEqual(
                set(params.get("required") or []),
                {p["id"] for p in action.get("parameters") or []
                 if p.get("required")}, action["id"])
        type_enum = spec["paths"]["/api/objects"]["get"]["parameters"][0]
        self.assertEqual(type_enum["schema"]["enum"],
                         [ot["id"] for ot in self.ontology["object_types"]])
        action_enum = spec["paths"]["/api/actions/{action_id}"]["post"][
            "parameters"][0]
        self.assertEqual(action_enum["schema"]["enum"],
                         [a["id"] for a in self.ontology["action_types"]])

    def test_python_client_matches_definition(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary = sdk_gen.generate_sdk(
                self.ontology, tmp,
                published_version_id=self.store.published_version_id)
            self.assertEqual(summary["files"],
                             ["openapi.json", "ontology_client.py",
                              "ontology_client.ts"])
            module = load_client_module(Path(tmp) / "ontology_client.py")
        self.assertEqual(module.PUBLISHED_VERSION_ID,
                         self.store.published_version_id)
        for ot in self.ontology["object_types"]:
            typed = getattr(module, sdk_gen._class_name(ot["id"]))
            self.assertEqual(set(typed.__annotations__),
                             {p["id"] for p in ot["properties"]}, ot["id"])
            self.assertEqual(set(typed.__required_keys__),
                             {ot["primary_key"]}, ot["id"])
            self.assertTrue(hasattr(module.OntologyClient,
                                    f"list_{ot['id']}"))
            self.assertTrue(hasattr(module.OntologyClient,
                                    f"get_{ot['id']}"))
        for action in self.ontology["action_types"]:
            method = getattr(module.OntologyClient, action["id"])
            signature = inspect.signature(method)
            for spec in action.get("parameters") or []:
                self.assertIn(spec["id"], signature.parameters,
                              action["id"])
                param = signature.parameters[spec["id"]]
                if spec.get("required"):
                    self.assertIs(param.default,
                                  inspect.Parameter.empty)
                else:
                    self.assertIsNone(param.default)

    def test_regeneration_follows_definition_change(self):
        changed = copy.deepcopy(self.ontology)
        changed["object_types"][0]["properties"].append({
            "id": "risk_level", "display_name": "风险等级",
            "type": "enum",
            "dictionary": {"high": "高", "low": "低"}})
        changed["object_types"].append({
            "id": "dock", "display_name": "码头",
            "primary_key": "dock_code",
            "properties": [{"id": "dock_code", "display_name": "码头编码",
                            "type": "string"}]})
        for action in changed["action_types"]:
            if action["id"] == "expedite_po":
                action["parameters"].append(
                    {"id": "priority", "type": "integer",
                     "required": True})
        with tempfile.TemporaryDirectory() as tmp:
            sdk_gen.generate_sdk(changed, tmp, published_version_id=2)
            spec = json.loads((Path(tmp) / "openapi.json")
                              .read_text(encoding="utf-8"))
            module = load_client_module(Path(tmp) / "ontology_client.py")
        self.assertEqual(spec["info"]["version"], "2")
        self.assertIn("risk_level", spec["components"]["schemas"]
                      ["PurchaseOrder"]["properties"])
        self.assertEqual(spec["components"]["schemas"]["PurchaseOrder"]
                         ["properties"]["risk_level"]["enum"],
                         ["high", "low"])
        self.assertIn("Dock", spec["components"]["schemas"])
        self.assertIn("risk_level", module.PurchaseOrder.__annotations__)
        self.assertTrue(hasattr(module.OntologyClient, "list_dock"))
        signature = inspect.signature(module.OntologyClient.expedite_po)
        self.assertIs(signature.parameters["priority"].default,
                      inspect.Parameter.empty)

    def test_malicious_display_name_cannot_inject_code(self):
        # 定义是 config 角色可改的：display_name 等自由文本带换行/
        # 三引号/反斜杠时，生成客户端不得逃逸注释/docstring 注入
        # 可执行代码（生成物由开发/集成方运行）
        payload = 'x"""\nINJECTED = 1\n"""'
        changed = copy.deepcopy(self.ontology)
        changed["name"] = payload
        changed["object_types"][0]["display_name"] = payload
        changed["object_types"][0]["properties"][0]["display_name"] = \
            payload + "\\"
        changed["object_types"][0]["primary_key"] = payload
        changed["action_types"][0]["display_name"] = payload
        changed["action_types"][0]["target_type"] = payload
        source = sdk_gen.generate_python_client(changed, payload)
        compile(source, "ontology_client.py", "exec")  # 能编译
        namespace = {}
        exec(compile(source, "ontology_client.py", "exec"), namespace)
        self.assertNotIn("INJECTED", namespace)  # 注入行没被执行
        self.assertNotIn("INJECTED = 1",
                         [line.strip() for line in source.splitlines()])

    def test_committed_sdk_matches_seed_definition(self):
        # 仓库内 sdk/ 生成物与种子已发布定义逐字节一致，
        # 定义变更后忘了重跑 generate-sdk 会被这里拦下
        with tempfile.TemporaryDirectory() as tmp:
            sdk_gen.generate_sdk(
                self.ontology, tmp,
                published_version_id=self.store.published_version_id)
            for name in ("openapi.json", "ontology_client.py",
                         "ontology_client.ts"):
                self.assertEqual(
                    (Path(tmp) / name).read_bytes(),
                    (ROOT / "sdk" / name).read_bytes(), name)


class TestTypescriptClient(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.ontology = self.store.ontology
        self.source = sdk_gen.generate_typescript_client(
            self.ontology, self.store.published_version_id)

    def test_interfaces_and_methods_match_definition(self):
        self.assertIn("export interface PurchaseOrder {", self.source)
        # 主键必填、其余可选；enum 字面量联合；date 标 string
        self.assertIn("  po_no: string;", self.source)
        self.assertIn("  delay_days?: number;", self.source)
        self.assertIn('  status?: "escalated" | "expediting" | "frozen"'
                      ' | "open" | "rescheduled";', self.source)
        self.assertIn("  promise_date?: string;", self.source)
        self.assertIn('  tier?: "A" | "B" | "C";', self.source)
        for ot in self.ontology["object_types"]:
            cls = sdk_gen._class_name(ot["id"])
            self.assertIn(f"export interface {cls} {{", self.source)
            self.assertIn(f"async list{cls}(", self.source)
            self.assertIn(f"async get{cls}(", self.source)
        # 动作参数 interface：required 必填；方法 camelCase，
        # 无必填参数时 params 可省略
        self.assertIn("export interface ReschedulePoParams {", self.source)
        self.assertIn("  new_date: string;", self.source)
        self.assertIn("  approval_by?: string;", self.source)
        self.assertIn("async reschedulePo(targetId: string, "
                      "params: ReschedulePoParams)", self.source)
        self.assertIn("async expeditePo(targetId: string, "
                      "params: ExpeditePoParams = {})", self.source)

    def test_runtime_contract_markers(self):
        # 路径段 encodeURIComponent、baseUrl 尾斜杠归一化、
        # 非 JSON 错误 payload 与空响应处理、Bearer token
        self.assertIn("encodeURIComponent(objectType)", self.source)
        self.assertIn("encodeURIComponent(objectId)", self.source)
        self.assertIn("encodeURIComponent(actionId)", self.source)
        self.assertIn('.replace(/\\/+$/, "");', self.source)
        self.assertIn("payload = { error: text };", self.source)
        self.assertIn("let payload: unknown = null;", self.source)
        self.assertIn("throw new OntologyApiError(response.status, payload);",
                      self.source)
        self.assertIn("headers.Authorization = `Bearer ${this.token}`;",
                      self.source)

    def test_regeneration_follows_definition_change(self):
        changed = copy.deepcopy(self.ontology)
        changed["object_types"].append({
            "id": "dock", "display_name": "码头",
            "primary_key": "dock_code",
            "properties": [{"id": "dock_code", "display_name": "码头编码",
                            "type": "string"}]})
        source = sdk_gen.generate_typescript_client(changed, 2)
        self.assertIn("export const PUBLISHED_VERSION_ID = 2;", source)
        self.assertIn("export interface Dock {", source)
        self.assertIn("async listDock(", source)

    def test_name_collisions_skipped_deterministically(self):
        # foo_bar 与 foo-bar 的 interface 同为 FooBar、动作方法同为
        # doThing：后者跳过并注释标注，不生成重复声明，通用入口保留
        ontology = {
            "name": "collision-demo", "version": "1",
            "object_types": [
                {"id": "foo_bar", "display_name": "甲",
                 "primary_key": "id",
                 "properties": [{"id": "id", "type": "string"}]},
                {"id": "foo-bar", "display_name": "乙",
                 "primary_key": "id",
                 "properties": [{"id": "id", "type": "string"}]},
                {"id": "ontology_client", "display_name": "丙",
                 "primary_key": "id",
                 "properties": [{"id": "id", "type": "string"}]},
            ],
            "action_types": [
                {"id": "do_thing", "display_name": "做甲",
                 "target_type": "foo_bar", "parameters": []},
                {"id": "do-thing", "display_name": "做乙",
                 "target_type": "foo_bar", "parameters": []},
                {"id": "list_foo_bar", "display_name": "撞便捷方法",
                 "target_type": "foo_bar", "parameters": []},
            ],
        }
        source = sdk_gen.generate_typescript_client(ontology, 1)
        self.assertEqual(source.count("export interface FooBar {"), 1)
        self.assertEqual(source.count("async doThing("), 1)
        self.assertIn("// 跳过 interface FooBar（foo-bar）", source)
        self.assertIn("// 跳过 interface OntologyClient"
                      "（ontology_client）", source)
        self.assertIn("// 跳过 interface DoThingParams（do-thing）", source)
        # 动作 camelCase 方法与对象 list 便捷方法重名：跳过动作方法
        self.assertEqual(source.count("async listFooBar("), 1)
        self.assertIn("// 跳过便捷方法 listFooBar（list_foo_bar）", source)
        self.assertIn("async listObjects<", source)
        self.assertIn("async applyAction<", source)
        # 确定性：同定义同产物
        self.assertEqual(
            source, sdk_gen.generate_typescript_client(ontology, 1))

    def test_malicious_display_name_cannot_inject_code(self):
        # display_name 带 */ 时不得逃逸块注释注入可执行代码
        payload = "x */\nINJECTED = 1;\n/*"
        changed = copy.deepcopy(self.ontology)
        changed["name"] = payload
        changed["object_types"][0]["display_name"] = payload
        changed["object_types"][0]["properties"][0]["display_name"] = \
            payload + "\\`"
        changed["action_types"][0]["display_name"] = payload
        changed["action_types"][0]["target_type"] = payload
        source = sdk_gen.generate_typescript_client(changed, payload)
        # 注释里 */ 已拆开；字面量里保留原文但换行被 JSON 转义
        self.assertIn("x * / INJECTED = 1; / *", source)
        self.assertNotIn("\nINJECTED = 1;", source)
        for line in source.splitlines():
            self.assertNotEqual(line.strip(), "INJECTED = 1;")


class TestGeneratedClientLive(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old_store = server.STORE
        server.STORE = Store()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever,
                                      daemon=True)
        cls.thread.start()
        cls.module = load_client_module(ROOT / "sdk" / "ontology_client.py")
        cls.client = cls.module.OntologyClient(
            f"http://127.0.0.1:{cls.port}")

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        server.STORE = cls.old_store

    def test_query_and_action_roundtrip(self):
        orders = self.client.list_purchase_order()
        self.assertIn("PO-2026-001", [o["po_no"] for o in orders])
        supplier = self.client.get_supplier("SUP-001")
        self.assertEqual(supplier["tier"], "A")
        result = self.client.expedite_po("PO-2026-001", note="sdk 测试")
        self.assertTrue(result["ok"])
        with self.assertRaises(self.module.OntologyApiError) as ctx:
            self.client.escalate_po("PO-2026-003")  # 冻结单状态机拒绝
        self.assertEqual(ctx.exception.status, 422)
        self.assertIn("非法状态转换", ctx.exception.payload["error"])


class TestGenerateSdkCli(unittest.TestCase):
    def test_cli_one_command_regenerates(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "sdk"
            proc = subprocess.run(
                [sys.executable, "-m", "ontology_os", "generate-sdk",
                 "--db", ":memory:", "--out", str(out)],
                cwd=ROOT, capture_output=True, text=True, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            summary = json.loads(proc.stdout)
            self.assertIn("purchase_order", summary["object_types"])
            self.assertIn("expedite_po", summary["actions"])
            self.assertTrue((out / "openapi.json").exists())
            self.assertTrue((out / "ontology_client.py").exists())
            self.assertTrue((out / "ontology_client.ts").exists())


if __name__ == "__main__":
    unittest.main()
