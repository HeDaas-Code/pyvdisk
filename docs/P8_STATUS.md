# P8 第一切片状态与验证记录

## 1. 当前范围

P8 仍处于 `in_progress`。本切片提供可选的标准库 TCP adapter，不改变 `AgentCore.open()` 的嵌入式默认行为，也不启用 CLI `serve`。

## 2. 已落地

| 文件 | 作用 |
|---|---|
| `pyvdisk/adapters/auth.py` | 设备凭据生成、验证、轮换和撤销，元数据不包含 bearer token |
| `pyvdisk/adapters/tcp/session.py` | 4 字节大端长度帧的 socket session、最大帧限制和并发发送锁 |
| `pyvdisk/adapters/tcp/client.py` | hello/auth 握手、同步 request/response、heartbeat 和 `Transport.call()` |
| `pyvdisk/adapters/tcp/server.py` | localhost 默认监听、握手、认证、session 限制、请求绑定和线程化连接处理 |
| `pyvdisk/core/router.py` | 显式 capability handler、agent/device 绑定和幂等响应缓存 |
| `tests/test_network_adapter.py` | 真实 localhost socket 的认证、撤销、绑定、过大帧和幂等回归 |

## 3. 已运行验证

- `tests/test_network_adapter.py tests/test_device_reconnect.py`
  - `40 passed`
- `tests/test_network_adapter.py`
  - `10 passed`, including one independent `spawn` process pair
- `python -m compileall -q pyvdisk`
  - PASS
- 零依赖导入
  - PASS

## 4. 尚未闭合

- 两个独立 OS 进程的 localhost 门禁。
- event ingest、持久化 ack/cursor、断线重连和 replay gap。
- heartbeat 超时到 `DeviceRegistry.degraded` 的联动。
- Core Host 的任务/能力路由与真实 CLI adapter。
- 凭据持久化、TLS/非 loopback 绑定和服务端重启恢复。

当前实现只把请求边界接入显式注册的 handler，不宣称 P8 网络阶段已经完成。
