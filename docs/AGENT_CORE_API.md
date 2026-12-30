# Agent Core API 参考

本文档对应仓库 `pyvdisk`（版本 `0.9.0`，`SCHEMA_VERSION = 1`）中 `pyvdisk/core/`、`pyvdisk/protocol/`、`pyvdisk/runtime/`、`pyvdisk/device/`、`pyvdisk/memory/` 的实际实现。所有字段、枚举、方法签名与错误消息均从源码抄录；所有 Python 代码块都可以直接粘到 `python -` 里跑通（工作目录为仓库根目录，或把仓库根目录加入 `PYTHONPATH`）。

- 校验以 `pyvdisk/core/records.py` 与 `pyvdisk/core/schema.py` 为准，协议层只是把同一套 schema 用到线上。
- 文中“拒收/报错”指抛出对应异常，不是返回值。
- 每个示例的打印结果都按当前实现给出；时间戳类字段每次不同，文中以结构说明代替具体数值。

---

## 1 概述

### 1.1 定位：Center Agent Core + Device Body

PyVDisk 原本是单机 Agent Runtime 的持久化内核（DataDisk、FS/Vector/Log/Checkpoint/WAL、ExecutionService/DurableQueue/RunState/Audit、VScript）。Agent Core 在这一层之上把 `.vdisk` 提升为**一个 Agent 的身份、人格、意图、记忆、任务与事件**的权威状态容器：

```text
Device Agent（身体：一台设备上的能力宿主）
    │  注册 / 心跳 / 能力上报 / 观察 / 动作回执
    ▼
Agent Core（唯一人格与唯一真相）
    │  State（identity/persona/intent/device/task/run）
    │  Event（append-only、按 topic 递增 sequence）
    │  Memory（结构化记忆 + 冲突策略 + 取代链）
    ▼
Core DataDisk（.vdisk：checkpoint / WAL / 引用同一批对象）
```

三条不可让渡的规则（与 `docs/AGENT_CORE_EVOLUTION.md` §3 一致，并由代码强制）：

1. **人格只属于 `agent_id`，Node/Device 不是独立 Agent**：`DeviceRecord.agent_id` 必须指向同一个 `AgentIdentity.agent_id`。
2. **设备不直接改核心人格与长期记忆**：`PersonaState` 只能经 `CoreState.update_persona()`（版本号 +1、带 `source_event`）写入；`MemoryRecord` 只能经 `MemoryStore.commit()` / `supersede()` 写入。
3. **真相是事件序列，不是最后一帧快照**：`EventBus` 按 topic 递增 `sequence`，设备重连按 `sequence` 补传，`EventBus.verify()` 可验证连续性。

### 1.2 与 pyvdisk 既有设施的关系

| 既有设施 | Agent Core 中的落点 | 代码入口 |
|---|---|---|
| `DataDisk` / `CheckpointStore` | CoreState 持久化（version 冲突检测、崩溃后重建） | `pyvdisk.core.state.CoreState` |
| `LogDisk` | 事件流的持久化后端（任何 `get/set` 后端皆可） | `pyvdisk.core.events.EventBus(backend=...)` |
| `VectorDisk` | 记忆的语义索引（`MemoryRecord.embedding_ref` 指向索引条目） | 字段级引用，无强制耦合 |
| `AgentSandbox` / `ScopedDataDisk` | 设备能力宿主（进程内） | `pyvdisk.device.local.LocalDeviceAgent` |
| `ExecutionService` / `RunStateStore` | Task/Step/Run 三层执行 | `pyvdisk.runtime.tasks.TaskRuntime` |
| `identity.py`（磁盘身份） | 与 Agent Identity 并存：磁盘标识 ≠ Agent 人格 | 两层 ID 不混用 |

### 1.3 模块地图

| 模块 | 职责 | 关键导出 |
|---|---|---|
| `pyvdisk.core.records` | 对象模型 + 生命周期/任务状态表 | `AgentIdentity`、`PersonaState`、`IntentState`、`DeviceRecord`、`MemoryRecord`、`TaskStep`、`TaskRecord`、`RunAttempt`、`SchemaError`、`LIFECYCLE_TRANSITIONS`、`TASK_TRANSITIONS`、`STEP_STATES`、`new_id` |
| `pyvdisk.core.schema` | 可机检 schema 子集与 `validate` | `SCHEMAS`、`validate`、`validate_named`、`schema_version`、`lifecycle_table` |
| `pyvdisk.core.state` | CoreState 持久化 | `CoreState`、`CoreStateError`、`IDENTITY_KEY`… |
| `pyvdisk.core.events` | 事件总线、序号、重放 | `EventBus`、`EventError`、`SequenceViolation` |
| `pyvdisk.core.capability` | 能力声明、索引、匹配、输入校验 | `CapabilityRegistry`、`CapabilitySpec`、`CapabilityRecord`、`capability_matches`、`parse_capability_name` |
| `pyvdisk.core.policy` | 能力/风险策略引擎 | `PolicyEngine`、`Rule`、`Decision`、`PolicyError` |
| `pyvdisk.protocol.envelopes` | 线上信封 | `EventEnvelope`、`RequestEnvelope`、`ResponseEnvelope`、`ActionGoal`、`ActionFeedback`、`ActionResult`、`DedupeWindow`、`EnvelopeError` |
| `pyvdisk.protocol.topics` | 逻辑主题与 QoS | `TOPICS`、`TOPIC_QOS`、`TOPIC_NAMES`、`QoS`、`topic_for`、`qos_for`、`topics_for_device` |
| `pyvdisk.protocol.lifecycle` | Node 生命周期与心跳健康 | `NodeDescriptor`、`NodeHealth`、`HeartbeatTracker`、`transition`、`LifecycleError` |
| `pyvdisk.runtime.tasks` | Task/Step/Run 生命周期 | `TaskRuntime`、`InMemoryTaskStore`、`TaskStore`、`TaskRuntimeError` |
| `pyvdisk.runtime.dispatch` | 把任务图派发到 `Transport` | `Dispatcher`、`DispatchResult`、`CapabilityResolver`、`DispatchError`、`EVENT_*` |
| `pyvdisk.device.registry` | 设备注册、生命周期、能力索引、读游标 | `DeviceRegistry`、`DeviceError` |
| `pyvdisk.device.local` | 进程内身体与能力处理函数 | `LocalDeviceAgent`、`CapabilitySpec`（含 handler）、`LocalResponse` |
| `pyvdisk.device.remote` | 远程身体、离线队列、重连补传 | `RemoteDeviceAgent`、`OfflineQueue`、`PendingItem`、`RemoteDeviceError` |
| `pyvdisk.device.transport` | 回环管道与帧编解码 | `LoopbackTransport`、`FramedJSONCodec`、`TransportError` |
| `pyvdisk.adapters.auth` | 可选设备凭据 | `Credential`、`CredentialStore`、`CredentialError` |
| `pyvdisk.adapters.tcp` | 可选标准库 TCP adapter | `TCPServer`、`CoreTCPServer`、`TCPClientTransport`、`SocketSession` |
| `pyvdisk.core.router` | 可选请求路由边界 | `CoreRouter`、`RouterError` |
| `pyvdisk.memory.store` | 记忆写入、策略、取代、召回 | `MemoryStore`、`MemoryError`、`ProposalResult` |
| `pyvdisk.memory.conflict` | 冲突检测与裁决 | `Conflict`、`detect`、`resolve`、`ACCEPT`/`REJECT`/`COEXIST` |
| `pyvdisk.memory.context` | 上下文编译 | `ContextCompiler`、`CompiledContext`、`ContextError` |

### 1.4 二十分钟最小闭环

```python
from pyvdisk.core.records import AgentIdentity, DeviceRecord, IntentState, TaskStep
from pyvdisk.core.state import CoreState
from pyvdisk.core.events import EventBus
from pyvdisk.device.registry import DeviceRegistry
from pyvdisk.memory.store import MemoryStore
from pyvdisk.protocol.envelopes import make_event, make_request, ResponseEnvelope
from pyvdisk.runtime.tasks import InMemoryTaskStore, TaskRuntime

agent = AgentIdentity.create("Echo", agent_id="agent.echo", continuity_id="continuity-001")

# 1) 身体注册并上线
registry = DeviceRegistry()
registry.register(DeviceRecord(device_id="device.desktop.main", agent_id=agent.agent_id,
                               device_type="desktop", platform="linux",
                               capabilities=["file.read"]))
registry.activate("device.desktop.main")

# 2) 意图 → 任务 → 步骤
intent = IntentState(agent_id=agent.agent_id, goal="读取桌面报告并摘要", priority=80).validate()
runtime = TaskRuntime(InMemoryTaskStore())
task = runtime.create_task(agent.agent_id, intent.goal,
                           [TaskStep(step_id="s1", capability="file.read",
                                     target_device="device.desktop.main",
                                     input={"path": "/home/desktop/report.md"})])
runtime.plan(task.task_id)
runtime.start(task.task_id)

# 3) 派发请求信封 + 记录事件
run = runtime.begin_step(task.task_id, "s1", idempotency_key="%s/s1/1" % task.task_id)
request = make_request("file.read", agent.agent_id, {"path": "/home/desktop/report.md"},
                       device_id="device.desktop.main", task_id=task.task_id,
                       step_id="s1", run_id=run.run_id, idempotency_key=run.idempotency_key)
bus = EventBus()
event = bus.append("/agent/task/progress", "task.step.dispatched",
                   "agent.core", agent.agent_id,
                   {"request_id": request.request_id},
                   task_id=task.task_id, step_id="s1")

# 4) 回执落库，任务收口
response = ResponseEnvelope.ok_response(request.request_id, {"chars": 1200}, event_seq=1)
runtime.complete_step(task.task_id, "s1", output_ref="/.tasks/records/%s/s1.md" % task.task_id)

print(response.status, response.ok)
print(runtime.get(task.task_id).status, bus.verify(), bus.last_seq("/agent/task/progress"))
```

输出：

```text
completed True
completed True 1
```

---

## 2 核心对象

共同基类 `CoreObject`（`pyvdisk/core/records.py`）：

| 成员 | 签名 | 行为 |
|---|---|---|
| `schema_version` | `int = SCHEMA_VERSION` | 当前恒为 `1` |
| `to_dict()` | `-> Dict[str, Any]` | `dataclasses.asdict`，嵌套 `TaskStep` 一并展开 |
| `from_dict(data)` | `classmethod -> CoreObject` | 未知字段抛 `SchemaError`，不做类型转换 |
| `copy()` | `-> CoreObject` | `from_dict(to_dict())`，深拷贝语义 |
| `validate()` | `-> self` | 各子类各自实现；返回自身便于链式调用 |

`TaskStep` **不继承** `CoreObject`：它没有 `schema_version`，但提供签名相同的 `to_dict()` / `from_dict()`。

### 2.1 `AgentIdentity`

一条持续身份，所有设备身体共享。

| 字段名 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `schema_version` | `int` | 否 | 默认 `1` |
| `agent_id` | `str` | 是 | 非空；`create()` 未给时生成 `agent.<8 hex>` |
| `continuity_id` | `str` | 是 | 非空；跨设备/跨重启的连续性标识，默认 `continuity-<12 hex>` |
| `display_name` | `str` | 是 | 非空，去空白后不能为空串 |
| `created_at_ns` | `int` | 否 | 默认 `time.time_ns()` |
| `updated_at_ns` | `int` | 否 | 默认 `time.time_ns()` |
| `version` | `int` | 是 | `>= 1`，默认 `1`；写入时用于冲突检测 |
| `persona_ref` | `str` | 否 | 默认 `"/.core/persona.json"` |
| `source` | `str` | 否 | 默认 `"agent.core"` |

方法：`create(display_name, agent_id=None, **kw)`（构造并 `validate`）、`validate()`，以及继承的 `to_dict/from_dict/copy`。

```python
from pyvdisk.core.records import AgentIdentity, SchemaError

ident = AgentIdentity.create("Echo", agent_id="agent.echo", continuity_id="continuity-001")
print(ident.agent_id, ident.continuity_id, ident.display_name, ident.version, ident.source)
ident.validate()

clone = AgentIdentity.from_dict(ident.to_dict())
print("roundtrip:", clone == ident)

try:
    AgentIdentity.create("   ")
except SchemaError as exc:
    print("ERR:", exc)

try:
    AgentIdentity.from_dict({**ident.to_dict(), "surprise": 1})
except SchemaError as exc:
    print("ERR:", exc)
```

输出：

```text
agent.echo continuity-001 Echo 1 agent.core
roundtrip: True
ERR: display_name must be a non-empty string
ERR: AgentIdentity got unknown fields: surprise
```

### 2.2 `PersonaState`

长期行为配置，只能由 Core 写。每次修改必须 `bump()`，产生新版本和来源事件。

| 字段名 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `agent_id` | `str` | 是 | 非空，必须与 `AgentIdentity.agent_id` 一致 |
| `version` | `int` | 是 | `>= 1`，默认 `1`；`bump()` 后为旧版本 +1 |
| `language` | `str` | 否 | 默认 `"zh-CN"` |
| `style` | `str` | 否 | 默认 `"direct"`；枚举 `direct` / `warm` / `neutral` / `formal` |
| `detail_level` | `str` | 否 | 默认 `"high"`；枚举 `low` / `medium` / `high` |
| `planning_style` | `str` | 否 | 默认 `"structured"`；枚举 `structured` / `exploratory` / `minimal` |
| `values` | `List[str]` | 否 | 默认 `[]`，不做枚举约束 |
| `updated_at_ns` | `int` | 否 | 默认 `time.time_ns()` |
| `source_event` | `str` | 否 | 默认 `""`；`bump()` 必填 |

方法：`validate()`、`bump(source_event, **changes)` —— 不改原对象，返回新版本；字段名不存在抛 `SchemaError("persona has no field <name>")`。

```python
from pyvdisk.core.records import PersonaState, SchemaError

persona = PersonaState(agent_id="agent.echo", values=["accuracy"]).validate()
next_persona = persona.bump("evt-persona-1", detail_level="medium", style="warm")
print(persona.version, persona.detail_level)          # 原对象不变
print(next_persona.version, next_persona.detail_level, next_persona.source_event)

try:
    persona.bump("evt-1", nickname="Echo")
except SchemaError as exc:
    print("ERR:", exc)

try:
    PersonaState(agent_id="agent.echo", style="sarcastic").validate()
except SchemaError as exc:
    print("ERR:", exc)
```

输出：

```text
1 high
2 medium evt-persona-1
ERR: persona has no field nickname
ERR: style must be one of direct, warm, neutral, formal, got 'sarcastic'
```

### 2.3 `IntentState`

当前正在推进的目标。状态变更没有 `transition()`，由调用方写 `status` 后 `validate()`。

| 字段名 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `agent_id` | `str` | 是 | 非空 |
| `intent_id` | `str` | 是 | 默认 `new_id("intent")` → `intent-<16 hex>` |
| `goal` | `str` | 是 | 非空 |
| `status` | `str` | 是 | 默认 `"active"`；枚举 `active` / `paused` / `satisfied` / `abandoned` |
| `priority` | `int` | 是 | `0..100`，默认 `50`；越界抛 `SchemaError` |
| `task_id` | `Optional[str]` | 否 | 默认 `None`；绑定到 `TaskRecord.task_id` |
| `created_at_ns` / `updated_at_ns` | `int` | 否 | 默认当前纳秒 |
| `version` | `int` | 是 | 默认 `1` |
| `source_event` | `str` | 否 | 默认 `""` |

```python
from pyvdisk.core.records import IntentState, SchemaError

intent = IntentState(agent_id="agent.echo", goal="读取桌面报告并摘要", priority=80).validate()
print(intent.intent_id.startswith("intent-"), intent.status, intent.priority, intent.task_id)

satisfied = IntentState.from_dict({**intent.to_dict(), "status": "satisfied"})
print(satisfied.validate().status)

for bad in ({"goal": ""}, {"priority": 101}):
    try:
        IntentState(**{**intent.to_dict(), **bad}).validate()
    except SchemaError as exc:
        print("ERR:", exc)
```

输出：

```text
True active 80 None
satisfied
ERR: goal must be a non-empty string
ERR: priority must be 0..100
```

### 2.4 `DeviceRecord`

一个身体。设备不是独立 Agent，`agent_id` 指向同一人格。

| 字段名 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `device_id` | `str` | 是 | 非空；全局唯一，建议 `device.<类型>.<实例>` |
| `agent_id` | `str` | 是 | 非空，指向所属 Agent |
| `device_type` | `str` | 是（schema） | 默认 `"generic"`；`DeviceRecord.validate()` 不校验，`device_record` schema 要求非空 |
| `platform` | `str` | 否 | 默认 `""`，如 `linux` / `win32` / `android` |
| `lifecycle` | `str` | 是 | 默认 `"unconfigured"`；枚举见 §3 |
| `capabilities` | `List[str]` | 是（schema） | 每个元素非空；注册时去重，顺序保留 |
| `sensors` / `actuators` | `List[str]` | 否 | 默认 `[]` |
| `last_event_seq` | `int` | 否 | `>= 0`，默认 `0`；中心侧见过的该设备最大事件序号 |
| `last_heartbeat_ns` | `int` | 否 | 默认 `0`；`DeviceRegistry.heartbeat()` 写入 |
| `node_version` | `str` | 否 | 默认 `"1.0.0"` |
| `registered_at_ns` / `updated_at_ns` | `int` | 否 | 默认当前纳秒 |
| `version` | `int` | 是 | 默认 `1`，每次 `transition()`/`heartbeat()`/`set_capabilities()` +1 |
| `metadata` | `Dict[str, Any]` | 否 | 默认 `{}`，自由字段 |

方法：`validate()`、`can_transition(target) -> bool`、`transition(target) -> DeviceRecord`（非法边抛 `SchemaError("illegal device transition A -> B")`）。

```python
from pyvdisk.core.records import DeviceRecord, SchemaError

device = DeviceRecord(device_id="device.desktop.main", agent_id="agent.echo",
                      device_type="desktop", platform="linux",
                      capabilities=["file.read", "screen.read"]).validate()
print(device.lifecycle, device.version, device.can_transition("inactive"))
activated = device.transition("inactive").transition("active")
print(activated.lifecycle, activated.version, device.lifecycle)

try:
    device.transition("recovering")            # unconfigured 不能直接到 recovering
except SchemaError as exc:
    print("ERR:", exc)

try:
    DeviceRecord(device_id="d", agent_id="a", lifecycle="inactive",
                 capabilities=[], last_event_seq=-1).validate()
except SchemaError as exc:
    print("ERR:", exc)
```

输出：

```text
unconfigured 1 True
active 3 unconfigured
ERR: illegal device transition unconfigured -> recovering
ERR: last_event_seq must be >= 0
```

### 2.5 `MemoryRecord`

一条带来源、有效期与取代链的持久事实。`active` 是唯一“当前为真”判据。

| 字段名 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `agent_id` | `str` | 是 | 非空 |
| `memory_id` | `str` | 是 | 默认 `new_id("mem")` → `mem-<16 hex>` |
| `type` | `str` | 是 | 默认 `"semantic"`；枚举 `semantic` / `episodic` / `preference` / `relationship` / `experience` |
| `subject` / `predicate` / `object` | `str` | 是 | 非空；`(subject, predicate, object)` 为记忆的身份键；`MEMORY_PREDICATES` 是建议值，不强制 |
| `content` | `str` | 是 | 非空，自然语言原文 |
| `source_event` | `str` | 否 | 默认 `""`；产生这条记忆的事件 ID |
| `source_device` | `str` | 否 | 默认 `""`；产生这条记忆的设备 ID |
| `valid_from_ns` | `int` | 否 | 默认当前纳秒；冲突裁决用（越大越新） |
| `valid_to_ns` | `Optional[int]` | 否 | 默认 `None`；非空时必须 `>= valid_from_ns` |
| `version` | `int` | 是 | 默认 `1`；同一 `memory_id` 不允许回退 |
| `supersedes` / `superseded_by` | `Optional[str]` | 否 | 取代链两端；不能自指 |
| `embedding_ref` | `Optional[str]` | 否 | 指向向量索引条目，如 `"memory:mem-001"` |
| `confidence` | `float` | 是 | `0.0..1.0`，默认 `1.0` |
| `created_at_ns` / `updated_at_ns` | `int` | 否 | 默认当前纳秒 |

属性/方法：`validate()`、`active`（`valid_to_ns is None and superseded_by is None`）、`key()`（`"subject|predicate|object"`）。

```python
from pyvdisk.core.records import MemoryRecord, SchemaError

record = MemoryRecord(agent_id="agent.echo", subject="user", predicate="prefers",
                      object="compact_tables", content="用户偏好紧凑表格。",
                      source_event="evt-1", source_device="device.mobile.phone").validate()
print(record.memory_id.startswith("mem-"), record.key(), record.active, record.confidence)

closed = record.copy()
closed.superseded_by = "mem-next"
print("被取代后 active:", closed.active)

expired = MemoryRecord(agent_id="agent.echo", subject="user", predicate="knows",
                       object="alice", content="认识 Alice",
                       valid_from_ns=10, valid_to_ns=20).validate()
print("有效期已闭合 active:", expired.active)

for bad in ({"confidence": 1.5}, {"valid_from_ns": 10, "valid_to_ns": 5}, {"type": "rumour"}):
    try:
        MemoryRecord(**{**record.to_dict(), "memory_id": "mem-x", **bad}).validate()
    except SchemaError as exc:
        print("ERR:", exc)
```

输出：

```text
True user|prefers|compact_tables True 1.0
被取代后 active: False
有效期已闭合 active: False
ERR: confidence must be 0..1
ERR: valid_to must be >= valid_from
ERR: type must be one of semantic, episodic, preference, relationship, experience, got 'rumour'
```

### 2.6 `TaskStep` 与 `TaskRecord`

`Task` 是跨设备目标，`Step` 是任务图节点（绑定能力与目标设备）。

**`TaskStep`**（无 `schema_version`）

| 字段名 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `step_id` | `str` | 是 | 非空，任务内唯一 |
| `capability` | `str` | 是 | 非空，如 `file.read` |
| `target_device` | `Optional[str]` | 否 | 默认 `None`；为空时由 `begin_step(device_id=...)` 指定 |
| `status` | `str` | 是 | 默认 `"pending"`；枚举 `pending`/`ready`/`running`/`waiting`/`succeeded`/`failed`/`skipped`/`cancelled` |
| `depends_on` | `List[str]` | 否 | 默认 `[]`；元素必须是本任务内已存在的 `step_id` |
| `input` | `Dict[str, Any]` | 否 | 默认 `{}`；成为 `RequestEnvelope.input` |
| `output_ref` | `Optional[str]` | 否 | 默认 `None`；产物路径，如 `/.tasks/records/<task>/s1.md` |
| `run_id` | `Optional[str]` | 否 | 默认 `None`；指向当前 `RunAttempt` |
| `attempts` | `int` | 否 | `>= 0`，默认 `0`；`begin_step()` 时 +1 |
| `max_retries` | `int` | 否 | `>= 0`，默认 `2`；`fail_step()` 据此决定重试或失败整个任务 |
| `timeout_ms` | `Optional[int]` | 否 | 默认 `None` |

**`TaskRecord`**

| 字段名 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `agent_id` | `str` | 是 | 非空 |
| `task_id` | `str` | 是 | 默认 `new_id("task")` → `task-<16 hex>` |
| `goal` | `str` | 是 | 非空 |
| `status` | `str` | 是 | 默认 `"created"`；枚举见 §3 |
| `steps` | `List[TaskStep]` | 是 | 默认 `[]`；`step_id` 不得重复、依赖必须存在、图不得成环 |
| `checkpoint` | `Optional[str]` | 否 | 默认 `None`；最后一次成功步骤的标识 |
| `artifacts` | `List[str]` | 否 | 默认 `[]` |
| `priority` | `int` | 是 | `0..100`，默认 `50` |
| `created_at_ns` / `updated_at_ns` | `int` | 否 | 默认当前纳秒 |
| `version` | `int` | 是 | 默认 `1`；`transition()`/`with_step()` +1 |
| `source_event` | `str` | 否 | 默认 `""`；`transition(target, source_event)` 写入 |

方法：`validate()`、`step(step_id)`（不存在抛 `KeyError`）、`ready_steps()`、`can_transition(target)`、`transition(target, source_event="")`、`copy()`、`with_step(step)`（未知 `step_id` 抛 `KeyError`，不改原对象）。

```python
from pyvdisk.core.records import SchemaError, TaskRecord, TaskStep

task = TaskRecord(agent_id="agent.echo", goal="读取桌面报告并摘要", steps=[
    TaskStep(step_id="s1", capability="file.read", target_device="device.desktop.main",
             input={"path": "/home/desktop/report.md"}),
    TaskStep(step_id="s2", capability="text.summarize", depends_on=["s1"], max_retries=2),
]).validate()
print(task.task_id.startswith("task-"), task.status, [s.step_id for s in task.ready_steps()])

running = task.transition("planned", "task.plan").transition("running", "task.start")
print(running.status, running.version, running.source_event)

done_s1 = TaskStep.from_dict({**running.step("s1").to_dict(),
                              "status": "succeeded", "attempts": 1,
                              "output_ref": "/.tasks/records/%s/s1.md" % task.task_id})
after = running.with_step(done_s1)
print(after.version, after.step("s1").status, [s.step_id for s in after.ready_steps()])

try:
    task.transition("completed")
except SchemaError as exc:
    print("ERR:", exc)

for bad_steps in ([TaskStep(step_id="s1", capability="c", depends_on=["nope"])],
                  [TaskStep(step_id="s1", capability="x"), TaskStep(step_id="s1", capability="y")],
                  [TaskStep(step_id="a", capability="x", depends_on=["b"]),
                   TaskStep(step_id="b", capability="y", depends_on=["a"])]):
    try:
        TaskRecord(agent_id="a", goal="g", steps=bad_steps).validate()
    except SchemaError as exc:
        print("ERR:", exc)
```

输出：

```text
True created ['s1']
running 3 task.start
4 succeeded ['s2']
ERR: illegal task transition created -> completed
ERR: step s1 depends on unknown step nope
ERR: duplicate step_id in task
ERR: task step graph contains a cycle
```

### 2.7 `RunAttempt`

某个 Step 的**一次**执行尝试，是可恢复与幂等的锚点。

| 字段名 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `run_id` | `str` | 是 | 默认 `new_id("run")` → `run-<16 hex>` |
| `task_id` | `str` | 是 | 非空 |
| `step_id` | `str` | 是 | 非空 |
| `device_id` | `Optional[str]` | 否 | 默认 `None`；缺省取 `TaskStep.target_device` |
| `status` | `str` | 是 | 默认 `"pending"`；枚举 `pending`/`running`/`succeeded`/`failed`/`cancelled` |
| `attempt` | `int` | 否 | `>= 0`，默认 `0`；`begin_step()` 写 `step.attempts + 1` |
| `idempotency_key` | `Optional[str]` | 否 | 默认 `None`；同 key 重放返回既有 run，不重复执行 |
| `request_id` | `Optional[str]` | 否 | 默认 `None`；对应 `RequestEnvelope.request_id` |
| `result_ref` / `error_ref` | `Optional[str]` | 否 | 成功产物引用 / 失败原因引用（恢复时写 `"interrupted"`） |
| `feedback` | `List[Dict[str, Any]]` | 否 | 默认 `[]`；`ActionFeedback` 的落库形态 |
| `created_at_ns` / `started_at_ns` / `finished_at_ns` / `updated_at_ns` | `int` / `Optional[int]` | 否 | 前两者默认当前纳秒/`None`，后两者默认 `None`/当前纳秒 |
| `version` | `int` | 是 | 默认 `1`；每次状态写入 +1 |

```python
from pyvdisk.core.records import RunAttempt, SchemaError

run = RunAttempt(task_id="task-001", step_id="s1", device_id="device.desktop.main",
                 attempt=1, idempotency_key="task-001/s1/1").validate()
print(run.run_id.startswith("run-"), run.status, run.attempt, run.device_id)

run.feedback.append({"progress": 0.5, "message": "half"})
print(run.validate().feedback[0]["progress"])

for bad in ({"status": "exploded"}, {"attempt": -1}):
    try:
        RunAttempt(**{**run.to_dict(), **bad}).validate()
    except SchemaError as exc:
        print("ERR:", exc)
```

输出：

```text
True pending 1 device.desktop.main
0.5
ERR: status must be one of pending, running, succeeded, failed, cancelled, got 'exploded'
ERR: attempt must be >= 0
```

---

## 3 状态机

### 3.1 Node / 设备生命周期

`NODE_LIFECYCLE = ("unconfigured", "inactive", "active", "degraded", "recovering", "finalized")`，`NODE_TERMINAL = ("finalized",)`。表来自 `LIFECYCLE_TRANSITIONS`，逐字抄录：

| 当前状态 | 允许的下一状态 |
|---|---|
| `unconfigured` | `inactive`、`finalized` |
| `inactive` | `active`、`unconfigured`、`finalized` |
| `active` | `degraded`、`inactive`、`finalized` |
| `degraded` | `recovering`、`inactive`、`finalized` |
| `recovering` | `active`、`degraded`、`finalized` |
| `finalized` | （终态，无出边） |

注意 `active` **不能**直接回到 `active`，也不能直接到 `recovering`；`DeviceRegistry.recover()` 会替调用方走完 `degraded → recovering → active` 两条边。

### 3.2 任务状态

`TASK_STATES = ("created", "planned", "running", "waiting", "recovering", "completed", "failed", "cancelled")`，`TASK_TERMINAL = ("completed", "failed", "cancelled")`。表来自 `TASK_TRANSITIONS`：

| 当前状态 | 允许的下一状态 |
|---|---|
| `created` | `planned`、`cancelled`、`failed` |
| `planned` | `running`、`cancelled`、`failed` |
| `running` | `waiting`、`recovering`、`completed`、`failed`、`cancelled` |
| `waiting` | `running`、`failed`、`cancelled` |
| `recovering` | `running`、`failed`、`cancelled` |
| `completed` | （终态） |
| `failed` | `recovering` |
| `cancelled` | （终态） |

`failed` 是唯一非终态“失败”：它只能经 `recovering` 回到 `running`（`TaskRuntime.recover()` 正是这条路径）。

### 3.3 Step 状态

`STEP_STATES = ("pending", "ready", "running", "waiting", "succeeded", "failed", "skipped", "cancelled")`。

Step 没有独立的转移表：状态由 `TaskRuntime` 写入 —— `begin_step()` 写 `running`；`complete_step()` 写 `succeeded`；`fail_step()` 写 `failed`（可重试时退回 `pending` 并清空 `run_id`）；`recover()` 把 `running` 退回 `pending`。`ready` 是“依赖已满足、可被领取”的标记，`ready_steps()` 同时接受 `pending` 与 `ready`。

### 3.4 运行示例（含非法转换）

```python
from pyvdisk.core.records import (
    LIFECYCLE_TRANSITIONS, TASK_STATES, TASK_TERMINAL, TASK_TRANSITIONS,
    DeviceRecord, SchemaError, TaskRecord, TaskStep,
)
from pyvdisk.protocol.lifecycle import LifecycleError, transition, transition_table

print("finalized 出边:", LIFECYCLE_TRANSITIONS["finalized"], "| 任务终态:", TASK_TERMINAL)
print("状态表覆盖:", set(TASK_TRANSITIONS) == set(TASK_STATES))
print("active 的合法目标:", transition_table()["active"])

device = DeviceRecord(device_id="device.desktop.main", agent_id="agent.echo",
                      lifecycle="inactive", capabilities=["file.read"]).validate()
for target in ("active", "degraded", "recovering", "active", "inactive"):
    device = device.transition(target)
    print("device ->", device.lifecycle, "v", device.version)

for state, target in (("inactive", "recovering"), ("finalized", "active"), ("active", "active")):
    try:
        DeviceRecord(device_id="d", agent_id="a", lifecycle=state,
                     capabilities=[]).transition(target)
    except SchemaError as exc:
        print("ERR:", exc)

for state, target in (("created", "completed"), ("completed", "running"),
                      ("cancelled", "recovering"), ("waiting", "planned")):
    try:
        TaskRecord(agent_id="a", goal="g", status=state,
                   steps=[TaskStep(step_id="s1", capability="c")]).transition(target)
    except SchemaError as exc:
        print("ERR:", exc)

try:
    transition("finalized", "active")
except LifecycleError as exc:
    print("ERR:", exc)
```

输出：

```text
finalized 出边: set() | 任务终态: ('completed', 'failed', 'cancelled')
状态表覆盖: True
active 的合法目标: ['degraded', 'finalized', 'inactive']
device -> active v 2
device -> degraded v 3
device -> recovering v 4
device -> active v 5
device -> inactive v 6
ERR: illegal device transition inactive -> recovering
ERR: illegal device transition finalized -> active
ERR: illegal device transition active -> active
ERR: illegal task transition created -> completed
ERR: illegal task transition completed -> running
ERR: illegal task transition cancelled -> recovering
ERR: illegal task transition waiting -> planned
ERR: illegal node transition finalized -> active
```

---

## 4 Schema 校验

`pyvdisk/core/schema.py` 是刻意做小的 JSON-Schema 子集（纯标准库），供外部工具、线上契约与 CI 复用同一套判据。

### 4.1 三个入口

| 函数 | 签名 | 行为 |
|---|---|---|
| `validate` | `validate(instance, schema, path="$") -> List[str]` | 返回违规描述列表；空列表表示合法。**不抛异常**（除遇到未知 `type` 时把问题记成一条违规） |
| `validate_named` | `validate_named(name, instance) -> List[str]` | 按 `SCHEMAS[name]` 校验；`name` 不在表内抛 `KeyError("unknown schema: <name>")` |
| `schema_version` | `schema_version() -> int` | 返回 `SCHEMA_VERSION`（当前 `1`） |
| `lifecycle_table` | `lifecycle_table() -> Dict[str, List[str]]` | `{状态: 排序后的合法目标}`，与 `LIFECYCLE_TRANSITIONS` 同源 |

违规消息格式固定为 `$...: 原因`，例如 `$.steps[0].status: 'bogus' not in [...]`、`$.agent_id: required`、`$.event_seq: below minimum 0`。

`SCHEMAS` 的 11 个名字：

| 名字 | 对应对象 |
|---|---|
| `agent_identity` | `AgentIdentity` |
| `persona_state` | `PersonaState` |
| `intent_state` | `IntentState` |
| `device_record` | `DeviceRecord` |
| `memory_record` | `MemoryRecord` |
| `task_step` | `TaskStep` |
| `task_record` | `TaskRecord`（`steps.items` 递归为 `task_step`） |
| `run_attempt` | `RunAttempt` |
| `event_envelope` | `EventEnvelope` |
| `request_envelope` | `RequestEnvelope` |
| `response_envelope` | `ResponseEnvelope` |

`ActionGoal` / `ActionFeedback` / `ActionResult` 没有 JSON schema 条目：它们的契约写在 `validate()` 里（见 §5.4）。

### 4.2 支持的关键字子集

| 关键字 | 支持的行为 | 边界（必须知道） |
|---|---|---|
| `type` | `object`/`array`/`string`/`integer`/`number`/`boolean`/`null` | `bool` 不当作 `integer`/`number`（显式报 `got boolean`）；未知类型产出 `unsupported schema type <t>` |
| `required` | 缺失即报 `<path>.<name>: required` | 只检查键存在，不检查值 |
| `properties` | 逐字段递归校验；同时决定 `additionalProperties` 是否生效 | 未在 `properties` 声明的键依赖 `additionalProperties` |
| `enum` | `instance not in enum`（Python `in`，不是子串匹配） | 元素必须可哈希比较 |
| `minLength` | 仅对 `str` 生效 | 没有 `maxLength` |
| `minimum` / `maximum` | 对 `int`/`float` 生效 | 无 `exclusiveMinimum` |
| `items` | 仅当是 `dict` 时逐元素递归 | 无 `prefixItems`、`uniqueItems` |
| `additionalProperties` | 仅当 `is False` **且** `properties` 非空时报 `unexpected property` | 空 `properties` + `additionalProperties: false` 不会拦截任何键 |

**不支持**：`$ref`、`allOf`/`anyOf`/`oneOf`、`pattern`、`format`、`multipleOf`、`maxItems`、`dependentRequired`。需要这些时用 `CapabilitySpec.input_schema` + `CapabilityRegistry.validate_input()`，或在对象自己的 `validate()` 里写代码。

### 4.3 可选字段为 `None` 的语义

- 对象里**可选**字段显式写 `None`，视为“缺省”而不是类型错误：`validate` 直接跳过该字段（`value is None and name not in required` 分支）。
- **必填**字段写 `None` 会进入类型校验，报“期望类型，得到 NoneType”。
- 因此 `records` 层的 `to_dict()`（含 `None`）与 `envelopes` 层的 `to_dict()`（丢 `None`）都能通过同一套 schema；线上传输用后者，`absent` 与 `null` 不混用。

### 4.4 运行示例

```python
from pyvdisk.core import schema
from pyvdisk.core.records import TaskStep

print(schema.schema_version(), len(schema.SCHEMAS))

step = TaskStep(step_id="s1", capability="file.read")
payload = step.to_dict()
print("target_device:", payload["target_device"])
print("step 合法:", schema.validate_named("task_step", payload))

print("缺必填:", schema.validate_named("memory_record", {"agent_id": "a"}))
print("枚举越界:", schema.validate_named(
    "task_step", {**payload, "status": "sleeping"}))
print("多余字段:", schema.validate_named("task_step", {**payload, "extra": 1}))
print("必填为 None:", schema.validate_named(
    "memory_record", {"agent_id": "a", "memory_id": "m", "type": "semantic",
                      "subject": "user", "predicate": "prefers", "object": "x",
                      "content": None, "confidence": 0.5}))
print("嵌套路径:", schema.validate_named("task_record", {
    "agent_id": "a", "task_id": "t", "goal": "g", "status": "created",
    "steps": [{"step_id": "s1", "capability": "c", "status": "bogus"}]}))

print("整数不认 bool:", schema.validate(True, {"type": "integer"}))
print("数值越界:", schema.validate(-1, {"type": "integer", "minimum": 0}))
print("枚举:", schema.validate("x", {"type": "string", "enum": ["a", "b"]}))
print("数组元素:", schema.validate(["a", 1], {"type": "array", "items": {"type": "string"}}))
print("additionalProperties 生效:", schema.validate(
    {"x": 1}, {"type": "object", "properties": {"y": {"type": "integer"}},
               "additionalProperties": False}))
print("additionalProperties 空 properties 不生效:", schema.validate(
    {"x": 1}, {"type": "object", "properties": {}, "additionalProperties": False}))
print("未知 type:", schema.validate(1, {"type": "bogus"}))

try:
    schema.validate_named("nope", {})
except KeyError as exc:
    print("ERR:", exc)

print("lifecycle_table.active:", schema.lifecycle_table()["active"])
```

输出：

```text
1 11
target_device: None
step 合法: []
缺必填: ['$.memory_id: required', '$.type: required', '$.subject: required', '$.predicate: required', '$.object: required', '$.content: required', '$.confidence: required']
枚举越界: ["$.status: 'sleeping' not in ['pending', 'ready', 'running', 'waiting', 'succeeded', 'failed', 'skipped', 'cancelled']"]
多余字段: ['$.extra: unexpected property']
必填为 None: ['$.content: expected string, got NoneType']
嵌套路径: ["$.steps[0].status: 'bogus' not in ['pending', 'ready', 'running', 'waiting', 'succeeded', 'failed', 'skipped', 'cancelled']"]
整数不认 bool: ['$: expected integer, got boolean']
数值越界: ['$: below minimum 0']
枚举: ["$: 'x' not in ['a', 'b']"]
数组元素: ['$[1]: expected string, got int']
additionalProperties 生效: ['$.x: unexpected property']
additionalProperties 空 properties 不生效: []
未知 type: ['$: unsupported schema type bogus']
ERR: 'unknown schema: nope'
lifecycle_table.active: ['degraded', 'finalized', 'inactive']
```

---

## 5 消息信封

`pyvdisk/protocol/envelopes.py`。所有信封：

- `validate()` 先跑 `validate_named(...)`，违规抛 `EnvelopeError`，消息形如 `RequestEnvelope invalid: <前 3 条违规>; ... (+N more)`。
- `to_dict()` 丢弃 `None` 字段（`absent` 而非 `null`）。
- `wire()` 输出紧凑规范 JSON（键排序、无空格、UTF-8），`unwire()` 接受 `bytes` 或 `str`。
- `from_dict()` 拒绝未知字段（`got unknown fields: ...`）。

### 5.1 `EventEnvelope`：已经发生的事实

| 字段名 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `event_id` | `str` | 是 | 非空；幂等键，重复 `event_id` 不消耗新序号 |
| `sequence` | `int` | 是 | `>= 0`；**按 `source_node`（事件总线实现为按 topic）递增**，`next_sequence(current) = current + 1` |
| `topic` | `str` | 是 | 非空，见 §6 |
| `type` | `str` | 是 | 非空，如 `task.step.succeeded` |
| `source_node` | `str` | 是 | 非空；产生事件的节点 |
| `agent_id` | `str` | 是 | 非空 |
| `device_id` / `task_id` / `step_id` / `causation_id` | `Optional[str]` | 否 | 默认 `None`；`causation_id` 指向上游事件或请求 |
| `timestamp_ns` | `int` | 否 | 默认当前纳秒 |
| `payload` | `Dict[str, Any]` | 否 | 默认 `{}`；必须是对象 |
| `schema_version` | `int` | 否 | 默认 `1` |

### 5.2 `RequestEnvelope`：一次有界请求

| 字段名 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `request_id` | `str` | 是 | 非空 |
| `capability` | `str` | 是 | 非空，如 `file.read` |
| `agent_id` | `str` | 是 | 非空 |
| `device_id` / `task_id` / `step_id` / `run_id` | `Optional[str]` | 否 | 默认 `None` |
| `input` | `Dict[str, Any]` | 否 | 默认 `{}` |
| `context_version` | `int` | 否 | 默认 `0`，必须 `>= 0`；调用方推理所依据的上下文版本，陈旧可被拒 |
| `deadline_ns` | `Optional[int]` | 否 | 默认 `None`（永不过期）；`expired(now_ns)` 判断 |
| `idempotency_key` | `Optional[str]` | 否 | 默认 `None`；设备侧折叠重试 |
| `schema_version` | `int` | 否 | 默认 `1` |

### 5.3 `ResponseEnvelope`：一次请求的终局

`RESPONSE_STATUSES = ("completed", "failed", "cancelled", "rejected")`，四种都是终态。

| 字段名 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `request_id` | `str` | 是 | 非空 |
| `status` | `str` | 是 | 枚举同上，默认 `"completed"` |
| `output` | `Dict[str, Any]` | 否 | 默认 `{}` |
| `observations` | `List[Dict[str, Any]]` | 否 | 默认 `[]`；元素必须是对象 |
| `artifacts` | `List[str]` | 否 | 默认 `[]`；元素必须是字符串 |
| `error` | `Optional[Dict[str, Any]]` | 否 | `failed`/`rejected` 时通常是 `{"code": ..., "message": ...}` |
| `metrics` | `Dict[str, Any]` | 否 | 默认 `{}`，如 `{"duration_ms": 42.0}` |
| `event_seq` | `int` | 否 | `>= 0`，默认 `0`；响应方已到达的源序号 |
| `device_id` | `Optional[str]` | 否 | 默认 `None` |

属性/工厂：`ok`（`status == "completed"`）、`ok_response(request_id, output=None, **kw)`、`failed_response(request_id, code, message, **kw)`、`rejected_response(request_id, reason, **kw)`。

### 5.4 Action 三件套

| 类 | 字段 | 校验要点 |
|---|---|---|
| `ActionGoal` | `goal_id`、`action`、`agent_id`、`task_id`、`step_id`、`target_device`、`input`、`deadline_ns` | `goal_id`/`action`/`agent_id` 非空；`input` 是对象；`deadline_ns` 为 `int` 或 `None`；`expired(now_ns)` |
| `ActionFeedback` | `goal_id`、`status`、`progress`、`checkpoint`、`message` | `goal_id`/`status` 非空；`progress` 必须是 `0.0..1.0` 的数（`bool` 被拒） |
| `ActionResult` | `goal_id`、`status`、`result`、`error`、`checkpoint` | `status` ∈ `ACTION_RESULT_STATUSES = ("succeeded","failed","cancelled")`；`status == "failed"` 必须带 `error` 对象；`result` 是对象 |

### 5.5 运行示例：三类信封 + 线上格式

```python
from pyvdisk.protocol.envelopes import (
    ActionFeedback, ActionGoal, ActionResult, EnvelopeError, EventEnvelope,
    RequestEnvelope, ResponseEnvelope, make_event, make_request, next_sequence,
)

event = make_event(
    topic="/agent/task/progress", type="task.step.succeeded",
    source_node="device.desktop.main", agent_id="agent.echo",
    payload={"step_id": "s1", "status": "succeeded"},
    sequence=next_sequence(0), device_id="device.desktop.main",
    task_id="task-001", causation_id="req-001",
)
print(event.sequence, event.event_id.startswith("evt-"))
wire = event.wire()
print(type(wire).__name__, wire[:60])
print("往返一致:", EventEnvelope.unwire(wire) == event)

generated = make_request("file.read", "agent.echo", {"path": "/home/desktop/report.md"},
                       device_id="device.desktop.main", task_id="task-001",
                       step_id="s1", run_id="run-001", context_version=3,
                       idempotency_key="task-001/s1/1")
print("make_request 生成 ID:", generated.request_id.startswith("req-"))

request = RequestEnvelope(
    request_id="req-001", capability="file.read", agent_id="agent.echo",
    device_id="device.desktop.main", task_id="task-001", step_id="s1",
    run_id="run-001", input={"path": "/home/desktop/report.md"},
    context_version=3, idempotency_key="task-001/s1/1",
).validate()
print(request.to_dict())
print("无 deadline 永不过期:", request.expired(now_ns=10**18))

response = ResponseEnvelope.ok_response(
    request.request_id, {"chars": 1200},
    artifacts=["/.tasks/records/task-001/s1.md"], event_seq=184)
print(response.ok, response.to_dict())
print(ResponseEnvelope.failed_response("req-2", "io_error", "permission denied").error)
print(ResponseEnvelope.rejected_response("req-3", "stale context",
                                         code="stale_context").status)

try:
    RequestEnvelope(request_id="r", capability="", agent_id="a").validate()
except EnvelopeError as exc:
    print("ERR:", exc)

goal = ActionGoal(goal_id="goal-1", action="/browser/extract_table",
                  agent_id="agent.echo", task_id="task-001", step_id="s2",
                  target_device="device.desktop.main",
                  input={"url": "https://example.com/report"}).validate()
print(goal.to_dict())

feedback = ActionFeedback(goal_id="goal-1", progress=0.4,
                          checkpoint="table/rows", message="已抓取 40%").validate()
print(feedback.to_dict())

result = ActionResult(goal_id="goal-1", status="succeeded",
                      result={"rows": 120}, checkpoint="table/done").validate()
print(result.ok, result.to_dict())

for bad in (lambda: ActionFeedback(goal_id="g", progress=1.5).validate(),
            lambda: ActionResult(goal_id="g", status="failed").validate(),
            lambda: ActionResult(goal_id="", status="succeeded").validate()):
    try:
        bad()
    except EnvelopeError as exc:
        print("ERR:", exc)
```

输出：

```text
1 True
bytes b'{"agent_id":"agent.echo","causation_id":"req-001","device_id'
往返一致: True
make_request 生成 ID: True
{'request_id': 'req-001', 'capability': 'file.read', 'agent_id': 'agent.echo', 'device_id': 'device.desktop.main', 'task_id': 'task-001', 'step_id': 's1', 'run_id': 'run-001', 'input': {'path': '/home/desktop/report.md'}, 'context_version': 3, 'idempotency_key': 'task-001/s1/1', 'schema_version': 1}
无 deadline 永不过期: False
True {'request_id': 'req-001', 'status': 'completed', 'output': {'chars': 1200}, 'observations': [], 'artifacts': ['/.tasks/records/task-001/s1.md'], 'metrics': {}, 'event_seq': 184, 'schema_version': 1}
{'code': 'io_error', 'message': 'permission denied'}
rejected
ERR: RequestEnvelope invalid: $.capability: shorter than minLength 1
{'goal_id': 'goal-1', 'action': '/browser/extract_table', 'agent_id': 'agent.echo', 'task_id': 'task-001', 'step_id': 's2', 'target_device': 'device.desktop.main', 'input': {'url': 'https://example.com/report'}}
{'goal_id': 'goal-1', 'status': 'running', 'progress': 0.4, 'checkpoint': 'table/rows', 'message': '已抓取 40%'}
True {'goal_id': 'goal-1', 'status': 'succeeded', 'result': {'rows': 120}, 'checkpoint': 'table/done'}
ERR: ActionFeedback.progress must be within [0.0, 1.0], got 1.5
ERR: ActionResult.status 'failed' requires an error object
ERR: ActionResult.goal_id must be a non-empty string
```

### 5.6 最小 JSON 形态

事件：

```json
{"agent_id":"agent.echo","causation_id":"req-001","device_id":"device.desktop.main","event_id":"evt-1","payload":{"status":"succeeded"},"schema_version":1,"sequence":1,"source_node":"device.desktop.main","task_id":"task-001","timestamp_ns":1700000000000000000,"topic":"/agent/task/progress","type":"task.step.succeeded"}
```

请求：

```json
{"schema_version":1,"request_id":"req-001","capability":"file.read","agent_id":"agent.echo","device_id":"device.desktop.main","task_id":"task-001","step_id":"s1","run_id":"run-001","input":{"path":"/home/desktop/report.md"},"context_version":3,"idempotency_key":"task-001/s1/1"}
```

响应：

```json
{"schema_version":1,"request_id":"req-001","status":"completed","output":{"chars":1200},"observations":[],"artifacts":["/.tasks/records/task-001/s1.md"],"metrics":{"duration_ms":42.5},"event_seq":184,"device_id":"device.desktop.main"}
```

Goal / Feedback / Result：

```json
{"goal_id":"goal-1","action":"/browser/extract_table","agent_id":"agent.echo","task_id":"task-001","step_id":"s2","target_device":"device.desktop.main","input":{"url":"https://example.com/report"}}
{"goal_id":"goal-1","status":"running","progress":0.4,"checkpoint":"table/rows","message":"已抓取 40%"}
{"goal_id":"goal-1","status":"succeeded","result":{"rows":120},"checkpoint":"table/done"}
```

### 5.7 幂等窗口 `DedupeWindow`

| 成员 | 说明 |
|---|---|
| `DedupeWindow(capacity=4096)` | `capacity` 必须是 `>= 1` 的 `int`，否则 `EnvelopeError` |
| `seen(key)` | 只查询，不记录 |
| `add(key)` | 首次返回 `True`，重复返回 `False`；超过容量按插入顺序淘汰最旧 |
| `len(window)` / `key in window` | 当前窗口大小与包含判断 |

---

## 6 Topic 与 QoS

主题与投递保证由 `pyvdisk/protocol/topics.py` 单一裁定：逻辑名 → 总线路径 → `QoS`。`{device_id}` 是占位符，由 `topics_for_device()` 替换为具体设备。

### 6.1 `QoS` 字段

| 字段 | 类型 | 默认 | 含义 |
|---|---|---|---|
| `reliable` | `bool` | `False` | broker 确认/重试，不静默丢消息 |
| `durable` | `bool` | `False` | 落盘，broker 重启后仍在 |
| `ordered` | `bool` | `False` | 保持单发布者顺序 |
| `replayable` | `bool` | `False` | 晚订阅者可读历史 |
| `bounded` | `bool` | `False` | 队列有上限，溢出丢最旧 |
| `max_queue` | `Optional[int]` | `None` | 上限条数；给出时必须 `>= 1`，否则 `ValueError` |

`QoS.best_effort` 是派生属性：`not reliable`。

### 6.2 主题表（`TOPICS` + `TOPIC_QOS`）

| 逻辑名 | 路径 | reliable | durable | ordered | replayable | max_queue |
|---|---|---|---|---|---|---|
| `agent_events` | `/agent/events` | 是 | 是 | 是 | 是 | 无上限 |
| `task_progress` | `/agent/task/progress` | 是 | 否 | 是 | 是 | 无上限 |
| `device_status` | `/device/status` | 否 | 否 | 否 | 否 | `8` |
| `memory_observations` | `/memory/observations` | 是 | 否 | 是 | 否 | `64` |
| `memory_writes` | `/memory/writes` | 是 | 是 | 是 | 是 | 无上限 |
| `audit` | `/agent/audit` | 是 | 是 | 是 | 是 | 无上限 |
| `device_screen` | `/device/{device_id}/screen` | 否 | 否 | 否 | 否 | `4` |
| `device_voice` | `/device/{device_id}/voice` | 否 | 否 | 是 | 否 | `8` |
| `robot_pose` | `/robot/{device_id}/pose` | 否 | 否 | 否 | 否 | `4` |

三条值得记住的取舍（与 `AGENT_CORE_EVOLUTION.md` §12.7 的 QoS 分组一致）：

- **可重建性优先**：`agent_events`、`memory_writes`、`audit` 是 `durable + replayable` —— 丢掉一条就重建不出状态。
- **进度可重算**：`task_progress` 可回放但不落盘，因为任务状态本身在 `TaskStore` 里。
- **高频信号只留最新几帧**：`device_screen`、`robot_pose`、`device_status` 是 best effort + 有界，`max_queue` 分别 `4`、`4`、`8`。

`EventBus(capacity=...)` 的 `capacity`（默认 `100_000`）是**单个总线进程内的事件条数上限**，与上表的 `max_queue` 不是同一个东西：前者约束已进总线的事件存储，后者约束某个主题在传输层的排队。

### 6.3 函数

| 函数 | 行为 |
|---|---|
| `topic_for(name)` | 逻辑名 → 路径；未知抛 `KeyError("unknown topic: '<name>'")` |
| `qos_for(name)` | 逻辑名 → `QoS`；未知抛 `KeyError` |
| `topics_for_device(device_id)` | 全部路径做 `{device_id}` 替换；`device_id` 为空、含 `/` 或空白抛 `ValueError` |

服务与动作端点沿用 §5 的信封，不单独设 topic：

| 端点 | 形态 | 超时 | 幂等 |
|---|---|---|---|
| `/capability/register` | Service（`RequestEnvelope`） | `deadline_ns` | 同 `(name, device_id)` 覆盖注册 |
| `/memory/recall`、`/task/query` | Service | `deadline_ns` | 读操作 |
| `/context/compile` | Service | `deadline_ns` | 同指纹复用 `context_version` |
| `/device/heartbeat` | Service | `deadline_ns` | 覆盖写，幂等 |
| `/browser/extract_table`、`/robot/navigate`、`/report/generate`、`/message/wait_reply` | Action（`ActionGoal` → `ActionFeedback*` → `ActionResult`） | `ActionGoal.deadline_ns` | `goal_id` + `checkpoint` |

### 6.4 运行示例：主题表、QoS、逐设备路径、事件总线、去重窗口、离线队列、分帧

```python
from pyvdisk.core.events import EventBus, EventError
from pyvdisk.device.remote import OfflineQueue, PendingItem, RemoteDeviceError
from pyvdisk.device.transport import HEADER_SIZE, FramedJSONCodec, LoopbackTransport
from pyvdisk.protocol.envelopes import DedupeWindow
from pyvdisk.protocol.topics import (
    TOPIC_NAMES, TOPICS, QoS, qos_for, topic_for, topics_for_device,
)

print("主题数:", len(TOPIC_NAMES))
for name in TOPIC_NAMES:
    qos = qos_for(name)
    print("%-20s %-28s reliable=%-5s durable=%-5s ordered=%-5s replay=%-5s max_queue=%s" % (
        name, TOPICS[name], qos.reliable, qos.durable, qos.ordered,
        qos.replayable, qos.max_queue))

print("任务进度路径:", topic_for("task_progress"))
print("best_effort:", qos_for("device_screen").best_effort, qos_for("audit").best_effort)
print("逐设备路径:", topics_for_device("device.desktop.main")["device_screen"])

for bad in (lambda: topic_for("nope"), lambda: qos_for("nope"),
            lambda: topics_for_device(""), lambda: topics_for_device("a/b"),
            lambda: QoS(max_queue=0)):
    try:
        bad()
    except (KeyError, ValueError) as exc:
        print("ERR:", type(exc).__name__, exc)

class Backend:
    def __init__(self): self.data = {}
    def get(self, key): return self.data.get(key)
    def set(self, key, value): self.data[key] = value

backend = Backend()
bus = EventBus(backend=backend, capacity=1000)
e1 = bus.append(topic_for("task_progress"), "task.created", "agent.core", "agent.echo",
                {"goal": "读取桌面报告"}, task_id="task-001")
e2 = bus.append(topic_for("task_progress"), "task.step.started", "device.desktop.main",
                "agent.echo", {"step_id": "s1"}, task_id="task-001", step_id="s1",
                causation_id=e1.event_id)
print("序号:", e1.sequence, e2.sequence, bus.last_seq("/agent/task/progress"))

print("重放 event_id 不消耗序号:", bus.append(
    "/agent/task/progress", "task.created", "agent.core", "agent.echo",
    event_id=e1.event_id) is e1)
print("after_seq=1:", [ev.sequence for ev in bus.read("/agent/task/progress", after_seq=1)])
seen = []
print("replay 条数:", bus.replay("/agent/task/progress", seen.append),
      [ev.type for ev in seen])
print("连续性:", bus.verify(), "总数:", bus.count(), "按 id:", bus.by_id(e2.event_id).sequence)
print("截断前 1 条:", bus.truncate("/agent/task/progress", 1),
      "剩余 last_seq:", bus.last_seq("/agent/task/progress"))
print("重建后 last_seq:", EventBus(backend=backend).last_seq("/agent/task/progress"))

try:
    bus.append("", "x", "n", "a")
except EventError as exc:
    print("ERR:", exc)

window = DedupeWindow(capacity=2)
print("去重:", window.add("k1"), window.add("k1"), window.add("k2"), window.add("k3"),
      len(window), "k1" in window)

queue = OfflineQueue(max_items=2)
for index in range(3):
    queue.enqueue(PendingItem(kind="observation", payload={"sequence": index},
                              created_at_ns=index, sequence=index))
print("离线队列:", len(queue), "dropped:", queue.dropped,
      [item.sequence for item in queue.peek_all()])
print("drain(1):", [item.sequence for item in queue.drain(1)], "剩余:", len(queue))

try:
    queue.enqueue(PendingItem(kind="bogus", payload={}, created_at_ns=0))
except RemoteDeviceError as exc:
    print("ERR:", exc)

client, server = LoopbackTransport().pair()
frame = FramedJSONCodec.encode({"request_id": "req-1", "capability": "file.read"})
client.send(frame)
print("帧长:", HEADER_SIZE, len(frame), "对端收到:", server.recv() == frame)
print("解码:", FramedJSONCodec.decode(frame))
print("半帧:", FramedJSONCodec.decode(frame[:6])[0])
```

输出：

```text
主题数: 9
agent_events         /agent/events                reliable=True  durable=True  ordered=True  replay=True  max_queue=None
task_progress        /agent/task/progress         reliable=True  durable=False ordered=True  replay=True  max_queue=None
device_status        /device/status               reliable=False durable=False ordered=False replay=False max_queue=8
memory_observations  /memory/observations         reliable=True  durable=False ordered=True  replay=False max_queue=64
memory_writes        /memory/writes               reliable=True  durable=True  ordered=True  replay=True  max_queue=None
audit                /agent/audit                 reliable=True  durable=True  ordered=True  replay=True  max_queue=None
device_screen        /device/{device_id}/screen   reliable=False durable=False ordered=False replay=False max_queue=4
device_voice         /device/{device_id}/voice    reliable=False durable=False ordered=True  replay=False max_queue=8
robot_pose           /robot/{device_id}/pose      reliable=False durable=False ordered=False replay=False max_queue=4
任务进度路径: /agent/task/progress
best_effort: True False
逐设备路径: /device/device.desktop.main/screen
ERR: KeyError "unknown topic: 'nope'"
ERR: KeyError "unknown topic: 'nope'"
ERR: ValueError device_id must be a non-empty string
ERR: ValueError device_id must not contain '/' or whitespace: 'a/b'
ERR: ValueError max_queue must be a positive int or None
序号: 1 2 2
重放 event_id 不消耗序号: True
after_seq=1: [2]
replay 条数: 2 ['task.created', 'task.step.started']
连续性: True 总数: 2 按 id: 2
截断前 1 条: 1 剩余 last_seq: 2
重建后 last_seq: 2
ERR: topic must be a non-empty string
去重: True False True True 2 False
离线队列: 2 dropped: 1 [1, 2]
drain(1): [1] 剩余: 1
ERR: PendingItem.kind must be one of request, observation, heartbeat, ack, got 'bogus'
帧长: 4 51 对端收到: True
解码: ({'capability': 'file.read', 'request_id': 'req-1'}, b'')
半帧: None
```

已知边界：`truncate()` 之后每个 topic 的“已截断水位”（floor）只存在于进程内，没有写进后端；重启后 `EventBus.verify()` 会用 `range(1, n+1)` 重新比对而返回 `False`。需要重启后仍可验证，就不要对可回放 topic 做 `truncate()`。

## 7 Task → Step → Run

### 7.1 三层模型

| 层 | 对象 | 生命周期 | 谁写 | 持久化键 |
|---|---|---|---|---|
| Task | `TaskRecord` | `created → planned → running → (waiting/recovering) → completed/failed/cancelled` | `TaskRuntime.plan/start/complete/fail/cancel` | `CoreState.TASKS_KEY`（`TaskStore.save_task`） |
| Step | `TaskStep` | `pending → running → succeeded/failed`，失败可退回 `pending` 重试 | `TaskRuntime.begin_step/complete_step/fail_step/recover` | 内嵌在 `TaskRecord.steps` |
| Run | `RunAttempt` | `running → succeeded/failed`（终态）；`pending` 仅作初值 | `TaskRuntime` 各步 | `CoreState.RUNS_KEY`（`TaskStore.save_run`） |

不变式（`TaskRuntime` 强制）：

1. **状态只经 `TaskRecord.transition()`**：非法边转成 `TaskRuntimeError`，且已存任务不被修改（先校验后落库）。
2. **`begin_step` 按 `idempotency_key` 幂等**：同一 key 重放返回既有 `RunAttempt`，不新增尝试。
3. **`fail_step(retry=True)` 的重试条件是 `step.attempts <= step.max_retries`**，满足则 Step 退回 `pending` 并清空 `run_id`；否则 Step 变 `failed` 并让任务 `failed`。
4. **`complete_step` 在全部 Step 为 `succeeded`/`skipped` 时自动把任务标 `completed`**。
5. **`recover()` 把所有 `running` 的 Run 标 `failed`、`error_ref="interrupted"`**，对应 Step 退回 `pending`，`attempts` 不重置。

### 7.2 一次完整执行（状态变化已在注释中标出）

```python
from pyvdisk.core.records import TaskStep
from pyvdisk.runtime.tasks import InMemoryTaskStore, TaskRuntime, TaskRuntimeError

store = InMemoryTaskStore()
runtime = TaskRuntime(store)

task = runtime.create_task(
    agent_id="agent.echo", goal="读取桌面报告并摘要",
    steps=[
        TaskStep(step_id="s1", capability="file.read",
                 target_device="device.desktop.main",
                 input={"path": "/home/desktop/report.md"}),
        TaskStep(step_id="s2", capability="text.summarize",
                 depends_on=["s1"], max_retries=2),
    ],
    priority=80,
)
print("create:", task.status, task.version, task.source_event,
      [s.step_id for s in runtime.ready_steps(task.task_id)])

print("plan:", runtime.plan(task.task_id).status)
print("start:", runtime.start(task.task_id).status)

run = runtime.begin_step(task.task_id, "s1", idempotency_key="%s/s1/1" % task.task_id)
print("begin_step:", run.status, run.attempt, run.device_id,
      len(runtime.runs(task.task_id)))
print("幂等重放:", runtime.begin_step(task.task_id, "s1",
      idempotency_key="%s/s1/1" % task.task_id).run_id == run.run_id)

runtime.complete_step(task.task_id, "s1",
                      output_ref="/.tasks/records/%s/s1.md" % task.task_id)
print("complete_step:", runtime.snapshot(task.task_id)["ready_steps"],
      runtime.get(task.task_id).step("s1").status)

runtime.begin_step(task.task_id, "s2")
runtime.fail_step(task.task_id, "s2", error_ref="model.timeout")
after_fail = runtime.get(task.task_id)
print("可重试失败:", after_fail.status, after_fail.step("s2").status,
      after_fail.step("s2").attempts, after_fail.step("s2").run_id)

runtime.begin_step(task.task_id, "s2")
runtime.complete_step(task.task_id, "s2",
                      output_ref="/.tasks/records/%s/s2.md" % task.task_id)
final = runtime.get(task.task_id)
print("收口:", final.status, final.source_event, final.version)
print("runs:", [(r.step_id, r.status, r.attempt) for r in runtime.runs(task.task_id)])

try:
    runtime.begin_step(task.task_id, "s1")
except TaskRuntimeError as exc:
    print("ERR:", str(exc).startswith("task '"),
          str(exc).endswith("is completed, expected running"))

# 崩溃恢复
rt2 = TaskRuntime(InMemoryTaskStore())
t2 = rt2.create_task("agent.echo", "崩溃恢复",
                     [TaskStep(step_id="s1", capability="file.read")])
rt2.plan(t2.task_id); rt2.start(t2.task_id)
rt2.begin_step(t2.task_id, "s1")
print("崩溃前:", rt2.get(t2.task_id).status, rt2.get(t2.task_id).step("s1").status)
rt2.recover(t2.task_id)
print("恢复后:", rt2.get(t2.task_id).status, rt2.get(t2.task_id).step("s1").status,
      [(r.status, r.error_ref) for r in rt2.runs(t2.task_id)])
print("可再次领取:", [s.step_id for s in rt2.ready_steps(t2.task_id)])
```

输出：

```text
create: created 1 task.create ['s1']
plan: planned
start: running
begin_step: running 1 device.desktop.main 1
幂等重放: True
complete_step: ['s2'] succeeded
可重试失败: running pending 1 None
收口: completed task.auto_complete 10
runs: [('s1', 'succeeded', 1), ('s2', 'failed', 1), ('s2', 'succeeded', 2)]
ERR: True True
崩溃前: running running
恢复后: running pending [('failed', 'interrupted')]
可再次领取: ['s1']
```

### 7.3 恢复与幂等的边界

| 场景 | 行为 |
|---|---|
| `begin_step` 同一 `idempotency_key` | 返回既有 Run，不新增 `RunAttempt`，不改 `step.attempts` |
| `begin_step` 未给 key | 每次调用都是新尝试（`attempt = step.attempts + 1`），重复调用会累加 |
| `complete_step` / `fail_step` 遇到非 `running` 的 Step | `TaskRuntimeError`（`step 's1' is pending, expected running`） |
| `fail_step(retry=False)` | 直接 Step `failed` + 任务 `failed` |
| `recover()` 遇到 `created`/`planned`/`completed`/`cancelled` | `TaskRuntimeError("cannot recover task in state '...'")` |
| `snapshot()` | `step_counts` / `run_counts` 覆盖全部枚举值，缺项补 0 |

---

### 7.4 Dispatcher：把任务图跑在 Transport 上

`pyvdisk/runtime/dispatch.py` 是 `TaskRuntime` 之上的驱动层：按 `ready_steps()` 取步骤，构造 `RequestEnvelope`，经 `Transport.call()` 发给设备，再按响应调用 `complete_step`/`fail_step`。

| 成员 | 行为 |
|---|---|
| `Dispatcher(runtime, transport, resolver=None, event_sink=None)` | `runtime` 必须能提供 `get/plan/start/begin_step/complete_step/fail_step/recover/cancel/ready_steps`；`transport` 必须暴露 `call(request)`，否则 `DispatchError` |
| `dispatch_step(task_id, step_id)` | 只跑一次尝试；任务处于 `created`/`planned`/`waiting` 时自动 `plan`+`start`；已终态或步骤已 `succeeded`/`skipped` 时返回 `steps_executed=0` |
| `run_until_blocked(task_id, max_steps=100)` | 循环派发就绪步骤直到任务终态或无就绪步骤；超过 `max_steps` 抛 `DispatchError` |
| `resume(task_id, max_steps=100)` | 先 `runtime.recover()`，再 `run_until_blocked()`；只接受 `running`/`failed`/`recovering` |
| `cancel(task_id)` | 经 runtime 置 `cancelled`；已终态（非 `cancelled`）抛 `DispatchError` |
| `CapabilityResolver(default_device=None)` | `register(capability, device_id)` 建立能力→设备路由（后注册覆盖前注册）；`step.target_device` 永远优先，其次路由表，最后 `default_device` |

`DispatchResult` 字段：`task_id`、`status`（`RESULT_STATUSES = ("completed", "running", "failed", "blocked", "cancelled")`）、`steps_executed`、`last_error`、`runs`（本次涉及的 `run_id` 列表）。

幂等键格式固定为 `"{task_id}:{step_id}:{attempt+1}"`；重放时 `begin_step` 返回已结算的 Run，`dispatch_step` 直接返回 `steps_executed=0`，不会再调一次 `transport.call()`。

事件（`event_sink(name, payload)`，payload 含 `task_id`/`step_id`/`run_id`）：`step.started`、`step.completed`、`step.failed`、`task.completed`、`task.failed`、`task.cancelled`。`event_sink` 抛异常会被吞掉，不影响派发。

```python
from pyvdisk.core.records import TaskStep
from pyvdisk.runtime.dispatch import CapabilityResolver, Dispatcher, DispatchError
from pyvdisk.runtime.tasks import InMemoryTaskStore, TaskRuntime


class EchoTransport:
    """把请求当调用：记录调用，按 capability 返回固定响应。"""

    def __init__(self, fail_capability=None):
        self.calls = []
        self.fail_capability = fail_capability

    def call(self, request):
        self.calls.append((request.capability, request.idempotency_key,
                           request.context_version, request.deadline_ns))
        if self.fail_capability and request.capability == self.fail_capability:
            return {"request_id": request.request_id, "status": "failed",
                    "error": {"code": "boom", "message": "processing failed"},
                    "event_seq": 3}
        return {"request_id": request.request_id, "status": "completed",
                "output": {"chars": 1200},
                "artifacts": ["/.tasks/records/%s/%s.md" % (request.task_id, request.step_id)],
                "event_seq": 2}


runtime = TaskRuntime(InMemoryTaskStore())
resolver = CapabilityResolver(default_device="device.desktop.main")
resolver.register("text.summarize", "device.local.main")
events = []
transport = EchoTransport()
dispatcher = Dispatcher(runtime, transport, resolver=resolver,
                        event_sink=lambda name, payload: events.append(name))

task = runtime.create_task("agent.echo", "读取桌面报告并摘要", [
    TaskStep(step_id="s1", capability="file.read", input={"path": "/home/desktop/report.md"}),
    TaskStep(step_id="s2", capability="text.summarize", depends_on=["s1"]),
])
print("初始:", runtime.get(task.task_id).status)
print("就绪:", [s.step_id for s in runtime.ready_steps(task.task_id)])

one = dispatcher.dispatch_step(task.task_id, "s1")
print("dispatch_step:", one.status, one.steps_executed, len(one.runs), one.last_error)
print("步骤状态:", runtime.get(task.task_id).step("s1").status)
print("事件:", events)
print("调用的设备能力:", [(c[0], c[1].split(":")[-1]) for c in transport.calls])

whole = dispatcher.run_until_blocked(task.task_id)
print("run_until_blocked:", whole.status, whole.steps_executed, len(whole.runs))
print("最终:", runtime.get(task.task_id).status, "事件序列:", events)
print("设备解析:", dispatcher._resolve_device(TaskStep(step_id="x", capability="text.summarize")))

# 失败 → 重试 → 耗尽
runtime2 = TaskRuntime(InMemoryTaskStore())
t2 = runtime2.create_task("agent.echo", "失败重试", [
    TaskStep(step_id="s1", capability="file.read", max_retries=1)])
d2 = Dispatcher(runtime2, EchoTransport(fail_capability="file.read"))
first_try = d2.dispatch_step(t2.task_id, "s1")
print("失败1:", first_try.status, first_try.last_error,
      runtime2.get(t2.task_id).step("s1").status)
second_try = d2.dispatch_step(t2.task_id, "s1")
print("失败2:", second_try.status, runtime2.get(t2.task_id).status)
print("runs:", [(r.attempt, r.status, r.error_ref) for r in runtime2.runs(t2.task_id)])

# 取消
runtime3 = TaskRuntime(InMemoryTaskStore())
t3 = runtime3.create_task("agent.echo", "取消", [TaskStep(step_id="s1", capability="file.read")])
print("cancel:", Dispatcher(runtime3, EchoTransport()).cancel(t3.task_id).status)

try:
    dispatcher.cancel(task.task_id)
except DispatchError as exc:
    print("ERR:", str(exc).startswith("task '"), str(exc).endswith("is already completed"))
```

输出：

```text
初始: created
就绪: ['s1']
dispatch_step: running 1 1 None
步骤状态: succeeded
事件: ['step.started', 'step.completed']
调用的设备能力: [('file.read', '1')]
run_until_blocked: completed 1 1
最终: completed 事件序列: ['step.started', 'step.completed', 'step.started', 'step.completed', 'task.completed']
设备解析: device.local.main
失败1: running boom: processing failed pending
失败2: failed failed
runs: [(1, 'failed', 'boom: processing failed'), (2, 'failed', 'boom: processing failed')]
cancel: cancelled
ERR: True True
```

## 8 设备注册与能力发现

### 8.1 注册序列

```text
LocalDeviceAgent.descriptor()  →  DeviceRegistry.register()      # lifecycle 强制 inactive，version 复位 1
                               →  DeviceRegistry.activate()      # inactive → active（version +1）
                               →  DeviceRegistry.heartbeat()     # 刷新 last_heartbeat_ns（version +1）
CapabilityRegistry.register()  →  search() / validate_input()      # 能力发现与输入预检
DeviceRegistry.advance_cursor()→  按设备推进已消费的事件序号
DeviceRegistry.stale_devices() →  degrade() / recover()            # 健康处置
```

`DeviceRegistry` 是 `DeviceRecord.lifecycle` 的唯一写入者；非法边以 `DeviceError` 形式出现（内部仍是 `DeviceRecord.transition()`）。

| 方法 | 签名要点 | 行为 |
|---|---|---|
| `register(record)` | 首次注册 | 强制 `lifecycle="inactive"`、`version=1`、补 `registered_at_ns`/`last_heartbeat_ns`、能力去重；重复 `device_id` 抛 `DeviceError` |
| `activate/deactivate/degrade` | `(device_id)` | 单边转移，非法边 `DeviceError` |
| `recover(device_id)` | `(device_id)` | `degraded → recovering → active`（`recovering` 只需最后一跳） |
| `heartbeat(device_id, now_ns=None)` | 时钟可注入 | 只改 `last_heartbeat_ns`，不动 `lifecycle` |
| `stale_devices(now_ns=None)` | `timeout_ns` 默认 `10_000_000_000` | 只返回 `active` 且心跳超时的设备 |
| `find_capability(capability, agent_id=None, lifecycle="active")` | 能力名精确匹配 | 返回 `DeviceRecord` 列表 |
| `set_capabilities(device_id, capabilities)` | 传 `str` 直接 `DeviceError` | 去重后整体替换 |
| `cursor(device_id)` / `advance_cursor(device_id, sequence)` | 序号 `>= 0` | 游标只前进不后退，回退抛 `DeviceError` |
| `remove(device_id)` | 返回 `bool` | 同时删除游标 |

### 8.2 能力发现

两套 `CapabilitySpec` 名字相同、职责不同，必须分清：

| 类 | 模块 | 用途 | 关键字段 |
|---|---|---|---|
| `CapabilitySpec`（**声明式**，`frozen`） | `pyvdisk.core.capability` | 注册到 `CapabilityRegistry`，供 Planner 搜索与输入预检 | `name`、`version`、`description`、`input_schema`、`output_schema`、`effects`、`idempotent`、`risk`、`timeout_ms`、`device_id`、`tags` |
| `CapabilitySpec`（**可执行**） | `pyvdisk.device.local` | 绑到某个身体上的处理函数 | `name`、`handler`、`risk`、`idempotent`、`timeout_ms` |

两者各有自己的 `CapabilityError`（同名不同类），捕获时按模块导入，不要混用。

能力名规则（`parse_capability_name`）：小写、仅 `[a-z0-9_.-]`、至少两段（`domain.action`），无空段；三段返回 `(domain, action, sub)`，更长时第三段是剩余部分用 `.` 连接。

搜索打分（`capability_matches`）：精确或整段命中 `1.0`；查询词元全命中 `0.8`；查询是某段前缀 `0.5`；部分词元命中按比例缩放到 `(0, 0.5)`；无命中 `0.0`。词元切分按 `[.\s/:_-]+` 且转小写，所以**中文查询要写成与 name/description/tags 中切出的词元一致的形式**（`"读取文件"` 不会被切成 `读取`/`文件`，`"read"`、`"file"` 可以命中）。

### 8.3 运行示例

```python
from pyvdisk.core.capability import CapabilityRegistry
from pyvdisk.core.capability import CapabilitySpec as DeclaredSpec
from pyvdisk.core.records import AgentIdentity, DeviceRecord
from pyvdisk.device.local import CapabilitySpec, LocalDeviceAgent
from pyvdisk.device.registry import DeviceError, DeviceRegistry
from pyvdisk.device.transport import FramedJSONCodec, LoopbackTransport

agent = AgentIdentity.create("Echo", agent_id="agent.echo", continuity_id="continuity-001")

def read_file(payload):
    return {"path": payload.get("path", ""), "chars": 1200,
            "summary": "季度报告：营收增长 12%"}

body = LocalDeviceAgent(
    device_id="device.desktop.main", agent_id=agent.agent_id,
    capabilities=[
        CapabilitySpec(name="file.read", handler=read_file, risk="low"),
        CapabilitySpec(name="screen.read", handler=lambda payload: {"width": 2560}),
    ],
    device_type="desktop", platform="linux",
)
registry = DeviceRegistry()
device = body.register(registry)
print("注册:", device.lifecycle, device.version, device.capabilities)

print("激活:", registry.activate("device.desktop.main").lifecycle)
print("心跳:", registry.heartbeat("device.desktop.main",
                                  now_ns=1_700_000_000_000_000_000).last_heartbeat_ns)
print("能力查找:", [d.device_id for d in registry.find_capability("file.read")])
print("未知名查找:", [d.device_id for d in registry.find_capability("nope")])

print("游标:", registry.cursor("device.desktop.main"),
      "→", registry.advance_cursor("device.desktop.main", 183))
print("同值推进幂等:", registry.advance_cursor("device.desktop.main", 183))
try:
    registry.advance_cursor("device.desktop.main", 182)
except DeviceError as exc:
    print("ERR:", exc)
try:
    registry.activate("device.desktop.main")          # active -> active 非法
except DeviceError as exc:
    print("ERR:", exc)

print("降级:", registry.degrade("device.desktop.main").lifecycle,
      "→ 恢复:", registry.recover("device.desktop.main").lifecycle,
      "→ 下线:", registry.deactivate("device.desktop.main").lifecycle)

# 声明式能力：搜索 + 输入预检
caps = CapabilityRegistry()
caps.register(DeclaredSpec(
    name="file.read", version="1.0.0", description="read a text file from the body",
    input_schema={"type": "object",
                  "properties": {"path": {"type": "string", "minLength": 1}},
                  "required": ["path"], "additionalProperties": False},
    effects=("fs.read",), risk="low", tags=("file", "read")),
    "device.desktop.main")
print("搜索 read:", [(r.spec.name, r.device_id) for r in caps.search("read")])
print("输入合法:", caps.validate_input("file.read", {"path": "/tmp/a.md"}))
print("输入非法:", caps.validate_input("file.read", {"path": ""}))
print("设备列表:", caps.devices_for("file.read"), caps.stats())

# 进程内派发使用和任务调度器相同的协议
from pyvdisk.protocol.envelopes import make_request, ResponseEnvelope

request = make_request("file.read", agent.agent_id, {"path": "/home/desktop/report.md"},
                       request_id="req-1", device_id=body.device_id)
response = body.call(request)
print("call:", response.status, response.output["chars"], response.event_seq)
print("未注册能力:", body.handle({"request_id": "req-2",
                                 "capability": "nope"}).status)

# 线上分帧：同一帧在回环两端一致
client, server = LoopbackTransport().pair()
frame = FramedJSONCodec.encode(response.to_dict())
client.send(frame)
print("两端一致:", server.recv() == frame,
      "解码:", FramedJSONCodec.decode(frame)[0]["status"])
print("响应往返一致:", ResponseEnvelope.unwire(response.wire()) == response)
```

输出：

```text
注册: inactive 1 ['file.read', 'screen.read']
激活: active
心跳: 1700000000000000000
能力查找: ['device.desktop.main']
未知名查找: []
游标: 0 → 183
同值推进幂等: 183
ERR: cursor for 'device.desktop.main' would go backwards: 183 -> 182
ERR: illegal device transition active -> active
降级: degraded → 恢复: active → 下线: inactive
搜索 read: [('file.read', 'device.desktop.main')]
输入合法: []
输入非法: ['$.path: shorter than minLength 1']
设备列表: ['device.desktop.main'] {'total': 1, 'devices': 1, 'health_counts': {'healthy': 1, 'degraded': 0, 'offline': 0}}
call: completed 1200 1
未注册能力: rejected
两端一致: True 解码: completed
响应往返一致: True
```

### 8.4 断线与补传

`RemoteDeviceAgent` 在链路断开时把信封压入 `OfflineQueue`，重连后按到达顺序补传：

| 成员 | 行为 |
|---|---|
| `connect()` / `disconnect()` / `online` | `online = _want_online and transport.connected` |
| `submit(envelope)` | 在线直发返回 `True`；失败或离线则入队并返回 `False` |
| `record_observation(topic, payload)` | 本地 `sequence` +1，构造 `EventEnvelope` 后 `submit` |
| `flush()` | 重连后按 FIFO 补传，遇到第一个失败即停，返回发送条数 |
| `poll()` / `handle(request, handlers)` | 取一条入站消息 / 执行处理器并返回 `ResponseEnvelope` 形态 |
| `status()` | `device_id`、`online`、`queue`、`queue_dropped`、`sequence`、`capabilities` |

离线队列默认上限为 `1024` 条，超出后移除最旧项并累加 `dropped`。
`ResponseEnvelope` 和对应的字典都以 `ack` 类型入队，补发时恢复为响应对象。
这里的 `ack` 是队列分类，网络端的持久化确认和断点续传仍在开发中。

---

## 9 记忆写入与取代

### 9.1 流程

```text
observation → EventLog → propose（只报告，不写） → conflict.detect → commit（按策略写）
                                                          │
                                          supersede（显式取代）/ expire（关闭有效期）
                                                          ▼
                                                recall / history / stats
```

- `propose(record)` 永不改动存储，返回 `ProposalResult(status, record, conflicts, superseded_ids)`。
- `commit(record)` 是唯一新增记录的路径：策略拒绝时抛 `MemoryError` 且存储不变；接受且存在冲突时，先关闭冲突记录（`superseded_by` + `valid_to_ns` + `version+1`），再写入新记录。
- 同一 `memory_id` 的 `version` **只能单调不减**，回退抛 `MemoryError`。
- `supersede(old_id, new_record)` 要求 `old_id` 存在且尚未被取代、`new_record.memory_id` 必须是新 ID，否则 `MemoryError`。
- `expire(memory_id, now_ns)` 只关闭有效期，不发明替代者。

### 9.2 冲突判定与多值谓词

`detect(candidate, existing)` 只在满足全部条件时产出一条 `Conflict`：

1. 不是同一条记录（`memory_id` 不同）；
2. 既有记录 `active`（未被取代、有效期未闭合）；
3. `subject|predicate` 相同；
4. `object` 不同；
5. **谓词不是多值谓词**。

`MULTI_VALUED_PREDICATES = frozenset({"prefers", "knows", "owns", "works_on", "related_to", "learned"})`：这些关系天然可同时成立（“偏好 A”与“偏好 B”不矛盾），所以不互相取代，直接返回空冲突列表。功能性关系（`located_at`、`is`、`has`、`travel_to`、`scheduled_for`…）才争用单一 `object` 槽位。

`Conflict` 字段：

| 字段 | 含义 |
|---|---|
| `key` | 既有记录的 `subject|predicate|object` |
| `candidate_id` / `existing_id` | 双方 `memory_id` |
| `reason` | `different_object`（候选更新）/ `stale_version`（候选 `valid_from_ns` 更旧）/ `expired_overlap`（保留值） |
| `existing_object` / `candidate_object` | 争议双方的 `object` |

### 9.3 策略表

| 策略 | 冲突裁决（`resolve` 返回） | `propose` 的 `status` | `commit` 的实际结果 |
|---|---|---|---|
| `newest_wins`（默认） | 对每个冲突，`candidate.valid_from_ns > existing.valid_from_ns` 才 `accept`，否则 `reject` | `superseded` / `rejected` | 接受：关闭全部冲突记录，新记录 `supersedes` 指向其中最新的一条；拒绝：`MemoryError` |
| `highest_confidence` | `candidate.confidence > existing.confidence`（严格大于）→ `accept`，否则 `reject` | `superseded` / `rejected` | 同上 |
| `coexist` | 一律 `coexist` | `coexisted` | 两条都保留 `active`，不取代 |
| `manual` | 一律 `coexist`（代码层不弹人工确认） | `coexisted` | 两条都保留；人工裁决后再调 `supersede`/`expire` |

`newest_wins` 比较的是 `valid_from_ns`（事实生效时间），不是 `created_at_ns`（入库时间）。

### 9.4 运行示例

```python
from pyvdisk.core.records import MemoryRecord
from pyvdisk.memory.conflict import MULTI_VALUED_PREDICATES
from pyvdisk.memory.store import MemoryError, MemoryStore


def fact(predicate, object_, content, valid_from_ns, confidence=0.8, **kw):
    return MemoryRecord(agent_id="agent.echo", subject="user", predicate=predicate,
                        object=object_, content=content, confidence=confidence,
                        valid_from_ns=valid_from_ns, **kw)


print("多值谓词:", sorted(MULTI_VALUED_PREDICATES))

store = MemoryStore(policy="newest_wins")
first = store.commit(fact("located_at", "shanghai", "用户在上海", 100))
print("首次提交:", first.active, first.version, first.supersedes)

candidate = fact("located_at", "beijing", "用户在北京", 200)
proposal = store.propose(candidate)
print("propose:", proposal.status,
      [(c.reason, c.existing_object, c.candidate_object) for c in proposal.conflicts])

committed = store.commit(candidate)
old = store.get(first.memory_id)
print("commit:", committed.object, "supersedes:", committed.supersedes == first.memory_id)
print("旧记录关闭:", old.active, old.superseded_by == committed.memory_id, old.version)

print("active:", [m.object for m in store.list(agent_id="agent.echo")])
print("history:", [(m.object, m.version, m.active)
                   for m in store.history("user", "located_at")])
print("recall 北京:", [m.object for m in store.recall("agent.echo", "北京")])
print("stats:", {k: store.stats("agent.echo")[k] for k in ("total", "active", "superseded")})

try:
    store.supersede(first.memory_id, fact("located_at", "shenzhen", "用户在深圳", 300))
except MemoryError as exc:
    print("ERR:", str(exc).startswith("memory mem-"),
          "was already superseded by mem-" in str(exc))

replacement = store.supersede(committed.memory_id,
                              fact("located_at", "shenzhen", "用户在深圳", 300, version=3))
print("supersede:", replacement.object, replacement.version,
      replacement.supersedes == committed.memory_id,
      store.get(committed.memory_id).superseded_by == replacement.memory_id)

expired = store.expire(replacement.memory_id, now_ns=400)
print("expire:", expired.valid_to_ns, expired.active)

for policy in ("newest_wins", "highest_confidence", "coexist", "manual"):
    s = MemoryStore(policy=policy)
    s.commit(fact("located_at", "shanghai", "上海", 100, confidence=0.9))
    cand = fact("located_at", "beijing", "北京", 200, confidence=0.5)
    print(policy, "->", s.propose(cand).status,
          [m.object for m in s.list(agent_id="agent.echo")])

multi = MemoryStore()
multi.commit(fact("prefers", "compact_tables", "偏好紧凑表格", 100))
print("prefers 并存:",
      multi.propose(fact("prefers", "wide_tables", "偏好宽表格", 200)).status,
      [m.object for m in multi.list(agent_id="agent.echo")])

s = MemoryStore()
rec = fact("located_at", "x", "X", 1)
s.commit(rec)
try:
    s.commit(MemoryRecord.from_dict({**rec.to_dict(), "content": "X2", "version": 0}))
except MemoryError as exc:
    print("ERR:", str(exc).startswith("memory mem-"),
          "cannot move from version 1 back to 0" in str(exc))
```

输出：

```text
多值谓词: ['knows', 'learned', 'owns', 'prefers', 'related_to', 'works_on']
首次提交: True 1 None
propose: superseded [('different_object', 'shanghai', 'beijing')]
commit: beijing supersedes: True
旧记录关闭: False True 2
active: ['beijing']
history: [('shanghai', 2, False), ('beijing', 1, True)]
recall 北京: ['beijing']
stats: {'total': 2, 'active': 1, 'superseded': 1}
ERR: True True
supersede: shenzhen 2 True True
expire: 400 False
newest_wins -> superseded ['shanghai']
highest_confidence -> rejected ['shanghai']
coexist -> coexisted ['shanghai']
manual -> coexisted ['shanghai']
prefers 并存: accepted ['compact_tables']
ERR: True True
```

## 10 上下文编译

`ContextCompiler.compile()` 把 identity / persona / intent / memory / device / event 压成一份不可变快照；设备拿到的是 `context_version` 而不是活状态，用于拒绝陈旧计划。

### 10.1 `CompiledContext` 字段

| 字段名 | 类型 | 说明 |
|---|---|---|
| `agent_id` | `str` | 非空；编译对象 |
| `device_id` | `Optional[str]` | 身体 ID；未知设备不退化为错误，而是 `unknown` body |
| `task_id` | `Optional[str]` | 关联任务 |
| `context_version` | `int` | 由输入指纹决定：同指纹复用同版本，新指纹在已发出最大版本上 +1；首个版本为 `1` |
| `identity` | `Dict[str, Any]` | 来自 `identity_provider()`；缺省只含 `{"agent_id": ...}` |
| `persona` | `Dict[str, Any]` | 来自 `persona_provider()`；缺省 `{}` |
| `intent` | `Optional[Dict[str, Any]]` | 来自 `intent_provider()`；`None` 表示未设置 |
| `memories` | `List[Dict[str, Any]]` | `memory_store.recall()` 的结果，过滤掉非 `active`，最多 `memory_limit` 条 |
| `capabilities` | `List[str]` | 设备 `capabilities`；未知设备为 `[]` |
| `policy` | `Dict[str, Any]` | `DEFAULT_POLICY` 叠加构造参数，默认 `{"approval": "auto", "max_steps": 100, "allow_write": True}` |
| `recent_events` | `List[Dict[str, Any]]` | `event_provider(cursor)` 的前 `event_limit` 条；缺省 `[]` |
| `body_context` | `Dict[str, Any]` | 已知设备：`device_type`/`available_capabilities`/`platform`/`lifecycle`；未知设备：`{"device_type": "unknown", "available_capabilities": []}` |

方法：`to_dict()`、`to_prompt_block()`、`token_estimate()`（`max(1, len(block) // 3)`）。

`ContextCompiler` 其他成员：`version`（已发出的最大版本，`0` 表示还没编译过）、`invalidate()`（清指纹缓存，已发版本号不变）、`compile(agent_id, device_id=None, task_id=None, query="", memory_limit=8, event_limit=5)`；`agent_id` 空白或 limit 非法抛 `ContextError`。

### 10.2 `to_prompt_block()` 分段

固定 6 段、固定顺序（`PROMPT_SECTIONS`）：`身份`、`人格`、`当前意图`、`相关记忆`、`可用能力`、`约束`。每段是 `## 标题` + `- 键: 值`（键按字典序），空段写 `（未设置）` / `（无）`。

### 10.3 运行示例

```python
from pyvdisk.core.records import AgentIdentity, DeviceRecord, IntentState, MemoryRecord, PersonaState
from pyvdisk.device.registry import DeviceRegistry
from pyvdisk.memory.context import ContextCompiler, ContextError
from pyvdisk.memory.store import MemoryStore

agent = AgentIdentity.create("Echo", agent_id="agent.echo", continuity_id="continuity-001")
persona = PersonaState(agent_id=agent.agent_id, values=["accuracy"],
                       updated_at_ns=1_700_000_000_000_000_000).validate()
intent = IntentState(agent_id=agent.agent_id, intent_id="intent-001",
                     goal="读取桌面报告并摘要", priority=80,
                     created_at_ns=1_700_000_000_000_000_000,
                     updated_at_ns=1_700_000_000_000_000_000).validate()

registry = DeviceRegistry()
registry.register(DeviceRecord(device_id="device.desktop.main", agent_id=agent.agent_id,
                               device_type="desktop", platform="linux",
                               capabilities=["file.read", "screen.read"]))
registry.activate("device.desktop.main")

store = MemoryStore()
store.commit(MemoryRecord(agent_id=agent.agent_id, subject="user", predicate="prefers",
                          object="compact_tables", content="用户偏好紧凑表格",
                          source_event="evt-1", source_device="device.mobile.phone"))

compiler = ContextCompiler(
    memory_store=store, device_registry=registry,
    identity_provider=lambda: {"agent_id": agent.agent_id, "display_name": agent.display_name},
    persona_provider=lambda: persona,
    intent_provider=lambda: intent,
    policy={"approval": "approve_medium", "max_steps": 50},
)
ctx = compiler.compile(agent_id=agent.agent_id, device_id="device.desktop.main",
                       task_id="task-001", query="表格", memory_limit=5, event_limit=0)
print(ctx.context_version, ctx.capabilities, ctx.body_context["lifecycle"])
print(ctx.to_prompt_block())
print("token_estimate:", ctx.token_estimate())

same = compiler.compile(agent_id=agent.agent_id, device_id="device.desktop.main",
                        task_id="task-001", query="表格", memory_limit=5, event_limit=0)
changed = compiler.compile(agent_id=agent.agent_id, device_id="device.desktop.main",
                           task_id="task-001", query="报告", memory_limit=5, event_limit=0)
print("同指纹:", same.context_version, "新指纹:", changed.context_version,
      "compiler.version:", compiler.version)

unknown = compiler.compile(agent_id=agent.agent_id, device_id="device.absent")
print("未知设备:", unknown.body_context, unknown.capabilities)

try:
    compiler.compile(agent_id="  ")
except ContextError as exc:
    print("ERR:", exc)
```

输出（`to_prompt_block()` 完整样例如下）：

```text
1 ['file.read', 'screen.read'] active
## 身份
- agent_id: agent.echo
- display_name: Echo

## 人格
- agent_id: agent.echo
- detail_level: high
- language: zh-CN
- planning_style: structured
- schema_version: 1
- source_event:
- style: direct
- updated_at_ns: 1700000000000000000
- values: accuracy
- version: 1

## 当前意图
- agent_id: agent.echo
- created_at_ns: 1700000000000000000
- goal: 读取桌面报告并摘要
- intent_id: intent-001
- priority: 80
- schema_version: 1
- source_event:
- status: active
- task_id: null
- updated_at_ns: 1700000000000000000
- version: 1

## 相关记忆
- [semantic] 用户偏好紧凑表格

## 可用能力
- file.read
- screen.read

## 约束
- allow_write: true
- approval: approve_medium
- max_steps: 50

token_estimate: 221
同指纹: 1 新指纹: 2 compiler.version: 2
未知设备: {'device_type': 'unknown', 'available_capabilities': []} []
ERR: agent_id 必须是非空字符串
```

（`身份` 段只含 provider 返回的两个键，说明可把 `AgentIdentity` 换成裁剪过的 dict 以控制 prompt 体积；直接返回完整对象会带 `created_at_ns` 等噪声字段。）

---

## 11 错误与退出码

### 11.1 异常层级

```python
from pyvdisk.core.records import SchemaError
from pyvdisk.protocol.envelopes import EnvelopeError
from pyvdisk.protocol.lifecycle import LifecycleError
from pyvdisk.runtime.tasks import TaskRuntimeError
from pyvdisk.device.registry import DeviceError
from pyvdisk.memory.store import MemoryError
from pyvdisk.core.events import EventError, SequenceViolation

print(SchemaError.__mro__[:3])
print(EnvelopeError.__mro__[:3])
print(SequenceViolation.__mro__[:4])
print(issubclass(LifecycleError, RuntimeError), issubclass(TaskRuntimeError, RuntimeError),
      issubclass(DeviceError, RuntimeError), issubclass(MemoryError, RuntimeError),
      issubclass(EventError, RuntimeError))
```

输出：

```text
(<class 'pyvdisk.core.records.SchemaError'>, <class 'ValueError'>, <class 'Exception'>)
(<class 'pyvdisk.protocol.envelopes.EnvelopeError'>, <class 'ValueError'>, <class 'Exception'>)
(<class 'pyvdisk.core.events.SequenceViolation'>, <class 'pyvdisk.core.events.EventError'>, <class 'RuntimeError'>, <class 'Exception'>)
True True True True True
```

### 11.2 触发条件表

| 异常 | 模块 | 基类 | 触发条件 | 典型消息 |
|---|---|---|---|---|
| `SchemaError` | `core.records` | `ValueError` | 对象违反自身契约：枚举越界、必填为空、`version < 1`、`last_event_seq < 0`、`confidence` 越界、有效期倒序、依赖未知 Step、重复 `step_id`、图成环、`from_dict` 出现未知字段、非法生命周期/任务转换 | `confidence must be 0..1`、`illegal device transition inactive -> recovering`、`task step graph contains a cycle` |
| `EnvelopeError` | `protocol.envelopes` | `ValueError` | 信封 schema 违规（汇总前 3 条）、非对象 payload、`sequence < 0`、`context_version` 非整数、`deadline_ns` 非整数、未知字段、`ActionFeedback.progress` 越界、`ActionResult` 失败无 `error`、`DedupeWindow` 容量非法、`next_sequence` 非整数 | `RequestEnvelope invalid: $.capability: shorter than minLength 1`、`ActionResult.status 'failed' requires an error object` |
| `LifecycleError` | `protocol.lifecycle` | `RuntimeError` | Node 生命周期非法转换、未知状态、`NodeDescriptor` 字段非法、`NodeHealth.status` 非法、`HeartbeatTracker` 的 `timeout_ns <= 0` 或 `miss_threshold < 1` | `illegal node transition finalized -> active` |
| `TaskRuntimeError` | `runtime.tasks` | `RuntimeError` | 未知 `task_id`/`step_id`/`run_id`、任务状态不符（`expected running`）、Step 非 `pending`/`ready`、Step 尚未就绪、Step 非 `running` 就完成/失败、`priority` 越界、重复 `task_id`、`store` 不实现 `TaskStore`、`recover()` 遇到不可恢复状态、`RunAttempt`/`TaskStep` 更新使用未知字段 | `unknown task: task-absent`、`step 's1' is not ready; ready steps: none` |
| `DeviceError` | `device.registry` | `RuntimeError` | 未知 `device_id`、重复注册、非法生命周期边、`recover()` 起始状态不允许、`advance_cursor` 回退或负值、`set_capabilities` 传 `str`、`timeout_ns <= 0`、持久化数据损坏（device 表/游标表非 dict） | `unknown device 'device.absent'`、`cursor ... would go backwards: 183 -> 182` |
| `MemoryError` | `memory.store` | `RuntimeError` | 未知 `memory_id`、策略拒绝写入、同一 `memory_id` 版本回退、`supersede` 使用已存在的 `memory_id`、取代已取代的记录、后端数据损坏、`memory_id` 与键不一致 | `unknown memory mem-absent`、`cannot move from version 1 back to 0` |
| `EventError` | `core.events` | `RuntimeError` | `topic`/`type`/`agent_id` 为空、`capacity < 1`、后端不是 topic map、后端缺少 `set`、`replay` 未给 handler | `topic must be a non-empty string` |
| `DispatchError` | `runtime.dispatch` | `RuntimeError` | 未知 `task_id`/`step_id`、`runtime` 或 `transport` 缺失、`transport.call()` 抛异常（被包成 `transport_error`）、`max_steps` 非法或超预算、`resume()` 遇到不可恢复状态、`cancel()` 遇到已完成任务 | `task '...' is already completed` |
| `SequenceViolation` | `core.events` | `EventError` | 恢复时某主题的序号小于 1 或没有严格递增 | `topic '/agent/events' restored sequence 1 after 2` |

同族但不在上表的异常（按模块导入，名字可能与其他模块撞名）：

| 异常 | 模块 | 触发条件 |
|---|---|---|
| `ContextError` | `memory.context` | `agent_id` 空白；`memory_limit`/`event_limit` 非 `>= 0` 整数；注入对象既非 dict 也不可 `asdict` |
| `CapabilityError`（声明式） | `core.capability` | 能力名不合规、`risk` 非法、`timeout_ms <= 0`、后端损坏、未知能力、`limit < 0` |
| `CapabilityError`（身体端） | `device.local` | 处理函数不可调用、`risk` 非法、重复能力名、能力返回非 `dict`、未知能力 |
| `PolicyError` | `core.policy` | 规则 `decision`/`max_risk` 非法、未知 `risk`、`require()` 被判 `deny`/`approve`、未知字段 |
| `TransportError` | `device.transport` | 未配对/已关闭句柄发送、`pair()` 重复、`encode` 非 dict、帧非 UTF-8/非 JSON/非对象 |
| `RemoteDeviceError` | `device.remote` | `OfflineQueue.max_items < 1`、`drain` 负数、`PendingItem.kind` 非法、空 `device_id`/`agent_id`、信封既非 dict 也无 `to_dict()` |
| `CoreStateError` | `core.state` | `disk` 为空、未挂载成功、陈旧写入（`version` 小于已存）、记录/集合损坏、写受保护命名空间、记录 ID 为空 |

### 11.3 一次失败矩阵

```python
from pyvdisk.core.capability import CapabilityError, CapabilityRegistry
from pyvdisk.core.events import EventBus, EventError, SequenceViolation
from pyvdisk.core.policy import PolicyEngine, PolicyError
from pyvdisk.core.records import AgentIdentity, DeviceRecord, MemoryRecord, TaskRecord, TaskStep
from pyvdisk.device.registry import DeviceError, DeviceRegistry
from pyvdisk.device.transport import LoopbackTransport, TransportError
from pyvdisk.memory.store import MemoryError, MemoryStore
from pyvdisk.protocol.envelopes import RequestEnvelope
from pyvdisk.protocol.lifecycle import transition
from pyvdisk.runtime.tasks import InMemoryTaskStore, TaskRuntime


def show(label, fn):
    try:
        fn()
    except Exception as exc:
        print("%-20s %-18s %s" % (label, type(exc).__name__, str(exc)[:64]))


show("identity", lambda: AgentIdentity.create("  "))
show("device", lambda: DeviceRecord(device_id="d", agent_id="a",
                                    lifecycle="inactive", last_event_seq=-1).validate())
show("task graph", lambda: TaskRecord(agent_id="a", goal="g", steps=[
    TaskStep(step_id="s1", capability="c", depends_on=["nope"])]).validate())
show("memory", lambda: MemoryRecord(agent_id="a", subject="s", predicate="p",
                                    object="o", content="c", confidence=2.0).validate())
show("envelope", lambda: RequestEnvelope(request_id="r", capability="",
                                         agent_id="a").validate())
show("lifecycle", lambda: transition("finalized", "active"))
show("task runtime", lambda: TaskRuntime(InMemoryTaskStore()).get("task-absent"))
show("device registry", lambda: DeviceRegistry().activate("device.absent"))
show("memory store", lambda: MemoryStore().supersede("mem-absent", MemoryRecord(
    agent_id="a", subject="s", predicate="p", object="o", content="c")))
show("event bus", lambda: EventBus().append("", "t", "n", "a"))
show("sequence", lambda: (_ for _ in ()).throw(SequenceViolation("non-increasing")))
show("capability", lambda: CapabilityRegistry().validate_input("nope", {}))
show("policy", lambda: PolicyEngine.strict().require("fs.write", risk="low"))
show("transport", lambda: LoopbackTransport().send({"x": 1}))
```

输出：

```text
identity             SchemaError        display_name must be a non-empty string
device               SchemaError        last_event_seq must be >= 0
task graph           SchemaError        step s1 depends on unknown step nope
memory               SchemaError        confidence must be 0..1
envelope             EnvelopeError      RequestEnvelope invalid: $.capability: shorter than minLength 1
lifecycle            LifecycleError     illegal node transition finalized -> active
task runtime         TaskRuntimeError   unknown task: task-absent
device registry      DeviceError        unknown device 'device.absent'
memory store         MemoryError        unknown memory mem-absent
event bus            EventError         topic must be a non-empty string
sequence             SequenceViolation  non-increasing
capability           CapabilityError    unknown capability 'nope' on device '<any>'
policy               PolicyError        fs.write not allowed: rule_approve (rule=*.write, device=None)
transport            TransportError     send on unpaired LoopbackTransport
```

### 11.4 进程退出码

Agent Core 本身没有自定义退出码：库内只抛异常。`tools/phase_gate.py` 是唯一定义退出码的入口：

| 退出码 | 含义 |
|---|---|
| `0` | 全部检查 PASS（`--twice` 时为两轮全绿） |
| `1` | 任一检查 FAIL，或 `--twice` 未收敛 |
| `2` | 全部检查 SKIP（该阶段的测试文件尚不存在） |

---

## 12 门禁命令

全部命令在仓库根目录执行（`tools/` 下两个脚本都会向上查找 `pyproject.toml` 定位根目录，因此在任意子目录执行也可）。

### 12.1 阶段门禁

```bash
python tools/phase_gate.py --phase P0 --twice
```

参数：

| 参数 | 取值 | 说明 |
|---|---|---|
| `--phase` | `P0`…`P6`、`all` | 阶段名 |
| `--twice` | 开关 | 连续跑两轮，两轮都 PASS 才输出 `GATE CONVERGED` |
| `--json` | 开关 | 输出机器可读 JSON（`phase`/`phases`/`twice`/`status`/`converged`/`duration_ms`/`python`/`root`/`rounds[].checks[]`） |
| `--timeout` | 秒 | 单条子进程超时，默认 `1800` |

每个阶段跑四项检查：

1. **target tests** —— 该阶段绑定的测试文件；
2. **full suite** —— 全量 `pytest -q`；
3. **zero-dep import** —— `import pyvdisk, pyvdisk.core.records, pyvdisk.core.schema`，并断言 `importlib.metadata.requires("pyvdisk")` 里没有非 `extra ==` 的运行时依赖；
4. **compileall** —— `python -m compileall -q pyvdisk`。

门禁会优先使用仓库内 `.venv/bin/python`（存在时），所以调用 `python tools/phase_gate.py` 与实际跑测试的解释器可能不同 —— 报告里的 `python` 字段就是实际使用的解释器。

本机当前输出：

```text
=== round 1/2 ===
[P0] target tests ...... PASS (2 files, 57 passed, 35 subtests passed)
[P0] full suite ........ PASS (924 passed, 9 skipped, 2 warnings, 35 subtests passed)
[P0] zero-dep import ... PASS
[P0] compileall ........ PASS
[P0] GATE .............. PASS
=== round 2/2 ===
[P0] target tests ...... PASS (2 files, 57 passed, 35 subtests passed)
[P0] full suite ........ PASS (924 passed, 9 skipped, 2 warnings, 35 subtests passed)
[P0] zero-dep import ... PASS
[P0] compileall ........ PASS
[P0] GATE .............. PASS

GATE CONVERGED
```

阶段与测试文件绑定（`tools/phase_gate.py` 的 `PHASES`）：

| 阶段 | 目标测试 |
|---|---|
| P0 | `tests/test_core_schema.py`、`tests/test_core_state.py` |
| P1 | `tests/test_protocol_envelopes.py`、`tests/test_protocol_lifecycle.py`、`tests/test_event_replay.py` |
| P2 | `tests/test_task_runtime.py`、`tests/test_action_dispatch.py`、`tests/test_task_recovery.py` |
| P3 | `tests/test_device_agent.py`、`tests/test_device_reconnect.py` |
| P4 | `tests/test_memory_records.py`、`tests/test_memory_context.py` |
| P5 | `tests/test_e2e_cross_device.py` |
| P6 | （空，只跑全量） |

门禁不再写 `.gate/<phase>.json`：`--json` 把报告打到 stdout。仓库里的 `.gate/P0.json`…`.gate/P6.json` 是早先 micro 阶段门禁留下的历史产物，内容与当前 Agent Core 阶段无关，不要拿它当结论。

退出码：全部 PASS → `0`；任一 FAIL → `1`；全部 SKIP（阶段测试文件尚不存在）→ `2`。

### 12.2 全量回归

```bash
python -m pytest -q
```

本机当前结果：

```text
924 passed, 9 skipped, 2 warnings, 35 subtests passed in 8.57s
```

只跑 Agent Core 对象模型合约：

```bash
python -m pytest -q tests/test_core_records.py
```

```text
41 passed in 0.10s
```

若 `python -m pytest` 报 `No module named pytest`，用仓库虚拟环境 `.venv/bin/python -m pytest -q`，或先 `python -m pip install -e ".[dev]"`。

### 12.3 文件所有权检查

```bash
python tools/swarm_check.py --matrix tools/ownership.json --changed
```

本机当前输出：

```text
matrix: /path/to/pyvdisk/tools/ownership.json (12 agents, 55 entries); changed files: 49
OK
```

行为：

| 检查项 | 说明 | 结果 |
|---|---|---|
| 重复声明 | 同一文件被两个 agent 声明 | `CONFLICT: <file> <- <agentA>, <agentB>` → 退出码 `1` |
| 无主改动 | `git status --porcelain` 里的改动文件不在任何 agent 名下（仅 `--changed`） | `UNOWNED: <file>` → 退出码 `1` |
| 全部通过 | 无冲突、无无主文件 | 打印 `OK` → 退出码 `0` |

其他用法：

```bash
python tools/swarm_check.py --matrix tools/ownership.json            # 只查矩阵自身冲突
python tools/swarm_check.py --matrix tools/ownership.json --init     # 以 DEFAULT_OWNERSHIP 重写矩阵文件
```

`tools/ownership.json` 里 `docs` 一项声明为目录 `docs/`，因此本文件（`docs/AGENT_CORE_API.md`）属于允许改动的范围；对 `pyvdisk/**`、`tests/**`、`tools/**` 的改动会落到别的 agent 名下，出现 `UNOWNED` 或被冲突检出。

### 12.4 零依赖与编译底线

```bash
python -m compileall -q pyvdisk
python -c "import sys, pyvdisk, pyvdisk.core.records, pyvdisk.core.schema, pyvdisk.core.state, pyvdisk.core.events, pyvdisk.core.capability, pyvdisk.core.policy, pyvdisk.protocol.envelopes, pyvdisk.protocol.lifecycle, pyvdisk.protocol.topics, pyvdisk.runtime.tasks, pyvdisk.runtime.dispatch, pyvdisk.device.registry, pyvdisk.device.local, pyvdisk.device.remote, pyvdisk.device.transport, pyvdisk.memory.store, pyvdisk.memory.conflict, pyvdisk.memory.context; blocked=[n for n in ('hnswlib','fuse','numpy','wasmtime') if n in sys.modules]; print('blocked:', blocked); sys.exit(1 if blocked else 0)"
```

期望输出 `blocked: []`，退出码 `0`。`pyproject.toml` 的 `dependencies` 为空，加速器（`hnswlib`、`fusepy`、`wasmtime`）全在 extras 中。
