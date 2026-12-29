"""Windows EXE 入口（PyInstaller 单文件）。

双击即启动 serve（8765）：
- 未设 ONTOLOGY_OS_TOKEN：只绑 127.0.0.1 本机演示；
- 设了 ONTOLOGY_OS_TOKEN：绑 0.0.0.0，内网可访问，访问带 ?token=。
数据库落在 EXE 同目录 data/ontology.db。
也可传参：ontology-os.exe --port 9000 --host 127.0.0.1
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ontology_os.server import serve  # noqa: E402


def main():
    import argparse
    p = argparse.ArgumentParser(prog="ontology-os")
    p.add_argument("--host", default=None)
    p.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8765")))
    p.add_argument("--db", default=None)
    args = p.parse_args()
    token = os.environ.get("ONTOLOGY_OS_TOKEN") or os.environ.get("ONTOLOGY_OS_TOKENS")
    host = args.host or os.environ.get("HOST") or ("0.0.0.0" if token else "127.0.0.1")
    exe_dir = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
    db = args.db or os.environ.get("ONTOLOGY_OS_DB") or os.path.join(exe_dir, "data", "ontology.db")
    print(f"ontology-os 启动: http://{host}:{args.port}/  数据库: {db}")
    if token:
        print(f"内网访问: http://<本机IP>:{args.port}/?token=<ONTOLOGY_OS_TOKEN>")
    else:
        print("未设 ONTOLOGY_OS_TOKEN，仅本机演示模式；内网部署请先 set ONTOLOGY_OS_TOKEN=长密码")
    serve(host, args.port, db_path=db)


if __name__ == "__main__":
    main()
