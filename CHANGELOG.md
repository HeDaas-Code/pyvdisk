# 变更日志

记录用户可见的变更。版本号与 `pyproject.toml` 的 `version` 一致；更早的历史见 git 提交。
本文件从 issue #1（核心缺口复盘）的修复开始维护，条目按该清单的编号标注。

## [Unreleased]

### Agent Core 订阅与设备发现

- 增加 `core.events.subscribe`、`topics` 和 `core.devices.set_capabilities`，附独立库存看板示例。
- 统一任务运行与恢复的进度主题，恢复事件跨主题顺序和截断游标，写入失败时不发布未保存事件。
- 多主题或发生裁剪的 `__events__` 增加空键元数据。可导入旧映射，旧版读取器可能无法打开新镜像。

### Agent Core 本地派发与事件回放
- `core.tasks.run` 可以直接使用 `LocalDeviceAgent`。处理器收到步骤的 `input`，旧版 `handle` 继续支持 `payload`。
- 修复离线响应被当作新请求补发的问题。补发按顺序取队首，发送失败时保留未发送项。
- 上下文按 `event_limit` 取事件，移除固定的 20 条上限。单主题连续事件分页只复制当前页。
- 事件恢复使用正式协议校验。无效记录会报错，后端读取异常会传给调用方。已有合法事件的存储格式保持不变。

### 进行中 — Agent Core P8 网络 adapter 第一切片
- 新增可选标准库 TCP client/server、长度帧 session、hello/auth 握手、heartbeat 和最大帧拒绝。
- 新增内存设备凭据的生成、验证、轮换与撤销，以及 `CoreRouter` 的显式 capability handler、设备绑定和幂等响应缓存。
- P8 仍未完成，CLI `serve`、event ack/cursor、断线重连和双独立进程门禁继续保持未实现状态。

### 完成 — Agent Core P7 后端注入与恢复边界
- `AgentCore.open(backend=...)` 支持内存、Checkpoint 和 scoped key-value backend，不要求 DataDisk。
- `CoreState.from_backend()` 保持版本化状态与关闭语义，注入的 backend 由调用方拥有。
- `TaskRuntime.recover()` 会清理运行记录已终态但 step 仍为 `running` 的孤儿状态。
- 新增 backend injection 与恢复回归测试，并将 P7 纳入 `tools/phase_gate.py`。

### 修复 — 发布信息同步
- `pyvdisk.__version__` 与 `pyproject.toml` 的 `0.9.0` 对齐。
- README 的测试说明改为当前工作树基线，不再保留 0.4.x 时期的测试数字。

### 完成 — VScript 跨挂载事务撤销
- Vector 集合和 Log 流的创建、删除、更新、追加、ack、compact 与 retention 现在在事务中写入目录快照。
- 进程内 rollback 与 WAL 崩溃恢复都使用同一 `restore_tree` undo 解释器，恢复入口同时支持 FS、Vector 和 Log 挂载。
- 快照恢复会先清理变更后目标树，避免新生成的日志 segment 或临时文件在回滚后残留。
- `DataDisk.close()` 保持释放镜像的行为，并通过 `last_checkpoint_error` 暴露关闭期间被保留的 checkpoint 失败。
- 新增 `tools/benchmark_infrastructure.py` 和 `docs/PERFORMANCE.md`，固定 Checkpoint、Queue、Vector、Log 的可重复本地基线。

## [0.9.0] - 2026-12-23

### 新增 — WebView 执行器（P6）
- **`WebViewExecutor`**（`pyvdisk/micro/executors/webview.py`）：以 headless 浏览器引擎运行网页为核心的 Guest 程序；页面由临时本地 origin 从 Guest VFS 提供，支持 `fetch` 同源资源、DOM/JS 结果回读与墙钟超时。
- **浏览器发现**：`PYVDISK_WEBVIEW_BROWSER` 或 PATH 中的 Chrome/Chromium/Edge；找不到返回 `MS_ENOSYS`，不静默降级。
- **协议扩展**：`ExecutorKind.WEB`、`ExecutionRequest.format`；`MicroExecutionService` 按请求格式构建 manifest，可注入 `WebViewExecutor` 执行 `format=web`。
- **测试**：内联 HTML/JS、资源 `fetch`、无限脚本超时、缺失浏览器、服务分发。

## [0.8.0] - 2026-12-23

### 新增 — PE/EXE 子集预研（P5）
- **`pyvdisk/micro/pe/`**：只读 PE 解析器。解析 DOS/PE 签名、COFF 与可选头（PE32/PE32+）、节表、导入表（DLL、按名/按序号）与基址重定位；畸形输入统一返回 `MS_EINVAL`。
- **`report` / `render_text`**：结构化与文本摘要，供后续可行性判断使用。
- **`docs/PE_CONSOLE_SCOPE.md`**：明确只做解析、不加载不执行；列出 Console 子集的后续里程碑与必须单独验收的边界。

## [0.7.0] - 2026-12-23

### 新增 — 宿主执行与桥接（P4）
- **`HostProcessExecutor`**（`pyvdisk/micro/executors/host_process.py`）：NATIVE 后端；临时工作根、`/input` 注入、`output` 产物清单、环境覆盖、墙钟超时与退出码。
- **`ProviderBridge`**（`pyvdisk/micro/bridge.py`）：按 `ProviderManifest` 通过 ctypes 只暴露声明的纯函数；缓冲区复制，缺失库/符号返回 `MS_ELINK`，调用失败返回 `MS_EIO`。
- **`check_closure`**（`pyvdisk/micro/closure.py`）：runtime/版本/ABI/架构、Guest 库、Host Provider 与能力授予的依赖闭包判定，输出 `Verdict` 与闭包哈希。
- **结果扩展**：`ExecutionResult.artifacts` 记录输出文件路径、大小与 sha256。

## [0.6.0] - 2026-12-23

### 新增 — WASM 与系统层（P3）
- **`WasmExecutor`**（`pyvdisk/micro/executors/wasm.py`）：基于可选依赖 `wasmtime` 的 WASI 执行器；支持 WAT/`_start`、WASI argv/env/stdin/stdout/stderr、fuel 上限与内存上限。核心仍零依赖；未安装 wasmtime 时用例 skip。
- **`GuestVFS`**（`pyvdisk/micro/vfs.py`）：`/input`、`/output`、`/tmp` 挂载表，`..` 越界拒绝、快照、摘要与文件清单。
- **`MicroCheckpointStore`**（`pyvdisk/micro/checkpoint.py`）：checkpoint 镜像 v1（run_id、内存摘要、VFS 摘要、link table），原子写入与校验。
- **`SyscallBroker`**（`pyvdisk/micro/syscall.py`）：decode → lift → authorize → dispatch → convert → audit 顺序与钩子；权限拒绝返回 `MS_ECAPABILITY`。
- **依赖**：新增 extra `wasm = ["wasmtime>=15"]`。

## [0.5.0] - 2026-12-23

### 新增 — VScript 执行器与服务契约（P2）
- **`VScriptExecutor`**（`pyvdisk/micro/executors/vscript.py`）：把 VScript 作为首个 SCRIPT 执行器接入 ms-abi-1；支持内联源码或从 DataDisk 读取入口文件，参数、stdout 与墙钟/输出预算映射到 VScript `Policy`。
- **`MicroExecutionService`**（`pyvdisk/micro/service.py`）：`submit`/`enqueue`/`run_next`/`status`/`cancel`/`logs`/`inspect`；复用 `RunStateStore` 与 `DurableQueue`，以 `operation_id` 做幂等键，记录终态结果。
- **`ExecutionRequest`/`ExecutionResult`**（`protocol.py`）与 `SyscallDispatcher`（`syscall.py`）骨架；`clock.monotonic`、`clock.sleep` 已注册，其余系统调用返回 `MS_ENOSYS`。
- **测试**：VScript 直接运行与执行器输出逐字节一致；队列入队/领取/完成；`operation_id` 幂等；取消与日志查询。

## [0.4.1] - 2026-12-23

### 新增 — 微系统协议骨架（P0）
- **`pyvdisk/micro/`**：ms-abi-1 协议层。包含稳定错误码 `ErrorCode`、调用信封 `CallEnvelope`、系统调用编号表 `Syscall`、Guest 句柄编码与 `HandleTable`（type/generation/slot）、协议对象记录、能力衰减规则，以及 Runtime / Program / Provider 三类 manifest 的严格解析与执行器注册协商（`ExecutorRegistry`）。
- **文档**：新增 `docs/MICRO_ABI.md`，冻结 ABI 常量、错误码、句柄位域、syscall 编号与 manifest 字段。
- **门禁**：新增 `tools/phase_gate.py` 与 `docs/PHASES.md`，阶段化推进以机器门禁与两次连续通过为收敛条件。

### 修复 — 补偿失败语义（P1）
- `DataDisk` 的补偿失败不再被吞掉：`_apply_undo` 或 participant `abort` 失败时不写 `compensated`，`checkpoint_wal()` 拒绝截断并抛 `DataDiskError`；恢复报告新增 `failed` 明细，故障修复后可重试完成补偿。

## [0.4.0] - 2026-09-30

### 新增 — 零依赖与跨平台（issue #2）
- **Windows 兼容层**：新增 `pyvdisk/compat.py`，把全部平台原语收敛到一处 —— 定位读写（`os.pread/pwrite` ↔ `lseek`+`read/write` + 互斥）、文件锁（`fcntl.flock` ↔ `msvcrt.locking`）、目录 `fsync`、`uid/gid`、符号链接探测。此前 `pyvdisk/infrastructure/checkpoint.py` 顶层 `import fcntl`，在 Windows 上连导入都会失败。现在除 `compat.py` 外，包内不再直接触碰这些原语，`tests/test_compat.py` 用一条守卫测试固定该约束。
- **去外部依赖**：`dependencies` 由 `["hnswlib>=0.8.0"]` 改为 `[]`。`VectorDisk` 新增内置 flat 索引后端（`pyvdisk/vector_index.py`），无 hnswlib 时自动回退，查询由 O(log n) 变 O(n) 但结果一致；索引文件带 `PVFLAT01` 魔数标识写入方，**两种后端互相可读**（hnswlib 写的盘无 hnswlib 也能查，反之亦然）。hnswlib / fusepy 降级为可选 extra：`pyvdisk[vector]`、`pyvdisk[fuse]`。
- **单文件快速上手**：新增 `examples/quickstart.py`（仅标准库，Windows / Linux 通用，无外部依赖），自底向上演示块设备、事务与检查点、向量检索、结构化日志、VScript、AgentSandbox。

### 新增 — AgentSandbox（issue #2）
- **`AgentSandbox`**：把 DataDisk 包成可直接交给 Agent 框架的工作区。`create()` / `open()`、`tools(style="openai"|"anthropic"|"mcp")`、`dispatch(name, arguments)`、`call()`（返回结构化 `ToolResult`）、`stats()`。
- **六个内置工具**：`write_file`、`read_file`、`list_files`、`make_directory`、`delete_file`、`run_script`；`read_only=True` 时按 capability 层拒绝写（不只是隐藏工具），`allow_delete=False` 可单独关掉删除。
- **路径空间是镜像不是宿主**：`..` 直接拒绝（不解析，便于审计留痕），`C:\Windows\x` 映射为镜像内 `/C:/Windows/x`；`/.system`、`/.vectors`、`/.logs` 及其清单文件对读写与列举一律不可见，脚本入口（`_SandboxFS`）与 Python 入口共用同一套路径规则。
- **审计**：每次工具调用（含被拒绝的调用）写入哈希链审计流 `agent-audit`，记录工具名、参数、状态、错误类型与能力摘要；`audit()` / `verify_audit()` / `retain_audit()` 可查、可校验、可裁剪。
- **`run_script`**：盘内 VScript 执行，默认不允许宿主读写（`host_read_roots` / `host_write_roots` 显式开启），脚本超时与输出/写入字节数均受限，避免脚本刷爆模型上下文。

### 修复 — ACID 与事务
- **A1** DataDisk 事务不再只覆盖 metadata：FS/Vector/Log 副作用走写前撤销日志（`kind=undo`），`abort()` 可回滚。
- **A2** participant 副作用在崩溃后由持久化的写前补偿日志按逆序补偿，并写入 `compensated` 标记；补偿幂等，重复 mount 结果一致。
- **A3（§8.6 一半）** `abort()`（含 `with` 块抛异常触发的隐式 abort）现在会按 enlist 逆序通知 participant `abort(txid, intents)`，并先把 intent 落盘；此前只有 mount 恢复会通知。
- **A5** VFS 后端的 `CheckpointStore` 也走临时文件 + `fsync` + `os.replace`，与 host 后端一致。

### 修复 — 队列与执行
- **B1** 队列操作体持久化，任务可跨进程续跑。
- **B5** `fail()` 走指数退避 + 抖动 + 最大延迟，不再立即回 `queued`。
- **B9** host 侧 Checkpoint/Queue 使用跨进程 `flock` + 原子替换。
- **C3** ExecutionService 对 Python 可调用对象同样启用 capability（ScopedDataDisk），治理承诺不再被绕过。
- **C4** `submit` 遇到 running 状态不再返回永不完成的 handle。

### 修复 — 日志、WAL 与恢复
- **B2** WAL 支持检查点与截断（`wal.ckpt.json` 记录明细），恢复不再每次全量重放。
- **B7** DataDisk 与 VScript 共用同一份 WAL 实现与恢复入口，`vscript run --wal` 是真实消费者。
- **C1** `LogDisk.compact()` 保留 consumers/event_ids，不再丢游标与去重表。
- **C2** `enforce_retention` 同步清理 `event_ids` 并校验消费者游标。

### 修复 — VScript
- **A4** `?.` 具备真正的空安全语义（`null?.a` 返回 `null`），不再被当成 `.`。
- **C8** 每个可撤销的 `fs.*` 变更都在生效**之前**记账，进程内回滚与崩溃恢复共用同一份 undo 解释器；旧内容 ≥64 KiB 落 `/.system/tx`，不再整份驻留内存。
- **C9** `host.*` 有了真实入口：`--host-read-root / --host-write-root` 注入 `Policy`，未授权时报错直接给出打开方式。
- **C8/D 附带**：FUSE 桥的 `readlink` 改回 lstat 语义（此前读任何符号链接都返回 EINVAL）；触发器水位线改用单调 `sequence`（此前用随机 uuid 事件 id 做文本比较，会丢约一半事件）；触发器注册即校验 pattern/stream。

### 新增能力
- **B4** 审计可读：`query(run_id/task_id/status/since/until/limit/newest_first)`、显式 `retain()`、默认开启的哈希链 `verify()` 与 `head()`。
- **D** `cron`、`triggers`、`fuse_mount` 从无测试到 69 例覆盖。
- **E** 打包补全 `pyvdisk.infrastructure` / `pyvdisk.vscript` 子包与 `py.typed`；补 `LICENSE`、`CHANGELOG.md`；CI 覆盖 3.9–3.12 与 Lint。

### 已知未完成（issue #1 剩余）
- **A3** Vector 在 `records_checksum` 不符时直接抛错，Log 只做段校验：文档承诺的“校验并按需重建”尚未实现。
- **B3** 无指标/健康检查模块。
- **B6** 无独立 worker 守护进程、优雅 drain 与运行中中断点。
- **C7** 多处全量重建/整文件重写（向量 HNSW、Log segment、`CheckpointStore.set`、RunState 幂等 key 扫描）。
- 当时边界：VScript 的 `vector.*` / `log.*` 变更不入 undo 记账；该边界已在后续未发布迭代中补齐。嵌套 `transaction` 的子事务在日志中归属自己的 txid。

## [0.3.0]

`pyproject.toml` 当前声明的版本，也是本文件开始维护时的版本。功能范围见 README 与 `docs/`。
