# REST 鉴权（P0-1）方案

> 背景：蟹道人走查 P0-1——REST 无鉴权、actor 请求体自报可伪造，
> 发布/回滚/重置/动作全开放，`--host 0.0.0.0` 无警告，health 回 db_path。
> 本文是最小版落地说明；不做完整多租户与 OIDC（阶段 4）。

## 统一 token 口径

与 MCP 网关（`docs/mcp-gateway.md`）同一套：不透明 token、服务端只存哈希、
角色预设权限。`ontology_os/auth.py` 是注册表与权限定义的唯一出处，
REST 与 MCP 共用角色语义（viewer/operator/editor/approver/admin）。

配置（环境变量）：

```bash
ONTOLOGY_OS_TOKENS='{"<token>": {"subject": "user:zhangsan", "role": "operator"}}'
# 或单 token 快捷方式（admin 身份）：
ONTOLOGY_OS_TOKEN=<token>
```

请求头：`Authorization: Bearer <token>`（兼容 `X-Ontology-Token`）。
前端从 `localStorage.ontology_os_token` 读取并带上。

## 权限与路由映射

| 权限 | 路由 | 角色 |
|---|---|---|
| （公开） | `/`、`/static/*`、`/api/health`（最小信息，不回 db_path） | — |
| read | GET ontology/objects/rules/workbench/versions、规则试跑/校验（只读已发布） | viewer 及以上 |
| action | POST `/api/actions/<id>` | operator 及以上 |
| config | 草稿读与增改删（未发布定义不给 viewer） | editor 及以上 |
| publish | POST definitions/publish、rollback | admin |
| reset | POST `/api/reset` | admin |
| audit | GET `/api/audit` | admin |

## actor 可信

动作 actor 只从 token 身份主体取，请求体 `actor` 一律忽略。
审计里记的 actor 因此不可伪造（演示模式除外，见下）。

## 拒绝留审计

未认证（401）与无权限（403）都写审计，`outcome=denied`，
与业务规则拒绝 `rejected` 分开；401 记 actor=anonymous，
403 已认证记真实 subject。演示身份在 Handler 层再校验来源回环。

## 演示模式与启动守卫

- 无令牌配置 + 回环绑定（默认 127.0.0.1）：演示身份 `demo-admin（回环演示身份）`，
  本地一条命令仍可跑，health 明示 `auth: demo-loopback`，启动日志明示。
- 无令牌配置 + 非回环绑定：**拒绝启动**并说明如何配置令牌。
- 有令牌配置：所有 API 按上表鉴权，演示身份不存在。

## 验收对应测试

`tests/test_rest_auth.py`：未授权动作/发布/重置被拒且留 denied 审计、
角色越权（viewer 做动作、operator 发布）被拒、伪造 actor 不生效、
health 不回 db_path、非回环无令牌启动失败、回环演示模式可跑。

## 前端构建产物说明

`frontend/src/api.js` 已带 token；`ontology_os/static` 构建产物同步带上
同一逻辑。本机无 npm（`make build-frontend` 报 `npm: not found`），
static bundle 为等价手工补丁；合并前请在有 Node/npm 的环境跑一次
`make build-frontend` 以源码重建产物并确认 diff 仅为 token 头逻辑。
