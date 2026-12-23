# WebView 执行器定位

WebView 执行器是**给大模型/Agent 使用的 headless Web 渲染基础设施**，不是桌面应用运行时。

## 定位

- 输入：Guest 网页程序（HTML / JS / CSS / 资源），来自 `.vdisk` 的 `/programs/<id>` 或请求内联数据。
- 执行：headless Chrome / Chromium / Edge（外部浏览器引擎）。
- 输出：渲染后的 DOM 写入 `ExecutionResult.stdout`，状态与退出码见 `status` / `exit_code`。
- 资源边界：临时本地 origin 只服务本次站点，`..` 越界路径拒绝，超时强杀浏览器进程组。

## 明确不加载 GUI 后端

- 不弹窗、不创建桌面窗口。
- 不集成 pywebview / WebView2 / GTK / Qt，不提供 GUI 依赖或 extra。
- 浏览器路径由 `PYVDISK_WEBVIEW_BROWSER` 或 PATH 查找；找不到返回 `MS_ENOSYS`。

## 给大模型的接口约定

- 程序格式：`format = "web"`。
- 结果读取：`result.stdout` 是最终 DOM 文本；`result.value` 保留执行附加信息。
- 资源注入：`ExecutionRequest.parameters["files"]` 或 Guest VFS。
- 超时：`limits.wall_ms`，超时映射 `timed_out` / 退出码 124。

## 后续增强范围（仍为 headless）

结构化页面快照（title / 可见文本 / 链接）、控制台日志、截图产物；不引入桌面窗口后端。
