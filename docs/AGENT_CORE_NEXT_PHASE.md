# PyVDisk Agent Core 下一阶段执行计划

> **产品形态约束：Agent Core 首先是可被其他 Python 应用安装、导入并嵌入的基座库。** 它不是一个必须独立部署的 daemon。Core Host、CLI、HTTP/TCP 和远程设备通信都属于可选运行适配器，不应成为应用使用 Agent Core 的前置条件。

## 0. 版本基线与计划边界

已提交基线是 `efb8d2b`（`agent-core-p7`）。P6 公共 Facade、P7 backend injection、恢复边界和关闭语义已经落地。当前工作树还包含 VScript Vector/Log undo、DataDisk close 诊断、打包版本一致性和性能基线工具，这些改动在提交前仍需经过差异审阅。

当前阶段顺序如下：

```text
P6 Python 库公共 Facade + 嵌入式应用集成                 已完成
  → P7 可替换 backend + 恢复边界                          已完成
  → P8 可选 Core Host + 真实网络 adapter                  待实现
  → P9 真实 Python 应用 + 两台真实设备闭环                待实现
```

这个计划服务于 Python 库产品化和真实应用闭环。它不会把产品改造成必须运行的分布式服务。库可以被宿主应用直接构造、调用和关闭，只有跨进程协同时才启用 Core Host 或 network adapter。

## 1. 当前实现盘点

| 组件 | 当前能力 | 后续缺口 |
|---|---|---|
| `AgentCore` | 稳定入口、生命周期、组件注入、DataDisk 重开 | 接入可选 Host adapter |
| `CoreState` | DataDisk 和兼容 key/value backend、版本校验、关闭 latch | 与网络 session 的请求边界对接 |
| `EventBus` | 序号、幂等、读取、回放和可选后端 | 网络 event ack、cursor 和 gap 处理 |
| `TaskRuntime` | Task/Step/Run、幂等、重试、恢复 | 网络请求的权限和超时路由 |
| `Dispatcher` | 抽象 Transport 派发和返回处理 | TCP session transport |
| `DeviceRegistry` | 注册、心跳、生命周期、能力列表和游标 | 凭据、session 限制和撤销 |
| `FramedJSONCodec` | 4 字节大端长度前缀和 UTF-8 JSON 编解码 | socket listener/client、deadline、最大帧和并发关闭 |
| `RemoteDeviceAgent` | 有界离线队列和顺序补传接口 | 真实掉线检测、ack 和队列持久化策略 |
| `MemoryStore` | 结构化记忆、冲突/取代和召回 | 网络上下文查询和跨进程证据 |

## 2. 产品与部署形态

### 2.1 嵌入式库是主形态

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

这个入口不启动 socket、CLI 子进程或后台线程。`path=`、已挂载 `disk=` 和兼容 `backend=` 只能三选一，借用的资源不由 Core 擅自关闭。

### 2.2 可选 Core Host

```text
┌──────────────────┐       ┌──────────────────┐
│ Desktop Device   │       │ Mobile/Second Dev│
│ Agent + abilities│       │ Agent + abilities│
└────────┬─────────┘       └────────┬─────────┘
         └──────── authenticated transport ────┐
                                                ▼
                                    ┌────────────────────┐
                                    │      Core Host      │
                                    │ State / Event / Task│
                                    │ Memory / Policy     │
                                    └──────────┬─────────┘
                                               ▼
                                      one authoritative
                                         agent.vdisk
```

Core Host 是人格和长期状态的唯一权威。设备可以保留有界离线队列和临时缓存，不能覆盖中心 identity、persona 或 memory。重连同步按 sequence/cursor 对账。

## 3. 已完成阶段

### 3.1 P6 公共 Facade

P6 已交付 `pyvdisk.agent`、嵌入式示例、生命周期契约、公共 API 文档和恢复测试。宿主应用可以在不启动 listener 的情况下创建 Core、注册设备、建立任务、读写记忆并关闭。

### 3.2 P7 backend injection 与恢复边界

P7 已交付 `InMemoryBackend`、`CheckpointBackend`、`ScopedBackend`、`BackendDoctor`、`CoreState.from_backend()`、`AgentCore.open(backend=...)` 和残留 `running` step 清理。当前 P7 门禁为目标测试 53 passed，全量测试 1032 passed，9 skipped，3 warnings，35 subtests passed。零依赖导入和 compileall 也已连续两轮通过。

P7 的约束保持如下：

- backend 只承诺已经测试的原子边界，不能无证据宣称跨 FS、Vector、Log 和外部 backend 的统一 exactly-once。
- `TaskRuntime.recover()` 按 step 的实际状态清理残留 `running` step，attempts 不回退。
- DataDisk close 优先释放资源。checkpoint 失败时保留 WAL，并通过 `last_checkpoint_error` 提供诊断。
- VScript FS、Vector 和 Log 事务撤销共用同一 undo 解释器，进程内 rollback 和 WAL 恢复都要清理新生成的 segment 或临时文件。

## 4. P8：可选 Core Host 与真实网络 adapter

P8 是可选模块，不是 `AgentCore.open()` 的依赖。第一版使用标准库 TCP stream 和现有 `FramedJSONCodec`。Host 只负责把嵌入式 Core 接到 listener/session，设备 client 只把 socket 接到既有 `RemoteDeviceAgent`，不复制任务、记忆或策略语义。HTTP 管理面后置。

建议模块：

```text
pyvdisk/adapters/host.py
pyvdisk/adapters/tcp/server.py
pyvdisk/adapters/tcp/client.py
pyvdisk/adapters/tcp/session.py
pyvdisk/adapters/auth.py
pyvdisk/core/router.py
```

连接流程如下：

```text
connect → hello(agent_id/device_id/protocol_version)
→ authenticate → register/capability sync → heartbeat
→ action request → feedback/result → event ingest/ack
→ disconnect/reconnect/replay
```

P8 的实现切片应按顺序完成协议编解码、请求路由、凭据生命周期、heartbeat、event ack/cursor、断线重连和两个独立 OS 进程的 localhost 验收。默认监听 `127.0.0.1`，最大 frame 默认 1 MiB，握手 deadline 5 秒，idle timeout 60 秒，每设备最多 2 个活动 session。

安全和资源约束如下：

- 非 loopback 绑定必须显式配置 TLS/CA 和设备凭据。
- bearer secret 不出现在 argv、日志或异常详情中。
- 凭据支持生成、轮换、撤销和过期。
- 每个请求检查 agent/device/task 绑定、capability、PolicyEngine、deadline 和 idempotency key。
- ack 只确认已经持久化的事件。离线队列溢出必须报告 dropped/gap，不能假装可靠补传成功。

P8 门禁至少覆盖部分 frame、粘包、非法 JSON、过大帧、未认证设备、撤销凭据、重复 request、断线、重连、event gap、服务端重启、慢 client 和并发 close。必须包含两个独立 OS 进程的 localhost 测试，不能只用 LoopbackTransport。

## 5. P9：宿主应用中的真实双设备连续性

首个场景如下：

```text
宿主 Python 应用拥有 AgentCore
设备 A（桌面）提供 file.read
设备 B（手机或第二台电脑）提交目标并展示结果
Core 在同一个权威 backend 中维护 identity/persona/task/event/memory
```

设备 B 发起“读取 A 上的报告并告诉我摘要”时，Core 创建 Task，向 A 派发 `file.read`，将结果落入事件和工件记录，再把结果返回 B。A 产生的 observation 应能被 B 侧下一次 context 编译读取到。

故障注入覆盖 A 执行前掉线、A 执行后回执前掉线、Core 在 Task running 时被终止、重复投递相同 request_id、B 带旧 cursor 重连、event sequence 缺口或重复序号，以及凭据撤销后的重连。

P9 通过标准如下：

- 所有节点读取同一个 `agent_id` 和 `continuity_id`。
- 同一 Task 的 task_id 不变，成功步骤不重复产生副作用。
- 事件序列不静默倒退，缺口可恢复或明确报告不可恢复范围。
- 任一在线设备都能查询同一任务结果和相关记忆。
- Core 重启后仍能关联脱敏的 request_id、event_id、sequence 和 task_id 证据。

## 6. 文件所有权与交付边界

```text
core-host        pyvdisk/adapters/host.py、Host 测试
network-server   pyvdisk/adapters/tcp/server.py、session.py、协议测试
network-client   pyvdisk/adapters/tcp/client.py、client 测试
auth-policy      pyvdisk/adapters/auth.py、pyvdisk/core/router.py、鉴权测试
integration      双进程和双设备 E2E、脚本、运行报告
lead             schema/API 冻结、CLI 集成、跨模块 review 和串行门禁
```

`pyproject.toml`、CLI 命令入口和 envelope schema 由 Lead 集成。模块实现可以并行，门禁和真实设备验收串行进行。不同任务不得同时修改同一文件。

## 7. 收口验证集

```text
1. 全量 pytest 与 P6/P7/P8/P9 目标测试结果
2. python -m compileall -q pyvdisk
3. 零运行时依赖检查
4. Core 重启恢复报告
5. 双进程或双设备日志（request_id/event_id/sequence/task_id）
6. 鉴权与策略拒绝测试结果
7. 故障注入结果（断线/重复请求/Core crash/replay gap）
8. swarm_check --changed 输出
9. changed files 和 migration/rollback note
10. 连续两轮门禁全绿，附提交和 tag
```

报告不得包含 token、私钥、完整用户数据或敏感 payload，只保留脱敏 ID 和结果。

## 8. 回滚与阶段推进

- P6、P7、P8、P9 各阶段独立提交，并分别使用 `agent-core-p6`、`agent-core-p7`、`agent-core-p8`、`agent-core-p9` 标签。
- `.vdisk` schema 当前仍为 version 1。持久化格式变更先做只读兼容性探测和备份，再做显式迁移，禁止启动时静默覆盖。
- 回滚代码不自动回滚已经提交的数据。迁移必须提供备份恢复步骤和旧版可读性验证。
- P8 只有在 P7 的 backend、关闭和恢复门禁稳定后开始。P9 只有在 P8 的双进程鉴权和重连门禁稳定后接入真实设备。
- 进入局域网部署前单独评审 TLS/证书管理、凭据轮换、网络暴露面和日志脱敏。

## 9. 产品边界

| 层 | 是否核心产品 | 职责 |
|---|---|---|
| AgentCore Python library | 是 | identity/persona/memory/task/policy/capability 的稳定 API 和生命周期 |
| DataDisk backend | 核心适配器之一 | 单机权威持久化，应用可注入或选择 Core 创建/打开 |
| Core Host | 可选 | 将一个库实例暴露给其他进程或设备 |
| TCP/HTTP/WebSocket adapter | 可选 | 跨进程或网络消息传递 |
| CLI | 可选开发/运维工具 | init/status/doctor/serve，不是应用必须依赖的调用入口 |
| Device plugin/driver | 可选 | 具体平台的本地感知与动作能力 |

版本策略要分别考虑 `pyvdisk` 包版本和 Agent Core API 版本。公共 Facade 一旦公开，需有 API compatibility policy、弃用周期、typing/py.typed 检查及 wheel/sdist 验收。内部子模块可以重构，稳定导入路径保持兼容。
