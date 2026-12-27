# PyVDisk 微系统编码阶段

门禁协议：每阶段必须 `tools/phase_gate.py --phase Pn` 连续两次通过，并由独立 verifier 复核后，才进入下一阶段。

| 阶段 | 目标 | 状态 | 门禁记录 |
|---|---|---|---|
| P0 | 协议冻结（`pyvdisk/micro/` 骨架） | gate_passed | `.gate/P0.json`（连续两次 PASS） |
| P1 | DataDisk 补偿/截断修复 | gate_passed | `.gate/P1.json`（连续两次 PASS） |
| P2 | VScript 统一到 ms-abi-1 + ExecutionService 契约 | gate_passed | `.gate/P2.json`（连续两次 PASS） |
| P3 | WASM 执行器 + Syscall Broker + Guest VFS + 最小检查点 | gate_passed | `.gate/P3.json`（连续两次 PASS） |
| P4 | 宿主进程执行器 + Host Provider Bridge + 依赖闭包 | gate_passed | `.gate/P4.json`（连续两次 PASS） |
| P5 | PE/EXE 子集预研（解析器，需人工 go/no-go） | gate_passed | `.gate/P5.json`（连续两次 PASS） |
| P6 | WebView 执行器（网页为核心的程序） | gate_passed | `.gate/P6.json`（连续两次 PASS） |
| P7 | Agent Core 后端注入与恢复边界 | gate_passed | `tools/phase_gate.py --phase P7 --twice`（目标测试 + 全量测试） |

状态取值：`planned` → `in_progress` → `gate_failed` → `in_progress` → `gate_passed` → `tagged`。

## 收敛定义

- 门禁连续两次 exit 0（第二次为无代码变更后的复跑）。
- 专项测试全绿，全量测试无退化。
- 无新增 `TODO` / `FIXME` / 占位注释；新用例不得无理由 skip。
- `CHANGELOG.md` 与版本号已更新。
- 独立 verifier 签字（附 `.gate/Pn.json` 证据）。
