# Windows Runtime 文档入口

## 当前职责边界

Runtime 按本次参数配置并启动 `claude -p`、`codex exec`，处理自己发起的外层调用的时限与取消，接收日志、退出状态和最终结果，并保存执行事实与任务留档。

本次资源范围包括可读文件、可写目录、可用 MCP，以及网关／数据库绑定。CLI 内部如何运行由 CLI 负责；MCP、网关和数据库内部授权由对应服务负责。Runtime 不另建权限判定器、默认回调桥、平台沙箱或内部进程监督方案。

| 设计层级 | 当前权威文档 |
| --- | --- |
| T0 总章 | [Agent Runtime §5.1](../../../designDoc/the_agent_runtime.md#51-external-executor-boundary) |
| T1 执行总约与四种常用场景 | [Execution Charter §5.1–5.2](../../../designDoc/agent_runtime_00_execution_charter.md#52-常用调用场景) |
| T2 场景配置、调用与留档 | [Invocation §4.3](../../../designDoc/agent_runtime_08_agent_execution_adapter_contract.md#43-常用调用场景) 及 §6.6 |
| T2 默认定义与验证 | [Registry §6.1](../../../designDoc/agent_runtime_01_module_contract_and_assembly.md#61-module-共用行为与-reviewer-默认环境)、[Capability Verification §4](../../../designDoc/agent_runtime_11_agent_capability_verification.md#4-capability-and-operation) |
| T2 授权集成边界 | [External Authority Integration §4](../../../designDoc/agent_runtime_09_authorization_integration_contract.md#4-capability-and-operation) |

## 当前状态

Design 已完成收敛与旧方案删除。2026-11-15 用户授权按新 Design 继续改代码并删除多余实现；原 Orca Opus 5.5 xhigh worker 已确认续接，当前先准备准确工程方案，再由 Astra 独立审核方案与代码，Primary 负责整体验收。现有代码尚未验收；没有切换共享 Python 环境或启用定期清理。

旧 IPC、沙箱和深入进程管理方案及其配套草稿、规格、方案审核材料已删除，不保留历史副本。它们不再是后续任务。

四个常用场景为纯文本／结构化输出、文件审核、代码开发并运行命令、已有 MCP／网关查询。普通 agent／Reviewer 默认采用 `provider_managed`，沿用所选 CLI／宿主配置；不强制断网或操作系统沙箱。已明确选择的严格要求与历史定义保持原义。

当前设计审核与验证见 [Design 落地记录](outer_cli_boundary_design/status.json)，当前任务事实见 [当前协调状态](PRIMARY_CONTINUATION_20261114.json)。

MCP 数据研究包含基本的本地保存和读回处理；最小 MCP-only 用例不代表整个场景。Reviewer 允许范围按真实历史用量及本次审核需要配置，不默认开放全量 Shell；见 [Invocation §8.2](../../../designDoc/agent_runtime_08_agent_execution_adapter_contract.md#82-必做命令限制命令与领域许可)。

当前总章明确三阶段外层合同：启动前任务组装、运行中外层控制和日志接收、结束结果／记录／留档。普通 Agent 要提供实际原生文件读写；CLI 内部执行由 CLI 自己负责。
