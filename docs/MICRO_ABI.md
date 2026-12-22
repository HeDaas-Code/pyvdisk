# ms-abi-1 协议说明

本文件冻结微系统协议层的第一版常量与数据形状。实现位于 `pyvdisk/micro/`，只依赖标准库。

## 常量

| 名称 | 值 |
|---|---|
| `ABI_VERSION` | `1` |
| `PAGE_SIZE` | `4096` |
| `MAX_ARGS` | `8` |

## 错误码

| 名称 | 值 | 含义 |
|---|---|---|
| `MS_OK` | 0 | 成功 |
| `MS_EINVAL` | 1 | 参数或格式错误 |
| `MS_ENOENT` | 2 | 对象不存在 |
| `MS_EACCES` | 3 | 权限或内存保护错误 |
| `MS_ENOMEM` | 4 | 资源耗尽 |
| `MS_EEXIST` | 5 | 已存在 |
| `MS_EBUSY` | 6 | 状态冲突 |
| `MS_ETIMEDOUT` | 7 | 超时 |
| `MS_ECANCELLED` | 8 | 被取消 |
| `MS_ECAPABILITY` | 9 | 能力不足或越权衰减 |
| `MS_EABI` | 10 | ABI / 架构不匹配 |
| `MS_ELINK` | 11 | 符号或依赖缺失 |
| `MS_EIO` | 12 | 宿主或存储 IO 失败 |
| `MS_ENOSYS` | 13 | 未实现的系统调用或格式 |

## 调用信封

```text
CallEnvelope {
    abi_version : u32          // 必须等于 1
    syscall_nr  : u32          // Syscall 编号
    flags       : u32          // NOWAIT=1, CANCELABLE=2
    argc        : u32          // ≤ 8
    args        : [u64; 8]
}
```

## Handle 编码

```text
63..56  type tag   8 bit   file=1 process=2 thread=3 memory=4
                            provider=5 capability=6 event=7 device=8
55..24  generation 32 bit  槽位每次关闭后 +1
23..0   slot       24 bit  单表最多 16,777,216 个句柄
```

`0` 永远无效；类型标签或 generation 不匹配一律 `MS_EINVAL`。

## 系统调用编号

| 组 | 调用与编号 |
|---|---|
| process | `spawn 0x0101`、`exit 0x0102`、`wait 0x0103`、`signal 0x0104`、`checkpoint 0x0105` |
| thread | `create 0x0201`、`join 0x0202`、`yield 0x0203`、`cancel 0x0204` |
| memory | `map 0x0301`、`protect 0x0302`、`unmap 0x0303` |
| fs | `open 0x0401`、`read 0x0402`、`write 0x0403`、`seek 0x0404`、`stat 0x0405`、`mkdir 0x0406`、`remove 0x0407`、`rename 0x0408`、`sync 0x0409` |
| clock | `monotonic 0x0501`、`sleep 0x0502` |
| device | `read 0x0601`、`write 0x0602` |
| runtime | `bridge_call 0x0701` |
| event | `create 0x0801`、`set 0x0802`、`reset 0x0803`、`wait 0x0804` |

## Manifest

### Runtime Manifest

必填：`runtime_id`、`version`、`abi`（必须 `ms-abi-1`）、`architecture`、`memory_model`、`filesystem_model`、`hash_algorithm`（`sha256`）、`entry.init_symbol`、`entry.gate_symbol`。

可选：`libraries`（`name/version/abi/source`；`source=host-provider` 时必须带 `provider`）、`limits`（`max_memory/max_threads/max_handles`）、`network`、`clock`。

### Program Manifest

必填：`program_id`、`format`、`architecture`、`abi`、`entry`、`runtime`、`runtime_version`。

可选：`version`、`argv`、`permissions`（`read/write/network/device`）、`limits`（`memory/cpu_seconds/threads/open_files`）。

### Provider Manifest

必填：`provider_id`、`kind`、`abi`、`architecture`、`provider_version`。

`kind=HOST_LIBRARY` 时必填：`backend`、`bridge_version`。其余：`requires`、`exports`（`symbol/bridge_id/args/returns`）。

## 不变量

1. 宿主指针、fd、线程句柄、TLS 地址、库地址不得进入 Guest 可见结构。
2. 能力只能衰减：操作、资源范围、过期时间、配额都不得超出父能力。
3. 句柄在关闭后必须使旧值失效（generation 变化）。
4. 任何清单字段错误都返回稳定错误码与 `detail`，不静默降级。
