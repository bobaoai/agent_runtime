# 配置文件契约参考手册

Runtime 在项目根目录 `<root>/.runtime/` 下仅读取两类用户／运维可维护的 JSON 配置文件：**主配置 `config.json`** 与**可选执行参数文件 `execution_parameters/*.json`**。两类配置均拒绝未知字段，路径不展开 `~`，且严禁存放明文密钥。主配置拒绝重复 JSON 键；执行参数文件目前对重复键采用最后一个值，编写时应保持键名唯一。

---

## 1. 主配置文件：`root/.runtime/config.json`

由 `load_runtime_config(root)` 只读加载（文件缺失时使用默认空结构）。顶层仅允许以下 **6 个可选字段**：

```json
{
  "provider_cli_paths": {
    "claude_cli": "C:\\Users\\alice\\.local\\bin\\claude.exe",
    "codex_cli": "C:\\tools\\codex\\codex.exe",
    "antigravity_cli": "C:\\Users\\alice\\AppData\\Local\\agy\\bin\\agy.exe"
  },
  "attempt_workspace_root": ".runtime/attempt_workspaces",
  "read_only_dependencies": [
    "C:\\shared\\reference_docs"
  ],
  "mcp_servers": {
    "claude_cli": {
      "my_catalog": {
        "config": {
          "type": "stdio",
          "command": "python",
          "args": ["C:\\work\\mcp_server.py"],
          "env": {
            "API_KEY": "${MY_CATALOG_API_KEY}"
          }
        },
        "environment_keys": ["MY_CATALOG_API_KEY"]
      }
    },
    "codex_cli": {
      "my_catalog": {
        "config": {
          "command": "python",
          "args": ["C:\\work\\mcp_server.py"],
          "env_vars": ["MY_CATALOG_API_KEY"],
          "default_tools_approval_mode": "approve"
        },
        "environment_keys": ["MY_CATALOG_API_KEY"]
      }
    }
  },
  "release_stores": {
    "shared": {
      "database_url_env": "RUNTIME_TASK_DSN",
      "schema": "runtime_definitions"
    }
  },
  "run_archive": {
    "host": "127.0.0.1",
    "port": 5432,
    "database": "central_runtime",
    "user": "runtime_archive_app",
    "schema": "runtime_archive",
    "password_credential": "runtime-archive-app-password"
  }
}
```

### 字段规范与校验细则

| 顶层字段 | 默认值 | 允许结构与强校验约束 |
| --- | --- | --- |
| `provider_cli_paths` | `{}` | 键仅限 `claude_cli`、`codex_cli`、`antigravity_cli`；值为非空无 NUL 路径字符串（相对路径相对于 `root` 解析）；Windows 上须指向原生 `.exe` |
| `attempt_workspace_root` | `<root>/.runtime/attempt_workspaces` | 非空无 NUL 路径字符串（相对路径相对于 `root` 解析）；不得与业务 `project_directory` 或 `read_only_dependencies` 重叠 |
| `read_only_dependencies` | `[]` | 保留的目录配置，`load_runtime_config` 会解析并返回路径列表，但 `run_task` 与 CLI 不自动继承。执行时须显式传 `read_only_dependencies=(...)` 或 `--read-only-dependency DIR`；省略调用参数表示不附加依赖。 |
| `mcp_servers` | `{}` | 顶层键仅限 `claude_cli`、`codex_cli`（Antigravity 暂不支持）。连接名匹配 `^[a-z0-9_-]{1,64}$`，禁止保留名 `runtime_commands`/`runtime_tools`。每项为 `{"config": {...}, "environment_keys": [...]}`；`environment_keys` 每项匹配 `^[A-Za-z_][A-Za-z0-9_]{0,127}$`。<br>• **Codex**：`config` 仅允许白名单字段（`command`, `args`, `cwd`, `url`, `startup_timeout_sec`, `tool_timeout_sec`, `enabled`, `enabled_tools`, `disabled_tools`, `default_tools_approval_mode`, `env_vars`, `bearer_token_env_var`, `env_http_headers`），**拒绝明文字段** `env`/`http_headers`/`bearer_token`，且所有引用变量必须列入 `environment_keys`。<br>• **Claude**（经 `setup` 导入校验）：`config` 仅允许 `type`（`stdio`/`http`/`sse`）、`command`、`args`、`env`、`url`、`headers`；`env` 与 `headers` 值须包含 `${VAR}` 环境变量引用。 |
| `release_stores` | `{}` | 命名 PostgreSQL 任务定义库定位表：键名匹配 `^[a-z0-9_-]{1,64}$`（允许 `aux`、`-shared` 等逻辑名）；值必须恰好包含 `database_url_env`（环境变量名）与 `schema`（`^[a-z_][a-z0-9_]{0,62}$`）。**DSN 本身绝不写入配置**，且 `database_url_env` 不得与转发给 Provider 或 MCP 的环境变量重名。 |
| `run_archive` | `null` | 中央 PostgreSQL 运行归档绑定，非 `null` 时必须恰好包含 6 个字段：`host`、`database`、`user`（非空 UTF-8 ≤ 255 B 无 NUL）、`port`（`1..65535` 整数）、`schema`（`^[a-z_][a-z0-9_]{0,62}$`）、`password_credential`（`^[a-z0-9][a-z0-9._-]{0,127}$`，指向本机 `wscred` 凭据名，绝不写密码）。 |

---

## 2. 执行参数文件：`root/.runtime/execution_parameters/`

用于在工作区级或单任务级预设默认 Provider、模型、effort 与超时，**与任务定义本身解耦**。

- **工作区级默认**：`root/.runtime/execution_parameters/workspace.json`
- **任务级覆写**：`root/.runtime/execution_parameters/workflows/<task_id>.json`

合并优先级：**显式调用实参（`call`） > 任务级文件（`workflow`） > 工作区级文件（`workspace`） > 内置默认（`default`）**。

```json
{
  "schema_version": "runtime_execution_parameters_v2",
  "transport_kind": "claude_cli",
  "model_id": "claude-sonnet-5-5",
  "reasoning_profile": "low",
  "run_timeout_seconds": 300
}
```

### 字段校验约束

| 字段 | 必填 | 约束 |
| --- | --- | --- |
| `schema_version` | 是 | `runtime_execution_parameters_v1` 或 `runtime_execution_parameters_v2` |
| `transport_kind` | 否 | `claude_cli`、`codex_cli` 或 `antigravity_cli`（不允许 `null`） |
| `model_id` | 否 | 非空字符串（不允许 `null`）；与本层 `transport_kind` 绑定，若高层切换了不同 `transport_kind` 却未覆写 `model_id` 将直接报错 |
| `reasoning_profile` | 否 | 非空字符串（不允许 `null`）；跨 Provider 切换约束同 `model_id` |
| `run_timeout_seconds` | 否 | 整数 `1..86400`（不允许 `null`）；跨 Provider 可正常继承 |

> 每次执行都会将四项参数的最终解析来源写入运行记录的 `execution_parameter_sources`（含 `layer` 与文件绝对路径 `file`）及 `run_timeout_seconds`，事后修改参数文件不影响历史记录取证。

---

## 3. 宿主机环境变量参考

| 变量名 | 用途 | 是否转发给模型子进程 |
| --- | --- | --- |
| `HOME`, `USER`, `LOGNAME`, `PATH`, `LANG`, `LC_ALL`, `LC_CTYPE`, `TZ`, `SSL_CERT_FILE`, `SSL_CERT_DIR`, `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, `NO_PROXY`, `CLAUDE_CODE_GIT_BASH_PATH` | Runtime 转发给原生 CLI 的最小基础环境白名单（外加 Windows 必需启动变量） | 是（按平台白名单过滤） |
| `CODEX_HOME`, `CODEX_CA_CERTIFICATE` | 仅 `codex_cli` 额外允许的环境键；本次 dev7 修订的 setup 与 check/run 均要求显式 CODEX_HOME 为非空绝对路径，未设时统一固定为 `~/.codex` | 仅 `codex_cli` |
| `CLAUDE_CONFIG_DIR` | dev7 起保留宿主明确选择的 Claude 账号/配置目录；设置时必须是非空绝对路径，setup 与 check/run 共用校验，不改为默认目录 | 仅 `claude_cli` |
| `mcp_servers.<transport>.<name>.environment_keys` 中的变量 | 仅当任务声明了对应 MCP 连接时转发 | 仅限选中连接 |
| `release_stores.<name>.database_url_env` 指定的变量 | 共享 PG 任务定义库 DSN（仅由 `open_task_store` 读取） | **严禁转发**（冲突时直接报错拒绝） |
| `AGENT_RUNTIME_TEST_DATABASE_URL` | 仅用于隔离测试 PostgreSQL 套件，**严禁指向生产或业务数据库** | 否 |
| `AGENT_RUNTIME_REAL_PROVIDERS` / `AGENT_RUNTIME_REAL_EVIDENCE_DIR` | 仅用于 `tests/real/` 真实 CLI 验收套件筛选与留证目录 | 否 |

`CLAUDE_CONFIG_DIR` 与 `CLAUDE_CODE_GIT_BASH_PATH` 是系统宿主绑定，不能通过 `--agent-env` / `agent_environment` 或 MCP 的 `environment_keys` 选择来覆盖。部署方应让 setup、Worker 和实际 Runtime 调用继承相同绑定；Runtime 不复制凭据、不自动切账号。未设置 `CLAUDE_CONFIG_DIR` 时继续使用原生 CLI 的默认目录规则。

Windows 的 Git Bash 可用性受宿主安装和 PATH 顺序影响。部署方可将 `CLAUDE_CODE_GIT_BASH_PATH` 明确设为已安装 Git for Windows 的 `bash.exe` 绝对路径，Runtime 原样传给 Claude。`launch.check=matched` 只证明最终启动内容符合请求，不证明 CLI 启动后实际提供 Bash 或某个工具已经调用成功；这些事实仍读原始事件与任务结果。

dev7 的系统保留名共 21 个；业务环境与 MCP `environment_keys` 均不得选择，即使值与宿主相同。Windows 名字比较不区分大小写：

```text
PATH TEMP TMP TMPDIR CLAUDE_CODE_TMPDIR PYTHONDONTWRITEBYTECODE
HOME USER LOGNAME USERPROFILE APPDATA LOCALAPPDATA
CODEX_HOME CODEX_CA_CERTIFICATE CLAUDE_CONFIG_DIR CLAUDE_CODE_GIT_BASH_PATH
SYSTEMROOT WINDIR COMSPEC PATHEXT SYSTEMDRIVE
```

此外，配置中 `release_stores.*.database_url_env`，以及 CLI `--workflow-ref` 使用的 `--release-database-url-env` 名字动态保留。旧 selection 用 `release_store` 选择前述命名绑定，不携带一个同名的 `release_database_url_env` 字段。这份集合不等于转发白名单；它规定调用方不能通过业务/MCP 入口改写哪些系统绑定。完整调用与环境选择规则见 [外部接入合同](call-inputs.md)。

setup 探针也遵守相同的 Provider 基础白名单；不会透传完整父环境。PG 原生任务库和旧版读取入口以三家 Provider 白名单的并集检查数据库变量名，包含 CLAUDE_CONFIG_DIR，先拒绝会被转发的绑定，再构造 DSN 或连接数据库。
