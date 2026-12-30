"""一条命令启动：python3 -m ontology_os serve [--port 8765] [--db PATH]

DB 路径优先级：--db > 环境变量 ONTOLOGY_OS_DB > ./data/ontology.db
（文件库持久化，目录自动创建；--db :memory: 可切回内存演示模式）。

起草三联体草稿：python3 -m ontology_os draft-rule --prose ... --target ...
（手动通道先行，见 docs/ai-drafting.md）。

对象集试跑：python3 -m ontology_os object-set --db :memory: \
  --definition '{"id":"delayed_po","object_type":"purchase_order",\
"filter":{"all":[{"property":"delay_days","op":"gt","value":0}]}}'
加 --save 保存定义复用；--id 求值已保存对象集（见 docs/object-sets.md）。

SDK 生成：python3 -m ontology_os generate-sdk [--db PATH] [--out DIR]
按已发布本体定义生成 OpenAPI + Python/TypeScript 客户端（见 docs/sdk.md）。
"""

import argparse
import json
import os
import sys

from . import drafting, sdk_gen
from .server import serve
from .store import NotFoundError, Store, ValidationError

DEFAULT_DB = "./data/ontology.db"


def main():
    parser = argparse.ArgumentParser(prog="ontology_os",
                                     description="开源企业本体系统 MVP")
    sub = parser.add_subparsers(dest="command", required=True)
    p_serve = sub.add_parser("serve", help="启动 Web 界面与 API")
    p_serve.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    p_serve.add_argument("--port", type=int,
                         default=int(os.environ.get("PORT", "8765")))
    p_serve.add_argument("--db", default=None,
                         help="SQLite 文件路径（默认 ./data/ontology.db，"
                              "或环境变量 ONTOLOGY_OS_DB；:memory: 为内存库）")
    p_draft = sub.add_parser("draft-rule", help="起草规则三联体草稿（手动通道）")
    drafting.add_cli(p_draft)
    p_set = sub.add_parser("object-set", help="对象集定义预览/保存/求值")
    p_set.add_argument("--db", default=None,
                       help="SQLite 文件路径（默认同 serve；:memory: 为内存库）")
    p_set.add_argument("--definition", default=None,
                       help="对象集定义 JSON（见 docs/object-sets.md）")
    p_set.add_argument("--id", default=None, help="求值已保存对象集的 id")
    p_set.add_argument("--save", action="store_true",
                       help="保存 --definition 给的定义后求值（默认只预览）")
    p_set.add_argument("--limit", type=int, default=None,
                       help="只返回前 N 条对象明细（count 仍是全量）")
    p_sdk = sub.add_parser(
        "generate-sdk", help="按已发布定义生成 OpenAPI + Python/TypeScript SDK")
    p_sdk.add_argument("--db", default=None,
                       help="SQLite 文件路径（默认同 serve；:memory: 为种子定义）")
    p_sdk.add_argument("--out", default="sdk",
                       help="生成物输出目录（默认 ./sdk）")
    args = parser.parse_args()
    if args.command == "serve":
        db_path = args.db or os.environ.get("ONTOLOGY_OS_DB") or DEFAULT_DB
        serve(args.host, args.port, db_path=db_path)
    elif args.command == "draft-rule":
        sys.exit(drafting.run_cli(args))
    elif args.command == "object-set":
        sys.exit(run_object_set(args))
    elif args.command == "generate-sdk":
        sys.exit(run_generate_sdk(args))


def run_object_set(args):
    """执行 object-set：输出求值结果 JSON；定义不合法/不存在退出 2。"""
    db_path = args.db or os.environ.get("ONTOLOGY_OS_DB") or DEFAULT_DB
    store = Store(db_path)
    try:
        if args.id:
            result = store.evaluate_object_set(args.id, limit=args.limit)
        elif args.definition:
            try:
                definition = json.loads(args.definition)
            except ValueError as exc:
                print(f"对象集定义不是合法 JSON：{exc}", file=sys.stderr)
                return 2
            if args.save:
                result = store.create_object_set(definition, actor="cli")[
                    "evaluation"]
            else:
                result = store.preview_object_set(definition,
                                                  limit=args.limit)
        else:
            print("object-set 须给 --definition 或 --id", file=sys.stderr)
            return 2
    except (ValidationError, NotFoundError) as exc:
        print(f"对象集求值失败：{exc}", file=sys.stderr)
        return 2
    finally:
        store.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def run_generate_sdk(args):
    """执行 generate-sdk：按已发布定义生成 SDK，输出摘要 JSON。"""
    db_path = args.db or os.environ.get("ONTOLOGY_OS_DB") or DEFAULT_DB
    store = Store(db_path)
    try:
        summary = sdk_gen.generate_sdk(
            store.ontology, args.out,
            published_version_id=store.published_version_id)
    finally:
        store.close()
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0



if __name__ == "__main__":
    main()
