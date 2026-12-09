# Agent Runtime 文档中心

本目录为 **Agent Runtime for Windows** 产品文档，对应当前源码 `agent-runtime-core 0.3.0.dev7` 未发布候选；最新已发布 Windows 预发包为 `0.3.0.dev2`。文档按使用阶段与架构层级组织，源码 docstring 保持英文，产品、设计与运维文档统一使用中文。

当前为按用户要求沿用 dev7 的修订候选，包含已验收的环境修复及新增的 v2 执行事实；旧 dev7 包仍保留。接入时同时核对交付提交、wheel SHA 和投影 schema，不能仅凭版本字符串区分候选。

---

## 按角色快速进入

| 你的角色／目标 | 推荐阅读路径 |
| --- | --- |
| **首次了解产品与能力边界** | [产品总览与职责边界](overview.md) → [可运行业务样例](../examples/README.md) |
| **首次在 Windows 上安装并跑通** | [统一安装与部署手册](installation.md) → [用户使用指南](user-guide.md) |
| **日常业务任务开发与集成** | [用户使用指南](user-guide.md) → [CLI 命令参考](reference/cli.md) / [Python API 参考](reference/python-api.md) / [配置契约](reference/configuration.md) |
| **外部平台／Worker 接入** | [外部接入、调用输入与静态检查](reference/call-inputs.md) → [setup 返回与 CLI 参数](reference/cli.md) → [启动内容证据](reference/launch.md) |
| **运维上线、PG 建库升级与排障** | [统一安装与部署手册 §5](installation.md#5-可选中央-postgresql-部署与升级dba--owner) → [运维排障与恢复 Runbook](runbook.md) |
| **架构评审与二次开发** | [系统架构与数据契约](architecture.md) → [分模块详细设计](#分模块详细设计) |
| **从 `0.2.0.dev24` 老版本升级** | [迁移指南](../MIGRATION.md) → [版本记录](../CHANGELOG.md) |

---

## 核心产品文档

| 文档 | 核心内容 |
| --- | --- |
| [产品总览与职责边界](overview.md) | 产品定位、四方职责划分、核心领域概念、端到端主流程、四类 Preset 严格工具加载边界、三家 CLI 差异与非目标 |
| [统一安装与部署手册](installation.md) | 宿主机前置、三家原生 CLI 安装登录、wheel/extras 安装、`agent-runtime-setup` 与 `--smoke`、MCP 导入、`wscred` 凭据、PG 两套 Schema（归档库／任务定义库）初始化与升级、上线联调门禁 |
| [用户使用指南](user-guide.md) | 本地与 PG 任务注册、4 类 Preset 实战、原生项目与命令许可、交付物快照与上下文标签、本地观测与工具轨迹、PG 归档检索恢复、清理与本地到期丢弃 |
| [系统架构与数据契约](architecture.md) | 三层代码架构、单次调用全链路时序、`.runtime/` 目录规范、核心 JSON Schema 契约、`normalized_tokens_v1` 用量口径、PostgreSQL 表结构、全局限额与退出码总览 |
| [运维排障与恢复 Runbook](runbook.md) | 退出码判读、高频故障处理决策表、纯存储恢复 SOP 与运维红线 |

---

## 分模块详细设计

按 `src/agent_runtime/` 的 7 大核心子系统逐一展开模块职责、状态机、关键不变量、接口契约与工程实现细节：

| 模块编号 | 设计文档 | 对应源码模块 |
| --- | --- | --- |
| **01** | [任务定义与版本注册表](modules/01-task-registry.md) | `definitions.py`, `task_store.py`, `legacy.py` |
| **02** | [单次执行引擎与幂等控制](modules/02-execution-engine.md) | `runtime.py`, `call_inputs.py` |
| **03** | [三家 Provider 原生适配层](modules/03-provider-adapters.md) | `providers.py`, `launch.py`, `invocation/invocation_schema_projection.py` |
| **04** | [Windows 原生运行时底座](modules/04-windows-runtime-core.md) | `invocation/`（进程与 Job、租约与零抢占观察、POSIX 替换与句柄目录操作、流采集与进度通道） |
| **05** | [交付物快照、本地观测与轨迹分析](modules/05-deliverables-observability.md) | `deliverables.py`, `run_records.py`, `trace.py`, `trace_observation.py` |
| **06** | [PostgreSQL 只插入归档与恢复](modules/06-postgres-archive.md) | `archive.py` |
| **07** | [环境准备、CLI 网关与基础组件](modules/07-setup-and-cli.md) | `setup.py`, `cli.py`, `__init__.py`, `foundation/*`, `skills/*` |

---

## 权威参考手册

| 参考手册 | 内容覆盖 |
| --- | --- |
| [CLI 命令参考](reference/cli.md) | 5 个控制台命令（`setup` / `registry` / `test-run` / `inspect` / `archive`）的完整子命令、参数表、互斥约束、退出码与输出格式 |
| [Python API 参考](reference/python-api.md) | `agent_runtime` 顶层 26 个惰性导出符号的分类签名、核心参数、返回值与异常契约 |
| [配置文件契约](reference/configuration.md) | `.runtime/config.json` 与 `.runtime/execution_parameters/*.json` 的完整字段规范、正则校验与安全边界 |
| [最终启动内容与内部核对](reference/launch.md) | 最终 argv、控制文件、解析结果、差异、脱敏与三家 Provider 对应样例；供消费方独立检查 |
| [持久化执行事实 v2](reference/tool-trace.md) | 同次运行保存的工具请求与身份、初始化、原生用量和诊断；读取位置、可读性状态、完整性与历史边界 |
| [外部接入、调用输入与静态检查](reference/call-inputs.md) | 本次 dev7 修订的完整接入顺序、系统账号与业务环境、准备/执行事实字段、无模型检查及责任边界 |

---

## 样例与真实测试

- **可运行业务样例**：[examples/README.md](../examples/README.md)（零 `FakeCLI`，覆盖全部 4 类 Preset、原生项目、交付物快照与隔离 PG 归档）
- **真实 CLI 验收套件**：[tests/real/README.md](../tests/real/README.md)（运行方法） · [tests/real/RESULTS.md](../tests/real/RESULTS.md)（历史实测留证）

## 维护合同与候选状态

- [R1 / R2 维护记录](maintenance.md)：已审设计、消费方约束与 dev5–dev8 修订沿革；对外接入以以上参考手册为准，验证证据见 [RESULTS.md](../tests/real/RESULTS.md)。
