# Loom Agent Core 公共 API 契约

> 适用代码：`pyvdisk/agent.py`（稳定入口 `pyvdisk.agent`）。
> 本文所有签名与 `pyvdisk/agent.py` 逐字一致；行为描述以该文件、`pyvdisk/core/records.py`
> 及 `tests/test_agent_public_api.py`、`tests/test_agent_embedding.py` 为准。
> 本文的 API 断言以源码和对应测试为准；示例使用当前稳定入口。

## 1. 定位：库，不是 daemon

Loom（代码入口 `pyvdisk.agent`）是一个**可被宿主 Python 应用安装、导入、嵌入的 Agent 基座库**。
宿主应用负责交互体验与领域逻辑；Loom 提供同一 Agent 的身份、人格、记忆、任务、能力、策略与设备索引。

三条硬约束：

1. **嵌入优先**：一个进程里 `AgentCore.open(...)` 得到实例，用完 `close()`。没有必须存在的服务端。
2. **不自动起东西**：`open()` 不监听端口、不启动后台线程、不 fork 子进程。
3. **Host / CLI / 网络 / 设备驱动都是可选 adapter**：它们调用同一套 Facade，不复制业务语义。

| 能力 | 当前状态 | 证据 |
|---|---|---|
| `AgentCore` / `AgentCoreConfig` / `AgentCoreError` 导入 | 已实现 | `agent.py:__all__`、`tests/test_agent_public_api.py:23` |
| `create()` / `open(path=)` / `open(disk=)` / `close()` / context manager / `closed` | 已实现 | `agent.py:406-544` |
| 五个服务门面 `devices` `tasks` `memory` `events` `context` | 已实现 | `agent.py:396-401` |
| DataDisk 持久化与 close/reopen 恢复 | 已实现 | `tests/test_agent_embedding.py:162-181` |
| 借用调用者 disk 不被关闭 | 已实现 | `tests/test_agent_embedding.py:183-195` |
| `tasks.run(transport=...)` 本地派发 | 可直接传入 `LocalDeviceAgent` | `tests/test_agent_embedding.py`、`tests/test_e2e_cross_device.py` |
| `core.capabilities`（`CapabilityRegistry`）与 `core.policy`（`PolicyEngine`） | 已实现，但**不在** `__all__` | `agent.py:488-494` |
| `open(data_disk=...)` 关键字 | 历史规划写法，当前不支持 | 当前入口使用 `path=`、`disk=` 或 `backend=` |
| Core Host / TCP / HTTP / WebSocket adapter | 尚未实现 | `LOOM_DEVELOPMENT_PLAN.md:156-188` |
| 内置 LLM 推理 / 模型 provider | 尚未实现 | 本文第 8 节 |
| 分布式调度、多 Agent 编排 | 尚未实现 | 本文第 8 节 |
| `pyvdisk.agent_components` 模块 | 尚未实现（当前组件在 `AgentCore.__init__` 内装配） | `LOOM_DEVELOPMENT_PLAN.md:105` 为规划项 |

## 2. 导入面

```python
from pyvdisk.agent import (
    AgentCore,
    AgentCoreConfig,
    AgentCoreError,
    DeviceService,
    TaskService,
    MemoryService,
    EventService,
    ContextService,
)
from pyvdisk.agent import DEFAULT_SIZE_BYTES   # 67108864，模块级常量，不在 __all__
```

`pyvdisk.agent.__all__` 恰好是下面 8 个名字（顺序同源码）：

| 导出名 | 类型 | 职责 | 获取方式 |
|---|---|---|---|
| `AgentCoreError` | 异常类（`RuntimeError` 子类） | Facade 层「不能打开/不能这样用」的唯一异常类型 | 直接继承 |
| `AgentCoreConfig` | frozen dataclass | 一个 Core 实例的全部配置；`validate()` 返回自身 | 构造或 `replace()` |
| `AgentCore` | 类 | 一个 Agent、一个权威状态容器、若干可选身体 | `AgentCore.create()` / `AgentCore.open()` |
| `DeviceService` | 类 | 本 Agent 的设备注册、生命周期、查找 | `core.devices` |
| `TaskService` | 类 | 任务图：创建、执行、恢复、观察 | `core.tasks` |
| `MemoryService` | 类 | 结构化记忆：写入、提议、取代、召回 | `core.memory` |
| `EventService` | 类 | 仅追加的事件流 | `core.events` |
| `ContextService` | 类 | 把状态编译成一次推理可用的上下文 | `core.context` |

服务类由 `AgentCore.__init__` 构造并挂在实例上；**宿主不自己 `DeviceService(...)`**，
构造函数签名不是公共契约（见 `agent.py:101`、`169`、`259`、`310`、`338`）。

## 3. `AgentCoreConfig`

```python
@dataclass(frozen=True)
class AgentCoreConfig:
    agent_id: str = ""
    display_name: str = "Agent"
    continuity_id: str = ""
    auto_create: bool = True
    size_bytes: int = DEFAULT_SIZE_BYTES      # 64 * 1024 * 1024 = 67108864
    memory_policy: str = "newest_wins"
    default_device: Optional[str] = None
    persona_style: str = "direct"
    language: str = "zh-CN"
```

| 字段 | 类型 | 默认值 | 校验规则 | 空值语义 |
|---|---|---|---|---|
| `agent_id` | `str` | `""` | `validate()` 不校验 | 空 → 打开时生成 `agent.<8 hex>` |
| `display_name` | `str` | `"Agent"` | 必须是 `str` 且 `strip()` 非空，否则 `AgentCoreError` | 不允许空 |
| `continuity_id` | `str` | `""` | `validate()` 不校验 | 空 → 生成 `continuity-<12 hex>` |
| `auto_create` | `bool` | `True` | `validate()` 不校验 | `False` 且镜像不存在 → `AgentCoreError` |
| `size_bytes` | `int` | `67108864` | 必须是 `int`、不能是 `bool`、必须 `> 0`，否则 `AgentCoreError` | 只在创建新镜像时使用 |
| `memory_policy` | `str` | `"newest_wins"` | `validate()` **不校验**；合法值 `newest_wins` / `highest_confidence` / `coexist` / `manual`，非法值在 `open()` 装配时由 `MemoryStore` 抛 `ValueError` | 见左 |
| `default_device` | `Optional[str]` | `None` | `validate()` 不校验 | 作为 `CapabilityResolver` 的兜底设备 |
| `persona_style` | `str` | `"direct"` | `validate()` 不校验；`PersonaState` 的取值域是 `direct` / `warm` / `neutral` / `formal` | 写入初始 persona |
| `language` | `str` | `"zh-CN"` | `validate()` 不校验 | 写入初始 persona |

`validate()` 的完整判据（逐条对应 `agent.py:85-92`）：

```python
if not isinstance(self.size_bytes, int) or isinstance(self.size_bytes, bool):
    raise AgentCoreError("size_bytes must be an int")
if self.size_bytes <= 0:
    raise AgentCoreError("size_bytes must be > 0")
if not isinstance(self.display_name, str) or not self.display_name.strip():
    raise AgentCoreError("display_name must be non-empty")
return self
```

配置是 frozen 的：`config.display_name = "other"` 抛 `FrozenInstanceError`（`test_agent_public_api.py:70-73`）。
要改就 `dataclasses.replace(config, display_name="Echo")`。

```python
from dataclasses import replace
from pyvdisk.agent import AgentCoreConfig

base = AgentCoreConfig(display_name="Echo", size_bytes=8 * 1024 * 1024)
small = replace(base, display_name="Echo-mini")
```

## 4. `AgentCore` 生命周期与资源所有权

### 4.1 构造与打开

```python
@classmethod
def create(cls, path: str, config: Optional[AgentCoreConfig] = None, **kw) -> "AgentCore"

@classmethod
def open(cls, path: Optional[str] = None, config: Optional[AgentCoreConfig] = None,
         *, disk: Any = None, backend: Any = None, transport: Any = None,
         policy: Optional[PolicyEngine] = None, **kw) -> "AgentCore"
```

| 入口 | 行为 | 失败条件 | 异常 |
|---|---|---|---|
| `create(path, config)` | 新建镜像（`DataDisk.create(path, size_bytes)`）后以 `auto_create=False` 打开 | `path` 已存在 | `AgentCoreError("refusing to overwrite existing image: ...")` |
| `open(path=, config=)` | 镜像不存在且 `auto_create=True` 时创建，再 `DataDisk(path).mount()` | 镜像不存在且 `auto_create=False` | `AgentCoreError("image does not exist: ...")` |
| `open(disk=)` | 借用已 mount 的 `DataDisk`，不再 mount | 无 disk 也没 path | `AgentCoreError("open() needs path=, disk= or backend=")` |
| `open(backend=)` | 借用任意 `get(key, default)`/`set(key, value)` 后端（`InMemoryBackend`、`ScopedBackend`、`CheckpointBackend`），不需要 DataDisk；Core 不关闭它 | 同时给多个存储源，或后端缺 `get`/`set` | `AgentCoreError` / `CoreStateError` |
| `open(path=, disk=, backend=)` | 拒绝 | 给了多于一个存储源 | `AgentCoreError("open() takes one of path=/disk=/backend=, got: ...")` |
| `open(**kw)` | `kw` 直接喂给 `AgentCoreConfig(**kw)` | 未知关键字 | `TypeError`（dataclass 构造） |

`config=` 与 `**kw` 二选一：给了 `config` 时 `**kw` 被忽略（`(config or AgentCoreConfig(**kw)).validate()`）。

打开时会做三件隐式工作：

1. `CoreState(disk).mount()` —— 版本校验与对象重载。
2. `_bootstrap_identity()` —— 镜像里没有 identity 时，写入 `AgentIdentity` 与 `PersonaState`
   （`agent_id`/`continuity_id` 来自 config 或自动生成；`style`/`language` 来自 config）。
3. 装配五个服务，共享同一个 `CheckpointStore`。

`transport=` 保存为实例默认传输：`core.tasks.run(task_id)` / `resume()` 未显式传 `transport=` 时回退到它；
显式传入的 `transport=` 始终优先（见 5.2）。`policy=` 会替换实例上的 `PolicyEngine`。

### 4.2 关闭

```python
def close(self) -> None
def __enter__(self) -> "AgentCore"
def __exit__(self, *exc) -> bool      # 返回 False，不吞异常
```

- `close()` **幂等**：第二次调用直接返回，不抛（`tests/test_agent_public_api.py:77-90`）。
- `close()` 先置 `closed = True`，再 `state.close()`；`state.close()` 抛异常时**仍会**尝试关闭自持的 disk。
- `close()` 后对状态的任何读写都会抛 `CoreStateError`（粘性关闭），不会透明重挂镜像。
- `__exit__` 总是 `close()`，并把异常继续向上抛（返回 `False`）。

### 4.3 `closed` 标志

`core.closed` 是普通实例属性，初始 `False`，`close()` 后 `True`。
关闭是**粘性**的：`close()` 后 `core.state` 拒绝任何存储访问（抛 `CoreStateError`），
事件门面也抛 `AgentCoreError("core is closed")`，不会再偷偷重挂镜像。
要继续使用同一镜像，请用 `AgentCore.open(...)` 创建一个新的实例；`CoreState.mount()` 仍可显式重新挂载。

### 4.4 资源所有权表

| 资源 | 谁创建 | 谁关闭 | 证据 |
|---|---|---|---|
| `path=` 打开的镜像文件与 `DataDisk` | `AgentCore`（`owns_disk=True`） | `close()` 关闭 disk | `agent.py:428-436`、`533-537` |
| `disk=` 传入的 `DataDisk` | 调用者 | **Core 不关闭**，`close()` 后 `disk.mounted` 仍为 `True` | `agent.py:428`、`tests/test_agent_embedding.py:183-195` |
| `CoreState` | `AgentCore.open()` | `close()` → `state.close()` | `agent.py:530-531` |
| `transport=` | 调用者 | Core 不关闭（仅持有引用） | `agent.py:445` |
| `policy=` | 调用者 | Core 不关闭 | `agent.py:443-444` |
| `EventBus` / `MemoryStore` / `DeviceRegistry` / `CapabilityRegistry` / `TaskRuntime` | `AgentCore.__init__` | 无独立关闭，随 `state.close()` 停止落盘 | `agent.py:367-373` |
| 宿主进程的线程 / loop / socket | 宿主 | 宿主 | 全文无 `threading` / `socket` / `asyncio` 启动 |

借用 disk 的完整写法：

```python
from pyvdisk.agent import AgentCore, AgentCoreConfig
from pyvdisk.infrastructure.disk import DataDisk

disk = DataDisk("/tmp/shared.vdisk")
disk.mount()
core = AgentCore.open(disk=disk, config=AgentCoreConfig(display_name="Echo", auto_create=False))
try:
    core.tasks.list()
finally:
    core.close()      # 只关 CoreState，不关 disk
    assert disk.mounted
    disk.close()      # 由调用者关闭
```

### 4.5 `AgentCore` 的其余成员

| 成员 | 签名 | 说明 |
|---|---|---|
| `disk` | `Any`（属性） | 实际使用的 `DataDisk` 或借用对象 |
| `config` | `AgentCoreConfig` | 打开时生效的配置 |
| `state` | `CoreState` | 权威状态容器 |
| `closed` | `bool` | 见 4.3 |
| `identity` | `AgentIdentity`（property） | 无 identity 时抛 `AgentCoreError("core has no identity")` |
| `persona` | `Optional[PersonaState]`（property） | 可为 `None` |
| `update_persona` | `(source_event: str, **changes) -> PersonaState` | 更新并校验人格状态，版本递增 |
| `intent` | `Optional[IntentState]`（property） | 可为 `None` |
| `capabilities` | `CapabilityRegistry`（property） | `register(spec, device_id)` / `get(name, device_id=None)` / `list(prefix="", device_id=None, health=None)` / `search(query, device_id=None, limit=10, min_score=0.1)` / `unregister(name, device_id)` / `set_health(name, device_id, health)` / `validate_input(name, payload, device_id=None)` / `devices_for(name)` / `stats()` |
| `policy` | `PolicyEngine`（property） | 打开时可用 `policy=` 注入替换 |
| `set_intent` | `(goal: str, *, priority: int = 50, task_id: Optional[str] = None) -> IntentState` | 走 `IntentState.validate()`：`goal` 非空、`priority` 在 `0..100` |
| `snapshot` | `() -> Dict[str, Any]` | `identity` / `devices` / `config` / `event_topics` 等键，不触发网络（`tests/test_agent_embedding.py:203-209`） |
| `__repr__` | `() -> str` | `AgentCore(agent_id='...', closed=False)`；无 identity 时为 `<no identity>` |

## 5. 服务门面

### 5.1 `core.devices` — `DeviceService`

```python
def register(self, device_id: str, *, device_type: str = "generic",
             capabilities: Optional[Iterable[str]] = None,
             platform: str = "", activate: bool = False,
             metadata: Optional[Dict[str, Any]] = None) -> DeviceRecord

def get(self, device_id: str) -> DeviceRecord
def list(self, lifecycle: Optional[str] = None) -> List[DeviceRecord]
def activate(self, device_id: str) -> DeviceRecord
def deactivate(self, device_id: str) -> DeviceRecord
def degrade(self, device_id: str) -> DeviceRecord
def recover(self, device_id: str) -> DeviceRecord
def heartbeat(self, device_id: str, now_ns: Optional[int] = None) -> DeviceRecord
def set_capabilities(self, device_id: str, capabilities: Iterable[str]) -> DeviceRecord
def find_capability(self, capability: str,
                    lifecycle: Optional[str] = "active") -> List[DeviceRecord]
```

| 方法 | 参数 | 返回 | 异常 |
|---|---|---|---|
| `register` | `device_id` 非空；`capabilities` 会去空、排序、去重；`activate=True` 等价于注册后立刻 `activate` | `DeviceRecord`（`lifecycle` 至少 `inactive`，`agent_id` 取当前 identity） | `AgentCoreError`（无 identity）；`SchemaError`（`device_id` 空）；`DeviceError`（重复注册或非法转移） |
| `get` | `device_id` | `DeviceRecord` | `AgentCoreError("unknown device: ...")` |
| `list` | `lifecycle` 过滤，`None` 为全部 | `List[DeviceRecord]`，仅本 Agent | 无 |
| `activate` / `deactivate` / `degrade` / `recover` | `device_id` | 转移后的 `DeviceRecord` | `DeviceError`（转移不在 `LIFECYCLE_TRANSITIONS` 内或未知设备） |
| `heartbeat` | `device_id`，`now_ns` 可选 | `DeviceRecord` | `DeviceError`（未知设备） |
| `find_capability` | `capability`，`lifecycle` 默认只看 `active` | `List[DeviceRecord]` | 无 |

`lifecycle` 取值域：`unconfigured` `inactive` `active` `degraded` `recovering` `finalized`。
合法边（`LIFECYCLE_TRANSITIONS`）：`inactive → active`、`active → degraded`、`degraded → recovering`、
`recovering → active|degraded`，其余抛 `DeviceError`。`degrade()` 只能从 `active` 进；
`recover()` 内部走 `degraded → recovering → active` 两跳，从 `inactive` 调用会抛 `DeviceError`。

实现细节两条（宿主可依赖，但不是语义承诺）：

- `find_capability()` 先按 `lifecycle` 过滤，再按当前 `identity.agent_id` 筛掉其他 Agent 的设备；
  多 Agent 共用同一 registry 时不会再串号。
- `register()` 的 `capabilities` 由 facade 做 `sorted({...})`，registry 再做一次去重；重复注册同一
  `device_id` 抛 `DeviceError("device ... already registered")`（`pyvdisk/device/registry.py:140-141`）。

```python
record = core.devices.register(
    "device.desktop.main", device_type="desktop",
    capabilities=["file.read"], platform="linux", activate=True,
    metadata={"host": "workstation-1"})
assert record.lifecycle == "active"
```

### 5.2 `core.tasks` — `TaskService`

```python
def create(self, goal: str, steps: Sequence[Any], *, priority: int = 50,
           task_id: Optional[str] = None, checkpoint: Optional[str] = None) -> TaskRecord
def save_checkpoint(self, task_id: str, checkpoint: str, *, expected_version: int,
                    status: Optional[str] = None, append_steps: Sequence[Any] = ()) -> TaskRecord

def get(self, task_id: str) -> TaskRecord
def list(self, status: Optional[str] = None) -> List[TaskRecord]
def plan(self, task_id: str) -> TaskRecord
def start(self, task_id: str) -> TaskRecord
def ready_steps(self, task_id: str) -> List[TaskStep]
def begin_step(self, task_id: str, step_id: str, *,
               idempotency_key: Optional[str] = None) -> RunAttempt
def complete_step(self, task_id: str, step_id: str,
                  output_ref: Optional[str] = None, *, auto_complete: bool = True,
                  checkpoint: Optional[str] = None) -> TaskRecord
def fail_step(self, task_id: str, step_id: str, error_ref: Optional[str] = None,
              retry: bool = True, *, checkpoint: Optional[str] = None) -> TaskRecord
def cancel(self, task_id: str) -> TaskRecord
def recover(self, task_id: str) -> TaskRecord
def snapshot(self, task_id: str) -> Dict[str, Any]
def run(self, task_id: str, transport: Any = None) -> DispatchResult
def resume(self, task_id: str, transport: Any = None) -> DispatchResult
```

| 方法 | 输入 | 返回 | 异常 |
|---|---|---|---|
| `create` | `goal`；`steps` 元素可以是 `TaskStep` 或能喂给 `TaskStep(**s)` 的 `dict`；`priority` 默认 50；`task_id` 留空自动生成 `task-<16 hex>` | `TaskRecord`，`status="created"` | `AgentCoreError`（无 identity）；`TaskRuntimeError`（重复 `step_id`、依赖未知、成环、空 goal）；`TypeError`（dict 键不匹配 `TaskStep` 字段） |
| `get` | `task_id` | `TaskRecord` | `TaskRuntimeError`（未知任务） |
| `list` | `status` 过滤 | `List[TaskRecord]` | 无 |
| `plan` | `task_id` | `TaskRecord`（`created` → `planned`） | `TaskRuntimeError`（非法转移） |
| `start` | `task_id` | `TaskRecord`（`planned` → `running`） | `TaskRuntimeError` |
| `ready_steps` | `task_id` | 依赖全部 `succeeded`/`skipped` 且自身 `pending`/`ready` 的步骤 | `TaskRuntimeError` |
| `begin_step` | `task_id`、`step_id`；`idempotency_key` 相同则复用已有 run | `RunAttempt`，新 run `status="running"` | `TaskRuntimeError`（步骤不 ready / 未知步骤） |
| `save_checkpoint` | 宿主格式的字符串、当前版本、可选状态与新增步骤 | `TaskRecord`，版本递增 | `TaskRuntimeError`（过期版本、非法步骤或状态） |
| `complete_step` | `task_id`、`step_id`、`output_ref`、`auto_complete`、`checkpoint` | `TaskRecord`（默认全步完成时自动结案） | `TaskRuntimeError` |
| `fail_step` | `task_id`、`step_id`、`error_ref`、`retry` | `TaskRecord`（可能 `failed`，可 `recovering`） | `TaskRuntimeError` |
| `cancel` | `task_id` | `TaskRecord`（`status="cancelled"`） | `TaskRuntimeError`（终态） |
| `recover` | `task_id` | `TaskRecord`（`recovering` 进入恢复） | `TaskRuntimeError` |
| `snapshot` | `task_id` | `Dict[str, Any]`（任务 + 步骤 + run 的只读视图） | `TaskRuntimeError` |
| `run` | `task_id` + `transport` | `DispatchResult` | `AgentCoreError`（`transport is None`）；`DispatchError`（派生自派发层，见下） |
| `resume` | `task_id` + `transport` | `DispatchResult` | `AgentCoreError`（`transport is None`）；`DispatchError` |

宿主动态规划时，可在 `create` 中传入初始的 `checkpoint` 字符串。执行 `plan`、`start` 和 `begin_step` 后，用 `complete_step(auto_complete=False, checkpoint=...)` 将结果和步骤状态保存到同一任务记录。此时任务保持开放，宿主可用 `save_checkpoint` 追加全新的 pending 步骤，或在全部步骤完成后显式提交 `status="completed"`。每次使用最近返回的任务版本作为 `expected_version`。同一镜像仍应由一个写入进程管理。

暂停时提交 `status="waiting"`，已启动步骤可用 `auto_complete=False` 收尾，失败时可用 `fail_step(retry=False, checkpoint=...)` 记录失败。通过 `status="running"` 恢复调度。执行尝试与任务是独立记录，未落盘的外部操作仍需宿主提供幂等保证。

`run` 接受实现了 `call(request)` 的对象。调度器传入 `pyvdisk.protocol.envelopes.RequestEnvelope`，
步骤参数放在 `request.input`。建议返回 `ResponseEnvelope`，也支持用属性或字典字段提供
`ok` / `status` / `output` / `artifacts` / `error` / `event_seq` 的已有 transport。

进程内执行时，可以直接把本地设备交给调度器。

```python
from pyvdisk.agent import AgentCore
from pyvdisk.agent_backends import InMemoryBackend
from pyvdisk.device.local import CapabilitySpec, LocalDeviceAgent

with AgentCore.open(backend=InMemoryBackend()) as core:
    device = LocalDeviceAgent("desktop", core.identity.agent_id, [
        CapabilitySpec("note.ref", lambda args: {"output_ref": args["path"]}),
    ])
    task = core.tasks.create("记录笔记位置", [
        {"step_id": "note", "capability": "note.ref", "target_device": "desktop",
         "input": {"path": "/notes/one.md"}},
    ])
    result = core.tasks.run(task.task_id, transport=device)
    assert result.status == "completed"
    assert core.tasks.get(task.task_id).step("note").output_ref == "/notes/one.md"
```

`LocalDeviceAgent.call` 调用处理器前会校验请求格式、Agent 身份、指定的目标设备和截止时间。
宿主仍负责授权、审批及外部操作的幂等性。旧版 `handle` 保留 `LocalResponse` 返回格式，
请求缺少 `input` 时才读取 `payload`。

`DispatchResult` 字段：`task_id`、`status`、`steps_executed`、`last_error`、`runs`。
`status` 取值域：`completed` `running` `failed` `blocked` `cancelled`。

`run` 期间产生的事件写到 `/agent/task/progress` 主题，`type` 为
`step.started` / `step.completed` / `step.failed` / `task.completed` / `task.failed` / `task.cancelled`。

### 5.3 `core.memory` — `MemoryService`

宿主组件需要直接使用 `MemoryStore` 时，可从只读属性 `core.memory_store` 借用当前实例。
它与 `core.memory` 和 `core.context` 共用一份可写的记忆集合。每次持久化都会写回整份集合，
因此同一后端键只应由一个实例维护。宿主应在 Core 关闭时停止使用借出的引用。
关闭后再次访问该属性会抛出 `AgentCoreError`。

```python
def remember(self, subject: str, predicate: str, object_: str, content: str = "",
             *, type_: str = "semantic", source_event: str = "",
             source_device: str = "", confidence: float = 1.0,
             memory_id: Optional[str] = None) -> MemoryRecord

def propose(self, record: MemoryRecord) -> ProposalResult
def supersede(self, old_id: str, new_record: MemoryRecord) -> MemoryRecord
def expire(self, memory_id: str) -> MemoryRecord
def recall(self, query: str = "", *, limit: int = 10,
           type_: Optional[str] = None) -> List[MemoryRecord]
def list(self, *, active_only: bool = True,
         type_: Optional[str] = None) -> List[MemoryRecord]
def get(self, memory_id: str) -> Optional[MemoryRecord]
```

| 方法 | 说明 | 返回 | 异常 |
|---|---|---|---|
| `remember` | `content` 为空时自动拼 `"{subject} {predicate} {object_}"`；`memory_id` 留空自动 `mem-<16 hex>`；`agent_id` 取当前 identity | `MemoryRecord`（已落盘的副本） | `AgentCoreError`（无 identity）；`SchemaError`（`type` 不在 `MEMORY_TYPES`、`predicate` 空、`confidence` 越界）；`MemoryError`（策略拒绝） |
| `propose` | 只演算不写入 | `ProposalResult(status, record, conflicts, superseded_ids)`；`status` ∈ `accepted` `rejected` `coexisted` `superseded` | `SchemaError` |
| `supersede` | 显式取代：旧记录被关闭（`superseded_by` + `valid_to_ns`），新记录 `version = old.version + 1` | 新 `MemoryRecord` | `MemoryError`（未知 id、已被取代、`memory_id` 已存在）；`SchemaError` |
| `expire` | 关闭一条记忆并保留历史记录，之后不再出现在默认 active 列表或上下文中 | `MemoryRecord` | `AgentCoreError`（记忆不属于当前 Agent）；`MemoryError`（未知 id） |
| `recall` | 关键词召回，active 记忆按命中次数排序；`limit <= 0` 返回 `[]` | `List[MemoryRecord]` | 无 |
| `list` | 默认只列 active | `List[MemoryRecord]`，按 `valid_from_ns` 倒序 | 无 |
| `get` | 按 id 取值 | `Optional[MemoryRecord]` | 无 |

`MEMORY_TYPES = ("semantic", "episodic", "preference", "relationship", "experience")`。
`MEMORY_PREDICATES` 是建议词表（`is` `has` `prefers` `knows` `owns` `located_at` `works_on` `related_to` `travel_to` `scheduled_for` `learned`），
`MemoryRecord.validate()` 只要求 `predicate` 非空，不强制取自词表。

### 5.4 `core.events` — `EventService`

```python
def append(self, topic: str, type: str, payload: Optional[Dict[str, Any]] = None,
           *, source_node: str = "agent.core", **ids) -> EventEnvelope

def read(self, topic: Optional[str] = None, *, after_seq: int = 0,
         limit: int = 100) -> List[EventEnvelope]
def subscribe(self, topic: str, *, after_seq: int = 0) -> EventSubscription
def topics(self) -> List[str]
def last_seq(self, topic: Optional[str] = None) -> int
def verify(self, topic: Optional[str] = None) -> bool
def count(self, topic: Optional[str] = None) -> int
```

| 方法 | 说明 | 返回 | 异常 |
|---|---|---|---|
| `append` | `**ids` 可传 `device_id` / `task_id` / `step_id` / `causation_id` / `event_id` / `agent_id`；`agent_id` 缺省取当前 identity，再缺省 `"agent.core"` | 事件对象（`.sequence` / `.event_id` / `.to_dict()`） | `EventError`（`topic` / `type` / `agent_id` 为空）；`SequenceViolation`（序号回退） |
| `read` | 省略主题时读取所有主题。每个主题只返回序号大于 `after_seq` 的事件 | `List[EventEnvelope]` | 无 |
| `subscribe` | 建立独立的单主题游标，按需拉取 | `EventSubscription` | `ValueError`（空主题、负序号或非整数） |
| `topics` | 已知主题按名称排序 | `List[str]` | 无 |
| `last_seq` | `topic=None` 取全局最大序号 | `int` | 无 |
| `verify` | 检查每个主题序号连续、无重复 `event_id` | `bool` | 无 |
| `count` | 事件条数 | `int` | 无 |

序号是**每主题**从 1 开始、只增不减；重复 `event_id` 幂等返回已有事件、不消耗序号。

事件沿用原有的 `__events__` 主题映射。打开 Core 时逐条按 `EventEnvelope` 校验，遇到格式错误、
主题错位、重复 ID 或序号回退会抛出 `EventError`。后端读取异常也会传给调用方。

`subscription.poll(limit=100)` 返回下一批连续事件，并将 `cursor` 推至本批末尾。空批次不推进游标。宿主处理成功后自行保存游标，失败时按上一次成功的序号重建订阅。订阅不启动线程或网络监听。历史被裁剪、当前游标无法连续读取时抛出 `SequenceViolation`。宿主可从任务快照核对进度再订阅。

```python
from pyvdisk.protocol.topics import topic_for

progress = core.events.subscribe(topic_for("task_progress"), after_seq=0)
for event in progress.poll():
    print(event.task_id, event.type)
```

`core.tasks.run` 和 `core.tasks.resume` 向同一个进度主题发布事件。独立业务示例见 [task_observer.py](../examples/task_observer.py)。设备端可以调用 `core.devices.set_capabilities` 更新发现列表，设备生命周期保持不变，策略仍由宿主配置。

事件存储保留按主题的映射。存在多个主题或截断时，保留空字符串键保存跨主题顺序和已裁剪的序号。新版本可读取旧映射。旧映射没有记录的跨主题顺序无法追溯，旧版读取器也可能拒绝新元数据。通过 `core.events.topics()` 枚举主题。追加或裁剪写入失败时，内存索引保持原状，调用方可在修复存储后重试。

### 5.5 `core.context` — `ContextService`

```python
def compile(self, *, device_id: Optional[str] = None,
            task_id: Optional[str] = None, query: str = "",
            memory_limit: int = 8, event_limit: int = 5) -> CompiledContext
```

- 返回 `CompiledContext`，字段：`agent_id`、`device_id`、`task_id`、`context_version`、
  `identity`、`persona`、`intent`、`memories`、`capabilities`、`policy`、`recent_events`、`body_context`。
- 方法：`to_dict()`、`to_prompt_block()`（固定 6 段：身份 / 人格 / 当前意图 / 相关记忆 / 可用能力 / 约束）、
  `token_estimate()`（`max(1, len(to_prompt_block()) // 3)`）。
- 未注册的 `device_id` 不报错，退化为 `body_context = {"device_type": "unknown", "available_capabilities": []}`。
- `recent_events` 按读取顺序取设备游标之后的前 `event_limit` 条，设为 0 时跳过读取。
- `context_version` 由输入指纹决定：同指纹复用同版本，新指纹在已发出最大版本上 `+1`。
- 异常：`AgentCoreError`（无 identity）；`ContextError`（`memory_limit` / `event_limit` 为负数或非 int）。

## 6. 典型调用序列

### 6.1 嵌入场景（最短闭环）

```python
from pyvdisk.agent import AgentCore, AgentCoreConfig

config = AgentCoreConfig(display_name="Echo", size_bytes=8 * 1024 * 1024)

with AgentCore.open("/tmp/echo.vdisk", config=config) as core:
    print(core.identity.agent_id, core.identity.continuity_id)
    core.devices.register("device.desktop.main", device_type="desktop",
                          capabilities=["file.read"], activate=True)
    core.memory.remember("user", "prefers", "compact_tables", "用户偏好紧凑表格")
    core.events.append("/agent/events", "core.started", {"v": 1})

# 关闭后重开：identity / continuity / persona / device / memory / event 全部恢复
with AgentCore.open("/tmp/echo.vdisk", config=config) as core:
    assert core.devices.list()[0].device_id == "device.desktop.main"
    assert core.events.count("/agent/events") == 1
```

### 6.2 任务派发场景（`transport` 实现 `call(request)`）

```python
from pyvdisk.agent import AgentCore, AgentCoreConfig

class _Response:
    def __init__(self, request_id, output, status="completed"):
        self.request_id = request_id
        self.status = status
        self.output = dict(output)
        self.artifacts = []
        self.error = None
        self.event_seq = 1

    @property
    def ok(self):
        return self.status == "completed"

class LocalTransport:
    """宿主自己的执行器：把 request 交给本地能力实现。"""

    def __init__(self):
        self.requests = []

    def call(self, request):
        self.requests.append(request)
        if request.capability == "file.read":
            path = request.input.get("path", "")
            with open(path, "r", encoding="utf-8") as fh:
                body = fh.read()
            return _Response(request.request_id, {"chars": len(body), "body": body})
        return _Response(request.request_id, {}, status="failed")

config = AgentCoreConfig(display_name="Echo", size_bytes=8 * 1024 * 1024)
with AgentCore.open("/tmp/echo.vdisk", config=config) as core:
    core.devices.register("device.desktop.main", capabilities=["file.read"], activate=True)
    task = core.tasks.create(
        "read the report",
        [{"step_id": "read", "capability": "file.read",
          "target_device": "device.desktop.main",
          "input": {"path": "/reports/q4.md"}}])

    transport = LocalTransport()
    result = core.tasks.run(task.task_id, transport=transport)
    assert result.status == "completed", result.last_error
    assert len(transport.requests) == 1
    assert core.tasks.get(task.task_id).status == "completed"
```

手动控制（不用 `run`，宿主自己拿 run 再回填）：

```python
core.tasks.plan(task.task_id)
core.tasks.start(task.task_id)
run = core.tasks.begin_step(task.task_id, "read", idempotency_key="k1")
assert run.status == "running"
core.tasks.complete_step(task.task_id, "read", output_ref="/out.md")
```

失败与恢复：

```python
core.tasks.fail_step(task.task_id, "read", error_ref="transport_error:Timeout", retry=True)
core.tasks.recover(task.task_id)
core.tasks.resume(task.task_id, transport=LocalTransport())
```

### 6.3 记忆与上下文编译场景

```python
from pyvdisk.agent import AgentCore, AgentCoreConfig

with AgentCore.open("/tmp/echo.vdisk",
                   config=AgentCoreConfig(display_name="Echo")) as core:
    core.devices.register("device.desktop.main", capabilities=["file.read"], activate=True)
    core.set_intent("汇总 Q4 报告", priority=70)

    first = core.memory.remember("user", "prefers", "compact_tables", "偏好紧凑表格")
    core.memory.remember("report.q4", "is", "quarterly", "Q4 报告位于 /reports/q4.md")

    # 只看不写：拿一条候选记录演算策略结果，不动库
    candidate = first.copy()
    candidate.memory_id = "mem-candidate-0001"
    candidate.content = "偏好更紧凑的两列表格"
    proposal = core.memory.propose(candidate)
    assert proposal.status in ("accepted", "coexisted", "superseded", "rejected")

    # 取代：显式表达"新值覆盖旧值"
    newer = first.copy()
    newer.memory_id = "mem-manual-0001"
    newer.content = "偏好更紧凑的两列表格"
    newer.version = first.version + 1
    core.memory.supersede(first.memory_id, newer)

    hits = core.memory.recall("紧凑", limit=5)
    ctx = core.context.compile(device_id="device.desktop.main",
                               task_id=None, query="紧凑",
                               memory_limit=8, event_limit=5)
    print(ctx.context_version, ctx.token_estimate())
    print(ctx.to_prompt_block())
```

`core.memory.propose(...)` 需要一条 `MemoryRecord`；上面用 `first.copy()` 是因为
`remember()` 返回的已经是落盘副本，`propose()` 只做演算、不改库。

## 7. 错误语义表

`AgentCoreError` 是 Facade 层唯一异常类型；底层模块保留自己的异常类型，**不被 Facade 包装**。

| 触发点 | 条件 | 异常 | 消息（源码原文） |
|---|---|---|---|
| `AgentCoreConfig.validate()` | `size_bytes` 非 `int` 或是 `bool` | `AgentCoreError` | `size_bytes must be an int` |
| `AgentCoreConfig.validate()` | `size_bytes <= 0` | `AgentCoreError` | `size_bytes must be > 0` |
| `AgentCoreConfig.validate()` | `display_name` 非 `str` 或全空白 | `AgentCoreError` | `display_name must be non-empty` |
| `AgentCore.create()` | 目标文件已存在 | `AgentCoreError` | `refusing to overwrite existing image: <path>` |
| `AgentCore.open()` | 既无 `path=` 也无 `disk=` | `AgentCoreError` | `open() needs path= or disk=` |
| `AgentCore.open()` | 同时给 `path=` 与 `disk=` | `AgentCoreError` | `open() takes either path= or disk=, not both` |
| `AgentCore.open()` | 镜像不存在且 `auto_create=False` | `AgentCoreError` | `image does not exist: <path>` |
| `AgentCore.open()` | `memory_policy` 不在 4 个合法值内 | `ValueError`（来自 `MemoryStore`） | `unknown memory policy ...` |
| `AgentCore.identity` | 镜像里没有 identity | `AgentCoreError` | `core has no identity` |
| `core.devices.register()` | 无 identity | `AgentCoreError` | `core has no identity; open the core first` |
| `core.devices.get()` | 设备未注册 | `AgentCoreError` | `unknown device: <id>` |
| `core.tasks.create()` | 无 identity | `AgentCoreError` | `core has no identity; open the core first` |
| `core.tasks.run()` | `transport is None` | `AgentCoreError` | `tasks.run needs a transport exposing call(request); pass transport=..., open the core with transport=..., or use begin_step/complete_step directly` |
| `core.tasks.resume()` | `transport is None` | `AgentCoreError` | `tasks.resume needs a transport exposing call(request)` |
| `core.memory.remember()` | 无 identity | `AgentCoreError` | `core has no identity; open the core first` |
| `core.context.compile()` | 无 identity | `AgentCoreError` | `core has no identity; open the core first` |
| `core.devices.*` 转移 | 非法生命周期转移 | `DeviceError` | 由 `pyvdisk.device.registry` 抛 |
| `core.tasks.*` | 未知任务/步骤、非法状态、依赖错误 | `TaskRuntimeError` | 由 `pyvdisk.runtime.tasks` 抛 |
| `core.tasks.run()` 派发 | 请求构造失败、transport 抛异常、`max_steps` 超限 | `DispatchError` | 由 `pyvdisk.runtime.dispatch` 抛 |
| `core.memory.*` | 策略拒绝、未知 id、版本回退 | `MemoryError` | 由 `pyvdisk.memory.store` 抛 |
| `core.events.*` | Core 已关闭 | `AgentCoreError` | `core is closed` |
| `core.events.append()` | `topic` / `type` / `agent_id` 为空 | `EventError` | 由 `pyvdisk.core.events` 抛 |
| `core.context.compile()` | `memory_limit` / `event_limit` 非法 | `ContextError` | 由 `pyvdisk.memory.context` 抛 |
| 任一记录对象 | 字段越界（枚举、置信度、空 id） | `SchemaError`（`ValueError` 子类） | 由 `pyvdisk.core.records` 抛 |

捕获策略：

```python
from pyvdisk.agent import AgentCore, AgentCoreConfig, AgentCoreError

try:
    core = AgentCore.open("/tmp/nope.vdisk",
                          config=AgentCoreConfig(auto_create=False))
except AgentCoreError as exc:
    print("open failed:", exc)          # image does not exist: /tmp/nope.vdisk
```

## 8. 非目标

以下行为**不在**这个库里，也不会因为 `open()` 自动发生：

| 非目标 | 含义 | 想要时的做法 |
|---|---|---|
| 自动起线程 | 无线程池、无调度线程、无后台心跳 | 宿主自己 `threading.Thread` 并在退出时 join |
| 自动起端口 | 无 listener、无 socket、无 HTTP server | 用 P8 的 adapter（尚未实现），或宿主自建服务层调用 Facade |
| 内置 LLM | 不调用任何模型、不托管 prompt 运行时 | 宿主把 `context.to_prompt_block()` 交给自己的模型客户端 |
| 分布式调度 | 不做多节点选主、不复制状态、不保证跨进程 exactly-once | 同一 `.vdisk` 单写者；跨进程需外部协调 |
| 权限/授权系统 | `PolicyEngine` 只是本地策略对象，不做身份认证 | 宿主在调用 Facade 之前完成认证与鉴权 |
| 自动重试调度 | `fail_step(retry=True)` 只登记可重试，不自己排下一次 | 宿主循环调用 `resume()` 或 `run()` |
| 向量检索 | `recall()` 是关键词匹配 | 宿主自行接 embedding 索引，`MemoryRecord.embedding_ref` 留位 |
| 守护进程生命周期 | 无 pid 文件、无 signal handler、无 watchdog | 宿主进程管理 |

## 9. 与 `pyvdisk.*` 旧 API 的关系

`pyvdisk.agent` 是**增量入口**，不是替代品：

- 旧模块 `pyvdisk.core.*`、`pyvdisk.device.*`、`pyvdisk.memory.*`、`pyvdisk.runtime.*`、
  `pyvdisk.infrastructure.*` 的公共 API **保持不变**，P0–P5 的回归必须全绿。
- `AgentCore` 是这些模块的组合层：它不重新实现对象语义，只做装配、生命周期与状态归属。
- 同一进程里同时使用旧 API 和 `AgentCore` 时，**所有子系统必须共享同一个 `CheckpointStore`**
  （`agent.py` 里的 `disk.checkpoints`）；否则内存投影会分裂成两份。
- `AgentCore` 不 re-export 记录类型。需要 `TaskStep`、`MemoryRecord` 等时，仍从原模块导入：

```python
from pyvdisk.core.records import TaskStep, MemoryRecord
from pyvdisk.agent import AgentCore, AgentCoreConfig
```

- 包名与 import 路径的迁移（`pyvdisk` → 新发行名）是单独议题：至少提供一个明确的 deprecation window，
  不得无提示删除 `pyvdisk.*`（`LOOM_DEVELOPMENT_PLAN.md:217-231`）。
- 早期规划文档里的 `AgentCore.open(data_disk="agent.vdisk", ...)` 是历史写法；当前实现使用 `path=`、`disk=` 或 `backend=`，三者只能选一个。本文以 `pyvdisk/agent.py` 为准。

---

### 附：核对清单

| 断言 | 证据 |
|---|---|
| 8 个导出名齐全 | `agent.py:53-62`、`tests/test_agent_public_api.py:23-28` |
| `open()` 无参抛 `AgentCoreError` | `agent.py:422-423`、`tests/test_agent_public_api.py:40-42` |
| `path=` 与 `disk=` 互斥 | `agent.py:424-425`、`tests/test_agent_public_api.py:44-46` |
| 配置默认值 | `agent.py:75-83`、`tests/test_agent_public_api.py:50-56` |
| 配置 frozen | `agent.py:71`、`tests/test_agent_public_api.py:70-73` |
| `close()` 幂等 | `agent.py:526-537`、`tests/test_agent_public_api.py:77-90` |
| 借用 disk 不被关闭 | `agent.py:428`、`tests/test_agent_embedding.py:183-195` |
| `run()` 无 transport 抛错 | `agent.py:234-237`、`tests/test_agent_embedding.py:126-130` |
| `run()` 走 transport 完成 | `agent.py:238-247`、`tests/test_agent_embedding.py:111-124` |
| close/reopen 恢复 | `tests/test_agent_embedding.py:162-181` |
| 不落 `.lock` 文件 | `tests/test_agent_embedding.py:209` |
