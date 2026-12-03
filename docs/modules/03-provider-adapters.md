# 模块 03：三家 Provider 原生适配层

- **对应源码**：`src/agent_runtime/providers.py`、`src/agent_runtime/launch.py`、`src/agent_runtime/invocation/invocation_schema_projection.py`
- **对外导出**：`provider_capabilities`（核心内部入口：`validate_provider_request`、`prepare_call`、`parse_response`、`normalize_usage`、`validate_codex_mcp_connections`、`installed_agy_program`）

---

## 1. 模块定位与设计原则

本子系统将 Runtime 的抽象任务定义与执行选项，直接翻译为三家原生 CLI（Claude Code、Codex、Antigravity）的命令行参数、私有控制文件与协议解析规则，坚持三条核心原则：

1. **单一真相源**：`provider_capabilities()` 既是 `agent-runtime-inspect --providers` 的输出，也是 `validate_provider_request()` 前置校验的直接依据，杜绝文档与代码脱节。
2. **绝不翻译原生权限语法**：Runtime 不把 Claude 的 Bash glob（`'python *'`）改写成 Antigravity 正则（`'regex:^...$'`），也不伪造三家等价的安全隔离承诺。
3. **原始字节与协议事件分离**：无法解码的非 UTF-8 诊断行保留在原始字节流中，绝不伪造 JSON 事件；`native_structured_output` 绝不退化为从自由文本中正则抠 JSON。

---

## 2. 能力矩阵与前置校验（`provider_capabilities` / `validate_provider_request`）

| 校验规则 | Claude (`claude_cli`) | Codex (`codex_cli`) | Antigravity (`antigravity_cli`) |
| --- | --- | --- | --- |
| 支持 Preset | `structured_output`, `file_review`, `code_change`, `mcp_data` | 全部 4 类 | `structured_output`, `file_review`, `code_change` |
| 支持 `--native-project` 的 Preset | `code_change`, `mcp_data` | `code_change`, `mcp_data`（须 `codex_execution_mode="host"`） | `code_change`（且 `code_change` 必须开启） |
| 支持的输出模式 | `native_structured_output`, `prompt_only_json` | `native_structured_output` | `native_structured_output` |
| `--command-permit` 规则 | 仅非 `structured_output` 且非 `native_project`；拒绝空串、换行、NUL 与 `)` | 不支持 | 仅非 `structured_output`；拒绝空串、换行、NUL（允许正则括号 `)`） |
| `--native-project` 附加依赖 | 拒绝 `--read-only-dependency` 与材料包 | 同左 | 同左 |

---

## 3. 三家原生 CLI 协议组装细节（`prepare_call`）

### 3.1 Claude Code（`claude_cli`）

- **工具暴露**：
  - `structured_output`：`--tools ""`、`--allowedTools ""`。
  - 非工具禁用 Preset：基础工具 `Read,Grep,Glob,Edit,Write`；仅当 `native_project` 或 `command_permits` 非空时追加 `Bash`；`native_project` 再追加 `PowerShell,Skill`；含 MCP 连接时追加 `ListMcpResourcesTool,ReadMcpResourceTool,ToolSearch`。
  - 放行规则：`--permission-mode dontAsk`，普通调用仅放行只读工具 + `Edit(./**)` + `Bash(<permit>)` + `mcp__<name>`；`native_project` 放行全部声明工具 + `Edit(./**)` + `mcp__<name>`。
- **隔离与上下文**：始终设 `autoMemoryEnabled=false`、`disableAllHooks=true`、`sandbox.enabled=false`、`--no-chrome`、`--no-session-persistence`、`--strict-mcp-config`。非原生项目额外传 `--safe-mode`（无 MCP 时）、`--disable-slash-commands`，并在 `settings` 中设 `claudeMdExcludes=["**"]`、`enabledPlugins={}` 与目录读写边界 `permissions`。
- **MCP 渲染与摘要**：将选定连接的 `item["config"]` 写入私有 `control/mcp.json`（`{"mcpServers": ...}`），`configuration.mcp_connection_sha256[name]` 记录对应单连接规范 JSON 的 SHA-256。

### 3.2 Codex（`codex_cli`）

- **特性与隔离**：通过 `-c` 覆写 `approval_policy="never"`、`web_search="disabled"`、`agents.enabled=false`、`allow_login_shell=false`、`features.shell_tool=true|false`，并统一关闭 13 项非核心内建特性（`multi_agent`/`plugins`/`apps`/`browser_use`/`computer_use`/`memories`/`hooks` 等）。非原生项目额外关闭 `project_doc_max_bytes=0`、`skills.include_instructions=false`、`features.skip_host_skill_discovery=true`。
- **OS Sandbox 模式**：默认 `host`（`-s danger-full-access`）；显式选择 `configured` 时，无工具用 `-s read-only`，有工具则构造 `permissions.agent_runtime.filesystem` 精确目录读写表。
- **MCP 强校验与双阶段防泄漏**：
  - `validate_codex_mcp_connections` 强制拒绝 `env`、`http_headers`、`bearer_token` 等明文字面量字段，并要求 `env_vars`、`bearer_token_env_var`、`env_http_headers` 引用的每个变量名均列入 `environment_keys`。
  - 渲染每条连接时复制 `entry = dict(item["config"])` 并强制置 `entry["enabled"] = True`，以该最终对象计算 `mcp_connection_sha256[name]` 并通过 `_toml(entry)` 编码传入 `-c mcp_servers.<name>=...`；所有未声明但本机启用的宿主 MCP 均以 `-c mcp_servers.<other>.enabled=false` 显式禁用。

### 3.3 Antigravity（`antigravity_cli`）

- **普通模式 vs 原生项目**：
  - 非原生项目（`structured_output` / `file_review`）：在 `cwd/.agents/agents/agent-runtime-task.md` 写入受控 Agent 定义，并传 `--agent agent-runtime-task --disable-slash-commands`。
  - 原生项目（`code_change --native-project`）：**不创建也不修改项目的 `.agents/agents/`**，省略 `--agent` 与 `--disable-slash-commands` 以使用原生默认 Agent 发现项目 `AGENTS.md` 与 `.agents/skills/`。
- **权限与安全底线**：
  - 会话级 `control/settings.json` 始终设 `enableTerminalSandbox=false`、`toolPermission="request-review"`、`artifactReviewPolicy="always-proceed"`；
  - 全程拒绝 `mcp(*)`、`read_url(*)`、`execute_url(*)`；无 `command_permits` 时额外追加 `command(*)` 拒绝（因 AGY frontmatter 不足以屏蔽命令工具）；
  - 工具型任务显式拒绝写入 `materials/` 与 `.agents/` 目录，放行项目与材料只读以及显式 `command(<permit>)`。

---

### 3.4 启动配置如何随运行记录保存

`configuration_for_call` 将已解析请求映射为原生配置，`prepare_call` 渲染 argv 与文件。dev4 在渲染前独立冻结请求侧预期，在最终组装及 MCP 核验后解析 argv 并读回实际文件，逐项核对。`configuration` 保留请求侧映射；实际启动内容、解析结果与差异保存在 `launch`，由 `inspect --view launch` 和 `archive read --view launch` 读取。字段契约与三家样例见 [最终启动内容](../reference/launch.md)。

| 保存位置 | 对应的启动事实 |
| --- | --- |
| `configuration.cli_program` / `output_mode` / `cli_flags` | 交给执行器的程序标识、选定输出模式、无值命令开关；程序标识不等于 OS 解析后的二进制身份。 |
| Codex `configuration.settings` | 实际 `-c` 覆写的非 MCP 值，保留原生点号键，包括审批、网页搜索、功能开关及显式文件权限配置。 |
| Codex `configuration.shell_tool` / `sandbox_mode` | 前者直接取自 `settings["features.shell_tool"]`；后者是实际 `-s` 参数，使用权限配置替代 `-s` 时为 `null`。`shell_tool` 不是完整工具许可清单。 |
| Claude `configuration.tools` / `allowed_tools` / `permission_mode` / `settings` | 分别对应 `--tools`、`--allowedTools`、`--permission-mode`、`--settings` 的实际值。 |
| Antigravity `configuration.settings` / `agent` | 实际写入控制文件的设置，以及显式 `--agent` 选择；未指定 Agent 时为 `null`。原始流回报的 Agent 另存 `provider_log.observed_agent`。 |
| `configuration.mcp_connections` / `mcp_connection_sha256` | 所选连接名及最终原生连接配置摘要；Codex 另存 `disabled_host_mcp`。不保存原始连接配置或环境变量值。 |

运行记录还保存已解析的参数来源与超时，并复用已计算的输入摘要为 `input_sha256`；`input.json`、`prompt.txt` 原本就保存在 Attempt 中。`inspect` 与归档读取返回保存的事实，旧记录缺失字段保持未知，不按当前代码补算。

宿主继承规则、服务端授权及实际工具调用仍需各自的证据；例如 AGY 的 Agent frontmatter 不能证明其实际暴露工具集合。最终 argv 按原生参数边界保存，秘密按 launch 契约脱敏。内部错配或解析失败会在模型执行前返回 `LaunchConfigurationMismatch`；消费方仍应按自己的要求独立检查 command/config。

---

## 4. Schema 投影与还原（`invocation_schema_projection.py`）

原生 CLI 的 `--json-schema` / `--output-schema` 仅支持 JSON Schema Draft 2020-12 的严格子集，本模块在**不放宽最终校验**的前提下完成安全投影：

- **通用任务面投影（`task_plane_output_schema`）**：保留完整规范 Schema 作为运行后的最终权威校验标准。
- **Claude 投影（`claude_native_output_schema`）**：裁剪不支持的组合关键字（如 `allOf`/`oneOf`/`not`/`if`/`then`/`else`/`uniqueItems`），将有限同构元组 `prefixItems` 放松为 `items`，保留可空 `anyOf` 分支并校验 `anyOf` 不与结构关键字同级混用，最后裁剪不可达的 `$defs`。
- **Codex 投影与还原（`codex_native_output_schema` + `normalize_codex_native_output`）**：在裁剪不支持关键字后，满足 OpenAI/Codex 严格模式要求（每个对象补充 `additionalProperties: false`，所有属性列入 `required`，并将原可选属性包装为可空分支）；模型返回后，`normalize_codex_native_output` 仅移除因投影引入的可选 `null` 占位符，再交由原始完整 `task.output_schema` 验收。
- **Antigravity**：直接传递 `task_plane_output_schema`。

---

## 5. 响应解析、模型一致性与用量归一化（`parse_response` / `normalize_usage`）

| Provider | 终态成功判定 | 模型一致性校验 | 特殊诊断 |
| --- | --- | --- | --- |
| **Claude** | 恰好 1 条 `system/init` + 1 条 `result`，且 `subtype=="success"`、`is_error is False` | `init.model` 与全部 `assistant.message.model`（去除 `[1m]` 后缀比对）均须匹配请求模型；记录 `model_observation_source`（`assistant` 或 `initialization`） | 无 |
| **Codex** | 恰好 1 条 `turn.completed`、至少 1 条 `agent_message`，且无 `turn.failed` / `error` | 原生流不回传模型名，`observed_model=None` | 无 |
| **Antigravity** | 恰好 1 条 `init` + 1 条 `result`，`status=="SUCCESS"` | `init.model` 须匹配请求模型；非原生项目另要求 `init.agent == "agent-runtime-task"`；记录 `observed_agent` | 无 `structured_output` 且含 `denied_actions` 时明确报错携带拒绝细节；`cache_read_tokens > input_tokens` 时将归一化输入置 `null` 并写入 `usage_diagnostics`，保留 `output_tokens` 与 `raw_usage` |
