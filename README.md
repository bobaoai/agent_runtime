# Agent Runtime for Windows

**Agent Runtime 在 Windows 上运行版本化的 Agent 任务，也支持直接接入带项目指令、业务 Skills、MCP 连接与独立 Python 环境的 Claude Code、Codex 与 Antigravity 原生项目。每次执行通过统一入口启动，按任务声明组装原生 CLI 配置与资源，并交回结构化结果与可审计的运行证据。**

> **版本状态**：当前源码为 `0.3.0.dev7` 未发布候选；最新已发布 Windows 预发包为 `0.3.0.dev2`。

> **本次 dev7 修订**包含 setup/run 共用过滤环境、两家账号目录统一校验与 PG 防转发修复。按本次交付的提交和 wheel SHA 识别修订；此前同版本候选包保留，不自动替换。

> 新执行还保存 `record.tool_trace`（`runtime_tool_trace_v2`），通过现有 `inspect --view tools` / 归档入口读取工具请求、初始化、用量与原生诊断。旧记录保持 v1；同版本历史包不据版本字符串补认 v2 能力。

dev5 新增显式业务环境 `--agent-env NAME` / `agent_environment`，以及零 Provider 调用的 `--check` / `check_task`。完整说明见 [调用输入与静态检查](docs/reference/call-inputs.md)。调用方的登录门禁与业务完整性检查继续独立执行。

> **English Summary** — `agent-runtime-core 0.3.0.dev7` (unreleased candidate) runs versioned single-task invocations through native Windows CLIs (`claude.exe`, `codex.exe`, `agy.exe`), assembles provider-native tool/resource settings by execution preset, validates JSON Schema structured outputs, manages Windows Job process trees and non-acquiring leases, captures declared post-stop deliverables, and supports read-only inspection plus optional PostgreSQL run archiving and task definition storage. Full documentation lives in [`docs/`](docs/README.md); Python API docstrings remain in English; upgrade notes from `0.2.0.dev24` are in [`MIGRATION.md`](MIGRATION.md).

---

## 核心定位与职责划分

业务项目负责定义 Agent 要完成什么工作、输入输出格式及业务验收标准；Agent Runtime 提供稳定的外层执行底座，涵盖四个核心环节：

| Runtime 稳定下来的部分 | 对业务项目意味着什么 |
| --- | --- |
| **1. 版本化任务定义** | 任务指令（Prompt）、输入／输出 JSON Schema 与运行 Preset 作为不可变版本保存（支持本地 `.runtime/tasks/` 或共享 PostgreSQL 单表存储），按精确版本号与 SHA-256 摘要加载。 |
| **2. 资源与工具装配** | 按任务声明的 Preset 与单次参数，组装工作目录、原生工具许可、项目上下文与 MCP 连接白名单；实际访问权限由所选 CLI 与宿主规则决定。模型、effort、超时与任务定义解耦，并记录每项参数的解析来源。 |
| **3. 可控的执行生命周期** | 在 Windows 上以原生 `.exe` + 独占 Job Object（创建时绑定、随结束清理进程树）+ 连续租约运行单次任务；完整处理完成、失败、超时、主动取消与 `request_id` 幂等复用，绝不自动重试未知外部副作用。 |
| **4. 证据留存与可追溯交接** | 严格校验结构化输出，保留原始 stdout/stderr 字节、标准五计数器用量、工具调用轨迹与停止后声明交付物快照，并提供本地多视图查询、显式到期丢弃与可选 PostgreSQL 只插入归档／恢复。 |

---

## 先选接入方式：标准任务调用 vs 原生项目调用

两种方式共用同一套版本化 `TaskDefinition` 与结构化输出契约，区别在于是否允许 CLI 按原生规则加载业务项目自身的指令与 Skills：

| 你的业务形态 | 接入方式 | 关键参数 |
| --- | --- | --- |
| 已有明确的 Prompt、输入输出 Schema，希望在受控环境中完成抽取、审核、分析或单点修改 | **标准任务调用**（默认）：屏蔽项目自身的 `CLAUDE.md` / `AGENTS.md`、斜杠命令与业务 Skills，只按任务定义与显式传入的资源运行 | 按下方四类 Preset 注册任务，传入 `--input` 及所需材料或 `--project-directory` |
| 已有完整的 Claude Code / Codex / Antigravity 业务项目，希望保留项目指令、业务 Skills 与项目 Python 环境 | **原生项目调用**：保留任务合同与证据留存，同时放开 CLI 原生发现项目指令与业务 Skills | 注册为 `code_change` 或 `mcp_data`，调用时显式传 `--project-directory` 与 `--native-project` |

- Claude Code 原生项目加载 `CLAUDE.md` 与 `.claude/skills/`；Codex 与 Antigravity 加载 `AGENTS.md` 与 `.agents/skills/`。
- 每次调用都是全新独立会话（Claude `--no-session-persistence`、Codex `--ephemeral`），绝不串联历史会话状态。

---

## 四类运行环境（Preset）与工具和工作目录矩阵

**按任务需要哪些工具、文件写到哪里、是否连接 MCP 来选择 Preset。** 同一个 Preset 可用于审核、写作、代码修改、数据抽取等任意业务场景，具体做什么由 Prompt 决定；**所有 Preset 均强制校验结构化输出 Schema，并默认关闭 OS Sandbox。**

下表中的目录表示任务约定的读写范围。Codex 默认 `host` 模式按宿主账号权限执行 Shell，`scratch/` 与项目目录不构成 OS 隔离边界；三家 CLI 的原生工具许可仍分别生效。Runtime 会在执行后复核材料副本的字节与属性，但这项检查不提供目录外写入隔离。

| 能力／工具加载边界 | 无工具环境 (`structured_output`) | 独立任务工作区 (`file_review`) | 项目工作区 (`code_change`) | 项目工作区 + MCP (`mcp_data`) |
| --- | --- | --- | --- | --- |
| **适用 CLI** | Claude / Codex / Antigravity | Claude / Codex / Antigravity | Claude / Codex / Antigravity（AGY 须加 `--native-project`） | Claude / Codex（Antigravity 不支持） |
| **结构化输出校验** | 强制（核心契约） | 强制（核心契约） | 强制（核心契约） | 强制（核心契约） |
| **读取文件** | **关闭** | **开启**（`materials/`、`scratch/`、只读依赖） | **开启**（项目目录、可选材料／依赖） | **开启**（项目目录、可选材料／依赖） |
| **写入／编辑文件** | **关闭** | **开启**（约定写入 `scratch/`；材料副本设只读并在执行后复核） | **开启**（约定写入 `--project-directory`） | **开启**（约定写入 `--project-directory`） |
| **文件搜索** | **关闭** | **开启**（Claude 原生 `Grep`/`Glob`；Codex 经 Shell） | **开启** | **开启**（Claude 原生；Codex 经 Shell） |
| **Shell 命令执行** | **关闭** | **按 CLI 严格区分**（见下表） | **按 CLI 严格区分**（见下表） | **按 CLI 严格区分**（见下表） |
| **MCP 工具调用** | **关闭** | **关闭** | **关闭** | **仅开放任务声明的连接白名单** |
| **原生项目上下文 (`--native-project`)** | 不支持 | 不支持 | 可选（AGY 必选） | 可选 |
| **交付物停止后快照 (`--deliverable`)** | 不支持 | 不支持 | 支持（复制到 `attempt/deliverables/`） | 支持（复制到 `attempt/deliverables/`） |
| **CLI 工作目录 (`cwd`)** | Attempt `scratch/`（无文件工具） | Attempt `scratch/`（只读材料在 `materials/`） | 调用方指定的 `--project-directory` | 调用方指定的 `--project-directory` |
| **OS Sandbox 默认值** | **关闭** | **关闭** | **关闭** | **关闭** |

### 三家原生 CLI 的工具与命令暴露差异

工具声明由 Preset 统一定义，但不同原生 CLI 的命令许可机制存在本质差异，Runtime **不翻译、不伪造等价安全隔离**：

| Provider | 原生工具与 Shell 命令暴露规则 |
| --- | --- |
| **Claude Code (`claude_cli`)** | `structured_output` 传 `--tools ""`。其余 Preset 默认只开放文件工具（`Read`/`Grep`/`Glob`/`Edit`/`Write`），**不暴露 `Bash`**；仅在显式传入 `--command-permit 'python *'` 或开启 `--native-project`（开放 `Bash`/`PowerShell`/`Skill`）时才暴露 Shell。`mcp_data` 通过 `--strict-mcp-config` 严格隔离 MCP 白名单。 |
| **Codex (`codex_cli`)** | `structured_output` 显式关闭 `features.shell_tool=false`。其余 Preset 开启原生 Shell 并默认 `--codex-execution-mode host`（`danger-full-access`，受宿主 `execpolicy` 约束，不支持按次 `--command-permit`；如需沙箱须显式传 `configured`）。`mcp_data` 启动前核对宿主清单并显式禁用全部未声明 MCP。 |
| **Antigravity (`antigravity_cli`)** | `structured_output` 仅保留 `finish` 并显式拒绝读写与命令。`file_review` 与 `code_change --native-project` 开放原生文件工具，但**默认写入 `deny: ["command(*)"]` 拒绝一切命令**；仅在显式提供原生锚定正则（如 `--command-permit 'regex:^python script\.py$'`）时放行对应命令。全程拒绝 `mcp(*)`、`read_url(*)`、`execute_url(*)`。 |

> 随时可运行 `agent-runtime-inspect --providers` 查看当前版本支持矩阵与命令规则语法（不调用模型）。

---

## 总体业务流程

```mermaid
flowchart LR
    S1["1. 环境准备<br/>安装 wheel + 原生 CLI 登录<br/>agent-runtime-setup [--smoke]"] --> S2["2. 任务注册<br/>定义 Prompt + Schema + Preset<br/>agent-runtime-registry register"]
    S2 --> S3["3. 受控执行<br/>单次运行 + 租约 + Job 进程树<br/>agent-runtime-test-run"]
    S3 --> S4["4. 观测与校验<br/>输出 / 日志 / 文件 / 工具轨迹<br/>agent-runtime-inspect"]
    S4 --> S5["5. 归档与生命周期<br/>PG 只插入归档 / 恢复 / 清理<br/>或本地到期丢弃"]
```

---

## 5 分钟快速开始

前置要求：**Windows 11**、**Python 3.11+**，并已安装且在终端完成原生登录（`claude auth login` / `codex login` / `agy`）。完整安装、MCP 导入与 PostgreSQL 部署请阅读 [统一安装与部署手册](docs/installation.md)。

```powershell
# 1. 安装 Runtime 包（可选 [postgres] / [cli_tools]）
python -m pip install ".[cli_tools,postgres]"

# 2. 初始化项目根目录（发现原生 .exe、安装内置操作 Skills、写入 .runtime/config.json，不调模型）
agent-runtime-setup --root C:\work\my_project --provider claude

# 3. 显式烟测验证已登录 CLI（消耗 1 次无工具模型调用）
agent-runtime-setup --root C:\work\my_project --provider claude --smoke --model claude-sonnet-5-5 --effort low

# 4. 注册版本化任务（也可通过 Python TaskDefinition + register_task）
agent-runtime-registry register --root C:\work\my_project --bundle .\examples\01_structured_output\task.json --selection-out C:\work\selection.json

# 5. 执行任务并查看结果与工具轨迹
agent-runtime-test-run --root C:\work\my_project --selection C:\work\selection.json --input .\examples\01_structured_output\input.json --transport claude_cli --model claude-sonnet-5-5 --effort low --progress --record-out C:\work\run.json
agent-runtime-inspect --record C:\work\run.json --view output
agent-runtime-inspect --record C:\work\run.json --view tools
```

或者直接运行零 Mock 的业务样例验证端到端能力：

```powershell
python .\examples\05_python_e2e_archive.py --validate-only
pwsh -NoProfile -File .\examples\01_structured_output\run.ps1 -Transport claude_cli -Model claude-sonnet-5-5 -Effort low
```

---

## 产品文档导航

全部正式产品文档统一沉淀在 [`docs/`](docs/README.md) 目录：

| 文档 | 内容说明 | 适用角色 |
| --- | --- | --- |
| [**文档中心总览**](docs/README.md) | 按角色快速定位全部指南、模块设计与参考手册 | 全部成员 |
| [**产品总览与职责边界**](docs/overview.md) | 产品定位、四方边界、核心概念模型、端到端主流程、三家 CLI 边界与非目标 | 全部成员 |
| [**统一安装与部署手册**](docs/installation.md) | Windows 宿主机准备、原生 CLI 登录、wheel 安装、Setup/Smoke、MCP 导入、`wscred` 与 PG 两套 Schema 部署及上线门禁 | 接入方、运维、DBA |
| [**用户使用指南**](docs/user-guide.md) | 本地／PG 任务注册、4 类 Preset 实战、原生项目与命令许可、交付物快照、本地观测、PG 归档与清理／到期丢弃 | 业务研发、Agent 开发者 |
| [**系统架构与数据契约**](docs/architecture.md) | 总体分层、调用生命周期时序、`.runtime/` 布局、JSON Schema 契约、五计数器用量、PG 表结构与全局预算 | 架构师、核心研发 |
| [**分模块设计说明书**](docs/README.md#分模块详细设计) | 7 大核心子系统（覆盖核心源码模块）的职责、状态机、边界与工程细节 | 核心研发、代码评审 |
| [**权威参考手册**](docs/README.md#权威参考手册) | [CLI 命令参考](docs/reference/cli.md) · [Python API 参考](docs/reference/python-api.md) · [配置文件契约](docs/reference/configuration.md) | 研发、运维、集成方 |
| [**运维排障与恢复 Runbook**](docs/runbook.md) | 退出码速查、高频故障决策表、纯存储恢复 SOP 与运维红线 | 运维、一线排障 |
| [**可运行业务样例**](examples/README.md) | 5 套零 FakeCLI 真实业务样例（PowerShell + Python 全链路）与真实测试索引 | 业务接入、测试 |
| [**迁移指南**](MIGRATION.md) / [**版本记录**](CHANGELOG.md) | 从 `0.2.0.dev24` 迁移的保留／退役边界与版本演进记录 | 历史项目升级 |
