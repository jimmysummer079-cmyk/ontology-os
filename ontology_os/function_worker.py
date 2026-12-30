"""函数沙箱子进程 bootstrap（可信代码，用户函数在此进程内运行）。

父进程以 `python -I -S function_worker.py` 启动本文件，stdin 传入
JSON {source, entrypoint, limits, ctx}，stdout 回 JSON 信封
{ok, result|error}。加载用户代码之前先自设 rlimit 硬上限、预导入
白名单模块、安装 audit hook 并收窄 builtins。

注意：进程内限制防误用与顺手探查，不构成对决心逃逸者的安全边界
（见 docs/function-runtime-sandbox.md §7）；强隔离靠部署层。
本文件不 import 本包任何模块，避免把服务端代码带进沙箱。
"""

import builtins
import json
import sys

ALLOWED_IMPORTS = frozenset({
    "math", "statistics", "decimal", "fractions", "datetime",
    "calendar", "collections", "itertools", "functools", "re", "json",
})

_BLOCKED_AUDIT_EVENTS = frozenset({
    "open", "socket.connect", "socket.bind", "subprocess.Popen",
    "os.system", "os.exec", "os.spawn", "os.fork", "os.posix_spawn",
    "ctypes.dlopen", "ctypes.dlsym", "urllib.Request",
})

_SAFE_BUILTINS = (
    "abs", "all", "any", "bool", "bytearray", "bytes", "dict",
    "divmod", "enumerate",
    "filter", "float", "frozenset", "int", "isinstance", "len",
    "list", "map", "max", "min", "pow", "range", "repr", "reversed",
    "round", "set", "slice", "sorted", "str", "sum", "tuple", "zip",
    "True", "False", "None",
    "ArithmeticError", "Exception", "IndexError", "KeyError",
    "TypeError", "ValueError", "ZeroDivisionError",
)


def _set_rlimits(limits):
    """自设资源硬上限（只能降不能升，用户代码无法解除）。"""
    try:
        import resource
    except ImportError:
        return False
    timeout = max(1, int(limits.get("timeout_seconds", 2)))
    memory_mb = int(limits.get("memory_mb", 256))
    caps = [
        ("RLIMIT_CPU", timeout),
        ("RLIMIT_AS", memory_mb * 1024 * 1024),
        ("RLIMIT_FSIZE", 0),
        ("RLIMIT_NOFILE", 64),
        ("RLIMIT_CORE", 0),
        ("RLIMIT_STACK", 64 * 1024 * 1024),
    ]
    for name, value in caps:
        limit = getattr(resource, name, None)
        if limit is None:
            continue
        try:
            _soft, hard = resource.getrlimit(limit)
            if hard != resource.RLIM_INFINITY:
                value = min(value, hard)
            resource.setrlimit(limit, (value, value))
        except (OSError, ValueError):
            pass
    return True


def _audit_hook(event, args):
    if event in _BLOCKED_AUDIT_EVENTS:
        raise PermissionError(f"沙箱禁止操作：{event}")
    if event == "import":
        module = str(args[0] or "").split(".")[0] if args else ""
        if module not in ALLOWED_IMPORTS:
            raise PermissionError(f"沙箱禁止导入模块：{module}")


def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    root = str(name).split(".")[0]
    if level or root not in ALLOWED_IMPORTS:
        raise PermissionError(f"沙箱禁止导入模块：{name}")
    return builtins.__import__(name, globals, locals, fromlist, level)


def main():
    payload = json.loads(sys.stdin.read())
    limits = payload.get("limits") or {}
    # 预导入白名单模块：之后 audit hook 拦 open，导入不再读文件
    for module in sorted(ALLOWED_IMPORTS):
        try:
            __import__(module)
        except ImportError:
            pass
    _set_rlimits(limits)
    sys.addaudithook(_audit_hook)
    safe_builtins = {name: getattr(builtins, name)
                     for name in _SAFE_BUILTINS
                     if hasattr(builtins, name)}
    safe_builtins["__import__"] = _safe_import
    namespace = {"__builtins__": safe_builtins,
                 "__name__": "ontology_function"}
    try:
        code = compile(payload["source"], "<ontology-function>", "exec")
        exec(code, namespace)
        entrypoint = namespace.get(payload.get("entrypoint") or "main")
        if not callable(entrypoint):
            raise ValueError(
                f"入口函数不存在或不可调用：{payload.get('entrypoint')}")
        result = entrypoint(payload.get("ctx") or {})
        envelope = {"ok": True, "result": result}
    except BaseException as exc:  # 用户代码异常转结构化错误回父进程
        envelope = {"ok": False,
                    "error": f"{type(exc).__name__}: {exc}"[:2000]}
    sys.stdout.write(json.dumps(envelope, ensure_ascii=False))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
