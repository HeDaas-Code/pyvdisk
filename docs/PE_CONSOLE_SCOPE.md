# PE/EXE 子集范围（P5）

本阶段只做**只读解析**：识别 PE 结构、节表、导入与基址重定位，为后续可行性判断提供数据。**不加载、不映射、不执行 PE 映像**。

## 已覆盖

- DOS `MZ` 头、`e_lfanew`、`PE\0\0` 签名。
- COFF 头：machine、节数、时间戳、可选头大小、characteristics。
- 可选头：PE32 与 PE32+ magic、入口 RVA、ImageBase、SizeOfImage、Subsystem、数据目录数量。
- 节表：名称、VirtualAddress/VirtualSize、RawOffset/RawSize、characteristics。
- 导入表：DLL 名称、按名称导入的函数、按序号导入的条目。
- 基址重定位：块头、类型与偏移计数。

## 明确不做

- 不执行 x86/x64 指令，不模拟 Win32/UCRT/kernel32。
- 不处理资源、异常表、TLS、延迟导入、绑定导入、CLR 头。
- 不提供 GUI、线程、注册表、设备或网络兼容层。
- 不承诺运行任意 `.exe`；执行能力是独立子项目，需要单独立项与验收。

## 后续里程碑（未启动）

1. PE 映射：节到 Guest 地址空间、重定位应用、导入地址表填充。
2. Console 子集：`WriteFile`/`ExitProcess` 等最小 API。
3. 指令解释器或硬件虚拟化后端。

每一层都必须单独通过门禁；解析器通过不代表可以执行。
