# 模块 07：环境准备、CLI 网关与基础组件

- **对应源码**：`src/agent_runtime/__init__.py`、`src/agent_runtime/cli.py`、`src/agent_runtime/setup.py`、`src/agent_runtime/foundation/*`、`src/agent_runtime/skills/*`
- **对外导出**：`setup_runtime`、`load_runtime_config` 及 5 个控制台脚本入口

---

## 1. 模块定位与职责

本子系统构成 Runtime 的**公共门面、宿主机配置托管层与无副作用基础工具层**：
- 顶层 `__init__.py` 通过 `__getattr__` 实现 25 个公开符号的惰性加载，保证 `import agent_runtime` 仅依赖 Python 标准库。开发测试可在显式加入包源码路径后用 `python -I -S` 验证这一点；已安装包的检查使用 `python -I`，保留正常的 site-packages 加载。
- `foundation/` 提供严格无循环依赖的底层校验与编码原语。
- `setup.py` 提供幂等环境准备与显式 `--smoke` 烟测。
- `cli.py` 提供薄壳命令行入口与统一结果／脱敏错误输出。

---

## 2. 基础组件层（`foundation/`）

| 模块 | 核心职责 |
| --- | --- |
| `foundation_environment_setup.py` | 1. `load_runtime_config` / `_parse_runtime_config`：解析并严格校验 `.runtime/config.json`（拒绝重复 JSON 键、未知字段、非法路径与明文凭据；统一 `release_stores` 键规则 `^[a-z0-9_-]{1,64}$`、`run_archive` 字段与 `password_credential` 规则）；相对路径按 `root` 归一化，不展开 `~`。<br>2. `setup_runtime`：幂等安装／升级随 wheel 打包的 3 个内置操作 Skill（`agent-runtime-usage`、`agent-runtime-registration`、`agent-runtime-test-run`）至 `.agents/skills/` 与 `.claude/skills/`，并记录 `.runtime/setup.json` 哈希；仅覆盖哈希匹配官方历史或上次托管版本的文件，**绝不覆盖用户本地改写内容**；自动清理受管退役 Skill（`agent-runtime-evaluation`、`agent-runtime-task-data`）。 |
| `foundation_contract_validation.py` | `validate_id` 等基础标识符校验。 |
| `foundation_json_encoding.py` | `write_stdout_line`（Windows 编码安全单行 JSON 输出）与 `decode_cli_event`（原生 CLI JSONL 行解码）。 |
| `foundation_schema_traversal.py` | JSON Schema Draft 2020-12 语法感知遍历（`iter_json_schema_nodes`、`transform_json_schema_nodes`、`resolve_local_schema_reference`、`strict_output_schema_projection`），准确区分 Schema 节点与普通属性名，避免把名为 `$ref` 的业务字段误判为外部引用。 |

---

## 3. 环境准备与显式烟测（`setup.py`）

`agent-runtime-setup` 按严格分层执行，**默认绝不调用模型、绝不触发登录、绝不修改无关配置**：

1. **前置参数检查**（违规直接返回 exit `2`，不写盘）：
   - `--smoke` 只能单选一家 Provider（拒绝 `--provider both`），必须提供非空 `--model` 与 `--effort`，超时范围 `1..86400`；
   - `--mcp` 拒绝 `--provider antigravity`，连接名须匹配 `^[a-z0-9_-]{1,64}$` 且不为保留名 `runtime_commands`/`runtime_tools`；
   - `--*-path` 必须与选定 `--provider` 匹配。
2. **原生 `.exe` 发现优先级**（`_prepare_program`）：
   - 显式 `--*-path` → 已有 `config.json` 中的 `provider_cli_paths`（若已配置路径启动失败则保留并报错，不擅自覆盖；保留原有相对路径拼写）→ `PATH` 上的原生 `.exe` → Claude/Codex 检查 PATH 启动器旁的固定 npm 包路径（`_npm_package_program`，不解析脚本内容），Antigravity 检查 `%LOCALAPPDATA%\agy\bin\agy.exe`。
   - 仅运行短超时（15 秒）`--version` 与各 CLI 原生登录状态命令（Claude `auth status --json`、Codex `login status`、Antigravity 报告 `not_verified`）。
   - 本次 dev7 修订的所有探针使用与执行准备共用的 Provider 基础环境过滤；不透传完整父环境。所选 Claude/Codex 的显式账号目录在任何 setup 写入前校验，空值/相对路径失败，不以另一账号继续。
3. **无明文凭据 MCP 导入**（`_prepare_connection`）：
   - 支持显式 `--mcp-config FILE`（UTF-8 兼容 BOM，`utf-8-sig`），接受 Runtime `mcp_servers` 格式或 Claude `mcpServers` 格式；Codex 省略 `--mcp-config` 时调用 `codex mcp get <name> --json`。
   - 严格拒绝明文字面量环境变量／Header／Token；刷新 Codex 条目时保留项目已设置的 `enabled`、`enabled_tools`、`disabled_tools`、`default_tools_approval_mode`。
4. **原子更新与显式烟测**：
   - 先做写前复核（`_read(config_path) != before` 即中止）与完整 `_parse_runtime_config` 预校验，再原子写入 `.runtime/config.json`。
   - 生成可直接复制的 PowerShell `next_steps` 命令模板（明确标出 `<model>` / `<effort>` 占位符）。
   - 仅当传入 `--smoke` 且准备无缺项时，通过 `run_task` 执行一次临时 `runtime_setup_smoke`（校验随机 32 位 hex `nonce`），将运行记录保留在 `smoke.record_path`；烟测通过后自动从 `next_steps` 移除重复烟测提示；中断或异常时保持完整一致的 `smoke` 字段结构（未取得记录时运行字段为 `null`）并返回对应退出码（`130` / `1`）。

---

## 4. 统一 CLI 网关与错误处理（`cli.py`）

`cli.py` 提供 `agent-runtime-registry`、`agent-runtime-test-run`、`agent-runtime-inspect` 三个入口（`agent-runtime-setup` 在 `setup.py`，`agent-runtime-archive` 在 `archive.py`），遵循统一的命令行边界设计：

1. **统一执行包装（`_perform`）**：
   - 成功时向 `stdout` 输出单行规范 JSON；
   - 退出码按记录状态精确映射：`completed` → `0`、`failed` → `1`、`cancelled` → `130`；对 `runtime_run_record_v1` 额外检查 `deliverables[]`（任一项 `cancelled` → `130`，任一项非 `captured` → `1`），且在写 `stdout` 前完成状态判定；
   - 捕获 `KeyboardInterrupt` 返回 `130`；
   - 捕获其余异常统一通过 `archive._safe_error(exc)` 格式化为 JSON 输出到 `stderr` 并返回 `1`——**任何 `psycopg` 数据库异常均屏蔽正文（`detail=null`，仅保留 `error_type` 与 `sqlstate`）**，杜绝畸形 DSN 密码泄漏到日志。
2. **显式空参数 fail-closed**：
   - `--store` 与 `--definition-store` 全部绑定 `type=_store_name` 校验器，且所有分支使用 `is not None` / `is None` 判断，传入空串 `""` 或非法名称在参数解析期即返回 exit `2`，绝不静默回退到本地 `.runtime/tasks/`。
3. **执行后归档编排（`_archive_after_run`）**：
   - `test-run --archive` 在加载定义和调用模型前即静态预检 `root/.runtime/config.json` 是否存在 `run_archive` 绑定；
   - 若执行或交付物采集被取消，自动跳过归档与清理并返回 `status="cancelled"`（exit `130`）；
   - 组合调用 `save_test_run_archive` 与可选 `cleanup_test_run_archive`，独立返回 `{run, archive, cleanup, receipt_path, recovery, status}`，`receipt_path` 仅在文件实际落盘时返回路径（否则为 `None`），并针对 `readback_failed` / `write_failed` / `unknown` / 清理未完成分别生成纯存储恢复命令。
4. **节流进度输出（`_progress_printer`）**：
   - `--progress` 仅向 `stderr` 打印 `runtime pid=... elapsed=... stdout=...B stderr=...B state=...`（常规状态至少间隔 1 秒节流，关键状态触发立即打印），保证 `stdout` 始终为单个干净 JSON。

---

## 5. 内置操作员 Skills（`src/agent_runtime/skills/`）

随 wheel 打包并在 `setup_runtime` 中安装到项目的 3 份中文操作指引：
- **`agent-runtime-usage`**：帮助业务项目选择接入方式（标准任务 vs 原生项目）、Preset、查看 `inspect --providers` 与执行烟测。
- **`agent-runtime-registration`**：指导本地及 PG 任务定义注册、Selection 生成与不可变版本规则。
- **`agent-runtime-test-run`**：指导单次任务执行、交付物／上下文声明、归档与本地到期丢弃，以及异常恢复红线。
