# CLI 命令权威参考手册

`agent-runtime-core` 安装后提供 **5 个** Windows 控制台命令。所有命令的正常结果均以单个 JSON 输出到 `stdout`，诊断进度与错误 JSON 输出到 `stderr`。数据库异常统一经 `_safe_error` 脱敏（`detail: null`，仅保留 `error_type` 与 `sqlstate`）。

> 通用退出码：`0` 成功 · `1` 运行／采集／归档／清理／校验失败 · `2` 参数语法或前置 `parser.error` 校验失败 · `130` 取消或中断。
> 通用版本参数：`agent-runtime-registry`、`agent-runtime-test-run`、`agent-runtime-inspect` 均支持 `--version-info`。

---

## 1. `agent-runtime-setup`

准备项目根目录（安装 3 个内置操作 Skills、探测原生 `.exe` 并更新 `.runtime/config.json`、可选导入 MCP 或执行显式烟测）。

```powershell
agent-runtime-setup --root DIR --provider {antigravity,both,claude,codex} [OPTIONS]
```

| 参数 | 必填 | 说明与校验规则 |
| --- | --- | --- |
| `--root DIR` | 是 | 项目根目录（不存在时自动创建） |
| `--provider` | 是 | `claude`、`codex`、`both`（Claude + Codex）或 `antigravity` |
| `--claude-path EXE` | 否 | 显式指定原生 `claude.exe`（仅配 `claude`/`both`），覆盖原配置 |
| `--codex-path EXE` | 否 | 显式指定原生 `codex.exe`（仅配 `codex`/`both`） |
| `--antigravity-path EXE` | 否 | 显式指定原生 `agy.exe`（仅配 `antigravity`） |
| `--mcp NAME` | 否 | 可重复；导入指定 MCP 连接（`^[a-z0-9_-]{1,64}$`，禁止保留名；不支持 `antigravity`） |
| `--mcp-config FILE` | 否 | 显式 MCP 配置源（需配 `--mcp`，支持 Runtime `mcp_servers` 或 Claude `mcpServers` JSON，兼容 UTF-8 BOM） |
| `--smoke` | 否 | 准备无缺项后发起 1 次无工具随机 `nonce` 烟测（拒绝 `--provider both`） |
| `--model MODEL` | 配 `--smoke` 必填 | 烟测模型名 |
| `--effort EFFORT` | 配 `--smoke` 必填 | 烟测 reasoning effort |
| `--run-timeout-seconds N` | 否 | 烟测超时（需配 `--smoke`，默认 `120`，范围 `1..86400`，越界返回 exit `2`） |

**输出要点**：返回 JSON 对象含 `root`、`status`（`prepared` / `incomplete` / `failed` / `cancelled`）、`changed_paths`、`providers`、`mcp_servers`、`missing`、`next_steps`、`note`，以及启用 `--smoke` 时的 `smoke`（`status` / `transport` / `run_status` / `run_id` / `record_path` / `failure_detail`）。

`providers` 以实际 transport 名 `claude_cli` / `codex_cli` / `antigravity_cli` 为键，只包含本次选中的 Provider。接入方读取以下字段：

| 字段 | 类型与含义 |
| --- | --- |
| `program` | 字符串或 null；本次选中的原生程序绝对路径。路径已选择但程序无法启动时也可能有值，必须结合 started 判断。 |
| `source` | `explicit`、`configured`、`path`、`npm_package`、`installed_path` 或 null，说明发现来源。 |
| `started` | 布尔值；`--version` 探测是否成功，不代表已调用模型。 |
| `version` | started=true 时提供：原生 `--version` 输出的首行，至多 200 字符。不是已去产品名前缀的纯版本号。 |
| `login` | 探测后的 `logged_in` / `not_logged_in` / `unknown`；AGY 为 `not_verified`。未启动程序时缺此字段，不能补成成功。 |
| `auth_method` | Claude 状态输出提供时的简短认证方式或 null；可能缺失，不是账号身份/授权证明。 |

省略 `--*-path` 会沿配置路径、PATH 和原生安装位置发现程序；显式选择或已有配置的程序启动失败时，不换另一个程序继续。准备后应把报告的 `program` 显式传给 `test-run --cli-path`，并在同一安装环境执行命令。严格接入的完整顺序见 [外部接入合同](call-inputs.md)。

首次发现的程序会写入 root 的 `provider_cli_paths`，后续复用该 root 时 configured 优先于 PATH。机器迁移或 CLI 重装后，即使当前 PATH 已有新程序，旧配置失效仍会报错；调用方应显式传新 `--*-path` 更新绑定，或按自身目录管理规则建立新的 Runtime root。

消费方同时检查退出码、`status`、`missing` 与所选 `providers.<transport>.login`。Claude 只有原生 `auth status --json` 返回 exit 0 且 `loggedIn` 为布尔 true 才标为 `logged_in`；非零却报告 true 为 `unknown`，明确 false 为 `not_logged_in`。Codex 使用原生 `login status` 的退出码；无法完成探测为 `unknown`。这两家的非就绪登录使 `missing` 非空、`status=incomplete`、exit 1。未找到/无法启动程序时 `started=false`，没有登录结论。

AGY 的 `login=not_verified` 表示没有受支持的登录状态探测，不等于已登录；Runtime 支持 AGY 不代表某个消费方已经接入它。setup 成功也不证明 MCP 授权。导入后的实际连接配置从公开 `load_runtime_config(root)["mcp_servers"][transport][name]` 或 `root/.runtime/config.json` 读取，其中 `environment_keys` 包含导入时补齐的原生环境引用。setup 的 `mcp_servers` 输出是动作报告，不是最终配置副本。setup 失败时 `changed_paths` 仍列出失败前已写入的文件。

本次 dev7 修订的 setup 与 check/run 对所选 Provider 的 `CLAUDE_CONFIG_DIR` / `CODEX_HOME` 共用非空绝对路径校验，并使用同一过滤宿主基础环境。所有版本、登录和 Codex MCP 配置探针都不再继承完整父环境。账号键不能经业务环境或 MCP 选择覆盖。Git Bash 的宿主绑定与验证边界见 [安装部署](../installation.md) 和 [环境变量参考](configuration.md)。

---

## 2. `agent-runtime-registry`

注册、加载与生成版本化任务定义的精确 Selection（绝不选择模型或启动 CLI）。

### 2.1 子命令 `register`

```powershell
agent-runtime-registry register --root DIR --bundle FILE [--selection-out FILE] [--store NAME]
```

- `--bundle FILE`：接受 `TaskDefinition` JSON、`runtime_task_definition_v1` 或 `dev24` 单目标编译包。
- 原生封套验证其 schema_version、已声明的 definition_sha256 和外层字段；错误声明在写入前拒绝。无声明摘要的新定义由 Runtime 生成摘要。
- `--store NAME`：写入 `release_stores.<NAME>` 指向的 PostgreSQL 单表库（`^[a-z0-9_-]{1,64}$`；省略时注册到本地 `.runtime/tasks/`；空串返回 exit `2`）。
- `--selection-out FILE`：将生成的精确 Selection 独占写入新文件。

### 2.2 子命令 `register-module` / `register-reviewer`

```powershell
agent-runtime-registry register-module --root DIR --version VER [--source PATH | --skill-id ID --module-id ID [--source-root DIR]] [--workflow-id ID] [--preset PRESET] [--mcp-connection NAME ...] [--max-attempts 1] [--selection-out FILE] [--store NAME]
```

- `--preset`：`structured_output` / `file_review` / `code_change` / `mcp_data`（`register-module` 默认 `structured_output`，`register-reviewer` 默认 `file_review`）。
- `--mcp-connection NAME`：可重复，仅 `mcp_data` 接受且必填。
- `--max-attempts`：仅接受 `1`（其他值拒绝，自动重试已退役）。
- 原生定义文件优先走 `register --bundle`；若经此入口读取，省略 preset/MCP/task_id 时保留文件声明，显式冲突则拒绝。目录来源的两种 CLI 默认 preset 保持。

### 2.3 子命令 `load` / `select`

```powershell
agent-runtime-registry load --root DIR [--selection FILE | (--id ID | --workflow ID) [--version VER] [--store NAME]] [--kind {task,module,workflow}] [--raw] [--selection-out FILE]
```

- `--store NAME`：从命名 PG 任务库加载，**不可**与 `--selection`、`--raw` 或非 `task` 的 `--kind` 混用（冲突返回 exit `2`）。
- `--raw`：仅读取本地原始定义 JSON（可用于查看已退役的多节点 Workflow），不可与 `--selection` 或 `--store` 混用。

---

## 3. `agent-runtime-test-run`

执行一次版本化任务，落盘本地规范记录与 Attempt 现场，可选交付物采集与执行后 PG 归档。

```powershell
agent-runtime-test-run --root DIR (--task ID | --selection FILE | --workflow-ref REF) --input FILE [OPTIONS]
```

| 参数分组 | 参数 | 说明与约束 |
| --- | --- | --- |
| **任务目标（三选一）** | `--task ID` / `--workflow ID` | 任务 ID（可配 `--version VER` 与 `--definition-store NAME`） |
| | `--selection FILE` | 精确 Selection JSON（本地、PG 或历史 dev24；不可配 `--definition-store`） |
| | `--workflow-ref REF` | 历史 dev24 PG 只读快照引用（配 `--workflow-sha256`、`--release-database-url-env`、`--release-schema`） |
| **任务来源与输入** | `--definition-store NAME` | 从命名 PG `release_stores` 加载 `--task`（需配 `--task`；`^[a-z0-9_-]{1,64}$`；空串返回 exit `2`） |
| | `--version VER` | 指定版本号；省略时按最大 `registration_order` 加载最新版 |
| | `--input FILE` | 必填；输入 JSON 文件路径（校验 `input_schema`） |
| **模型与运行时** | `--transport` | `claude_cli` / `codex_cli` / `antigravity_cli` |
| | `--model MODEL` / `--effort EFFORT` | 显式模型与 effort（Codex / AGY 必填） |
| | `--run-timeout-seconds N` | 超时秒数（`1..86400`） |
| | `--cli-path EXE` / `--cli EXE` | 显式覆盖原生 `.exe` 路径 |
| **工作区与权限** | `--project-directory DIR` | 项目目录（`code_change`/`mcp_data` 及 `--deliverable` 必填） |
| | `--native-project` | 放开目标项目原生指令与业务 Skills（AGY `code_change` 必填） |
| | `--codex-execution-mode` | 仅 Codex 接受；省略仍为 `host`（无 OS Sandbox），显式值为 `host` 或 `configured` |
| | `--material-root DIR` | 只读材料源目录 |
| | `--material RELPATH` / `--all-materials` | 互斥；须有材料根；指定项必须是文件，不能用目录项代替全选 |
| | `--read-only-dependency DIR` | 附加只读依赖目录（可重复；不可配 `--native-project`） |
| | `--command-permit RULE` | 可重复；原生命令规则（Claude `'python *'`；AGY `'regex:^...$'`；Codex 不支持） |
| **显式环境** | `--agent-env NAME` | 可重复；只传名字，从本次 Runtime 进程环境取值。缺失、保留名、重复或 MCP 来源冲突失败，不转发未选业务变量。 |
| **静态检查** | `--check` | 相同输入与资源校验，零 Provider 调用、零 Runtime 现场写入；有效 exit 0，无效 exit 1；不能替代调用方登录门禁。详见 [调用合同](call-inputs.md)。 |
| **幂等与输出** | `--request-id ID` | 幂等键（已确认停止的终态同请求直接复用） |
| | `--record-out FILE` | 将结果 JSON 额外独占写入新文件（不可与 `--archive-receipt-out` 同路径） |
| | `--progress` | 在 `stderr` 节流显示 PID／耗时／流字节数，`stdout` 保持单行 JSON |
| **交付物与上下文** | `--deliverable RELPATH` | 可重复；停止后从项目目录只读快照到 `attempt/deliverables/`（需 `--project-directory`） |
| | `--max-deliverable-bytes N` | 单文件字节上限（默认 `64 MiB`，需配 `--deliverable` 且 ≥ 1） |
| | `--max-deliverable-total-bytes N` | 总尝试复制字节上限（默认 `256 MiB`，需配 `--deliverable` 且 ≥ 1） |
| | `--context-tag KEY=VALUE` | 可重复；唯一键名的非秘密字符串标签 |
| **执行后归档** | `--archive` | 执行结束后立即归档并独立回读校验（启动前静态检查 `run_archive` 绑定） |
| | `--archive-receipt-out FILE` | 新回执路径（需配 `--archive`，默认在 `record.json` 同目录生成） |
| | `--archive-cleanup` | 归档 `verified` 后自动清理自有 Attempt（需配 `--archive`） |

---

## 4. `agent-runtime-inspect`

本地只读检查、Provider 能力查询与显式本地到期丢弃（绝不连 PG、绝不调用模型）。四大模式互斥，四选一：

| 模式 | 完整命令形态 | 说明 |
| --- | --- | --- |
| **单记录检查** | `agent-runtime-inspect --record FILE [--view {summary,output,log,files,tools,launch}]` | 也接受 `--test-run-record FILE`；默认 `summary`；不可附带 `--root` 或列表／保留期参数 |
| **本地运行列表** | `agent-runtime-inspect --list --root DIR [--task ID] [--status {running,completed,failed,cancelled}] [--transport {claude_cli,codex_cli,antigravity_cli}] [--limit N]` | 默认 `--limit 50`（≥ 1）；不接受 `--view`；Windows 下非抢占探测新版租约状态 |
| **Provider 能力查询** | `agent-runtime-inspect --providers` | 返回与前置校验同源的 `provider_capabilities()` 字典；不接受任何其他参数 |
| **本地到期丢弃** | `agent-runtime-inspect --discard-local --root DIR --retention-seconds N [--task ID] [--hold] [--apply]` | `--retention-seconds` 必为正整数；默认只读预览（不拿锁）；加 `--apply` 在排他租约内复核完整归属并删除过期自有 Attempt；不校验 PG 归档 |

---

## 5. `agent-runtime-archive`

面向中央 PostgreSQL 归档库（`run_archive` 绑定）的显式保存、元数据检索、验签回读恢复与安全清理。

| 子命令 | 完整命令形态 | 关键参数与语义 |
| --- | --- | --- |
| **`save`** | `agent-runtime-archive save --root DIR --record FILE --receipt-out FILE [--cleanup]` | `--receipt-out` 必须是已存在目录中的新文件；写入并独立回读验签通过才返回 exit `0`；加 `--cleanup` 在 `verified` 后继续执行清理 |
| **`list`** | `agent-runtime-archive list --root DIR [--task ID] [--run-id ID] [--request-id ID] [--status STATUS] [--transport T] [--model M] [--since ISO] [--until ISO] [--limit N] [--latest-per-run]` | 仅读元数据列；`--since`（闭区间）与 `--until`（开区间）需带时区且 `--since < --until`（按 `archived_at_utc` 过滤）；`--limit` 范围 `1..1000`（默认 `50`）；`--latest-per-run` 先按已知 `run_id` 去重取最新再过滤 |
| **`read`** | `agent-runtime-archive read --root DIR (--receipt FILE \| --archive-id ID) [--view {summary,output,log,tools,launch}] [--extract-to DIR]` | `--receipt` 与 `--archive-id`（`^run_archive_[0-9a-f]{32}$`）二选一；每次全量验签；`--extract-to` 必须是已存在父目录下的全新目录，绝不覆盖现有目录 |
| **`cleanup`** | `agent-runtime-archive cleanup --root DIR (--receipt FILE \| --archive-id ID) [--query] [--hold]` | 重新从 PG 验签并核对现场与交付物未变更；`--query` 仅演练不删除；`--hold` 保留全部目录；所有 Attempt 为 `deleted`/`cleanable`/`absent` 时 `complete=true`（exit `0`） |
