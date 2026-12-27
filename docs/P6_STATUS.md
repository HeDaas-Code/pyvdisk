# P6 交付状态与验证记录

本文保留 P6 交付时的历史验收快照。P7 后续状态与当前测试基线见 `docs/P7_STATUS.md`。

## 1. 结论

P6 第一刀已通过动态验收：公共 Facade、嵌入集成、后端、CLI、恢复测试与示例全部实跑通过。

```text
P6 新增测试   82 passed
P6 交付时全量回归  1006 passed, 9 skipped, 2 warnings, 35 subtests passed
compileall    PASS
P6 双轮门禁   GATE CONVERGED
所有权检查    OK（loom-facade 已登记 9 个新文件）
```

## 2. 落地清单

| 文件 | 角色 |
|---|---|
| `pyvdisk/agent.py` | 公共 Facade：`AgentCore`、`AgentCoreConfig`、`DeviceService`/`TaskService`/`MemoryService`/`EventService`/`ContextService` |
| `tests/test_agent_public_api.py` | 导入面、配置校验、关闭语义 |
| `tests/test_agent_embedding.py` | 真实 `.vdisk` 嵌入、任务派发、记忆、事件、上下文、重开持久化、借用盘不被关闭 |
| `pyvdisk/agent_backends.py` | `KeyValueBackend`/`InMemoryBackend`/`CheckpointBackend`/`ScopedBackend`/`BackendDoctor`/`open_data_disk_backend` |
| `tests/test_agent_backends.py` | 34 个后端用例 |
| `pyvdisk/agent_cli.py` | 可选 CLI：`init`/`status`/`doctor`；`serve` 以退出码 2 拒绝并指向 P8 |
| `tests/test_agent_cli.py` | 10 个 CLI 用例 |
| `tests/test_agent_recovery.py` | 9 个恢复/持久化用例 |
| `examples/embed_agent_core.py` + `.md` | 宿主应用嵌入示例 |
| `tests/test_embed_example.py` | 示例可执行性测试 |
| `docs/AGENT_CORE_PUBLIC_API.md` | 公共 API 契约文档 |

`tools/phase_gate.py` 的 `P6` 已从"无专属测试"改为指向上述 P6 测试文件。

## 3. 验收中修掉的缺陷

| # | 现象 | 位置 | 修复 |
|---|---|---|---|
| 1 | 空 `continuity_id` 被传给 `AgentIdentity.create()`，因显式空值覆盖默认生成而 `SchemaError` | `pyvdisk/agent.py::_bootstrap_identity` | 只把非空的 `agent_id`/`continuity_id` 传入，其余交由记录层生成 |
| 2 | `hasattr(AgentCore, "devices")` 为假，类级 introspection 找不到服务门面 | `pyvdisk/agent.py::AgentCore` | 增加类级占位属性，实例化后覆盖为具体服务 |
| 3 | `close()` 后读取会透明重挂镜像（`closed` 只是标志） | `pyvdisk/core/state.py` | `CoreState` 增加粘性关闭 latch：`_store()` 在关闭后抛 `CoreStateError`；`mount()` 可显式重开 |
| 4 | 关闭后事件门面的纯内存读取仍可返回 | `pyvdisk/agent.py::EventService` | 增加 `closed_check`，关闭后抛 `AgentCoreError("core is closed")` |
| 5 | P6 文件未登记到蜂群所有权矩阵，`swarm_check --changed` 报 9 个 UNOWNED | `tools/ownership.json` | 新增 `loom-facade` 归属 |
| 6 | `phase_gate` 的 P6 没有目标测试，只能 SKIP | `tools/phase_gate.py` | 映射到 6 个 P6 测试文件 |

同步更新了 `docs/AGENT_CORE_PUBLIC_API.md` 中已失效的四处描述（`transport=` 回退、`find_capability` 的 `agent_id` 过滤、`tasks.run` 错误消息、关闭语义）。

## 4. 尚未闭合（留给 P7）

| # | 事项 | 说明 |
|---|---|---|
| ~~1~~ | ~~`agent_backends` 未接入 `AgentCore.open()`~~ | P7 已闭合：`open(backend=...)` 注入契约 + `CoreState.from_backend` |
| ~~2~~ | ~~`recover()` 可能留下 `running` step~~ | P7 已闭合：按 step 状态而非 run 状态回退，新增 9 个用例 |
| 3 | `recover()` 对 `waiting/created/planned` 直接抛错 | 契约明确为仅接受 running/failed/recovering，未改 |
| 4 | `save_identity(increment=True)` 首次写入不递增 | 既有行为，跨重开保持稳定，暂不改 |
| 5 | 2 条 setuptools license 格式弃用警告 | 需在 2027-02-18 前把 `project.license` 改为 SPDX 字符串 |

## 5. 复现命令

```bash
cd "$(git rev-parse --show-toplevel)"
.venv/bin/python -m pytest -q tests/test_agent_public_api.py tests/test_agent_embedding.py \
    tests/test_agent_backends.py tests/test_agent_cli.py tests/test_agent_recovery.py \
    tests/test_embed_example.py
.venv/bin/python -m pytest -q
.venv/bin/python examples/embed_agent_core.py
.venv/bin/python tools/swarm_check.py --matrix tools/ownership.json --changed
.venv/bin/python tools/phase_gate.py --phase P6 --twice
```
