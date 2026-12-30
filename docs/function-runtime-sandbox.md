# 函数运行时沙箱方案（ROADMAP 阶段 3，先方案后代码）

状态：**P1 已实现**（使用说明见 function-runtime.md），P2/P3 部署强
隔离未做。方案基线公开 main `46d1559`，P1 实现基线 `738b33d`。ROADMAP 阶段 3
第 4 项口径：「Python 子进程沙箱（资源限额），函数只产 edit 集/提议，
经动作引擎落库。」本文把这句话展开成可评审、可分期落地的设计，
并明确哪些防得住、哪些防不住，不夸大。

## 0. 现状（基线实测）

- 派生属性已声明化（`ontology_os/derived.py`）：定义里声明
  `function_ref + parameters + inputs`，`function_ref` 只能引用
  `ontology_os/functions.py` 注册的两个内置纯函数（延期风险分、
  齐套率），不接受任意代码。发布校验查参数范围，运行时按已发布
  声明在进程内求值。
- 动作引擎（`Store.apply_action`）是唯一写入口：只读拦截 →
  参数校验 → `submission_criteria` 规则真查 → 累计上限 →
  声明式 `edit_ops` 在副本上试算 → 状态机校验 → 对象/edits/审计
  同事务落库，拒绝也写审计。
- 规则表达式走受限求值器（AST 白名单，禁函数调用/下标/下划线
  属性），与派生函数同一信任边界：**当前系统不执行任何用户代码**。
- 部署形态：Python ≥3.10 标准库、零必填依赖；Docker 镜像
  `python:3.12-slim`，当前以 root 运行（Dockerfile 未设 `USER`），
  服务端是多线程 `ThreadingHTTPServer`。这两点对沙箱设计有直接
  影响，见 §4、§5。

## 1. 目标与非目标

目标：让配置者在定义里声明一段 Python 函数，运行时在子进程沙箱里
执行；函数**只能读声明过的输入、只能产出 edit 集/提议**，落库仍
走动作引擎全套守卫（规则、状态机、审计、幂等），函数本身拿不到
数据库句柄、文件、网络与子进程。

非目标（第一版明确不做）：

- 不做通用代码执行平台：不跑任意脚本、不给 shell、不装第三方包
  （只允许标准库白名单模块，见 §4.3）。
- 不承诺对抗「决心逃逸的攻击者」的强隔离：Python 进程内限制不是
  安全边界（§5 说清），强隔离靠部署层（非 root、只读文件系统、
  seccomp/bubblewrap/独立容器）分期补。
- 不替代规则表达式与内置派生函数（分层关系见 §6）。

威胁模型（按谁能写函数分层）：

| 角色 | 能力 | 主要风险 |
|---|---|---|
| editor（config） | 写草稿定义（含函数源码） | 写出死循环/爆内存/误改数据的函数；令牌被盗后植入恶意函数 |
| publish 角色 | 发布定义使函数生效 | 评审疏漏让恶意/有缺陷函数上线 |
| operator/viewer | 触发动作/查询 | 高频触发造成资源耗尽；通过返回值套取输入数据 |

所以防线分三层：**发布门禁**（谁能让函数生效、源码进版本可审计
回滚）、**运行时隔离**（子进程 + 限额 + 能力剥夺）、**落库守卫**
（edit 集逐条校验，函数说改什么不算数，动作引擎说了算）。

## 2. 总体架构

```
定义（草稿→发布校验→已发布版本，源码随版本存、带 hash）
        │
调用方（动作执行 / 计算求值 / dry-run 提议）
        │
父进程 Store ──① 按声明组装输入快照（target + inputs 关联对象 + params）
        │      ② 并发信号量 + 限额参数
        ▼
子进程（每次调用新起，不复用）
  bootstrap（可信代码）：自设 rlimit → 装 audit hook/导入白名单
        → exec 函数源码 → 调 main(ctx) → stdout 写 JSON 结果
        │  stdin: 输入 JSON（限大小）   stdout: 结果 JSON（限大小）
        ▼
父进程 ──③ 校验结果形状（edit 白名单/类型/枚举/大小）
        ④ 走动作引擎守卫链（规则/累计上限/状态机）→ 同事务落库+审计
           或 dry-run 只回提议不落库
```

关键决策：

- **每次调用新起子进程，不做进程池复用**。复用会让上一次调用的
  全局状态、已导入模块、被篡改的内置函数污染下一次；新起的代价
  是每次约 30–80ms 的解释器启动（本机量级，落地时实测），对
  动作时调用可接受，对列表页逐行求值不可接受——这正是与内置
  派生函数分层的理由（§6）。并发上限用信号量控制（§3）。
- **父子只用 stdin/stdout JSON 通信**，不共享内存、不传文件描述符、
  不传数据库路径与令牌。子进程环境变量白名单重建（§4.1）。
- **函数源码内嵌在定义版本里**（随草稿/发布/回滚走），不引用
  仓库文件路径：版本即审计、回滚即下线；源码大小上限 64KB，
  发布时算 SHA-256 存入定义，审计记录带 hash（§7）。

## 3. 资源限额：怎么定、怎么强制

默认值（声明里可在上限内调小、不可调大；调大需改服务端配置）：

| 资源 | 默认 | 硬上限 | 强制手段 |
|---|---|---|---|
| 墙钟超时 | 2s | 10s | 父进程计时，超时先 SIGTERM、200ms 后 SIGKILL 整个进程组 |
| CPU 时间 | 2s | 10s | 子进程 bootstrap 自设 `RLIMIT_CPU`（超限收 SIGXCPU/SIGKILL） |
| 内存 | 256MB | 512MB | `RLIMIT_AS`（地址空间）；纯标准库函数基线约 20–40MB，256MB 留足余量又不至于拖垮宿主 |
| 输入 JSON | 1MB | 1MB | 父进程组装时截断报错（不静默截断数据，超限拒绝调用） |
| 输出 JSON | 1MB | 1MB | 父进程限量读 stdout，超限杀进程并报错（防管道灌爆父进程内存） |
| stderr | 64KB | 64KB | 限量读，只进错误信息不进审计全文 |
| 打开文件数 | 64 | 64 | `RLIMIT_NOFILE` |
| 文件写入 | 0（禁） | 0 | audit hook 拦 `open` 写模式 + `RLIMIT_FSIZE=0` 兜底 |
| 进程数 | 禁 fork | — | audit hook 拦 subprocess/os.fork 等（§4.3）；`RLIMIT_NPROC` 只作辅助（见下方注意） |
| core dump | 0 | 0 | `RLIMIT_CORE=0`，防内存内容落盘 |
| 并发调用 | 4 | 16 | 父进程信号量，排队超时 5s 拒绝（防触发型 DoS） |
| 调用频率 | 按 actor 限流 | — | 复用现有鉴权身份计数，超限 429 式拒绝并写审计 |

注意与取舍：

- **`preexec_fn` 不能用**：服务端是多线程的，`subprocess` 的
  `preexec_fn` 在多线程父进程里有死锁风险（官方文档明确警告）。
  限额改由子进程 bootstrap 在加载用户代码**之前**自设 rlimit——
  bootstrap 是可信代码，用户代码拿到控制权时限额已生效，效果
  等价且无线程风险。进程组用 `start_new_session=True`（或
  Python 3.11+ 的 `process_group`），父进程按组杀，防子进程
  逃逸后残留。
- **`RLIMIT_NPROC` 是按真实用户 ID 计数的**，不是按进程树：
  子进程与服务端同用户时，这个值要么误伤服务端、要么形同虚设。
  所以禁 fork 的主力是 audit hook + 导入白名单，NPROC 只在
  子进程降权到独立用户时才有意义（§5 分期）。
- `RLIMIT_AS` 在个别平台（macOS）行为不一致；本项目部署口径是
  Linux/Docker，方案按 Linux 写，非 Linux 平台降级为只有墙钟
  超时 + 输出限量，并在健康检查里明示沙箱强度等级，不假装等强。
- 超时/超限/崩溃一律转成结构化拒绝（带原因、写审计），不重试：
  函数可能已产生部分输出，重试语义不清；幂等仍由动作层
  idempotency_key 保证。

## 4. 隔离手段（分层，逐层说清强度）

### 4.1 进程与环境（父进程侧，强）

- `sys.executable -I -S` 启动子进程：`-I` 隔离模式忽略环境变量
  与用户 site-packages，`-S` 不加载 site。解释器只认 bootstrap
  显式给的路径。
- 环境变量白名单重建：只给 `PATH`（最小值）、`LANG=C.UTF-8`、
  `TZ=UTC`、`PYTHONHASHSEED=0`（结果可复现）。**不传**
  `ONTOLOGY_OS_TOKEN(S)`、数据库路径、代理变量等任何服务端秘密。
- 工作目录切到新建的空临时目录（调用后删除），`close_fds=True`，
  stdin/stdout/stderr 三管道之外不继承任何文件描述符。
- 这一层防得住：函数直接读服务端文件/数据库/令牌（它根本拿不到
  路径与句柄）、污染父进程内存、拖死父进程（限额+杀组）。

### 4.2 资源限额（内核强制，强）

§3 的 rlimit + 墙钟杀组由内核执行，用户代码无法在进程内解除
（rlimit 硬上限只能降不能升，bootstrap 设的是硬上限）。
防得住：死循环、内存膨胀、输出灌爆、CPU 独占。

### 4.3 能力剥夺（进程内，防君子与误伤，不防决心逃逸）

bootstrap 在 exec 用户源码前完成：

- **导入白名单**：自定义 meta_path finder，只允许
  `math, statistics, decimal, fractions, datetime, calendar,
  collections, itertools, functools, re, json` 等纯计算模块；
  `os, sys, subprocess, socket, pathlib, io, ctypes, importlib,
  threading, multiprocessing` 等一律拒绝导入。
- **audit hook（PEP 578）**：`sys.addaudithook` 拦截
  `open`、`socket.connect`、`subprocess.Popen`、`os.system`、
  `os.exec`、`os.spawn`、`os.fork`、`ctypes.dlopen`、`import`
  （非白名单）等事件，命中抛 `PermissionError`。audit hook
  一旦安装不可移除，这是它比「删 builtins」可靠的地方。
- **builtins 收窄**：exec 的 globals 只给安全子集
  （`len/range/min/max/sum/sorted/abs/round/...`），不给
  `open/eval/exec/compile/__import__/input/globals/locals/vars`。
- **发布时 AST 扫描**（静态层）：禁非白名单 import、禁 dunder
  属性访问（`__class__`、`__subclasses__` 等）、禁 `while True`
  无界循环的明显形态、查源码大小与入口函数存在。定位是
  **发布门禁的 lint**，不是安全证明。

这一层防得住：误写的文件/网络/子进程调用、顺手 `import os`
探环境、绝大多数「不小心越界」。**防不住**：熟悉 CPython 内部
结构的人用对象图逃逸（如经字面量类的 `__subclasses__` 链、
`gc` 对象遍历）——AST 扫描能挡已知形态，但 Python 进程内沙箱
历史上被反复绕过，业界共识是它不构成安全边界。所以 §5 的
部署层隔离是必选项而非装饰，只是分期。

### 4.4 数据面最小化（父进程侧，强）

- 函数只能看到声明 `inputs` 解析出的对象快照（与派生属性同一
  声明形态：alias/object_type/cardinality/match），看不到全库、
  看不到未声明类型。列级权限（阶段 3 权限项）落地后，输入组装
  按调用者列权限过滤，与 MCP `call_function` 现口径一致。
- 返回值逐条校验（§5 接口）：edit 只能改声明白名单内的
  对象类型/属性，值按属性类型与枚举字典校验，条数与总大小
  有上限。函数返回什么不算数，校验通过的才进守卫链。

## 5. 接口形态：只产 edit 集/提议

### 5.1 定义声明（进本体定义，随版本发布）

```jsonc
"functions": [
  {
    "id": "suggest_reschedule",
    "display_name": "改期建议",
    "runtime": "python-subprocess",
    "entrypoint": "main",
    "source": "def main(ctx):\n    ...",
    "source_sha256": "<发布时计算>",
    "inputs": [
      {"alias": "supplier", "object_type": "supplier",
       "cardinality": "one", "match": {"supplier_code": "supplier_code"}}
    ],
    "edit_targets": [
      {"object_type": "purchase_order",
       "properties": ["promise_date", "status", "delay_days"]}
    ],
    "limits": {"timeout_seconds": 2, "memory_mb": 256}
  }
]
```

发布校验新增：源码大小/AST 扫描、entrypoint 存在、inputs 引用
类型与字段存在（复用派生属性的校验逻辑）、edit_targets 属性
存在且非只读类型、limits 不超硬上限。草稿改源码不影响运行时，
发布后生效、回滚即下线，与规则/动作同口径。

### 5.2 函数签名与返回

```python
def main(ctx):
    # ctx = {
    #   "target": {...},            # 目标对象快照
    #   "inputs": {"supplier": {...} | None, "inventory": [...]},
    #   "params": {...},            # 动作参数（已校验）
    #   "as_of": "2026-12-29T...",  # 父进程注入的时间，函数不读时钟
    #   "definition_version": 3,
    # }
    return {
        "edits": [
            {"object_type": "purchase_order", "object_id": "PO-2026-001",
             "property": "promise_date", "value": "2027-01-05"},
        ],
        "message": "按供应商产能建议改期",   # 可选，进审计（限长、清洗）
        "breakdown": {...},                  # 可选，展示用（限大小）
    }
```

约定：

- **确定性**：不读时钟、不用随机（白名单不给 `random`/`time`；
  需要「现在」用 `ctx.as_of`）。同输入同输出，可重放、可测试。
- **edit 集是提议不是命令**：父进程逐条校验——对象存在、类型
  在 `edit_targets` 白名单、属性在白名单、值类型/枚举合法、
  条数 ≤100；任一非法整批拒绝（不部分落库，与动作事务口径
  一致），拒绝原因逐条回报。
- **落库走动作引擎**：函数挂在动作定义上（动作新增
  `function_ref`，与 `edit_ops` 二选一或函数产 edits 后再叠加
  声明式 edit_ops，二选一为第一版口径，简单可审计）。守卫链
  不变：只读拦截 → 参数校验 → submission_criteria → 累计上限
  → 函数产 edits（副本试算）→ 状态机 → 同事务落库+审计。
  函数改状态字段一样过状态机，冻结单该拒还是拒。
- **dry-run 提议模式**：同一调用加 `dry_run` 只回 edit 提议与
  逐条校验结果、不落库，供审批流（阶段 3–4）与批量预检复用；
  预检口径与执行一致（函数在预检时真跑一遍，成本计入限额）。
- **计算型函数**（只返回值不产 edits）共用同一运行时：
  `{"value": ..., "breakdown": {...}}`，供派生属性分层接入
  （§6）。第一版先做 edit 型，计算型随派生接入做。

### 5.3 审计

每次调用写审计（成功/拒绝/超时/超限都写）：函数 id、源码 hash、
定义版本、调用者、目标、输入 hash（不存原始输入，防敏感数据
进审计）、耗时、edit 条数与逐条 changes（落库时）、拒绝原因。
函数 `message` 限长并清洗后进审计，防日志注入。

## 6. 与现有内置派生函数的关系：分层并存，不替代

| 层 | 机制 | 信任 | 成本 | 适用 |
|---|---|---|---|---|
| L0 规则表达式 | 受限求值器 AST 白名单 | 高 | 微秒级 | submission_criteria、edit_ops value_expr |
| L1 内置派生函数 | `derived.py` 声明 + `functions.py` 注册纯函数，进程内 | 高（代码随仓库评审） | 微秒级 | 列表/工作台逐行求值的热路径（风险分、齐套率） |
| L2 沙箱用户函数 | 本方案子进程 | 中（config 可写、发布门禁） | 30–80ms + 执行 | 动作时复杂计算、配置者自定义逻辑、低频求值 |

- **不替代 L1**：热路径逐行起子进程不可接受，且内置函数经代码
  评审、参数有声明范围，信任等级更高。L1 继续是派生属性默认。
- **接口对齐、平滑迁移**：L2 计算型函数复用派生声明的
  `inputs/parameters` 形态；将来派生声明的 `function_ref` 可
  指向沙箱函数（声明加 `runtime` 字段区分），求值入口不变、
  缓存按（定义版本, 输入 hash）做。配置者先用 L2 验证逻辑，
  稳定后可「毕业」为 L1 内置函数进仓库评审。
- **不替代 L0**：能用表达式写的规则不写函数；函数是表达式
  表达不了的复杂逻辑（多步计算、聚合、建议生成）才用。

## 7. 固有限制（说清防不住的）

1. **Python 进程内隔离不是安全边界**。audit hook + 导入白名单 +
   builtins 收窄能挡误用与顺手探查，挡不住熟悉 CPython 逃逸
   技巧的决心攻击者。真正的边界要靠部署层，分期补齐：
   - P1：Docker 镜像改非 root 用户运行（当前 root 是现成风险，
     与沙箱无关也该改）；子进程降权到独立低权限用户
     （`RLIMIT_NPROC` 与文件权限随之生效）。
   - P2：只读根文件系统 + 独立 tmpfs；seccomp 系统调用过滤
     （经 bubblewrap/nsjail 或 ctypes prctl，需评估零依赖口径
     是否允许可选外部工具，缺失时健康检查明示降级）。
   - P3：网络命名空间隔离（`unshare -n` 需特权）或独立
     sidecar 容器跑函数，服务端经管道/本地 socket 通信。
   在 P1–P3 落地前，**函数作者的信任等级等同于能发布定义的
   角色**，发布评审就是安全评审，文档与界面都要明示这一点，
   不能宣传成「任意代码安全执行」。
2. **数据外带面**：函数能看到声明输入，返回值/message/breakdown
   就是外带通道。靠输入最小化、输出限大小、message 限长清洗、
   审计留痕控制；防不住作者把已见数据编码进合法返回值——这与
   任何「能看数据的人」同级，靠权限与审计治理，不靠沙箱。
3. **资源耗尽的残余面**：单调用限额挡得住单发，挡不住高频
   触发（靠并发信号量 + 按 actor 限流）、挡不住内核级漏洞、
   挡不住同宿主其他进程的资源竞争（cgroups 是部署层的事）。
4. **侧信道**：耗时、错误信息差异可被用来探测输入数据；
   第一版不做恒定时间之类处理，明示即可。
5. **平台差异**：rlimit/audit hook 在 Linux 最完整；macOS
   开发机、Windows 上强度降级，健康检查须报告实际强度，
   测试在 Linux 口径下写、非 Linux 跳过并标注。

## 8. 预计改动文件（实现期清单，本方案不写代码）

新增：

- `ontology_os/function_runtime.py`：父进程侧运行器（组装输入、
  起子进程、限量读、超时杀组、结果校验、并发信号量）。
- `ontology_os/function_worker.py`：子进程 bootstrap（自设
  rlimit、audit hook、导入白名单、exec 源码、调 entrypoint）。
  独立文件而非 `-c` 字符串，避免源码拼接注入面。
- `tests/test_function_runtime.py`：见 §9。
- `docs/function-runtime.md`：实现后使用文档（本方案落地后
  改名为设计记录或合并）。

改动：

- `ontology_os/store.py`：动作 `function_ref` 接入守卫链、
  dry-run 提议、审计字段（函数 id/hash/耗时）；输入组装复用
  派生属性的 inputs 解析。
- `ontology_os/validation.py`：发布校验加函数声明校验
  （源码大小/AST 扫描/inputs/edit_targets/limits）。
- `ontology_os/server.py`：函数试跑/提议接口（config 权限试跑、
  action 权限执行，与现有权限口径一致）；健康检查报沙箱强度。
- `ontology_os/auth.py`：如需独立 `function` 权限再加，第一版
  复用 config/action/publish，不新增角色。
- `frontend/`：配置面函数编辑器（源码框 + 试跑 + 提议预览），
  可后置一期，先 API/CLI。
- `Dockerfile`：非 root 用户（P1，与沙箱同批或先行）。
- `README.md` / `ROADMAP.md`：状态口径更新（实现后）。

不改：`derived.py`/`functions.py`（L1 不动）、规则求值器、
MCP 网关（`call_function` 将来可开放沙箱计算型函数，另议）。

## 9. 测试清单（实现期）

限额与隔离：

- 死循环函数墙钟超时被杀、返回结构化拒绝、父进程不受影响；
- 内存膨胀函数被 `RLIMIT_AS` 拦下；输出灌爆被限量读拦下；
- 函数尝试 `open` 读文件、写文件、socket 连接、subprocess、
  `import os/sys/ctypes`、dunder 逃逸形态，逐个断言被拒；
- 环境变量里无令牌/数据库路径（函数尝试读 environ 探针）；
- 并发超上限排队超时拒绝；同函数连续调用无状态残留。

接口与守卫：

- 合法 edit 集经动作引擎落库，审计含函数 id/hash/定义版本；
- edit 越白名单（类型/属性）、值类型错、枚举外、对象不存在，
  整批拒绝且不部分落库；
- 函数改状态字段过状态机（冻结单拒绝，口径与声明式动作一致）；
- submission_criteria 不通过时函数不被调用（守卫顺序）；
- dry-run 提议不落库、不写 applied 审计；
- 定义回滚后函数随版本下线；草稿改源码未发布不生效；
- 发布校验拦超大源码、非白名单 import、edit_targets 指向
  只读类型、limits 超硬上限。

一致性与回归：

- 同输入两次调用结果一致（确定性）；输入 hash 进审计可对账；
- 全量既有测试不回归；非 Linux 平台相关用例跳过并标注。

## 10. 分期与待拍板

分期：P0 本方案评审 → P1 运行时 + edit 型函数 + dry-run 提议
（含 Dockerfile 非 root）→ P2 计算型接入派生声明 + 配置面编辑器
→ P3 部署层强隔离（seccomp/bubblewrap/sidecar，按部署形态选）。

待拍板（评审时定，不阻塞 P1 设计）：

1. 限额默认值（2s/256MB/并发 4）是否符合预期负载；
2. 动作 `function_ref` 与 `edit_ops` 第一版二选一，还是允许叠加；
3. 函数发布是否需要比普通定义更严的评审（如 publish 角色
   之外再加一人确认），还是沿用现有发布门禁；
4. edit 集是否允许跨对象类型多对象（第一版建议只允许目标
   对象 + 声明的联动类型，条数上限 100）。
