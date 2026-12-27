# 单机基础设施性能基线

这是一个用于比较实现变化的本地基线，不是 CI 性能门禁。命令会创建临时 `.vdisk`，依次测量 Checkpoint、DurableQueue、Vector 和 Log 的公开 API。

```bash
.venv/bin/python tools/benchmark_infrastructure.py --items 100 --size-mib 64
.venv/bin/python tools/benchmark_infrastructure.py --items 500 --size-mib 64
```

## 2026-12-27 本地结果

环境是 Python 3.12.16、Linux x86_64、内置 flat vector backend。每个命令只执行一次，数值用于识别趋势，不代表跨机器性能承诺。

| 项目 | 100 项 | 500 项 |
|---|---:|---:|
| Checkpoint `set` | 34.821 ms | 251.131 ms |
| Queue enqueue + claim + complete | 274.114 ms | 8345.392 ms |
| Vector `upsert` | 363.642 ms | 2382.81 ms |
| Log `append` | 432.888 ms | 6701.38 ms |

## 结论

- Queue 在 500 项时明显出现全量状态重写和扫描成本，优先调查增量 checkpoint 或批量提交接口。
- Log append 会反复重写 manifest 和当前 segment，适合先做批量 append 或 segment 缓存实验。
- Vector upsert 当前每次更新索引，批量 upsert 的路径应优先于单条调用优化。
- Checkpoint 本身增长较平稳，但它是 Queue 和 Agent Core 多个状态面的共同写入底座。

性能优化必须保持单机语义、崩溃恢复和 exactly-once 约束。先增加基准和故障测试，再改变持久化写入策略。
