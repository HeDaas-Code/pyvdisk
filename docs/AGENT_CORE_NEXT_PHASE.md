# PyVDisk Agent Core 下一阶段执行计划

> **产品形态约束：Agent Core 首先是可被其他 Python 应用安装、导入并嵌入的基座库。** 它不是一个必须独立部署的 daemon。Core Host、CLI、HTTP/TCP 和远程设备通信都属于可选的运行适配器；不应成为应用使用 Agent Core 的前置条件。

## 0. 版本基线与计划边界

基线提交：`e63ec20`（`agent-core-p5`）。P0–P5 已完成，验证基线为全量 `924 passed, 9 skipped, 35 subtests passed`。后续阶段不把此前的 in-process/fake transport 测试结果冒充真实网络验收。

本计划的下一阶段目标先把 P0–P5 组件收敛为稳定、可组合的 Python 公共 API，再提供独立 Core Host 和真实跨设备链路作为可选 adapter。阶段顺序：

```text
P6 Python 库公共 Facade + 嵌入式应用集成
  → P7 可选 Core Host + 真实网络 Transport adapter
  → P8 两台真实设备的端到端应用闭环
```

这是 Python 库产品化和一个真实应用闭环计划，不是把产品改造成必须运行的分布式服务。库可以被宿主应用直接构造、调用、关闭；需要跨进程时才启用 Core Host / network adapter。第一阶段限定单 Agent 身份、一个权威状态容器，后续验收至少两个 Device Agent。

## 1. 当前实现盘点

| 已有组件 | 已有能力 | 仍需闭合 |
|---|---|---|
| `CoreState` | DataDisk checkpoint 持久化、版本校验、对象重载 | Core 级组合、启动/关闭生命周期与迁移入口 |
| `EventBus` | 每主题序号、幂等、读取/回放、可选 get/set 后端 | 接入真实 LogDisk/DataDisk 并证明重启续序 |
| `TaskRuntime` | Task/Step/Run、幂等、重试、恢复 | 与 CoreState/真实 DataDisk 长期运行组合 |
| `Dispatcher` | 通过抽象 Transport 派发并处理返回 | 真实请求-响应连接器和服务端路由 |
| `DeviceRegistry` | 注册、心跳、生命周期、能力列表与游标 | 设备身份凭据、网络会话、撤销/过期处理 |
| `FramedJSONCodec` | 4 字节大端长度前缀 + UTF-8 JSON 编解码 | socket listener/client、超时、最大帧、并发关闭 |
| `RemoteDeviceAgent` | 有界离线队列、顺序补传接口 | 真实网络掉线检测、ack 与持久化队列策略 |
| `MemoryStore` | 结构化记忆、冲突/取代、召回 | 真 DataDisk backend、跨重启回读和向量索引联动 |
| P5 E2E | 测试夹具验证跨设备语义 | 两个独立进程及真实网络、真实磁盘闭环 |

## 2. 目标产品与部署形态

### 2.1 嵌入式库是主形态

```python
from pyvdisk.agent import AgentCore, AgentCoreConfig

with AgentCore.open(
    data_disk="agent.vdisk",
    config=AgentCoreConfig(agent_id="agent.echo", display_name="Echo"),
) as core:
    desktop = core.devices.register(...)
    task = core.tasks.create(...)
    context = core.context.compile(device_id=desktop.device_id, task_id=task.task_id)
```

上面的 API 是下一阶段需要落地并冻结的目标 Facade，不代表当前仓库已经有 `pyvdisk.agent.AgentCore`。P6 必须先实现该稳定入口，再写依赖它的下游示例。库调用不要求启动 socket、CLI 子进程或独立服务。

### 2.2 可选独立 Host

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

Core Host 是唯一人格与长期状态权威。Device Agent 可以保留有界离线队列和临时缓存，但不能覆盖中心 persona、identity 或 memory。任何重连同步按 sequence/cursor 对账。

当应用只在一个 Python 进程中运行时，应用实例直接拥有 `AgentCore`。当桌面/手机设备需要远程协同时，部署可选 Core Host；Host 内部调用同一套 Python Facade，不能再实现一套独立业务语义。

## 3. P6：稳定 Python 公共 API 与嵌入式集成

### 3.1 交付物

建议新增：

```text
pyvdisk/agent.py                 AgentCore / AgentCoreConfig / stable library facade
pyvdisk/agent_components.py      default component wiring and protocols
examples/embed_agent_core.py    existing Python app imports and embeds the Core
tests/test_agent_public_api.py  public API import/signature/usage tests
tests/test_agent_embedding.py   embedded app lifecycle + persistence tests
docs/AGENT_CORE_API.md           public API contract, source-compatible examples
```

`AgentCore` 最小责任：

```text
construct/open → identity/persona → devices/capabilities
→ tasks/actions/events → memory/context → close
```

依赖和后端约定：

1. 所有现存子系统均可独立使用；Facade 只做明确的依赖注入和生命周期编排，不吞掉已有接口。
2. 应用可传入既有 DataDisk、backend、transport、policy 和 executor；默认组件的所有权、持久化范围、关闭行为写进类型签名/文档。
3. 一进程嵌入时不自动开监听端口、不启动后台线程，除非调用者显式启动对应 adapter。
4. DataDisk-backed 后端必须是真实 `.vdisk`，重开同一镜像时能恢复状态；内存后端只作为测试与短生命周期选项。
5. 公共 API 不把内部模块路径当唯一契约；提供 `pyvdisk.agent` 稳定入口，同时决定是否从顶层 `pyvdisk` re-export。

### 3.2 Python 应用集成样例

```python
from pyvdisk.agent import AgentCore, AgentCoreConfig
from pyvdisk.core.records import DeviceRecord, TaskStep

config = AgentCoreConfig(agent_id="agent.echo", display_name="Echo")
with AgentCore.open("/tmp/echo.vdisk", config=config) as core:
    core.devices.register(DeviceRecord(
        device_id="device.desktop.main", agent_id="agent.echo",
        device_type="desktop", capabilities=["file.read"],
    ))
    task = core.tasks.create(
        goal="read a report",
        steps=[TaskStep(step_id="read", capability="file.read",
                        target_device="device.desktop.main",
                        input={"path": "/reports/q4.md"})],
    )
    result = core.tasks.run(task.task_id)
    print(result.status)
```

这是目标调用体验，具体 API 在 P6 合并前必须由实现、测试和文档共同冻结。示例中的 `AgentCoreConfig`、`AgentCore.open`、`core.devices`、`core.tasks.run` 当前尚未存在；不得将示例先于实现宣称为可运行。

### 3.3 P6 门禁

```bash
.venv/bin/python -m pip install -e .
.venv/bin/python -c "from pyvdisk.agent import AgentCore, AgentCoreConfig; print(AgentCore.__name__, AgentCoreConfig.__name__)"
.venv/bin/python -m pytest -q tests/test_agent_public_api.py tests/test_agent_embedding.py
.venv/bin/python tools/phase_gate.py --phase P6 --twice
```

退出条件：

- 全新 Python 进程能 `pip install -e .` 并从稳定入口 import，不依赖测试目录或工作树内部路径。
- 嵌入式宿主 app 能创建、使用、关闭 Core；close 后宿主进程继续运行，Core 不偷偷结束宿主 loop/thread。
- 同一 `.vdisk` 关闭并重开后，identity/continuity/persona/task/event/memory 状态均恢复。
- 内存 backend 与 DataDisk backend 的支持范围明确；backend 的对象所有权和并发语义明确。
- 用户自带 transport/executor/policy 可注入；没有提供 network adapter 时仍可完整使用本地 Python API。
- 人格与长期记忆仍只由 Core 写路径修改；旧公共 API 回归全绿。
- 核心运行时依赖保持标准库；可选 extras 不阻塞普通应用安装。

## 4. P7：可选 Core Host 与真实网络 Transport adapter

### 4.1 传输选择

P7 是库的可选 adapter，不是 AgentCore 的构造前置条件。第一版可使用标准库 TCP stream + 现有 `FramedJSONCodec`。Host 只负责把嵌入式 `AgentCore` 接到 listener/session；设备 client 只把 socket 接到既有 `RemoteDeviceAgent`，不复制任务、记忆或策略逻辑。协议 envelope 增加 hello/auth、request、response、event、ack、heartbeat 消息类型。HTTP 管理面后置。

### 4.2 建议模块

```text
pyvdisk/network/server.py
pyvdisk/network/client.py
pyvdisk/network/session.py
pyvdisk/network/auth.py
pyvdisk/core/router.py
tests/test_network_protocol.py
tests/test_core_router.py
tests/test_network_process_e2e.py
```

### 4.3 最小消息流程

```text
connect → hello(agent_id/device_id/protocol_version)
→ authenticate → register/capability sync → heartbeat
→ action request → feedback* → response/result
→ event ingest → ack(sequence) → disconnect/reconnect/replay
```

### 4.4 安全和资源门禁

- 默认监听 `127.0.0.1`；绑定非 loopback 必须提供显式配置和 CA/凭据文件路径。
- 不在 CLI 参数或日志打印 bearer secret；设备凭据支持生成、轮换、撤销和过期。
- 最大 frame 默认 1 MiB；超过上限立即关闭 session 并记拒绝事件。
- 连接握手 deadline 5 秒；idle timeout 60 秒；每设备最多 2 个活动 session。
- 每条请求检查 `agent_id/device_id/task_id` 绑定、capability、PolicyEngine 和 idempotency key。
- 心跳建议周期 10 秒，过期阈值 30 秒；设备 `degraded` 后不再接收新 Action，已经运行的动作按策略取消或收尾。
- `ack` 只确认持久化后的事件；若本地离线队列满，必须返回 dropped count 并触发 gap 状态，不能假装可靠补传成功。

### 4.5 P7 门禁

```bash
.venv/bin/python -m pytest -q tests/test_network_protocol.py tests/test_core_router.py tests/test_network_process_e2e.py
.venv/bin/python tools/phase_gate.py --phase P7 --twice
```

必须有两个独立 OS 进程的 localhost 测试，不能只用 LoopbackTransport。覆盖部分 frame、粘包、非法 JSON、过大帧、断线、重连、重复 request、未认证设备、撤销凭据、服务端重启、event gap、慢 client 和并发关闭。同时用一个仅 import `AgentCore` 的应用测试证明：没有启动 host/listener 时库仍独立工作。

## 5. P8：宿主应用中的双设备真实连续性

### 5.1 首个真实场景

```text
设备 A（桌面）提供 file.read
设备 B（手机或第二台电脑）提交目标并显示/播报结果
Core 在同一个 .vdisk 中维护 identity/persona/task/event/memory
```

由一个实际 Python 应用 import 并拥有 AgentCore，再启动可选 Host adapter；设备 B 发起“读取 A 上的报告并告诉我摘要”时，Core 创建 Task，向 A 派发 `file.read`，把结果落入事件和工件记录，再把结果返回 B。A 产生的 observation 应能被 B 侧下一次上下文编译读取到。验收必须明确区分三个进程/对象：宿主应用、Core library instance、可选 Host adapter。

### 5.2 故障注入

```text
A 在 Action 执行前断线
A 在执行后、回执前断线
Core 在 Task 正在 running 时被杀进程
Core 重启后重复投递相同 request_id
B 重连并带旧 cursor
设备上报序号缺口或重复序号
设备凭据被撤销后重连
```

### 5.3 P8 验收标准

- 手机/桌面所有节点读取同一个 `agent_id` 与 `continuity_id`。
- 同一 Task 的 task_id 不变，所有步骤有确定状态；已成功步骤不重复产生动作。
- 事件序列无静默倒退；发现缺口时明确标记并能从持久化日志恢复或报告不可恢复范围。
- 设备离线时队列持久化策略有明确定义；重启 Device Agent 后队列仍可恢复，或产品规格明确采用内存队列并丢弃时可观测。
- 从任一在线设备可查询同一任务结果和可见的相关记忆。
- Core 重启后验收通过；进程日志和 DataDisk 证据可关联 request/event/task。

## 6. 团队并行文件所有权建议

```text
core-host        pyvdisk/core/host.py, pyvdisk/core/services.py, host tests
network-server   pyvdisk/network/server.py, session.py, network protocol tests
network-client   pyvdisk/network/client.py, transport adapter, client tests
auth-policy      pyvdisk/network/auth.py, core/router.py, auth/router tests
integration      process e2e tests, scripts, AGENT_CORE_OPERATIONS.md
lead             schema/API 冻结、依赖集成、跨模块 review、串行门禁和 release
```

禁止两个子任务同时改同一文件。`pyproject.toml`、CLI 命令入口和 envelope schema 由 Lead 集中集成。模块实现可并行，门禁与真实设备验收串行进行。

## 7. 结束收口验证集

```text
1. 全量 pytest 与 P6/P7/P8 目标测试结果
2. python -m compileall -q pyvdisk
3. 零运行时依赖检查
4. Core 重启恢复报告（DataDisk path/hash、identity version、task/event/memory counts）
5. 双进程或双设备日志（request_id/event_id/sequence/task_id）
6. 鉴权与策略拒绝测试结果
7. 故障注入结果（断线/重复请求/Core crash/replay gap）
8. swarm_check --changed 输出
9. changed files + migration/rollback note
10. 连续两轮门禁全绿，附提交和 tag
```

报告不得包含 token、私钥、完整用户数据或敏感 payload；只保留脱敏 ID 与结果。

## 8. 回滚与阶段推进

- P6/P7/P8 每阶段独立提交并打 `agent-core-p6`、`agent-core-p7`、`agent-core-p8` tag。
- 当前 `.vdisk` schema 仍为 version 1；任何持久化格式变更先做只读兼容性探测与备份，再做显式迁移，不允许启动时静默覆盖。
- 回滚代码不自动回滚已提交数据；迁移须提供备份恢复步骤和旧版可读取性验证。
- P7 在 P6 双写锁、Core restart recovery 未通过前不得开工；P8 在 P7 双进程鉴权与重连门禁未通过前不得接真实设备。
- 进入局域网部署前必须单独评审 TLS/证书管理、凭据轮换、网络暴露面和日志脱敏。

## 9. 首轮两周任务切片

```text
Day 1–2  API/持久化契约 review，确定 CoreHost 构造与 DataDisk lifecycle
Day 3–5  CoreHost + CLI init/status/doctor +真实磁盘重启恢复
Day 6–8  TCP framing server/client + localhost 双进程 hello/heartbeat
Day 9–10 路由、鉴权、PolicyEngine、Action request/response
Day 11–12 event ack/cursor、disconnect/reconnect、幂等和 bounded frame
Day 13–14 桌面+第二设备 E2E、故障注入、连续双门禁、收口报告
```

首轮完成只代表真实设备闭环成立，不宣称多租户、云 HA、端到端加密覆盖所有部署形态或机器人硬件适配完成。

## 10. 产品边界

| 层 | 是否核心产品 | 职责 |
|---|---|---|
| AgentCore Python library | 是 | identity/persona/memory/task/policy/capability 的稳定 API 和生命周期 |
| DataDisk backend | 核心适配器之一 | 单机权威持久化；应用可提供或选择 Core 创建/打开 |
| Core Host | 可选 | 将一个库实例暴露给其他进程/设备 |
| TCP/HTTP/WebSocket adapter | 可选 | 跨进程/网络消息传递 |
| CLI | 可选开发/运维工具 | init/status/doctor/serve，不是应用必须依赖的调用入口 |
| Device plugin/driver | 可选 | 具体平台的本地感知与动作能力 |

版本策略要分别考虑 `pyvdisk` 包版本与 Agent Core API 版本。公共 Facade 一旦公开，需有 API compatibility policy、弃用周期、typing/py.typed 检查及安装包 wheel/sdist 验收；内部子模块可重构，但稳定导入路径保持兼容。
