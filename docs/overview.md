# 产品总览与职责边界

## 1. 产品定位

**Agent Runtime for Windows** 是面向企业级 Windows 环境的**单任务原生 CLI 执行器与证据层**。它把一份版本化的任务定义（Prompt、输入／输出 JSON Schema、执行 Preset）稳定地交给本机已登录的原生 CLI（Claude Code、Codex 或 Antigravity）执行一次，校验结构化结果，并将原始日志、标准用量、参数来源、工具轨迹与声明的交付物快照沉淀为可审计的本地记录和可选的 PostgreSQL 归档。

在评测、代码审核、自动化分析或工作流节点等场景中，上层业务系统或编排平台负责组织题库、参考答案、业务评分与批量实验；Runtime 专注于单次任务执行的**确定性边界与可追查证据**。

---

## 2. 四方职责边界

清晰划分四方权责，防止 Runtime 越界演变为黑盒平台：

| 责任方 | 拥有什么 | 绝不越界做什么 |
| --- | --- | --- |
| **Agent Runtime** | 版本化任务注册与内容哈希；单次调用的目录／环境／参数组装与来源记录；Windows Job 进程树生命周期；输出 Schema 校验；本地运行记录、零抢占租约观测、工具轨迹摘要；停止后交付物只读快照；可选 PG 归档与**仅限自有 Attempt 目录**的清理／到期丢弃 | 不做多节点 Workflow 调度或持久化状态机；不自动重试未知外部副作用；不托管 Provider 登录态、OAuth 或业务密钥；不清理或覆盖业务 `project_directory` 与业务数据库；普通命令不执行数据库 DDL |
| **任务所有者（业务项目）** | 业务 Prompt、输入／输出 Schema 含义、业务验收标准、项目源码与业务数据库、`--deliverable` 清单与 `--context-tag` 上下文标签 | 不把 Runtime 技术状态 `completed` 当作业务质量审批 |
| **Provider 原生 CLI** | 模型推理、内部工具调用、本地登录态、自身 MCP 协议实现与服务端授权 | Runtime 不绕过其原生认证，不对模型正文做二次宽容 JSON 提取来掩盖结构违规 |
| **数据库 Owner / 运维** | 中央 PG 归档库（`run_archive`）与任务定义库（`task_definition`）的 Schema 建表与原子升级 DDL、最小权限应用角色授予、本机 `wscred` 凭据托管 | 应用角色仅持有 `USAGE` 与 `SELECT, INSERT`，不授予 `UPDATE` / `DELETE` / `ALTER` |

---

## 3. 核心概念模型

| 概念 | 含义与关键不变量 |
| --- | --- |
| **TaskDefinition（任务定义）** | 不可变的单任务版本单元：绑定 `task_id`、`version`、`prompt`、`input_schema`、`output_schema`、`preset`、`mcp_connections`、`output_mode` 与 `metadata`。**绝不绑定模型、effort、超时或凭据。** |
| **Selection（精确选择文件）** | 由代码生成的任务指针（本地 `runtime_task_selection_v1` 或跨项目 PG `runtime_postgres_task_selection_v1`），固定 `task_id`、`version` 与 `definition_sha256`，防止后续注册新版本静默替换线上调用。 |
| **Preset（运行环境预设）** | 声明本次任务允许的工具与工作区形态，共 4 种：`structured_output`、`file_review`、`code_change`、`mcp_data`。 |
| **Attempt（单次尝试现场）** | Runtime 独自拥有的单次执行目录（`<attempt_workspace_root>/<attempt_id>/`），保存输入、Prompt、只读材料副本、`scratch/`、交付物快照、`output.json` 与记录副本；受兄弟目录排他租约与封存标记保护。 |
| **Run Record（运行记录）** | 单次调用的权威事实文档（`runtime_run_record_v1`），在进程启动前即写入 `running` 状态，结束并封存后原子更新为终态（`completed` / `failed` / `cancelled`）。 |
| **Deliverable（声明交付物）** | 项目任务中由调用方通过 `--deliverable` 显式声明的相对文件路径；仅在进程**确认停止后**从项目目录句柄锚定只读复制到 `attempt/deliverables/`，绝不回写原项目。 |
| **Run Archive（中央归档）** | 显式触发的 PostgreSQL 只插入档案（`run_archive` + `archive_content`），写入后通过独立新连接逐文件回读校验 SHA-256 与字节长度，并生成代码签发的回执（Receipt）。 |

---

## 4. 总体端到端流程

```mermaid
flowchart TD
    subgraph P1["阶段一：环境准备（一次性 / 幂等）"]
        A1["安装 wheel 与原生 CLI 并完成本机登录"] --> A2["agent-runtime-setup 写入 config.json 与内置 Skills"]
        A2 --> A3["可选：agent-runtime-setup --smoke 验证单家 CLI"]
    end

    subgraph P2["阶段二：任务版本注册（只读模型无关）"]
        B1["编写 TaskDefinition / module_registration.json"] --> B2["agent-runtime-registry register [--store NAME]"]
        B2 --> B3["产出不可变版本与 Selection 摘要文件"]
    end

    subgraph P3["阶段三：单次受控执行"]
        C1["agent-runtime-test-run / run_task"] --> C2["四层参数解析 + 前置校验 + request_id 幂等检查"]
        C2 --> C3["准备 Attempt + 持连续租约 + 原子发布 running 记录"]
        C3 --> C4["Windows Job 启动原生 .exe + 流式采集 + 停止确认"]
        C4 --> C5["材料完整性复核 + 结构化输出校验 + 交付物停止后快照"]
        C5 --> C6["封存 Attempt + 原子双写终态记录 + 释放租约"]
    end

    subgraph P4["阶段四：观测、归档与生命周期管理"]
        D1["inspect --list / --view output|log|files|tools"]
        D2["archive save / list / read --extract-to / cleanup"]
        D3["inspect --discard-local [--apply] 本地到期丢弃"]
    end

    P1 --> P2 --> P3
    C6 --> D1
    C6 --> D2
    C6 --> D3
```

---

## 5. 接入方式与 Preset 严格工具边界

### 5.1 两种接入方式

- **标准任务调用（默认）**：聚焦任务定义本身，通过各 CLI 的原生选项抑制项目指令、斜杠命令与业务 Skills；宿主认证、原生权限及 CLI 版本仍会影响执行，不能保证跨宿主行为完全一致。
- **原生项目调用（`--native-project`）**：适用于已有成熟指令与业务 Skills 的项目。放开 CLI 按原生规则加载项目上下文，同时仍保留 Runtime 的输入输出 Schema 校验、进程树生命周期、参数来源取证与交付物快照。

原生模式沿用 CLI 的项目和宿主发现规则。放入选定业务 Skills 只表示这些资源可被发现，Runtime 不保证排除用户目录、所选 CODEX_HOME 等位置的其他指令或 Skills，也不提供排他 Skills 选择接口。实际发现范围取决于 CLI 版本及宿主配置。

### 5.2 四类 Preset 资源与工具边界

表中的文件读写目录表示任务范围；实际访问限制取决于 Provider 原生许可与宿主配置。尤其 Codex 默认 `host` 模式使用宿主账号权限，任务目录不构成 OS 隔离边界。材料副本的执行后完整性复核也不提供目录外写入隔离。

| Preset | 定位 | 必需／可选资源 | 文件读写 | Shell 命令 | MCP 白名单 | 原生项目 | 交付物快照 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `structured_output` | 纯结构化推理、分类、抽取 | 仅 JSON 输入（拒绝一切文件／目录／许可／MCP） | 关闭 | 关闭 | 关闭 | 不支持 | 不支持 |
| `file_review` | 材料阅读、分析与独立草稿产出 | 可选 `--material-root` / `--material` / `--all-materials` / `--read-only-dependency` | 读材料＋写 `scratch/` | 按 CLI 规则 | 关闭 | 不支持 | 不支持 |
| `code_change` | 在业务项目内读写代码、运行命令与产出文件 | 必填 `--project-directory`；AGY 须同时传 `--native-project` | 读写项目目录 | 按 CLI 规则 | 关闭 | 可选（AGY 必选） | 支持 |
| `mcp_data` | 在业务项目内结合声明的 MCP 数据服务完成任务 | 必填 `--project-directory` 与定义中的 `mcp_connections` | 读写项目目录 | 按 CLI 规则 | 仅声明连接 | 可选 | 支持 |

每次工具型调用的 `stdin` 顶部均由代码自动注入 `## Runtime Invocation Locations` JSON 段，明确告知模型本次的实际工作目录、可写目录、只读材料目录、只读依赖与 `runtime_python` 路径。

---

## 6. 三家原生 CLI 能力与边界矩阵

**所有 Provider 在全部 Preset 下默认关闭 OS Sandbox。** Runtime 仅管理外层执行与进程树，不把三家不同的原生权限语法互相翻译。

| 维度 | Claude Code (`claude_cli`) | Codex (`codex_cli`) | Antigravity (`antigravity_cli`) |
| --- | --- | --- | --- |
| **支持 Preset** | 全部 4 类 | 全部 4 类 | `structured_output`, `file_review`, `code_change`（**不支持 `mcp_data`**） |
| **原生项目 Preset** | `code_change`, `mcp_data` | `code_change`, `mcp_data`（仅 `host` 模式） | `code_change`（且 `code_change` 必须启用） |
| **OS Sandbox 默认** | 关闭（`sandbox.enabled=false`） | 关闭（`host` / `danger-full-access`；`configured` 需显式指定） | 关闭（`enableTerminalSandbox=false`） |
| **模型与 Effort** | 兼容默认 `claude-opus-5[1m]` / `xhigh` | 必须显式提供 | 必须显式提供 |
| **结构化输出模式** | `native_structured_output`、`prompt_only_json` | 仅 `native_structured_output` | 仅 `native_structured_output` |
| **按次命令许可 (`--command-permit`)** | 支持非原生项目调用，语法如 `'python *'`；未传时不暴露 `Bash` | 不支持（沿用宿主 `execpolicy`） | 支持 `file_review` 与 `code_change --native-project`，语法为锚定正则 `'regex:^...$'`；未传时拒绝 `command(*)` |
| **MCP 接入与隔离** | `--strict-mcp-config` 私有 `mcp.json` | 执行前校验 `codex mcp list --json` 并显式禁用未声明服务 | 暂不支持（上游 CLI 缺少单次 MCP 配置参数，全程 `deny: ["mcp(*)"]`） |
| **原生登录探测 (`setup`)** | `claude auth status --json` | `codex login status` | 无状态命令，报告 `not_verified`，由 `--smoke` 实测验证 |

---

## 7. 明确的非目标与已知边界

1. **不做多节点编排与自动重试**：需要多步编排或失败重试时，由上层业务代码或外部调度器在检查记录后显式发起新调用。
2. **不做凭据管家与授权代理**：Provider 登录、MCP 服务端 OAuth 授权和业务数据库凭据均由宿主与对应服务维护；Runtime 拒绝将数据库连接变量透传给模型进程。
3. **非原子项目快照**：`--deliverable` 逐文件锚定读取，不构成整个代码仓库的原子快照，也不证明文件必然由模型新生成。
4. **宿主机实测边界**：物理 OneDrive 实时同步盘并发与桌面版 Codex alpha 客户端不在当前已验证的宿主机矩阵内；Windows 句柄替换与云同步标签兼容逻辑已在本地 NTFS 上完成验证。
