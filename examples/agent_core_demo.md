# Agent Core 演示脚本

`examples/agent_core_demo.py` 是一个单文件、纯标准库、无网络的可运行演示，用真实对象验证
Agent Core 的六个契约点。它不是示意图：每一行 `[ok]` 后面都对应一条断言，断言失败即
`AGENT CORE DEMO: FAIL -- <原因>` 且退出码 1。

```bash
python examples/agent_core_demo.py
echo $?        # 0 = PASS
```

依赖只有 `pyvdisk.core.records` 与 `pyvdisk.core.schema` 两个**已存在**模块。仍在并行开发的模块
（目前是 `pyvdisk.device.registry`）通过 `_optional()` 可选导入：导入成功走真实注册链路，
不可用则退化为 `DeviceRecord.transition()` 走生命周期表，两种情况都打印 `[ok]`，且都不影响退出码。

## 1. 这个 demo 验证了哪六件事

| 幕 | 验证的事实 | 任务树阶段 | 依据 |
|---|---|---|---|
| 1 身份 | `AgentIdentity` 经 `to_dict()` → JSON 文件 → `from_dict()` 后 `agent_id` / `continuity_id` / `version` / `created_at_ns` 全部不变，且 `validate_named("agent_identity", ...)` 返回 `[]` | **P0**（P0.1 冻结核心对象 Schema；P0.2 持久化前提） | `records.py:105-136`、`schema.py` 的 `AGENT_IDENTITY` |
| 2 人格与版本 | `PersonaState.bump()` 生成新版本：`version 1 → 2`、`detail_level high → medium`、`source_event` 落到新副本上，并且**旧副本未被就地修改** | **P0**（P0.1 版本字段）+ **P4**（人格连续性：写入必须产生事件与版本） | `records.py:164-173` |
| 3 设备注册 | 两个设备（`desktop` / `mobile`）注册后处于 `inactive`、`version=1`；`activate()` 后 `active`、`version=2`，能力清单原样保留。注册表不可用时退化为 `unconfigured → inactive → active` 且 `active → unconfigured` 被 `LIFECYCLE_TRANSITIONS` 拒绝 | **P3**（P3.1 LocalDeviceAgent / P3.2 设备生命周期） | `records.py:19-26, 234-244` |
| 4 任务图 | 三步图 `file.read → file.read → artifact.create`，`step-2` 依赖 `step-1`、`step-3` 依赖 `step-2`；`ready_steps()` 每轮只放出恰好一个可执行步骤，全部 `succeeded` 后任务 `created → planned → running → completed` | **P2**（P2.1 Task/Step/Run、P2.2 依赖与调度） | `records.py:382-413` |
| 5 记忆 | `MemoryRecord` 被 `supersede` 后：旧记录 `superseded_by` 指向新记录且 `active=False`，新记录 `supersedes` 指回旧记录且 `active=True`，`version+1`，而两者 `key()`（`subject|predicate|object`）相同 | **P4**（记忆写入链 proposal → conflict check → commit；旧版本不覆盖新版本） | `records.py:288-293` |
| 6 Schema 校验 | 缺 `subject` 的 payload 被 `validate_named("memory_record", ...)` 精确报在 `$.subject: required`；补齐后同一校验返回 `[]` | **P0**（P0.1 "Schema 文件可独立校验"） | `schema.py:283-335` |

阶段口径来自 `docs/TEAM_TASK_TREE.md` 的 P0/P1/P2/P3/P4 编号；本 demo 不覆盖 P1（协议 envelope）
与 P5（跨设备场景），那两层需要真实链路，见第 3 节。

## 2. 预期输出样例

以下为一次真实运行（`continuity_id`、`memory_id` 为每轮随机生成，其余字段名与取值稳定）：

```text
PyVDisk Agent Core demo · 6 acts · stdlib only · no network
records: pyvdisk.core.records  schema: pyvdisk.core.schema
registry: available

=== act 1/6 · 身份 · AgentIdentity (P0.1) ===
agent_id       = agent.demo01
continuity_id  = continuity-ae18d65533e4
version        = 1
schema_version = 1
persona_ref    = /.core/persona.json
round-trip     = 294 bytes on disk, 0 schema errors, agent_id/continuity_id/version identical
[ok] identity survives serialize -> file -> deserialize unchanged

=== act 2/6 · 人格与版本 · PersonaState.bump (P0.1 / P4) ===
v1: detail_level=high style=direct version=1
v2: detail_level=medium style=direct version=2 source_event=demo.persona.tune
version 1 -> 2, previous state untouched, detail_level high -> medium
[ok] persona edits are append-only and versioned

=== act 3/6 · 设备注册 · lifecycle (P3) ===
device.desktop.main  type=desktop  lifecycle=active   version=2 capabilities=file.read,screen.read,browser.open,terminal.run
device.mobile.phone  type=mobile   lifecycle=active   version=2 capabilities=notification.read,screen.read
2 devices registered (inactive, v1) and activated (v2); capabilities preserved
[ok] DeviceRegistry register -> activate round-trip verified

=== act 4/6 · 任务图 · TaskRecord / TaskStep (P2) ===
goal=读取桌面报告并生成摘要 status=running
step graph: step-1[file.read] -> step-2[file.read] after step-1 -> step-3[artifact.create] after step-2
ready_steps() = ['step-1']
step-1 -> succeeded, ready_steps() = ['step-2']
step-2 -> succeeded, ready_steps() = ['step-3']
step-3 -> succeeded, ready_steps() = []
final: status=completed version=7 steps=step-1:succeeded,step-2:succeeded,step-3:succeeded
[ok] 3-step dependency graph drained in order, task completed (version 7)

=== act 5/6 · 记忆 · MemoryRecord / supersede (P4) ===
v1: memory_id=mem-314bee0f774e48a3 version=1 superseded_by=mem-demo0002 active=False
v2: memory_id=mem-demo0002 version=2 supersedes=mem-314bee0f774e48a3 active=True
key v1=user|prefers|compact_tables  key v2=user|prefers|compact_tables
[ok] supersede keeps one live record and one closed record, same key, version+1

=== act 6/6 · Schema 校验 · validate_named (P0.1) ===
illegal payload (no subject) -> 1 error(s):
  - $.subject: required
legal payload -> []
[ok] schema rejects the broken payload at $.subject and accepts the fixed one

AGENT CORE DEMO: PASS
```

注册表尚不可用时，第 3 幕换成这段（其余五幕不变，仍是退出码 0）：

```text
=== act 3/6 · 设备注册 · lifecycle (P3) ===
[skip: pyvdisk.device.registry 不可用 — P3 并行开发中，改用 DeviceRecord 转换演示]
device.desktop.main  type=desktop  lifecycle=unconfigured capabilities=file.read,screen.read,browser.open,terminal.run
device.mobile.phone  type=mobile   lifecycle=unconfigured capabilities=notification.read,screen.read
device.desktop.main: unconfigured -> inactive -> active (version 1 -> 3)
illegal transition rejected: illegal device transition active -> unconfigured
[ok] DeviceRecord transitions verified (fallback path, 2 devices, 1 illegal move rejected)
```

两次运行的差异只有随机 ID（`continuity_id`、`memory_id`）；版本计数恒定（任务 `version=7` =
3 次步骤更新 + 2 次状态转换 + 初始 1，设备 `version=2` = 注册 + 激活），字段名与判定条件不变。

## 3. 如何把它扩展成真实设备链路

demo 里所有"设备"都是内存里的 `DeviceRecord`，任务步骤只是直接置 `succeeded`。要变成真实链路，
按 `docs/TEAM_TASK_TREE.md` 的 **P5 首个跨设备场景**推进，验收链按顺序落地：

```text
入口设备 → Core → Device Registry → desktop.file.read
→ Task/Step/Run → Event Log → 摘要 → 任意设备查询结果
```

四步扩展，每一步都能直接对着本 demo 的对应幕替换：

1. **第 3 幕 → 真实注册**：把 `_device()` 的内存构造换成设备进程启动时向 Core 注册
   （`POST /v1/devices/register`，见 `docs/AGENT_CORE_EVOLUTION.md` 第 5 节），能力清单由
   `DeviceRegistry` 持久化到 `__devices__`，心跳走 `heartbeat(device_id)`，断线用 `degrade()` /
   `recover()` 走 `degraded → recovering → active`，而不是直接减掉设备。
2. **第 4 幕 → 真实 dispatch**：`TaskStep` 的 `capability` 与 `target_device` 保持不变，但每步执行改成
   `RunAttempt`（`records.py:416`）：`begin_step` 用 `idempotency_key` 保证重复 request 不重复执行，
   成功后 `with_step(status="succeeded", run_id=.../output_ref=...)`，失败走 `attempts` / `max_retries`
   与 `recovering`。`ready_steps()` 仍是唯一的调度入口，不要另写一遍依赖判断。
3. **第 5 幕 → 真实记忆链**：`supersede` 的两条记录改为经 `MemoryStore.propose()` → 冲突检查 →
   `commit()` 落库（`pyvdisk/memory/store.py`），`source_event` / `source_device` 必须是真实事件
   （手机写入、桌面可查），向量索引用 `embedding_ref` 关联 `VectorDisk`。
4. **第 1 幕 → 中心状态**：`identity.json` 不再写临时目录，而是落到 CoreState 的
   `/.core/identity.json`（P0.2），保证 8 条验收链中的"重挂载后状态一致"和"任意设备查询同一 task_id"。

P5 要求的故障注入（桌面断线、Core 重启、重复请求、任务中断、事件重复补传）就是在上面四步之上跑
demo 的断言：把第 4 幕的 `ready_steps()` 序列在重启后重放，仍必须得到 `['step-1'] → ['step-2'] →
['step-3'] → []`，且已完成步骤不重复执行。那一层的门禁是
`tests/test_device_agent.py tests/test_device_reconnect.py tests/test_event_replay.py`（P3.3）。

扩展时保持本 demo 不变，把它当回归基线：任何一层改坏，`python examples/agent_core_demo.py` 会先红。
