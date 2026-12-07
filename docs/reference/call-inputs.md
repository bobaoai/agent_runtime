# 外部接入、调用输入与静态检查

本文描述本次 dev7 修订候选的公开接入合同；显式业务环境与静态检查从 dev5 起提供。不要求接入方读取 Runtime 内部模块或历史维护计划。CLI 完整参数见 [CLI 参考](cli.md)，Python 签名见 [API 参考](python-api.md)。

## 宿主与 Worker 的接入顺序

| 步骤 | 公开入口 | 消费方读取和判定 |
| --- | --- | --- |
| 1. 确认 Runtime 安装 | 用实际绑定的 Python 执行 `-I -c "import agent_runtime; print(agent_runtime.__version__)"` | 得到该解释器实际加载的版本；如需核对安装来源，同次读取 `agent_runtime.__file__`。不要用仓库目录中的版本或另一个 PATH 上的命令代替。 |
| 2. 绑定宿主环境并准备 | 同一安装环境的 `agent-runtime-setup --root DIR --provider claude` 或 `codex`，可选 `--claude-path` / `--codex-path` | 登录要求严格的调用方必须同时要求 exit 0、`status="prepared"`、`missing=[]`，且所选 `providers[transport].started=true`、`login="logged_in"`。读取 `program` 与 `version`，见 [setup 输出合同](cli.md#1-agent-runtime-setup)。 |
| 3. 注册/加载与 MCP 回读 | `registry register --bundle`（原生文件）、`register-module`（目录源）、`load`；Python `load_selection` / `load_runtime_config` | 保留实际 selection 与定义身份；若导入 MCP，从 `root/.runtime/config.json` 或 `load_runtime_config(root)` 读取最终所选连接的 `environment_keys`。setup 的 MCP 输出只描述导入动作。 |
| 4. 校验完整调用 | `test-run ... --check` 或 `check_task(...)` | 使用准备时同一程序、账号环境和实际调用参数；只接受完整合法的 `runtime_call_check_v1`，且 exit 0、valid=true、errors=[]。这一步不证明登录或 MCP 授权。 |
| 5. 执行 | 同一 `test-run` 参数去掉 `--check`，或 `run_task(...)` | 将步骤 2 的实际程序显式传入 `--cli-path` / `cli_path`，避免执行时重新发现其他程序。检查退出码、运行 `status`、输出及声明的交付物结果。归档是独立结果。 |
| 6. 读取实际证据 | 返回 record、`inspect --view launch/log/tools`、`archive read` | 依据下面的字段表核对本次实际版本、程序、命令与工具事实。历史记录缺字段保持未知，不按当前配置补算。 |

上述步骤不构成跨进程事务；版本、文件、登录和授权在 setup 后仍可能变化。运行时会重新校验并报告真实结果。要求严格版本锁定的调用方保留准备时的观测值和自己的期望值，在执行后分别比较。

`account_dirs`、`runtime_python`、`required_runtime_version`、`required_cli_versions`、Worker 的 slots/内存/CPU 等是调用方配置字段，Runtime 不接收它们作为新的 JSON 或 YAML 封套。调用方先按自己的配置规则补齐固定默认值或发现实际程序，再编码现有公开参数；不能把业务必需值缺失解释为 Runtime 已确认。Runtime 自己的可选参数与缺省解析继续按 API 参考执行。

## 系统账号绑定与业务环境的区别

| 宿主环境键 | Runtime 行为 | 外部 Worker 的职责 |
| --- | --- | --- |
| `CLAUDE_CONFIG_DIR` | 仅转发给 Claude；显式值须非空绝对路径，setup 与 check/run 共用校验；不设置时由原生 CLI 使用默认目录。 | 将选定账号目录放入 setup、检查和执行的同一子进程环境。若 Worker 合同要求必须显式选择，则缺键也应由 Worker 拒绝。 |
| `CODEX_HOME` | 仅转发给 Codex；显式值须非空绝对路径，setup 与 check/run 共用校验；未设置时两条路径均使用现有 `~/.codex` 缺省。 | 要求持久且显式绑定的 Worker 仍须拒绝缺键或不存在目录，不能依赖 Runtime 的通用缺省满足自己的必填要求。 |
| `CLAUDE_CODE_GIT_BASH_PATH` | 现有宿主白名单保留此值，不替部署方选择 Git 安装。 | 需要固定 Bash 时绑定实际 `bash.exe` 路径，并用原生事件及实际命令验收工具可用性。 |

这些是系统宿主绑定，不通过 `--agent-env` / `agent_environment` 或 MCP 环境选择来覆盖。它们不出现在业务 `environment_selection` 中；该字段不能用作实际账号身份的证明。Python API 的宿主绑定来自 Runtime 进程环境；多个账号的并发调用应由调用方使用各自固定环境的独立 Runtime 进程，不靠并发修改全局 `os.environ`。

本次 dev7 修订的 setup 版本/登录/MCP 配置探针与执行准备共用按 Provider 过滤的宿主基础环境。父进程的 `ANTHROPIC_API_KEY`、`OPENAI_API_KEY`、`CODEX_API_KEY`、Worker 自身密钥等不会隐式传入探针，也不会借这些变量让未登录的账号目录通过门禁。实际执行在相同基础上另外加入显式选择的业务/MCP 变量和 Runtime 私有临时目录；这不表示 setup 会模拟这些附加配置的授权结果。

账号目录是否已存在、是否与 Worker 的 work_root/project_root/清理目标重叠，由拥有这些目录及清理操作的 Worker 校验。Runtime 不拥有账号目录、不复制认证模板，也不递归快照或哈希宿主账号目录。原生 CLI 仍会读取其配置；Codex 现有 `mcp list` 探测用于隔离未选择连接，不等于账号目录内容审计。

## 运行事实的公开字段

| 事实 | 准备时读取 | 执行后读取原始 record |
| --- | --- | --- |
| Runtime 版本 | 绑定 Python 的 `agent_runtime.__version__` | `runtime_version` |
| CLI 程序路径 | `setup.providers[transport].program` | `launch.parsed.program` / `launch.argv[0]`；`configuration.cli_program` 是组装侧值 |
| CLI 版本文本 | `setup.providers[transport].version`（原生 `--version` 首行，至多 200 字符） | `execution_log.attempts[].provider_log.cli_version`（原生 `--version` 输出去首尾空白） |
| 请求参数及来源 | 调用方解析结果 | `model`、`effort`、`run_timeout_seconds`、`execution_parameter_sources` |
| 最终命令及引用配置 | 尚未执行，不作为实际启动证据 | `launch.argv`、`launch.files`、`launch.parsed`，字段含义见 [启动内容合同](launch.md) |
| 业务/MCP 环境选择 | `check.environment_selection` | `environment_selection`，只记录名字、来源、选择者 |
| 工具实际可用/调用与产物 | setup/check 不证明 | 原生日志、`inspect --view tools` 摘要、任务输出与 `deliverables`；`launch.check=matched` 仅证明组装核对 |

本次候选的新执行将工具请求、初始化、用量事件和原生诊断保存到 `record.tool_trace`（schema=`runtime_tool_trace_v2`）。消费方通过原有 tools 入口读取同一保存结果，字段与未知/脱敏语义见 [执行事实合同](tool-trace.md)。要求 v2 时缺失/v1 不能回退自行解码；原来的版本、总用量、停止字段继续复用。

CLI 版本不是 Runtime 统一规范化的 SemVer 字段，可能含 `Claude Code`、`codex-cli`、预发布后缀等文本。多行输出时，setup 的首行与运行日志的整段文本可能不等；调用方应保留原文，按相同首行截取口径或明确提取的版本号比较，不能直接把整段文本不等当作版本漂移。未执行到版本探测或最终组装时，相应字段可能缺失。

`inspect` 会将原始记录整理为 inspection 对象，例如版本身份在 `identity.runtime_version`，日志视图在 `execution_log`；归档读取将 inspection 放在 `record_inspection`。不要把原始 record 路径直接套到所有返回对象上。

目录资源不必为了接入 Runtime 而整树哈希。Runtime 保留的定义/输入摘要、显式材料内容校验、控制文件摘要、请求幂等与归档完整性各有实际用途，不等于 Worker 的项目/账号目录快照规则。账号环境变化不会自动变成新的 request_id；同一已完成请求仍重放原记录，需要新执行时由调用方给新的请求身份。

## 显式业务环境

CLI 重复 `--agent-env NAME`，只传名字，从本次 Runtime 进程环境读取值。Python 使用 `run_task(..., agent_environment={"NAME": "value"})`，不需要修改全局 os.environ。省略或 None/空字典表示不额外选择。键须匹配 `[A-Za-z_][A-Za-z0-9_]{0,127}`；Windows 大小写冲突拒绝。值必须是无 NUL 字符串，空字符串合法，不做模板或 shell 展开。

选中但缺失、保留名、与所选 MCP 父环境值不一致均报错；不删键继续运行。多个 MCP 同名选择合并。业务显式值可以满足父环境没有的 MCP 同名选择；上游若规定必须来自某个宿主引用，则由上游先检查，不以别处值补位。保留集合见 [环境变量参考](configuration.md#3-宿主机环境变量参考)。

新记录的 `environment_selection` 只含名字、`source`（`call` / `runtime_process_environment`）及 `selected_by`（`agent` / `mcp:<name>`），不包含值。变量值只在内存中传递；显式业务值的摘要参与已有 request_id 比较，不把原值写进请求索引。旧记录不回填。

## 完整调用检查

在同一条 `agent-runtime-test-run` 命令加 `--check`。任务选择、输入、项目/材料、模型/effort/超时、MCP、许可、业务环境与输出声明与正式执行共用校验。缺失输入文件、坏 selection、错误 schema、非法组合、缺失环境值均返回失败；不用模拟 Provider 来检查。

```powershell
agent-runtime-test-run --root C:\work\host --selection C:\work\selection.json --input C:\work\input.json --transport claude_cli --model claude-sonnet-5-5 --effort low --cli-path C:\tools\claude.exe --agent-env RESEARCH_REGION --check
```

```python
from agent_runtime import load_selection, check_task, run_task

task = load_selection(root, selection)
options = dict(transport="claude_cli", model="claude-sonnet-5-5", effort="low",
               timeout=600, cli_path=claude_exe,
               agent_environment={"RESEARCH_REGION": "APAC"})
report = check_task(root, task, complete_input, **options)
if report["valid"] is not True:
    raise ValueError(report["errors"])
record = run_task(root, task, complete_input, **options)
```

返回 `schema_version="runtime_call_check_v1"`、`valid`、`errors`（`field/code/message`）、`environment_selection`。有效结果 errors=[]；无效结果至少一个字段错误且 environment_selection=[]。CLI valid/invalid 分别 exit 0/1，语法错误 2，中断 130，内部异常沿现有 stderr JSON 返回 1。消费方不能把缺字段、未知结果或错误码当作成功。

检查不启动任何 Provider/MCP 进程，不初始化/更新 Skills，不创建 run/Attempt/请求索引/回执，不执行 record-out/archive/cleanup/progress。PG selection 可能只读访问数据库。它检查新启动的当前输入条件，不预占请求锁，也不承诺后续重放或资源仍然可用。run 继续保留原有幂等与最终启动核对；真正启动时复用同一组校验。

`codex_execution_mode` 缺省为 None：Codex 解析为 host，其他 Provider 不能显式接收该选项。`--material` 与 `--all-materials` 互斥；全选必须有材料根；显式材料项必须是文件；空依赖路径拒绝。选择文件已经固定版本时，不再接受无效的 --version 覆盖或无目标的 release-reference 参数。

输入文件无法读取或解析时错误定位 `/input`；已读取 JSON 的对象类型/Schema 错误定位 `/input_payload` 及其子路径。交付物最多 64 个，context_refs 最多 32 项、单字符串最多 1024 UTF-8 字节、整份规范 JSON 最多 16 KiB；context 的保留凭据键拒绝。单文件和总量字节限额分别为正整数（拒绝 bool），是独立预算，允许总量小于单文件上限；采集时两者都生效。消费方可以要求更严格的预算关系，但那不是 Runtime 的通用约束。

## 注册与启动证据修复

register --bundle 验证原生封套 schema_version、definition、已声明的 definition_sha256 及源 registration_order 类型。错误声明在写入前失败；无旧摘要声明时生成新摘要。task_from_source 在合法版本变更前先验证源摘要，对原生文件显式 preset/task_id/MCP 参数的冲突报错；省略与空序列分开。目录来源仍按原有 CLI/API 缺省注册。

launch 不再接收或扫描转发环境值；模型、摘要及变量引用名保持原样。只有原生 MCP 的明确秘密字段、凭据 URL/参数等位置被遮盖；环境引用字段按其语义保留。合法 `${VAR}`、`Bearer ${VAR}`、`Basic ${VAR}` 模板保留，未知混写字面量在这些敏感位置保留摘要。解析失败不留下半份快照；嵌套秘密差异保持 mismatch。记录与 CLI 内容的逐项核对仍由 `--view launch` 提供。
