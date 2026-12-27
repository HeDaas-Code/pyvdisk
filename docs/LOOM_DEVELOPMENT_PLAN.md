# Loom Agent Core 后续开发清单

> Loom 是一个可被 Python 应用安装、导入和嵌入的 Agent 基座库，不是一个必须独立部署的完整 Agent 产品。用户应用负责交互体验和领域逻辑；Loom 提供同一 Agent 的身份、人格、记忆、任务、能力、策略与设备适配基础设施。
>
> Core Host、CLI、TCP/HTTP/WebSocket、桌面/手机/机器人 adapter 都是可选扩展。仅嵌入 Loom 的应用无需启动 daemon、监听端口或后台线程。

## 0. 基线

- 已提交基线：提交 `efb8d2b`，标签 `agent-core-p7`。
- 当前测试基线：`1032 passed, 9 skipped, 3 warnings, 35 subtests passed`。
- 当前现有包名仍是 `pyvdisk`，Agent Core 子模块在 `pyvdisk.core`、`pyvdisk.protocol`、`pyvdisk.runtime`、`pyvdisk.device`、`pyvdisk.memory`。
- Loom 作为产品/项目名提案；本清单不会假定 PyPI 名称、Python import 路径或商标已确认。命名与包迁移要单独审议，兼容旧 `pyvdisk.*` API。
- 现阶段 P5 验收通过的是测试夹具跨设备闭环，不等同于真实 socket 或两台设备网络验收。

## 1. 产品分层

```text
宿主 Python 应用（用户编写的 Agent 应用）
    └── Loom Agent Core Library（主产品，可嵌入）
          ├── Identity / Persona / Intent
          ├── Memory / Context
          ├── Task / Step / Run
          ├── Capability / Policy
          ├── Device Registry / Event Bus
          ├── DataDisk backend
          └── 可选 adapters
                ├── Core Host
                ├── TCP/HTTP/WebSocket
                ├── Desktop / Mobile / Robot
                └── 模型/语音/视觉/其他应用集成
```

原则：

1. 库 Facade 是稳定的应用调用入口；内部模块可以演进。
2. 单进程使用时，Core 由宿主应用显式创建、调用、关闭，不自动启网络或线程。
3. 独立 Core Host 只是把同一个 Facade 暴露给其他设备；不允许 Host 自己维护另一份任务/记忆逻辑。
4. 设备是同一个 Agent 的身体节点，不是平行人格；identity/persona/长期记忆的权威状态在 Core。
5. DataDisk 是首个一等持久化 backend，但 Facade 通过 backend/transport/executor 接口允许注入。
6. 网络 adapter、机器人驱动和具体模型 provider 不进入核心强制依赖。

## 2. 阶段依赖图

```text
P6 稳定 Python Facade + 嵌入式集成
  ↓
P7 后端协议/持久化语义收敛
  ↓
P8 可选 Core Host + 真实网络 adapter
  ↓
P9 真实 Python 应用 + 两台真实设备闭环
  ↓
Loom 命名/包发布与兼容迁移（可与 P8/P9 后段并行，但发布需 P6/P7 通过）
```

P7 可以先实现 backend adapter，但不得先于 P6 冻结公共对象所有权与生命周期。P8 不阻塞用户使用纯嵌入库；P9 才验证远端设备组合。

## 3. P6：稳定 Python API 与嵌入式集成

### 3.1 目标 Facade

当前稳定入口：

```python
from pyvdisk.agent import AgentCore, AgentCoreConfig

with AgentCore.open(
    path="agent.vdisk",
    config=AgentCoreConfig(agent_id="agent.echo", display_name="Echo"),
) as core:
    device = core.devices.register(...)
    task = core.tasks.create(...)
    context = core.context.compile(device_id=device.device_id, task_id=task.task_id)
```

上面的接口已经由 P6 的公共 API 契约、实现和测试冻结。`disk=` 和 `backend=` 注入形式由 P7 补充，网络 adapter 仍属于后续 P8。

### 3.2 最小公共对象

```text
AgentCoreConfig
AgentCore
CoreComponents（可选：注入 backend / policy / transport / executor）
CoreStateView
DeviceService
TaskService
MemoryService
EventService
ContextService
```

至少定义：

- `AgentCore.open(data_disk, config, *, components=None)` 的创建/重开规则。
- `AgentCore.close()` 和 context manager 行为；只有 Core 创建/拥有的资源由 Core 关闭，调用者注入的 backend 默认不被擅自关闭。
- 服务 facade 的方法名、输入输出类型、异常类型和是否同步。
- 单进程模式不启动 listener 或后台线程。
- 依赖注入与测试 seam；应用可以替换 backend、policy、executor 或 transport。
- 稳定导入路径 `pyvdisk.agent`；是否在 `pyvdisk` 顶层 re-export 单独决策。

### 3.3 文件/任务

```text
pyvdisk/agent.py
pyvdisk/agent_components.py
examples/embed_agent_core.py
tests/test_agent_public_api.py
tests/test_agent_embedding.py
```

### 3.4 P6 验收

```bash
.venv/bin/python -m pip install -e .
.venv/bin/python -c "from pyvdisk.agent import AgentCore, AgentCoreConfig; print(AgentCore.__name__)"
.venv/bin/python -m pytest -q tests/test_agent_public_api.py tests/test_agent_embedding.py
.venv/bin/python tools/phase_gate.py --phase P6 --twice
```

通过标准：

- 全新 Python 进程可安装并 import 公共入口。
- 一个真实 Python 应用不启动 Host/listener 就能创建 Core、注册本地能力、建立任务、调用能力、读写记忆并正常关闭。
- 关闭后宿主应用继续运行；Core 不偷偷关闭调用者的 loop、线程、DataDisk 或 injected backend。
- 真实 DataDisk close/reopen 恢复 identity/continuity/persona/task/event/memory。
- API 类型、异常和资源所有权写入 `docs/AGENT_CORE_API.md` 并与代码一致。
- 旧 `pyvdisk` 公共 API 不回归。

## 4. P7：后端协议与持久化收敛

### 4.1 目标

让 Core facade 的内存、设备、事件、任务和记忆状态明确持久化到可替换 backend。DataDisk 是默认一等实现；其他应用可注入兼容的 key/value/event backend。不要把 VectorDisk 强制成唯一记忆存储：结构化 MemoryRecord 和来源 Event 先为真相，向量索引是可重建的语义检索加速层。

### 4.2 关键工作

```text
CoreBackend protocol：get/set/transaction 或明确的原子性语义
EventBackend protocol：append/read/ack/replay
MemoryBackend：records/version/source event；VectorIndex 可选
DataDisk adapters：CheckpointStore/LogDisk → Core backend protocols
schema/version migration：只读探测、备份、显式迁移、旧版兼容策略
```

需要明确各存储操作的原子边界。跨 FS、Vector、Log 或外部 backend 的事务不能无证据地宣称统一 exactly-once；只承诺已测试并可恢复的范围。

### 4.3 P7 验收

```bash
.venv/bin/python -m pytest -q tests/test_agent_backends.py tests/test_agent_recovery.py tests/test_agent_migration.py
.venv/bin/python tools/phase_gate.py --phase P7 --twice
```

覆盖真实 `.vdisk` 重开、WAL 恢复、event sequence 续接、记忆来源追溯、backend 替换、schema 不支持时明确拒绝、备份后迁移、代码回滚后旧镜像可读。

## 5. P8：可选 Core Host 与真实网络 adapter

P8 是可选安装 extra/模块，不是 `AgentCore.open()` 的依赖。优先标准库 TCP stream + 现有 `FramedJSONCodec`；只有真实需求成立再提供 HTTP 管理面。

建议模块：

```text
pyvdisk/adapters/host.py
pyvdisk/adapters/tcp/server.py
pyvdisk/adapters/tcp/client.py
pyvdisk/adapters/tcp/session.py
pyvdisk/adapters/auth.py
pyvdisk/core/router.py
```

连接流程：

```text
connect → hello(agent_id/device_id/protocol_version)
→ authenticate → register/capability sync → heartbeat
→ action request → feedback/result → event ingest/ack
→ disconnect/reconnect/replay
```

P8 强制门禁：

- 默认只监听 `127.0.0.1`；非 loopback 必须明确配置 TLS/CA 与设备凭据。
- 最大 frame 默认 1 MiB；握手 5 秒；idle 60 秒；每设备默认最多 2 个活动 session。
- 不把 token 放在 argv、日志或错误详情；凭据可轮换、撤销、过期。
- 每次 action 检查 agent/device/task 绑定、capability、PolicyEngine、deadline、idempotency key。
- ack 只在 event 持久化后返回；队列溢出报告 dropped/gap，不假装投递成功。
- 两个独立 OS 进程 localhost 测试，禁止只以 LoopbackTransport 作为网络证据。
- 覆盖断线、部分帧、粘包、坏 JSON、超大帧、重复 request、重连补传、Core 重启、凭据撤销、慢 client 与并发 close。

## 6. P9：嵌入式应用中的真实双设备闭环

首个验收场景：

```text
宿主 Python 应用 import Loom/PyVDisk AgentCore
设备 A（桌面）提供 file.read
设备 B（手机/另一台设备）发起目标并展示结果
Core 在同一权威状态 backend 里维护 identity/persona/task/event/memory
```

验收链：设备 B 发起读取 → Core 建 Task → dispatch 到 A → A 返回文件内容/工件 → Core 记录事件与任务结果 → B 收到结果 → 下一轮 B 的 Context 能看到 A 提交的 observation。

故障注入：

```text
A 在执行前掉线
A 执行后、回执前掉线
Core 在 Run running 时被终止并重启
相同 request_id 重复投递
B 带旧 cursor 重连
event sequence 缺口/重复
device credential revoke 后重连
```

通过标准：同一个 `agent_id`/`continuity_id`；Task ID 稳定；成功步骤不会重复产生副作用；事件序列不倒退；缺口可恢复或明确报告；任何在线设备可查同一任务结果与相关记忆；所有证据能用脱敏 request/task/event/device ID 关联。

## 7. Loom 命名与包发布

Loom 是产品名提案，不代表名称已完成 PyPI、商标、仓库、域名占用核验。暂不改现有 package/import 名称。

P6 前半优先保证稳定 Python API；并行做命名检查与迁移方案：

```text
产品名：Loom Agent Core（暂定）
当前发行包：pyvdisk
当前 import：pyvdisk.*
候选新发行包/import：单独核名和审批后确定
兼容原则：至少提供一个明确 deprecation window，不能无提示删掉 pyvdisk.*
```

发布门禁包括 wheel/sdist clean install、`py.typed`、公共 API smoke test、零运行时依赖、旧 API regression、安装到新环境后的文档示例执行。名称冲突未核实时只能作为内部项目代号，不做公开发布宣称。

## 8. 蜂群文件所有权建议

```text
api-contract     docs/AGENT_CORE_API.md + public API contract tests（先冻结签名）
facade           pyvdisk/agent.py + pyvdisk/agent_components.py
backend-adapter  pyvdisk/adapters/storage/* + backend/recovery tests
host-server      pyvdisk/adapters/host.py + tcp/server/session
host-client      pyvdisk/adapters/tcp/client.py + RemoteDeviceAgent adapter
security         adapters/auth.py + core/router.py + auth tests
integration      examples/embed_agent_core.py + independent-process/device E2E
lead             API/schema review、pyproject/init 集成、跨模块 review、门禁与 tag
```

同一文件禁止多 Agent 并发写。Facade 契约与 `pyproject.toml` 由 Lead 集中集成；分模块实现可以并行，门禁和真实设备验证串行。

## 9. 阶段收口验证集

```text
1. 全量 pytest + 当前阶段目标测试
2. 连续两轮目标门禁 PASS
3. compileall + zero runtime dependency
4. clean venv 的 pip install + 公共 import
5. Embedded app 生命周期与持久化重开证据
6. backend/DataDisk recovery 与 schema migration 报告
7. 两个 OS process/真实设备通信日志
8. auth/policy 拒绝、frame limit、secret logging 检查
9. task/event/sequence/replay 与 crash injection 证据
10. swarm_check --changed + changed-files 清单
11. 兼容策略、迁移/回滚命令、commit/tag
```

不记录 token、私钥或完整用户 payload；只用脱敏 ID 和结果。

## 10. 首轮两周切片

```text
Day 1–2  冻结 AgentCore/Config/Components API 与资源所有权
Day 3–5  实现 Facade + 真实 DataDisk open/close/reopen
Day 6–7  嵌入式 Python 应用示例 + clean install/public import tests
Day 8–9  持久化 backend protocols + recovery/schema migration tests
Day 10   P6 双轮门禁与评审
Day 11–12 命名/包名核验；确定是否仅改产品名或建立兼容分发包
Day 13–14 根据用户部署需求决定是否启动 P8 Host/TCP adapter 任务；若需求未决，继续完善 library backend/e2e，不默认做 daemon
```
