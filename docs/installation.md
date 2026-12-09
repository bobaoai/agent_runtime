# 统一安装与部署手册

本手册覆盖 **Agent Runtime for Windows** 从零环境准备、包安装、项目初始化与烟测、MCP 导入，到可选中央 PostgreSQL（运行归档库／任务定义库）部署与上线联调门禁的完整步骤。当前源码为 `0.3.0.dev7` 未发布候选，最新已发布 Windows 预发包为 `0.3.0.dev2`。所有命令均可直接在 Windows PowerShell 中执行。

---

## 1. 宿主机与前置依赖

### 1.1 系统与 Python

- **操作系统**：Windows 11（x64 / ARM64），NTFS 卷（支持 `FileRenameInfoEx` POSIX 原子替换与 Windows Job Object）。
- **Python**：Python **3.11+**。推荐为业务项目使用独立虚拟环境（venv），或使用团队统一的共享 Runtime 虚拟环境。

### 1.2 原生 CLI 安装与本机登录

按项目实际需要安装至少一个原生 CLI，并**由操作者在终端完成原生登录**。Runtime 绝不接收明文账号密码或替你触发交互式登录。

| Provider | 必需可执行文件 | 本机登录方式 | 注意事项 |
| --- | --- | --- | --- |
| **Claude Code** (`claude_cli`) | 原生 `claude.exe` | `claude auth login` | 自动探测 `PATH` 或 npm 包内 `bin/claude.exe` |
| **Codex** (`codex_cli`) | 独立原生 `codex.exe` | `codex login` | 禁止使用 `.cmd`/`.bat`/`.ps1` 启动器；桌面版 alpha 未在验证矩阵内 |
| **Antigravity** (`antigravity_cli`) | 原生 `agy.exe` | 终端运行 `agy` 并按提示完成登录 | 默认查找 `%LOCALAPPDATA%\agy\bin\agy.exe`；`setup` 不探测其登录态，需通过 `--smoke` 实测 |

> **为什么拒绝 `.cmd` / `.bat` / `.ps1` 启动器？** 脚本启动器会经由 `cmd.exe` 或 PowerShell 二次解析参数，无法保证 JSON Schema、正则许可与路径原样送达原生 CLI。若 `PATH` 上仅有 npm 启动器，`agent-runtime-setup` 会自动在相邻 npm 包布局中查找真正的原生 `.exe`，或允许你通过 `--claude-path` / `--codex-path` / `--antigravity-path` 显式指定。

### 1.3 Claude 账号目录与 Git Bash 的宿主绑定

若部署已选择独立 Claude 账号目录，在启动 setup 与 Worker 的**同一宿主环境**设置 `CLAUDE_CONFIG_DIR` 为该目录的绝对路径。dev7 将该值保留到 Claude 子进程；空值或相对路径直接拒绝，避免 setup 根与执行项目目录不同造成账号目录偏移。不要为了通过登录检查删除变量或改用默认账号目录。

dev8 同样在 setup 与 check/run 校验所选 Codex 的 `CODEX_HOME`，显式空值或相对路径直接拒绝；未设置时统一使用既有 `~/.codex` 缺省。setup 探针与执行准备共用 Provider 基础环境过滤，不通过父进程中未选择的 API Key 替代目录登录。要求账号显式必填的 Worker 仍应先检查目录存在与自身工作/清理目录不重叠。

依赖 Bash 命令许可的 Windows 部署还应明确绑定已安装的 Git Bash，避免 Git Bash 与 PowerShell 启动 Worker 时的 PATH 顺序差异：

```powershell
# 按本部署实际选择填写；只设置当前进程及其子进程，不修改机器全局环境。
$env:CLAUDE_CONFIG_DIR = 'C:\accounts\chosen-claude'
$env:CLAUDE_CODE_GIT_BASH_PATH = 'C:\Program Files\Git\bin\bash.exe'
agent-runtime-setup --root C:\work\my_project --provider claude
# 在同一环境启动实际 Worker；仍须检查 setup exit/status/missing/login。
```

两个变量属于部署绑定，不是业务 `--agent-env`；Runtime 不代选账号或 Git 安装，也不复制认证文件。setup 的登录检查不证明 Bash 可用，`launch matched` 也不保证启动后的工具集合。部署验收应查看 Claude 原生 init 工具列表，并实际执行业务所需命令；不要只凭模型成功返回判断命令已执行。

---

## 2. 安装 `agent-runtime-core`

### 2.1 可选依赖矩阵

| 安装形态 | 依赖内容 | 适用场景 |
| --- | --- | --- |
| 基础安装 | `jsonschema>=4.23` | 本地任务注册、执行、交付物快照、本地观测与到期丢弃 |
| `[postgres]` | `psycopg[binary]>=3.2` | 接入中央 PostgreSQL 归档库（`run_archive`）或共享任务定义库（`task_definition`） |
| `[cli_tools]` | `mcp>=1.29,<2` | 运行本地合成 MCP 样例与基于 Python `mcp` SDK 的工具脚本 |
| `[test]` | `pytest`, `build`, `psutil`, `psycopg[binary]`, `mcp`, `setuptools` | 仓库开发、构建 wheel 与运行完整测试套件 |

### 2.2 安装命令

共享环境使用已发布的 `0.3.0.dev2` wheel。以下假设已将发布文件下载到当前目录的 `dist/`：

```powershell
# 仅本地执行与观测
python -m pip install .\dist\agent_runtime_core-0.3.0.dev2-py3-none-any.whl

# 含 PostgreSQL 归档／任务库支持（团队部署推荐）
python -m pip install ".\dist\agent_runtime_core-0.3.0.dev2-py3-none-any.whl[postgres]"

```

验证本次 dev7 修订候选时，在独立测试虚拟环境中从当前源码目录安装：

```powershell
# 候选源码安装，含本地 MCP 工具样例与 PostgreSQL 支持
python -m pip install ".[cli_tools,postgres]"
```

### 2.3 验证安装与 5 个命令行入口

```powershell
# 验证当前 Python 环境中实际安装的版本
python -I -c "import agent_runtime; print(agent_runtime.__version__)"

# 验证全部 5 个控制台入口
agent-runtime-setup --help
agent-runtime-registry --version-info
agent-runtime-test-run --version-info
agent-runtime-inspect --version-info
agent-runtime-archive --help
```

查看当前 Runtime 支持的 Provider 能力矩阵（不调用模型、不写盘）：

```powershell
agent-runtime-inspect --providers
```

---

## 3. 项目根目录初始化与显式烟测

### 3.1 初始化项目根目录（不调模型、幂等）

`agent-runtime-setup` 会完成三件事：安装／同步 3 个内置操作 Skills（`.agents/skills/` 与 `.claude/skills/`）、探测并记录原生 `.exe` 路径到 `root/.runtime/config.json`、检查可探测的登录态并生成下一步命令模板。

```powershell
# 同时准备 Claude 与 Codex
agent-runtime-setup --root C:\work\my_project --provider both

# 仅准备单家 Provider 或显式指定原生 .exe
agent-runtime-setup --root C:\work\my_project --provider claude
agent-runtime-setup --root C:\work\my_project --provider codex --codex-path C:\tools\codex\codex.exe
agent-runtime-setup --root C:\work\my_project --provider antigravity
```

**结果判读**：
- `status == "prepared"` 且 `missing == []` → 退出码 `0`。
- `status == "incomplete"`（例如尚未登录或未找到原生 `.exe`）→ 退出码 `1`，按 `missing` 与 `next_steps` 补齐后重跑即可。
- 重复执行完全相同的 `setup` 命令是幂等操作（`changed_paths == []`）；若 `.runtime/config.json` 中原本是相对路径，不传 `--*-path` 时会原样保留。
- 目标项目中已有的业务 Skills、`CLAUDE.md`、`AGENTS.md` 绝不会被覆盖。

### 3.2 显式模型烟测（消耗 1 次无工具模型额度）

默认 `setup` **只做准备、不证明模型能调通**。用 `--smoke` 对单家已登录 Provider 做一次端到端烟测（每次只能测一家，须显式指定 `--model` 和 `--effort`）：

```powershell
# Claude 烟测
agent-runtime-setup --root C:\work\my_project --provider claude --smoke --model claude-sonnet-5-5 --effort low --run-timeout-seconds 120

# Codex 烟测
agent-runtime-setup --root C:\work\my_project --provider codex --smoke --model gpt-6-astra --effort low --run-timeout-seconds 120

# Antigravity 烟测（先运行 agy models 核对本机当前可用模型目录）
agent-runtime-setup --root C:\work\my_project --provider antigravity --smoke --model gemini-4-carbon-low --effort low --run-timeout-seconds 120
```

**烟测契约**：
- 发送 1 次无工具 `structured_output` 请求，校验随机 32 位 hex `nonce` 原样返回，并把普通运行记录留在 `smoke.record_path`。
- 通过后 `status == "prepared"`、`smoke.status == "passed"`（exit `0`），且 `next_steps` 不再重复建议烟测；**不注册业务任务，不自动重试，也不代替 MCP 或业务项目验收**。
- 参数越界（如超时超出 `1..86400`）在写盘前返回 exit `2`；执行中中断返回 exit `130`；失败返回 exit `1`。

---

## 4. 按需导入 MCP 连接（仅 Claude / Codex）

Runtime 只将任务显式声明的 MCP 连接传递给对应 CLI，且**严禁在配置文件中写入明文密钥**（只能使用环境变量引用）。Antigravity 当前不支持 `--mcp`。

```powershell
# 1) Codex：直接从本机原生 Codex 配置导入指定连接（内部调用 codex mcp get NAME --json）
agent-runtime-setup --root C:\work\my_project --provider codex --mcp my_service

# 2) Claude（或显式源文件）：从现有 Runtime 配置或 Claude mcpServers JSON 导入指定连接
agent-runtime-setup --root C:\work\my_project --provider claude --mcp my_service --mcp-config C:\work\mcp_source.json
```

**导入规则与安全约束**：
- **Claude**：`env` 与 `headers` 中的每个值必须包含 `${ENV_VAR}` 环境变量引用，拒绝明文字面量，自动将引用变量汇总到 `environment_keys`。
- **Codex**：仅接受白名单字段，拒绝 `env` / `http_headers` / `bearer_token` 等明文字段，要求使用 `env_vars` / `env_http_headers` / `bearer_token_env_var`；重复导入时保留项目已设置的 `enabled`、`enabled_tools`、`disabled_tools`、`default_tools_approval_mode`（`setup` 永不自动写入 `approve`）。
- 仅修改选中的连接条目，未声明的连接绝不被扫描、读取或改写。

---

## 5. 可选：中央 PostgreSQL 部署与升级（DBA / Owner）

Runtime 支持两套彼此独立、最小权限的 PostgreSQL 存储：**运行归档库（`run_archive`）**与**共享任务定义库（`task_definition`）**。

> **安全铁律**：所有普通运行、注册、查询与归档命令**绝不执行 DDL**；应用角色仅授予 `USAGE ON SCHEMA` 与表级 `SELECT, INSERT`，**不得授予 `UPDATE` / `DELETE` / `ALTER`**。

### 5.1 首次部署运行归档库（`run_archive` + `archive_content`）

由数据库 Owner 生成并审阅 DDL 后，使用管理员连接执行：

```powershell
python -c "from agent_runtime import run_archive_ddl; print(';\n\n'.join(run_archive_ddl('runtime_archive', grant_role='runtime_archive_app')) + ';')" > .\runtime_archive_init.sql
```

该脚本创建：
- `<schema>.run_archive`（含 11 个可空元数据查询列与 3 条复合索引）
- `<schema>.archive_content`（含字节长度与 SHA-256 约束）
- 授予 `runtime_archive_app`：`USAGE ON SCHEMA` 与两表的 `SELECT, INSERT`。

### 5.2 已有旧版归档库无损升级

若已有早期版本的 `runtime_archive`（缺少 11 个索引查询列），由数据库 Owner 生成**单条原子升级语句**（即便在 `autocommit` 模式下执行也能保证全有或全无）：

```powershell
python -c "from agent_runtime import run_archive_upgrade_ddl; print(run_archive_upgrade_ddl('runtime_archive')[0] + ';')" > .\runtime_archive_upgrade.sql
```

该语句内部自动执行：`LOCK TABLE ... IN ACCESS EXCLUSIVE MODE` → 前置检查已有同名列类型与可空性 → `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`（历史行留 `NULL`，不回填）→ 后置核对 → 创建 3 条复合索引。未升级前 `archive read` 仍可回读历史档案；新索引 `list` / `save` 会明确返回 `RunArchiveSchemaUpgradeRequired`。

### 5.3 配置运行归档绑定与 `wscred` 凭据

1. 通过宿主机中央凭据客户端 `wscred` 存入应用角色密码（例如凭据名 `runtime-archive-app-password`）并确认已登录。
2. 在项目 `root/.runtime/config.json` 中添加 `run_archive`（**只填凭据名，绝不写密码**）：

```json
{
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

### 5.4 部署共享任务定义库（`task_definition`，可选）

若多个项目需要共享同一份版本化任务定义且不写本地镜像，由数据库 Owner 在单个事务中执行单表 DDL：

```powershell
python -c "from agent_runtime import task_definition_ddl; print(';\n\n'.join(task_definition_ddl('runtime_definitions', grant_role='runtime_task_app')) + ';')" > .\runtime_definitions_init.sql
```

在各消费项目的 `root/.runtime/config.json` 中添加命名 `release_stores` 绑定（DSN 仅存宿主机环境变量，**绝不写进配置文件、Selection 文件或透传给模型与 MCP 进程**）：

```json
{
  "release_stores": {
    "shared": {
      "database_url_env": "RUNTIME_TASK_DSN",
      "schema": "runtime_definitions"
    }
  }
}
```

---

## 6. 上线部署验收门禁清单

每次在共享环境安装新 wheel 或升级中央数据库后，按以下 7 步完成一次真实环境闭环验收：

1. **烟测通过**：`agent-runtime-setup --root <tmp_root> --provider <p> --smoke --model <m> --effort low` 返回 exit `0`。
2. **执行＋交付物＋归档闭环**：注册并运行带 `--deliverable out/report.txt --context-tag env=deploy_gate --progress --archive` 的真实任务，返回 exit `0`。
3. **本地观测核验**：运行 `agent-runtime-inspect --list --root <tmp_root>` 与 `--record <record_path> --view tools`，确认状态、参数来源（`execution_parameter_sources`）与工具轨迹正常。
4. **模拟项目改写与回执丢失**：手工修改项目中的 `out/report.txt`，并**删除本地归档回执文件**。
5. **无回执目录找回**：运行 `agent-runtime-archive list --root <tmp_root> --run-id <run_id> --latest-per-run` 找回 `archive_id`。
6. **演练并清理自有 Attempt**：先运行 `agent-runtime-archive cleanup --root <tmp_root> --archive-id <archive_id> --query` 确认 `cleanable`，再去掉 `--query` 实际删除自有 Attempt 目录。
7. **字节级精确恢复**：运行 `agent-runtime-archive read --root <tmp_root> --archive-id <archive_id> --extract-to <new_dir>`，确认恢复出的 `attempts/<attempt_id>/deliverables/out/report.txt` 与原快照逐字节一致，且原业务项目文件未被覆盖。
