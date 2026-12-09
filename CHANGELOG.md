# Changelog

本文件统一记录 `agent-runtime-core` 各版本的演进摘要。当前现行架构与使用方式以 [`docs/`](docs/README.md) 为准；历史开发过程细节保留在 Git 提交历史中。

---

## 0.3.0.dev7 执行事实修订（2026-12-08，本地候选，未发布）

- 新执行在最终封存前保存 `record.tool_trace`（runtime_tool_trace_v2），含可读/脱敏/未知请求、attempt/session/call 关联、MCP 名称、初始化、原生模型/用量事件与双流诊断。事实与调度策略分开，投影失败不替换执行状态。
- 现有 inspect/API/archive tools 入口只读保存的 v2；旧记录仍为 v1，不追填；存在但损坏/未知的投影拒绝读取，不回退原始流。
- 沿用 dev7 版本号，按新提交/wheel SHA识别；此前所有候选包保留。字段和限制见 [执行事实合同](docs/reference/tool-trace.md)。

## 0.3.0.dev7 修订（2026-12-07，本地候选，未发布）

- 按用户要求继续使用 `0.3.0.dev7`，保留原 dev8 已验收的全部修复；本次只调整包版本及说明，执行逻辑不回退。
- 原 dev7 与 dev8 wheel 均保留原字节；本次修订包放在独立目录，以交付提交和 SHA 明确区分。新增运行事实投影仍为设计，不包含在此包中。

## 0.3.0.dev8（历史本地候选；修复纳入 dev7 修订，未发布）

- setup 的版本、登录与 Codex MCP 配置探针改为复用执行准备的 Provider 宿主基础环境，不再透传完整父环境；未选择的宿主 API Key 和 Worker 密钥不再进入探针。
- `CODEX_HOME` 与 `CLAUDE_CONFIG_DIR` 对称校验：所选 Provider 的显式值须非空绝对路径，setup 写文件前及 check/run 共用；未设置 CODEX_HOME 时两条路径统一使用既有默认目录。
- PG 原生任务库与旧版读取入口复用三家 Provider 白名单并集进行防转发检查，补齐 CLAUDE_CONFIG_DIR。
- 同步版本文本比较口径、旧 selection 的 release_store 语义及配置程序路径优先级说明；保持已交付 dev5–dev7 包原样。

## 0.3.0.dev7（2026-12-07，本地候选，未发布）

- 修复 Claude setup 与执行环境的账号目录不一致：Claude 子进程保留宿主 `CLAUDE_CONFIG_DIR`，该名加入系统保留集合，不允许业务或 MCP 选择覆盖；空值、相对路径在 setup 与 check/run 明确拒绝。
- 明确既有 `CLAUDE_CODE_GIT_BASH_PATH` 的部署绑定职责，以及 launch 组装一致性与启动后实际工具可用性的区别；不增加工具许可或日志后检机制。
- 保留 dev5/dev6 已交付包，使用独立本地候选验证，不升级共享安装。

## 0.3.0.dev6（2026-12-07，本地候选，未发布）

- 修复 setup 的 Claude 登录探测：原生状态命令非零退出时，即使 JSON 声称 `loggedIn=true`，也返回 `unknown`、`missing` 非空和 exit 1。成功登录与明确未登录的既有行为保持。
- 补齐 setup 返回、规范化 MCP 配置回读、输入错误定位、数量与字节限额及静态检查无进程的定向回归；继续使用现有公开入口，不增加消费方 adapter 或兼容层。
- dev5 已交付 wheel 保持原字节与 SHA，不被本地修订覆盖。

## 0.3.0.dev5（2026-12-07，本地候选，未发布）

- 修复启动快照保真与脱敏：停止按转发环境值做全局子串替换；保留模型、摘要和环境引用名；在 MCP 凭据字段、URL 和参数的明确位置遮盖秘密。修复单短横线参数吞并、嵌套秘密差异和解析失败的半份快照。
- 注册原生定义时验证封套版本、声明摘要和源注册顺序类型；显式 preset/task_id/MCP 参数须与文件一致，省略与空序列分别处理，不再静默忽略。
- 新增每次调用的 `--agent-env NAME` / `agent_environment`；缺值、保留名或 MCP 来源冲突在启动前失败。记录仅保存所选名字、来源和选择者。
- 新增 `--check` / `check_task`，与执行共用静态输入及资源校验，返回 `runtime_call_check_v1`；不调用 Provider/MCP、不创建运行现场，也不替代调用方的实际登录检查。
- 完整回归 424 项通过（含 15 项隔离 PG），安装态 Claude/Codex 的 API/CLI 共 4 次真实调用通过；同次启动与环境选择证据通过隔离 PG 归档读回。详细范围及未覆盖项见 [验证记录](tests/real/RESULTS.md)。

## 0.3.0.dev4（历史候选，未单独发布）

- 在生产路径解析最终 argv、内联 JSON/TOML、引用控制文件和 Runtime 生成的 AGY frontmatter，与渲染前冻结的请求侧原生配置逐项核对；错配返回 `LaunchConfigurationMismatch`，不调用模型。
- 同次记录新增 `launch`，保存经脱敏的启动内容、原始摘要、解析结果及差异；新增 `inspect --view launch` / `archive read --view launch`，旧记录保持未知。
- Provider 许可范围、默认关闭 OS sandbox、AGY MCP 前置拒绝与原有归档表结构保持；消费方的独立要求检查仍由消费方完成。接口见 [最终启动内容](docs/reference/launch.md)。

## 0.3.0.dev3（历史候选，未单独发布）

- **运行期取证补齐**：
  - 本地运行记录新增 `execution_parameter_sources`（记录 `transport_kind` / `model_id` / `reasoning_profile` / `run_timeout_seconds` 四项参数的解析层级 `call` / `workflow` / `workspace` / `default` 与实际配置文件路径）以及 `run_timeout_seconds`（解析后的本次调用预算）。
  - `configuration` 新增 `mcp_connection_sha256`（对本次选中并交给 CLI 的规范 JSON 连接配置对象计算 SHA-256，包含 Codex 强制写入的 `enabled=true`，不含环境变量真实值）。
  - `inspect_test_run_record` 与 `archive read` 完整返回 `execution_parameter_sources`、`run_timeout_seconds` 与 `configuration`；旧版记录缺失时如实保持 `null`，不回填，且不影响已有 `request_id` 请求指纹。
- **正式产品文档体系重构**：统一收拢文档至 `docs/`，补齐统一安装部署手册、用户指南、7 大子系统分模块设计说明书与 CLI / Python API / 配置参考手册，移除散落的开发批次足迹文件。

## 0.3.0.dev2 (2026-12-02)

基于 `0.3.0.dev1` 最小重写完成 v0.3 全部主线能力并发布 Windows 预发包：

- **安装与显式烟测（Setup & Smoke）**：新增 `agent-runtime-setup --smoke`（单 Provider、显式模型/effort、随机 nonce 校验、保留普通运行记录、合法 `next_steps` 模板）；`agent-runtime-test-run --progress` 节流输出 PID / 耗时 / 流字节到 `stderr` 且保持 `stdout` 单一 JSON。
- **本地运行列表、连续租约与原生工具视图**：
  - 新增 `agent-runtime-inspect --list --root` 与 `list_local_runs`（无额外索引、有界扫描、损坏记录隔离）；
  - 新运行持有 `lease_scope="record_lifetime"` 连续租约（从首次发布记录持续到封存与最终快照完成）；Windows 读侧采用零锁字节探测，绝不阻塞租约持有者；
  - Windows 写侧采用 `FileRenameInfoEx` POSIX 原子替换，读侧采用共享删除句柄，解决高频查询阻塞收尾问题；
  - 新增 `agent-runtime-inspect --view tools`、`archive read --view tools` 与 `extract_tool_trace` 只读原生工具调用归并视图。
- **PostgreSQL 归档目录与执行后归档**：
  - `run_archive` 新增 11 个可空元数据查询列与 3 条复合索引，提供单语句原子升级 DDL（`run_archive_upgrade_ddl`）；
  - 新增 `agent-runtime-archive list`（支持 `--latest-per-run` 与时间过滤，仅读元数据）、`read/cleanup --archive-id`（无回执恢复与清理）；
  - 新增 `agent-runtime-test-run --archive` / `--archive-cleanup`（静态预检 `run_archive` 绑定、取消后自动跳过、独立报告执行与归档结果、纯存储恢复指引）。
- **交付物停止后快照与调用方上下文**：
  - 新增 `--deliverable` / `deliverables`（进程确认停止后以句柄锚定只读复制至 `attempt/deliverables/`，父目录大小写冲突预检、单文件与总字节预算钳位、采集失败不覆盖模型结果但阻止自动清理）；
  - 新增 `--context-tag` / `context_refs` 非秘密平面标签与 `execution_host` 宿主环境事实。
- **本地到期丢弃、PG 单表任务定义与 Antigravity 原生项目**：
  - 新增 `agent-runtime-inspect --discard-local` / `discard_local_attempts`（默认只读预览、`--apply` 在排他租约内复核完整归属并执行句柄绑定删除，保留规范记录与项目文件）；
  - 新增单表 `task_definition` PG 任务存储（`task_definition_ddl`、`PostgresTaskDefinitionStore`、`open_task_store`、`postgres_task_selection`）与 CLI `--store` / `--definition-store`（空参数显式 exit 2，数据库错误统一经 `_safe_error` 脱敏）；
  - 新增 Antigravity `code_change --native-project`、统一 `agent-runtime-inspect --providers` 能力查询与 AGY 异常缓存计数诊断（`usage_diagnostics`）；`mcp_data` 对 AGY 维持前置明确拒绝。
- **可运行样例与工程文档**：新增 5 套零 `FakeCLI` 真实业务样例（`examples/01..05`）及真实测试套件（`tests/real/` `R-01`–`R-20`）。

## 0.3.0.dev1 (2026-11-30)

- 完成单任务 Windows 原生 CLI 核心最小重写（基线回滚点 `86eb0d3`）：
  - 以轻量版本化 `TaskDefinition` 与单次调用取代原多节点 Workflow 引擎、授权声明链、Execution Ledger、Temporal 与 Live Inspector HTTP；
  - 保留常用 CLI 入口与 `0.2.0.dev24` 冻结定义／PG 归档只读兼容；
  - Windows 进程创建时绑定独占 Job Object（`PROC_THREAD_ATTRIBUTE_JOB_LIST` + `KILL_ON_JOB_CLOSE`），在超时、取消、异常及自然退出时统一终止调用内派生进程树；
  - 所有 Preset 默认关闭 OS Sandbox；新增 `normalized_tokens_v1` 五计数器标准用量口径。

---

## 0.2.x 历史发布摘要（已退役架构，冻结于基线 `86eb0d3`）

> 以下条目属于重写前的 `0.2.0.dev8`–`0.2.0.dev24` 平台版本，仅作历史版本溯源；其退役边界详见 [MIGRATION.md](MIGRATION.md)。

- **0.2.0.dev24**：Claude 临时目录清理支持清除只读位；统一 Attempt 超时截止线；Windows Claude 进程纳入 Job 管理；移除 `0.2.0.dev23` 任务数据库特性（任务数据访问回归业务项目自身）。
- **0.2.0.dev23**：实验性引入项目任务数据库入口（后于 `dev24` 撤回）。
- **0.2.0.dev22**：透传 Claude 启动失败结构化原因（`startup_failure_reason`）。
- **0.2.0.dev21**：新增显式运行后 PostgreSQL 两表归档（`agent-runtime-archive`、`run_archive` + `archive_content`、`wscred` 中央凭据读取）。
- **0.2.0.dev20**：新增 `--native-project` 原生项目模式（Claude `CLAUDE.md`/`.claude/skills/` 与 Codex `AGENTS.md`/`.agents/skills/`）。
- **0.2.0.dev18–dev19**：引入 Antigravity CLI (`agy`) 首个绑定（`structured_output` 与 `file_review`）、命令正则许可与 `denied_actions` 诊断。
- **0.2.0.dev17**：新增 `agent-runtime-setup` 一键项目准备命令与 MCP 无明文凭据导入。
- **0.2.0.dev15–dev16**：引入 `## Runtime Invocation Locations` 标准目录段、临时目录环境变量收敛与 Claude `anyOf` Schema 投影修复。
- **0.2.0.dev12–dev13**：引入四类执行 Preset、可运行模式样例、第三个内置操作 Skill（`agent-runtime-usage`）、精确定义 Selection 文件与本地记录检查命令。
- **0.2.0.dev8–dev11**：引入四层超时预算、实时进度观测通道与 `ordinary_input_tokens` 用量拆分。
