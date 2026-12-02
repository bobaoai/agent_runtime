# 样例 04 原生项目指令（Claude）

- 本项目提供名为 `demo_catalog` 的本地合成 MCP 服务，包含只读工具 `get_dataset_info`。
- 执行数据核对任务时，请直接调用 `demo_catalog` 的 `get_dataset_info` 工具，并在 `out/mcp_report.txt` 中写入返回的 `dataset_code` 与 `owner`。
