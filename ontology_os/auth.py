"""统一身份与权限（P0-1）：REST 与 MCP 网关共用同一 token 口径。

不透明 token + 服务端存哈希（与 docs/mcp-gateway.md 评审定版一致，不等 OIDC）。
权限分六类，角色是权限的预设组合：

  read     读本体/对象/规则/工作台/版本
  action   执行动作（actor 取身份主体，不信任请求体自报）
  config   草稿编辑（对象/链接/规则/动作定义）
  publish  发布/回滚定义版本
  reset    全重置（最危险，单独分权）
  audit    读审计日志

  viewer   read
  operator read + action
  editor   read + action + config
  approver read + action（MCP 提议审批另行校验角色）
  admin    全部

配置方式（环境变量）：
  ONTOLOGY_OS_TOKENS='{"<token>": {"subject": "user:zhangsan", "role": "operator"}}'
  ONTOLOGY_OS_TOKEN=<token>   # 单 token 快捷方式，身份 admin

无令牌配置时：回环绑定用明示演示身份（demo-admin，本地一条命令仍可跑）；
非回环绑定拒绝启动——不把无鉴权服务暴露到不可信网络。
"""

import hashlib
import ipaddress
import json
import os
import time
from dataclasses import dataclass, field

PERMISSIONS = ("read", "action", "config", "publish", "reset", "audit")
ROLE_PERMISSIONS = {
    "viewer": {"read"},
    "operator": {"read", "action"},
    "editor": {"read", "action", "config"},
    "approver": {"read", "action"},
    "admin": set(PERMISSIONS),
}
DEMO_SUBJECT = "demo-admin（回环演示身份）"


class AuthDenied(Exception):
    """未认证或无权限（HTTP 401/403，记 denied 审计）。"""

    def __init__(self, message, status=403, identity=None):
        super().__init__(message)
        self.status = status
        self.identity = identity  # 已认证但无权限时带身份，审计记真实 subject


@dataclass
class Identity:
    subject: str
    role: str = "viewer"
    client: str = "rest"
    expires_at: float = None
    # MCP scoped 声明（REST 不用，网关用）：与 mcp_gateway.Token 同口径
    tools: tuple = ()
    object_types: dict = field(default_factory=dict)
    actions: dict = field(default_factory=dict)
    rules: tuple = ()

    def expired(self, now=None):
        return self.expires_at is not None and (now or time.time()) >= self.expires_at

    def can(self, permission):
        return permission in ROLE_PERMISSIONS.get(self.role, set())


def _hash(token_value):
    return hashlib.sha256((token_value or "").encode()).hexdigest()


class TokenRegistry:
    """token 注册表：只存哈希，可吊销（删条目即失效）。"""

    def __init__(self, tokens=None):
        self._by_hash = {}
        for value, spec in (tokens or {}).items():
            if isinstance(spec, Identity):
                identity = spec
            else:
                identity = Identity(
                    subject=spec.get("subject") or "user:unknown",
                    role=spec.get("role") or "viewer",
                    client=spec.get("client") or "rest",
                    expires_at=spec.get("expires_at"),
                    tools=tuple(spec.get("tools") or ()),
                    object_types=spec.get("object_types") or {},
                    actions=spec.get("actions") or {},
                    rules=tuple(spec.get("rules") or ()),
                )
            if identity.role not in ROLE_PERMISSIONS:
                raise ValueError(f"未知角色：{identity.role}")
            self._by_hash[_hash(value)] = identity

    def __bool__(self):
        return bool(self._by_hash)

    def authenticate(self, token_value):
        identity = self._by_hash.get(_hash(token_value))
        if identity is None:
            raise AuthDenied("未授权：token 无效或缺失", status=401)
        if identity.expired():
            raise AuthDenied("未授权：token 已过期", status=401)
        return identity

    def require(self, token_value, permission):
        identity = self.authenticate(token_value)
        if not identity.can(permission):
            raise AuthDenied(
                f"无权执行 {permission}（角色 {identity.role}）", status=403,
                identity=identity)
        return identity


def registry_from_env(env=None):
    env = os.environ if env is None else env
    raw = env.get("ONTOLOGY_OS_TOKENS")
    if raw:
        try:
            parsed = json.loads(raw)
        except ValueError as exc:
            raise ValueError(f"ONTOLOGY_OS_TOKENS 不是合法 JSON：{exc}") from exc
        if not isinstance(parsed, dict):
            raise ValueError("ONTOLOGY_OS_TOKENS 必须是 {token: {subject, role}} 对象")
        return TokenRegistry(parsed)
    single = env.get("ONTOLOGY_OS_TOKEN")
    if single:
        return TokenRegistry({single: {"subject": "user:admin", "role": "admin"}})
    return TokenRegistry()


def is_loopback(host):
    if host in ("localhost", ""):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def resolve_startup_auth(host, registry):
    """返回 (registry, demo_mode)。非回环无令牌拒绝启动。"""
    if registry:
        return registry, False
    if not is_loopback(host):
        raise SystemExit(
            f"拒绝启动：绑定非回环地址 {host} 但未配置令牌。"
            "请设置 ONTOLOGY_OS_TOKENS 或 ONTOLOGY_OS_TOKEN，"
            "不要把无鉴权服务暴露到不可信网络。")
    return registry, True


def demo_identity():
    return Identity(subject=DEMO_SUBJECT, role="admin", client="demo")
