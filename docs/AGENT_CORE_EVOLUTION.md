# PyVDisk → Central Agent Core 演进路线

## 1. 结论

PyVDisk 已经不是普通虚拟磁盘，而是一个单机 Agent Runtime 的持久化内核：DataDisk 提供统一容器，FS/Vector/Log/Checkpoint/WAL 提供状态基础设施，ExecutionService/DurableQueue/RunState/Audit 提供可恢复执行，VScript 提供受能力约束的编排语言。

下一步不是继续增加“磁盘功能”，而是把 PyVDisk 的单机边界提升为 **Central Agent Core**：让 `.vdisk` 从“一个 Agent 的工作盘”变成“一个 Agent 的身份、人格、记忆、意图和任务的权威状态容器”。设备上的进程作为 Device Agent，向中心注册能力、上传观察、接受动作。

```text
现状：Agent → AgentSandbox → DataDisk → ExecutionService
目标：Device Agent → Agent Core API → Core DataDisk → Execution/Memory/Identity
```

## 2. 现有模块到目标系统的映射

| 现有 PyVDisk | 在 Agent Core 中的角色 | 下一步 |
|---|---|---|
| DataDisk | Core State Container | 增加 identity/persona/intent 命名空间 |
| ScopedDataDisk | Device/Task Capability Boundary | 增加 agent_id/device_id/task_id 绑定 |
| VectorDisk | 语义记忆索引 | 增加 memory record、版本和来源 |
| LogDisk | Agent Event Journal | 增加跨设备事件 envelope 和 sequence |
| CheckpointStore | Task/Device checkpoint | 增加 task step 和 device cursor |
| RunStateStore | 持久任务状态机 | 扩展为 TaskState + lease + device execution |
| DurableQueue | 中心任务队列 | 增加 device-targeted dispatch |
| VScript | Agent 工作流语言 | 增加感知、记忆和设备能力调用 |
| identity.py | 容器身份 | 扩展为 Agent Identity 与 Device Identity 两级 |
| AgentSandbox | 设备能力沙箱 | 从单进程视图扩展为远程 Device Session |

## 3. 不改动的核心原则

1. 保留 DataDisk 的单盘 ACID、WAL、checkpoint、generation 和 recovery。
2. 保留 capability-scoped namespace，不把 unrestricted DataDisk 交给 Agent。
3. 不让设备直接修改核心人格和长期记忆；所有长期状态经 Core 写入入口。
4. 不把 LLM 直接绑定到 Python API；统一经过 Capability Contract。
5. 先做一个 Core 进程和两个 Device Agent，不先做分布式集群。

## 4. 第一阶段：Core State Schema

在 `.vdisk` 中增加这些受保护命名空间：

```text
/.core/identity.json
/.core/persona.json
/.core/intent.json
/.core/device-registry.json
/.core/policy.json
/.memory/records/
/.memory/index/
/.tasks/records/
/.events/core/
/.events/devices/<device_id>/
```

核心身份：

```json
{
  "agent_id": "agent.echo",
  "continuity_id": "continuity-001",
  "display_name": "Echo",
  "schema_version": 1,
  "created_at_ns": 0,
  "persona_ref": "/.core/persona.json"
}
```

设备身份：

```json
{
  "device_id": "device.desktop.main",
  "agent_id": "agent.echo",
  "device_type": "desktop",
  "capabilities": ["screen.read", "browser.open", "terminal.run"],
  "last_event_seq": 0,
  "status": "online"
}
```

## 5. 第二阶段：Core API

新增一个不依赖具体模型的本地 API 服务：

```text
POST /v1/devices/register
POST /v1/devices/{id}/heartbeat
GET  /v1/capabilities?query=网页读取
POST /v1/tasks
GET  /v1/tasks/{id}
POST /v1/tasks/{id}/resume
POST /v1/events/ingest
POST /v1/memory/recall
POST /v1/memory/propose
POST /v1/actions/dispatch
GET  /v1/agent/context?task_id=...&device_id=...
```

设备动作 envelope：

```json
{
  "request_id": "req-001",
  "agent_id": "agent.echo",
  "device_id": "device.desktop.main",
  "task_id": "task-001",
  "capability": "browser.page.read",
  "input": {},
  "context_version": 12,
  "deadline_ns": 0
}
```

设备结果 envelope：

```json
{
  "request_id": "req-001",
  "device_id": "device.desktop.main",
  "status": "completed",
  "output": {},
  "observations": [],
  "artifacts": [],
  "error": null,
  "event_seq": 183
}
```

## 6. 第三阶段：两个 Device Agent

先实现两个适配器：

```text
LocalDeviceAgent：复用现有 Python API，运行在同一台机器
RemoteDeviceAgent：通过 WebSocket/HTTP 连接 Core，执行本地能力
```

Device Agent 生命周期：

```text
register → capability sync → heartbeat → receive action → execute → emit observation → ack
```

断线时：

```text
本地保存 pending action 和 observation queue
Core 保留 task truth
重连后按 event_seq 补传
重复 request_id 返回已持久化结果
```

## 7. 记忆模型

不要只把记忆存成向量。每条记忆必须同时存在结构化记录、事件来源和向量索引：

```json
{
  "memory_id": "mem-001",
  "type": "semantic",
  "subject": "user",
  "predicate": "prefers",
  "object": "compact_tables",
  "content": "用户偏好紧凑表格。",
  "source_event": "evt-100",
  "source_device": "device.mobile.phone",
  "valid_from": 0,
  "valid_to": null,
  "version": 3,
  "supersedes": "mem-000",
  "embedding_ref": "memory:mem-001"
}
```

写入流程：

```text
Device observation → Event Log → Memory Proposal → conflict check → commit → vector index
```

## 8. 任务模型

现有 RunStateStore 可以作为底层，但需要从单一 run 扩展成三层：

```text
Task：跨设备目标
Step：任务图中的一个动作
Run：某个 Step 的一次执行尝试
```

```json
{
  "task_id": "task-001",
  "agent_id": "agent.echo",
  "goal": "读取桌面网页并保存报告",
  "status": "running",
  "steps": [
    {
      "step_id": "step-1",
      "capability": "browser.page.read",
      "target_device": "device.desktop.main",
      "run_id": "run-1",
      "status": "succeeded"
    }
  ],
  "checkpoint": "step-1"
}
```

## 9. 推荐实现顺序

```text
P0  CoreState：identity/persona/intent/device registry schema
P1  Core API：register、heartbeat、memory、task、event
P2  LocalDeviceAgent：把现有 AgentSandbox 接到 Core API
P3  RemoteDeviceAgent：WebSocket dispatch + ack + reconnect
P4  SharedMemory：结构化记忆 + VectorDisk + 事件来源
P5  CrossDeviceTask：Task/Step/Run + checkpoint + retry
P6  VScript Core DSL：device.call、memory.recall、task.wait、event.on
P7  Offline/Recovery：事件补传、幂等、设备租约、冲突处理
```

## 10. 第一个验收场景

```text
手机或命令行输入：读取桌面上的报告并告诉我摘要。
```

系统必须完成：

```text
1. mobile/local Device Agent 将请求送到 Core
2. Core 从 device registry 找到 desktop 的 file.read 能力
3. Core 创建 Task/Step/Run
4. desktop Device Agent 执行读取
5. 结果写入 Core Event Log
6. Core 生成任务上下文并产生摘要
7. 任意已连接设备都能查询同一个 task_id 和结果
8. 重复 request_id 不重复执行
```

## 11. 当前最优先的代码工作

优先新增：

```text
pyvdisk/core_state.py
pyvdisk/agent_core.py
pyvdisk/device_agent.py
pyvdisk/protocol/envelopes.py
pyvdisk/protocol/schemas.py
pyvdisk/memory/records.py
pyvdisk/tasks/model.py
```

不优先改写：

```text
VirtualDisk
FS block layout
WAL recovery core
VScript lexer/parser
Vector index backend
```

这些已经是可靠底座。下一阶段的主要工作是把它们从“单机内部组件”提升为“中心 Agent 的持久化内核和跨设备协议”。

## 12. 吸收 ROS 的设计理念

这里不复制 ROS 的机器人语义，而是吸收它处理复杂分布式系统的结构性经验。

### 12.1 Node：能力节点

每个设备代理、模型服务、记忆服务和执行服务都注册为 Node。Node 有稳定 ID、生命周期、能力清单和健康状态。

```text
agent.core
device.desktop.main
device.mobile.phone
memory.core
planner.core
browser.executor
```

Node 不代表人格。人格只属于 `agent_id`；Node 是人格的运行组件或身体接口。

### 12.2 Topic：事件流

Topic 用于持续事件，不用于要求一次性完成的动作。

```text
/agent/events
/agent/memory/observations
/agent/device/status
/agent/task/progress
/device/desktop/screen
/device/robot/pose
```

每条事件包含 `event_id`、`sequence`、`source_node`、`agent_id`、`timestamp` 和 `causation_id`。设备同步只按 sequence 回放，禁止用最后状态覆盖。

### 12.3 Service：短事务

Service 用于明确的请求-响应操作：

```text
/capability/register
/memory/recall
/context/compile
/device/heartbeat
/task/query
```

Service 必须有超时、幂等键和结构化错误，不承载长时间动作。

### 12.4 Action：可观察的长任务

Action 是 Agent Core 中最重要的调用形态，适合网页操作、文件处理、机器人移动和等待外部事件。

```text
/browser/extract_table
/robot/navigate
/report/generate
/message/wait_reply
```

Action 固定有：

```text
goal → feedback* → result
```

并绑定 `task_id`、`step_id`、`run_id`、`target_device` 和 checkpoint。

### 12.5 Parameter Server：中心状态服务

ROS 的参数服务对应 Agent Core 的可版本化中心状态：

```text
/agent/identity
/agent/persona
/agent/policy
/agent/preferences
/agent/world-model
```

参数修改必须产生事件、版本号和来源，不能被设备静默覆盖。设备读取的是带 `context_version` 的快照。

### 12.6 Lifecycle：设备和能力生命周期

Node、Capability 和 Task 都采用生命周期，而不是简单布尔在线状态：

```text
unconfigured → inactive → active → deactivating → finalized
```

设备上线先注册，再激活能力；网络断开进入 `degraded`，重连后通过 event sequence 恢复；中心不能把离线设备的旧缓存直接当成最新真相。

### 12.7 QoS：事件投递策略

不同数据不能使用同一种同步策略：

| 数据 | QoS |
|---|---|
| 身份/人格变更 | reliable + durable + ordered |
| 任务状态 | reliable + ordered + replayable |
| 设备心跳 | best effort + latest |
| 摄像头帧 | best effort + bounded queue |
| 记忆写入 | reliable + idempotent |
| 审计事件 | reliable + append-only |

### 12.8 Graph：能力与设备图

所有 Node、Capability、Resource、Task 和 Memory 都进入一个可查询图：

```text
agent.echo
  ├─ owns → task-001
  ├─ has_body → device.desktop.main
  ├─ remembers → mem-001
  └─ can_use → browser.page.read

device.desktop.main
  └─ provides → browser.page.read
```

Planner 不直接猜测工具名，而是查询图并选择满足当前目标、设备在线、权限有效和延迟预算的能力路径。

### 12.9 Launch/Composition：系统启动图

系统启动不靠手工启动一堆脚本，而是用声明式 launch manifest：

```yaml
agent_id: agent.echo
nodes:
  - id: core
    entrypoint: pyvdisk.agent_core:run
  - id: desktop
    entrypoint: pyvdisk.device_agent:run
    device_id: device.desktop.main
  - id: memory
    entrypoint: pyvdisk.memory.service:run
depends_on:
  desktop: [core]
  memory: [core]
```

Core 负责启动顺序、健康检查、能力发现和优雅关闭；设备代理可以独立重启，不影响中心身份和长期记忆。

## 13. Agent ROS 的统一通信语义

最终统一成四种通信原语：

```text
Node      谁在运行
Topic     发生了什么
Service   立即请求什么
Action    需要持续完成什么
Parameter 中心状态是什么
```

PyVDisk 对应实现：

```text
Node       DeviceRegistry + Service lifecycle
Topic      LogDisk event stream
Service    Core API request/response
Action     DurableQueue + RunState + Checkpoint
Parameter  CoreState + versioned metadata
```
