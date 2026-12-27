# P7 交付状态与验证记录

## 1. 目标

P7 收敛 Agent Core 的可替换持久化后端和恢复边界。验收要求是 backend injection、scoped 隔离、关闭语义和孤儿 step 恢复都有专项测试，且目标测试、全量测试、零依赖导入和 compileall 连续两轮通过。

## 2. 落地清单

| 文件 | 作用 |
|---|---|
| `pyvdisk/agent_backends.py` | `InMemoryBackend`、`CheckpointBackend`、`ScopedBackend`、`BackendDoctor` 和 DataDisk backend 工具 |
| `pyvdisk/core/state.py` | `CoreState.from_backend()`、注入 backend 的生命周期和关闭 latch |
| `pyvdisk/agent.py` | `AgentCore.open(path=\|disk=\|backend=)` 三选一以及资源所有权 |
| `pyvdisk/runtime/tasks.py` | 恢复时按 step 状态清理残留 `running` step |
| `tests/test_agent_backend_injection.py` | backend 注入、scoped 隔离、借用语义和孤儿 step 恢复回归 |
| `tools/phase_gate.py` | P7 目标测试映射和门禁入口 |

## 3. 验证

本工作树已执行 `tools/phase_gate.py --phase P7 --twice`。

- P7 专项测试：53 passed
- 全量测试：1032 passed, 9 skipped, 3 warnings, 35 subtests passed
- 零运行时依赖检查：PASS
- compileall：PASS

跳过项来自本机未安装的 `hnswlib`、`wasmtime` 和浏览器，属于可选能力测试。

## 4. 当前边界

- backend injection 不改变 DataDisk 的事务边界。
- `AgentCore` 仍是嵌入式库，网络 Host 和 `serve` 适配器留给后续阶段。
- `TaskRuntime.recover()` 继续拒绝未启动任务的恢复请求，这是既有契约。

本次后续迭代另外补上了 VScript 的 Vector/Log undo、快照恢复时的孤儿文件清理和 DataDisk close 失败诊断，详见 `docs/CONTRACTS.md` 与 `tests/test_vscript_vector_log_undo.py`。
