"""一条命令启动：python3 -m ontology_os serve [--port 8765] [--db PATH]

DB 路径优先级：--db > 环境变量 ONTOLOGY_OS_DB > ./data/ontology.db
（文件库持久化，目录自动创建；--db :memory: 可切回内存演示模式）。

起草三联体草稿：python3 -m ontology_os draft-rule --prose ... --target ...
（手动通道先行，见 docs/ai-drafting.md）。
"""

import argparse
import os
import sys

from . import drafting
from .server import serve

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
    args = parser.parse_args()
    if args.command == "serve":
        db_path = args.db or os.environ.get("ONTOLOGY_OS_DB") or DEFAULT_DB
        serve(args.host, args.port, db_path=db_path)
    elif args.command == "draft-rule":
        sys.exit(drafting.run_cli(args))


if __name__ == "__main__":
    main()
