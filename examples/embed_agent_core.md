# 嵌入 Loom Agent Core：`examples/embed_agent_core.py`

这个示例演示一个宿主 Python 应用如何把 Loom（`pyvdisk.agent.AgentCore`）当成普通库嵌入：
进程内创建、使用、关闭，不启动 daemon、不监听端口、不起后台线程。单文件、纯标准库、无网络、无 sleep。

运行：

```bash
python examples/embed_agent_core.py
```

成功时退出码 0，最后一行是 `EMBED DEMO: PASS`；失败时打印 `EMBED DEMO: FAIL -- <异常类型>: <消息>` 并以 1 退出。

## 这段示例证明了什么

1. **一个 `.vdisk` 就是一个 Agent 的完整状态容器。**
   `AgentCore.create(path, AgentCoreConfig(display_name=..., size_bytes=...))` 在
   `tempfile.TemporaryDirectory()` 里新建镜像；身份（`core.identity.agent_id`、
   `core.identity.continuity_id`）在创建时引导生成并持久化，不依赖外部服务。

2. **设备是同一 Agent 的身体节点，注册即绑定。**
   `core.devices.register(device_id, device_type=..., platform=...,
   capabilities=["file.read"], activate=True)` 返回 `DeviceRecord`；
   `lifecycle` 直接是 `active`，`agent_id` 与 `core.identity.agent_id` 一致，
   `core.devices.find_capability("file.read")` 能按能力找回这台设备。

3. **任务图与真实分发可以解耦。**
   `core.tasks.create(goal, [ {step_id, capability, target_device, input}, ... ])` 得到
   `TaskRecord`（`status == "created"`）；`core.tasks.run(task_id, transport=本地 _Transport)`
   驱动整张图，返回 `DispatchResult`，其 `status == "completed"`、
   `steps_executed` 等于步数。**transport 只是一个暴露 `call(request)` 的对象**，
   示例里的 `_Transport` 记录每次请求并返回带
   `status/output/artifacts/error/event_seq` 的响应，因此不需要 socket、不需要设备在线。

4. **记忆与 prompt 上下文是 Core 的职责。**
   `core.memory.remember(subject, predicate, object_, content, type_=...)` 写入
   `MemoryRecord`，`core.memory.recall("紧凑")` 能按内容召回同一条 `memory_id`；
   `core.context.compile(device_id=..., task_id=..., query=...)` 返回
   `CompiledContext`，其 `to_prompt_block()` 输出可直接交给模型的分段文本
   （`## 身份 / ## 人格 / ## 当前意图 / ## 相关记忆 / ## 可用能力 / ## 约束`）。

5. **事件流可校验，不是装饰。**
   `core.events.append("/agent/demo", "agent.demo.started", {...})` 返回带单调
   `sequence` 的事件；`core.events.verify("/agent/demo")` 为 `True`，
   `core.events.count(...)` 与 `core.events.last_seq(...)` 与追加次数一致。

6. **关闭再重开同一镜像，状态不丢。**
   `core.close()` 之后用 `AgentCore.open(同一 path, config=...)` 重开：
   `identity.agent_id` / `identity.continuity_id` 不变，`tasks.get(task_id).status` 仍是
   `completed`，设备、`memory_id` 与事件校验结果全部还在。这证明宿主应用可以按需
   “打开—干活—关掉”，持久化不是进程内存的假象。

## 预期输出（行格式来自示例代码）

下面每行的字段名与结构就是示例真实打印的字段；尖括号内是运行时值，
`agent_id`、`continuity_id`、`task_id`、`memory_id`、`context_version` 每次运行都不同，
`tmp` 路径也每次不同。

```text
[ok] core created: agent_id=<agent-id> continuity_id=<continuity-id>
[ok] device active: device_id=device.desktop.main lifecycle=active capabilities=file.read
[ok] task created: task_id=<task-id> status=created steps=read,summarize
[ok] task dispatched: status=completed steps_executed=2 runs=2 step_output_ref=mem://reports/q4.md
[ok] memory written: memory_id=<memory-id> type=preference recall_hits=1
[ok] context compiled: context_version=<int> token_estimate=<int> memories=1
--- prompt block begin ---
## 身份
- agent_id: <agent-id>
- continuity_id: <continuity-id>
- display_name: Loom Embed Demo
...
## 相关记忆
- [preference] 用户偏好紧凑表格

## 可用能力
- file.read

## 约束
- allow_write: true
- approval: auto
- max_steps: 100
--- prompt block end ---
[ok] events appended: topic=/agent/demo count=2 last_seq=<int> verify=True
[ok] reopened image: agent_id=<agent-id> task=<task-id>/completed devices=1 memories=1 events=2
[ok] cleanup: temporary directory removed (<tmp-path>)
EMBED DEMO: PASS
```

说明：

- `## 身份` 段按字段名排序输出（`_section_identity` 对 `sorted(identity.items())` 渲染），
  `identity.to_dict()` 还包含 `created_at_ns`、`updated_at_ns`、`persona_ref`、
  `schema_version`、`source`、`version` 等字段，所以实际行数比上面节选多。
- `token_estimate` 的定义是 `len(to_prompt_block()) // 3` 且至少为 1，因此是随身份
  时间戳变化的整数，不写死。
- `[skip: ...]` 只会出现在能力索引查不到设备、或临时目录仍存在时；正常路径全部是 `[ok]`。
  `tests/test_embed_example.py` 要求至少 5 行 `[ok]`。
- `output_ref` 来自两处：transport 响应 `artifacts` 的第一项会写进 `TaskStep.output_ref`；
  `TaskRecord.artifacts` 不会被 `complete_step` 自动填充，所以示例打印的是 `step_output_ref`。

## 把本地 transport 换成真实设备 transport

示例里的 `_Transport` 是唯一与“设备”耦合的地方，接口只有一个方法：

```python
def call(self, request):  # request 携带 request_id/capability/device_id/task_id/
    ...                   # step_id/run_id/input/idempotency_key/context_version
    return response       # 需暴露 ok/status/output/artifacts/error/event_seq
```

真实适配器按同一形状实现即可，Core 的其余部分不改：

1. **选择传输**：进程内设备用本地对象；同机另一进程用 Unix socket / 命名管道；
   跨机用 WebSocket / TCP / HTTP。请求与响应的字段以
   [`docs/AGENT_CORE_API.md`](../docs/AGENT_CORE_API.md) 的 `pyvdisk/protocol/` 章节为准。
2. **序列化请求**：`pyvdisk.protocol.envelopes.make_request` 生成的 envelope 有
   `to_dict()`；线上传输发送它的字典形式，接收端按同样的 schema 重建。
3. **幂等与重试**：`request.idempotency_key` 由 `task_id:step_id:attempt`
   组成，设备端应据此去重；失败响应把 `status` 设为 `failed` 并在 `error`
   里给出 `{code, message}`，Core 会通过 `fail_step(retry=True)` 走重试路径。
4. **事件回传**：响应里的 `event_seq` 会进入 `step.completed` / `step.failed`
   事件负载，设备端应把本地事件序号带回，便于 Core 与设备对账。
5. **能力协商**：设备注册时的 `capabilities` 与 `core.devices.find_capability(...)`
   是唯一的路由依据；多设备时给 `core.tasks.create` 的步骤填 `target_device`，
   或配置 `AgentCoreConfig(default_device=...)`。

更完整的路线图与分层约定见
[`docs/LOOM_DEVELOPMENT_PLAN.md`](../docs/LOOM_DEVELOPMENT_PLAN.md)（产品分层、P0–P5 基线、
可选 adapter 的边界）。注意：仓库当前没有 `docs/AGENT_CORE_PUBLIC_API.md`，
公开 API 参考实际位于 [`docs/AGENT_CORE_API.md`](../docs/AGENT_CORE_API.md)。
