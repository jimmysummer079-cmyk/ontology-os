"""函数运行时（父进程侧）：沙箱子进程的启动、限额与结果校验。

设计见 docs/function-runtime-sandbox.md。口径要点：
- 每次调用新起子进程（function_worker.py），不复用；
- 父子只走 stdin/stdout JSON，环境变量白名单重建，不传令牌/DB 路径；
- 墙钟超时杀整个进程组，stdout/stderr 限量读防灌爆；
- 声明 limits 只能调小（cap 默认即默认值），调大走服务端环境变量；
- 并发信号量 + 按 actor 频率上限，防触发型资源耗尽。
"""

import ast
import hashlib
import json
import os
import re
import selectors
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from .function_worker import ALLOWED_IMPORTS

WORKER_PATH = Path(__file__).resolve().parent / "function_worker.py"

MAX_SOURCE_BYTES = 64 * 1024
MAX_INPUT_BYTES = 1024 * 1024
MAX_OUTPUT_BYTES = 1024 * 1024
MAX_STDERR_BYTES = 64 * 1024
MAX_EDITS = 100

DEFAULT_LIMITS = {"timeout_seconds": 2, "memory_mb": 256}
HARD_LIMITS = {"timeout_seconds": 10, "memory_mb": 512}
_DEFAULT_CONCURRENCY = 4
_MAX_CONCURRENCY = 16
_QUEUE_TIMEOUT_SECONDS = 5
_RATE_LIMIT_PER_MINUTE = 120

_semaphore = None
_semaphore_lock = threading.Lock()
_rate_lock = threading.Lock()
_rate_hits = {}


class FunctionError(Exception):
    """函数调用失败（超时/超限/被沙箱拒绝/结果不合法），带 kind 分类。"""

    def __init__(self, message, kind="error"):
        super().__init__(message)
        self.kind = kind


def source_hash(source):
    return hashlib.sha256(str(source or "").encode("utf-8")).hexdigest()


def validate_source(source, entrypoint="main"):
    """发布/运行前源码扫描，返回错误清单（空 = 合法）。

    定位是发布门禁 lint，不是安全证明（见方案 §4.3/§7）。
    """
    errors = []
    if not isinstance(source, str) or not source.strip():
        return ["函数 source 不能为空"]
    if len(source.encode("utf-8")) > MAX_SOURCE_BYTES:
        errors.append(f"函数 source 超过大小上限 {MAX_SOURCE_BYTES} 字节")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", entrypoint or ""):
        errors.append(f"entrypoint 不是合法标识符：{entrypoint!r}")
        return errors
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return errors + [f"函数 source 语法错误：{exc}"]
    entrypoints = {node.name for node in tree.body
                   if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    if entrypoint not in entrypoints:
        errors.append(f"函数 source 缺入口函数 {entrypoint}")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] not in ALLOWED_IMPORTS:
                    errors.append(f"禁止导入模块：{alias.name}"
                                  "（只允许纯计算白名单）")
        elif isinstance(node, ast.ImportFrom):
            if node.level or (node.module or "").split(".")[0] \
                    not in ALLOWED_IMPORTS:
                errors.append(f"禁止导入模块：{node.module}")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__") and node.attr.endswith("__"):
                errors.append(f"禁止 dunder 属性访问：{node.attr}")
        elif isinstance(node, ast.Name):
            if node.id.startswith("__") and node.id.endswith("__"):
                errors.append(f"禁止 dunder 名称：{node.id}")
        elif isinstance(node, ast.While):
            if isinstance(node.test, ast.Constant) and node.test.value:
                errors.append("禁止 while True 无界循环")
    return errors


def _server_cap(name, default):
    raw = os.environ.get(f"ONTOLOGY_OS_FUNCTION_{name}")
    if raw is None:
        return default
    try:
        return max(1, int(raw))
    except ValueError:
        return default


def normalize_limits(declared=None):
    """声明 limits 只能调小：cap 默认就是默认值（2s/256MB），只有
    服务端环境变量 ONTOLOGY_OS_FUNCTION_*_MAX 能把 cap 抬高（天花板
    10s/512MB）或收紧，config 角色自己调不到天花板。"""
    declared = declared or {}
    if not isinstance(declared, dict):
        raise FunctionError("limits 必须是对象", kind="validation")
    limits = {}
    for key, default in DEFAULT_LIMITS.items():
        hard = min(HARD_LIMITS[key],
                   _server_cap(key.upper() + "_MAX", default))
        value = declared.get(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or value <= 0:
            raise FunctionError(f"limits.{key} 必须是正数：{value!r}",
                                kind="validation")
        limits[key] = min(value, hard)
    unknown = set(declared) - set(DEFAULT_LIMITS)
    if unknown:
        raise FunctionError(f"limits 含未知键：{', '.join(sorted(unknown))}",
                            kind="validation")
    return limits


def _get_semaphore():
    global _semaphore
    with _semaphore_lock:
        if _semaphore is None:
            concurrency = min(
                _MAX_CONCURRENCY,
                _server_cap("CONCURRENCY", _DEFAULT_CONCURRENCY))
            _semaphore = threading.BoundedSemaphore(concurrency)
        return _semaphore


def _check_rate(actor):
    now = time.monotonic()
    limit = _server_cap("RATE_PER_MINUTE", _RATE_LIMIT_PER_MINUTE)
    with _rate_lock:
        hits = [t for t in _rate_hits.get(actor, []) if now - t < 60]
        if len(hits) >= limit:
            raise FunctionError(
                f"函数调用过于频繁（{actor} 每分钟上限 {limit}），稍后再试",
                kind="rate_limited")
        hits.append(now)
        _rate_hits[actor] = hits


def sandbox_strength():
    """健康检查口径：报告实际隔离强度，不假装等强。"""
    try:
        import resource  # noqa: F401
        rlimit = True
    except ImportError:
        rlimit = False
    return {
        "runtime": "python-subprocess",
        "platform": sys.platform,
        "rlimit": rlimit,
        "audit_hook": True,
        "strength": "subprocess+rlimit+audit-hook" if rlimit
                    else "subprocess+audit-hook（无 rlimit，强度降级）",
    }


def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.terminate()
        except OSError:
            pass
    try:
        proc.wait(timeout=0.2)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass


def _run_subprocess(payload, timeout):
    """起子进程、限量读输出、墙钟超时杀组。返回 stdout bytes。"""
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "LANG": "C.UTF-8",
        "TZ": "UTC",
        "PYTHONHASHSEED": "0",
    }
    with tempfile.TemporaryDirectory(prefix="ontology-fn-") as cwd:
        proc = subprocess.Popen(
            [sys.executable, "-I", "-S", str(WORKER_PATH)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, cwd=cwd, env=env,
            start_new_session=True, close_fds=True)
        out_chunks, err_chunks = [], []
        out_size = err_size = 0
        deadline = time.monotonic() + timeout
        try:
            proc.stdin.write(payload)
            proc.stdin.close()
        except BrokenPipeError:
            pass
        selector = selectors.DefaultSelector()
        for stream, kind in ((proc.stdout, "out"), (proc.stderr, "err")):
            selector.register(stream, selectors.EVENT_READ, kind)
        try:
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    _kill_group(proc)
                    raise FunctionError(
                        f"函数执行超时（墙钟上限 {timeout}s），已终止",
                        kind="timeout")
                for key, _mask in selector.select(timeout=remaining):
                    chunk = os.read(key.fileobj.fileno(), 65536)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    if key.data == "out":
                        out_size += len(chunk)
                        if out_size > MAX_OUTPUT_BYTES:
                            _kill_group(proc)
                            raise FunctionError(
                                f"函数输出超过上限 {MAX_OUTPUT_BYTES} 字节，"
                                "已终止", kind="output_too_large")
                        out_chunks.append(chunk)
                    else:
                        err_size += len(chunk)
                        if err_size <= MAX_STDERR_BYTES:
                            err_chunks.append(chunk)
            proc.wait(timeout=max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            raise FunctionError(
                f"函数执行超时（墙钟上限 {timeout}s），已终止",
                kind="timeout") from None
        finally:
            selector.close()
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    stream.close()
                except OSError:
                    pass
    if proc.returncode not in (0, None) and not out_chunks:
        detail = b"".join(err_chunks).decode("utf-8", "replace")[:500]
        raise FunctionError(
            f"函数子进程异常退出（code {proc.returncode}）"
            + (f"：{detail}" if detail else ""), kind="crash")
    return b"".join(out_chunks)


def run_function(definition, ctx, actor="demo-user"):
    """在沙箱子进程里执行一个函数声明，返回 (result, meta)。

    result 是函数返回的 dict（edits/message/breakdown 或 value）；
    形状校验由调用方按 edit 白名单做。失败抛 FunctionError。
    """
    source = definition.get("source") or ""
    entrypoint = definition.get("entrypoint") or "main"
    errors = validate_source(source, entrypoint)
    if errors:
        raise FunctionError("函数定义不合法：" + "；".join(errors),
                            kind="validation")
    limits = normalize_limits(definition.get("limits"))
    payload = json.dumps(
        {"source": source, "entrypoint": entrypoint,
         "limits": limits, "ctx": ctx},
        ensure_ascii=False).encode("utf-8")
    if len(payload) > MAX_INPUT_BYTES:
        raise FunctionError(
            f"函数输入超过上限 {MAX_INPUT_BYTES} 字节，拒绝调用",
            kind="input_too_large")
    _check_rate(actor)
    semaphore = _get_semaphore()
    if not semaphore.acquire(timeout=_QUEUE_TIMEOUT_SECONDS):
        raise FunctionError("函数并发已满，排队超时，请稍后再试",
                            kind="concurrency")
    started = time.monotonic()
    try:
        raw = _run_subprocess(payload, limits["timeout_seconds"])
    finally:
        semaphore.release()
    duration_ms = round((time.monotonic() - started) * 1000, 1)
    try:
        envelope = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise FunctionError(f"函数输出不是合法 JSON：{exc}",
                            kind="bad_output") from exc
    if not isinstance(envelope, dict) or not envelope.get("ok"):
        detail = (envelope or {}).get("error") or "未知错误"
        raise FunctionError(f"函数执行失败：{detail}", kind="function_error")
    result = envelope.get("result")
    if not isinstance(result, dict):
        raise FunctionError("函数必须返回对象（dict）", kind="bad_output")
    meta = {
        "function_id": definition.get("id"),
        "source_sha256": source_hash(source),
        "duration_ms": duration_ms,
        "input_sha256": hashlib.sha256(payload).hexdigest(),
        "limits": limits,
    }
    return result, meta
