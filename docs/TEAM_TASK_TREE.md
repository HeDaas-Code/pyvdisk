# PyVDisk Agent Core 团队任务树

任务树 ID：`tree-ed5ba836e0b516ef`

目标：将 PyVDisk 从单机 Agentic 数据与执行基础设施演进为 Central Agent Core，支持统一身份、人格、记忆、意图、设备节点、事件流、服务调用和可恢复跨设备动作。

## 依赖关系

```text
P0 CoreState 与数据契约
  ↓
P1 ROS 语义协议层
  ↓
P2 Core Runtime 与任务执行
  ↓
P3 Device Agent 与跨设备同步
  ├────────────┐
  ↓            ↓
P4 共同记忆   P5 首个跨设备场景
  └──────┬─────┘
         ↓
P6 工程收口与交付验证
```

## P0 CoreState 与数据契约

### P0.1 冻结核心对象 Schema

范围：`AgentIdentity`、`PersonaState`、`IntentState`、`DeviceRecord`、`MemoryRecord`、`TaskRecord`、`TaskStep`、`RunRecord`。

完成条件：

- 所有对象都有 `schema_version`、稳定 ID、`created_at`、`updated_at`、`source`。
- 记忆对象有 `valid_from`、`valid_to`、`version`、`supersedes`、`source_event`。
- 任务对象区分 `Task`、`Step`、`Run`。
- Schema 文件可独立校验。

### P0.2 实现 CoreState 持久化

范围：复用 DataDisk、CheckpointStore、WAL，增加：

```text
/.core/identity.json
/.core/persona.json
/.core/intent.json
/.core/device-registry.json
/.core/policy.json
/.memory/records/
/.memory/index/
/.tasks/records/
```

完成条件：

- 创建、读取、更新、版本冲突和恢复均可运行。
- 普通 `ScopedDataDisk` 不能访问受保护 CoreState。
- 重挂载后状态保持一致。

### P0.3 CoreState 单元门禁

```bash
python -m pytest -q tests/test_core_state.py tests/test_core_schema.py
```

必须覆盖：正常写入、并发版本冲突、WAL 崩溃恢复、非法路径、旧 API 兼容。

## P1 ROS 语义协议层

### P1.1 消息 Envelope

实现：`request`、`response`、`event`、`action goal`、`feedback`、`result`。

强制字段：

```text
request_id event_id sequence causation_id
agent_id device_id task_id step_id run_id
context_version schema_version timestamp_ns
```

### P1.2 Node 与 Lifecycle

生命周期：

```text
unconfigured → inactive → active → degraded → recovering → finalized
```

Node 必须支持注册、心跳、能力同步、状态变更和健康信息。

### P1.3 协议一致性门禁

```bash
python -m pytest -q tests/test_protocol_envelopes.py tests/test_protocol_lifecycle.py
```

必须验证：幂等、事件去重、sequence 顺序、错误结构、非法生命周期转换、schema 版本不兼容。

## P2 Core Runtime 与任务执行

### P2.1 Task/Step/Run

- `Task`：跨设备目标。
- `Step`：任务图中的动作和依赖。
- `Run`：Step 的一次具体执行尝试。

### P2.2 Action Dispatch

复用：`ExecutionService`、`DurableQueue`、`RunStateStore`、`CheckpointStore`、`Audit`。

必须支持：目标设备、feedback、result、retry、timeout、cancel、checkpoint 和恢复。

### P2.3 任务恢复门禁

```bash
python -m pytest -q tests/test_task_runtime.py tests/test_action_dispatch.py tests/test_task_recovery.py
```

注入进程终止、重复 request、超时、取消和 stale run，确认已完成步骤不重复执行。

## P3 Device Agent 与跨设备同步

### P3.1 LocalDeviceAgent

先复用现有 `AgentSandbox` 和 `ScopedDataDisk`，实现同机 Core → Device Agent → Capability 的闭环。

### P3.2 RemoteDeviceAgent

实现 WebSocket/HTTP dispatch、ack、heartbeat、event cursor、重连补传和设备租约。

### P3.3 跨设备一致性门禁

```bash
python -m pytest -q tests/test_device_agent.py tests/test_device_reconnect.py tests/test_event_replay.py
```

必须验证：设备断线、事件补传、重复事件、旧上下文、权限隔离和中心状态不被旧设备覆盖。

## P4 共同记忆与人格连续性

实现：

```text
MemoryRecord
MemoryProposal
MemoryConflict
ContextCompiler
```

记忆写入链：

```text
observation → event → proposal → conflict check → commit → vector index
```

门禁：手机产生的记忆必须能在桌面查询；旧版本不能覆盖新版本；每条记忆可追溯到事件和设备。

## P5 首个跨设备场景

场景：

```text
手机或命令行输入：读取桌面上的报告并告诉我摘要。
```

验收链：

```text
入口设备 → Core → Device Registry → desktop.file.read
→ Task/Step/Run → Event Log → 摘要 → 任意设备查询结果
```

故障注入：桌面断线、Core 重启、重复请求、任务中断、事件重复补传。

## P6 工程收口

### P6.1 全量回归

```bash
python -m pytest -q
python -m compileall pyvdisk
python -m pip install -e .
```

记录 Python 版本、平台、测试总数、通过数、跳过数、失败数和可选依赖状态。

### P6.2 契约审核

检查所有公共对象、跨节点消息、任务动作、长期记忆、状态修改是否具备版本、来源、幂等和审计信息。

### P6.3 证据包

```text
artifacts/
├── test-report.txt
├── protocol-schema.json
├── task-recovery.log
├── device-sync.log
├── memory-consistency.log
├── e2e-demo.log
├── event-replay.json
├── changed-files.txt
└── rollback.md
```

### P6.4 版本收口

确认分支、提交、版本号、迁移策略、回滚命令和下一阶段入口后，才允许关闭任务。
