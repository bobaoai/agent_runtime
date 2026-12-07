# 启动调用接口维护计划：R1 / R2

状态：**dev8 本地候选已实现并完成本轮定向验收，未发布或升级共享安装**。R1/R2 初始实现为 dev5 `cc572fb`，此前各候选实测证据保留；dev8 完整回归 464 项，安装态实际登录正反例及 Claude/Codex 两次真实调用通过，见 [验证记录](../tests/real/RESULTS.md)。本稿保留已审字段合同；使用说明见 [调用输入与静态检查](reference/call-inputs.md)。核对日期：2026-12-07；设计基线 `06920f6`。需求对应 Eval Kit `doc/parameter-handoff/03-runtime-inputs.md` 当前第 4–5 节（注册来源另见第 2 节），字段实例由其 `parameters.yaml` 维护。本文只维护 Runtime 的改动范围，不变更 Eval Kit、共享安装或发布状态。

同日补充核对形成 **dev6 本地修订**：仅修 setup 在 Claude 登录状态命令非零退出却返回 true 时的误报，保持 R1/R2 接口与 dev5 包原样。完整回归 444 项（含 15 项隔离 PG）及安装态实际 Claude/Codex setup、规范化 MCP 环境名回读通过。单文件与总量限额保持独立正整数预算，不新增消费方专属的大小关系限制。详见同一验证记录的 dev6 节；仍不发布或升级共享环境。

**dev7 宿主绑定修订**：保留 Claude 的 `CLAUDE_CONFIG_DIR`，与 Git Bash 路径同属部署方选择的系统绑定；拒绝空/相对账号目录和业务/MCP 覆盖。变量透传、登录状态、启动工具列表与实际工具调用分开留证，不把 launch matched 当作工具可用保证，也不新增运行后检查服务。

**dev8 探针环境修订**：后续 review 确认 dev7 仍有 setup 继承完整父环境、CODEX_HOME 校验不对称及 PG 防转发遗漏。现由 setup 与执行准备共用 Provider 基础环境，统一显式账号目录校验，PG 防转发复用同一环境名表。实际空目录加合成 API Key 的原生探针验证了 dev7 假阳性与 dev8 拒绝；先前“只补文档即可”的判断已由这次代码修订纠正。

## 本条 Eval Kit → Runtime 交接的前置约束

本节按 2026-12-07 Worker 配置收口方案同步：账号目录为调用方机器配置，CLI 路径/版本锁可选，固定保护默认值可由 Worker 解析；业务声明的完整性门禁继续由 Worker 保持。对外的通用接入合同见 [参考手册](reference/call-inputs.md)，不把此项目的必填策略加入 Runtime 通用 API。

- check 与 run 两条路径均由调用方先对**本次实际 CLI、账号及所选 CODEX_HOME/宿主绑定**确认登录。未登录、无法确认或条件不满足即报错停止；不改写为 not_verified 后继续，不换程序、账号、home 或模型，也不新增 auth-only 宽松 setup 模式或豁免入口。
- R2 通用 --check 仍是静态校验，不负责登录，不以 valid=true 代替上述登录门禁。后续实际调用若认证失效，仍按真实失败报告，不降级或切换绑定。
- Eval Kit 先按自己的配置合同解析可选系统值、固定默认值与 setup 实测程序，再编码 argv；无需用户手填所有系统字段。业务必填字段与已声明必需的宿主引用仍须满足，不能用 Runtime 通用缺省掩盖缺项。空集合、false、null 只在该字段允许时表示明确选择。
- 已解析 native_project=false 后省略该布尔 flag，或已明确某选项不适用后不编码它，是既有 CLI 表达。transport/model/effort/timeout 继续来自业务要求；实际程序可由 setup 发现后固定传入，不要求它原本就是用户手填项。
- Runtime 必须拒绝显式非法值、未支持组合与缺失的必需资源/变量，不删参数后返回成功。调用方只在返回结构完整合法、exit=0、schema_version 匹配、valid=true 且 errors=[] 同时成立时接受 R2；未命中检查、缺字段、未知结果或错误码不产生默认 accepted/pass。
- Runtime 无法从已经编码的 CLI 还原上游字段是否曾缺失，因此上游完整性门禁由 Eval Kit 保持；Runtime 的成功返回不反证它已执行。保留此分工，不增加调用方识别或另一套协议模式。

## 1. 已有能力：继续使用公开入口

| 需求 | 现有 CLI | 现有 Python API / 语义 |
| --- | --- | --- |
| 安装、运行根与原生程序 | `agent-runtime-setup --root --provider --claude-path/--codex-path/--antigravity-path`；运行用 `--root --cli-path` | `setup_runtime` 安装操作 Skills；`load_runtime_config` 读取配置；`run_task(..., cli_path=...)` 选择本次程序。`setup_runtime` 本身不替代 CLI 的程序/登录探测。 |
| 任务定义、版本和 selection | `registry register/register-module/register-reviewer/load/select`；`--selection` 或 `--task --version`；已有 PG `--store` / `--definition-store` | `TaskDefinition`、`task_from_source`、`register_task`、`load_selection`、`load_task` 及现有 PG task-store 接口。 |
| 完整 JSON 输入 | `test-run --input FILE` | `run_task(..., input_payload=...)` 按任务 input_schema 校验，不解释题库字段。 |
| 模型、强度、超时 | `--transport --model --effort --run-timeout-seconds` | `run_task(..., transport=..., model=..., effort=..., timeout=...)`；现有四层来源解析。 |
| 项目上下文 | `--project-directory --native-project --codex-execution-mode` | 同名 Python 参数，后者为 `codex_execution_mode`。项目类 preset 必须有项目目录，是否原生加载是另一项设置。 |
| 资料与额外依赖 | `--material-root --material/--all-materials --read-only-dependency` | `material_root`、`materials`、`read_only_dependencies`；原生模式的互斥限制保留。配置文件中的依赖不自动继承。 |
| MCP | setup 的 `--mcp/--mcp-config`；定义的 `mcp_connections`；配置的 `environment_keys` | 现有选择、原生配置、变量引用及缺值/冲突校验；AGY MCP 仍不支持。 |
| 原生能力与命令许可 | 定义 preset；`--command-permit`；Codex 执行模式 | `provider_capabilities()`、`command_permits` 与现有 Provider 组合校验。Eval Kit 不复制原生开关表。 |
| 输出与文件声明 | 定义 output_schema/output_mode；`--deliverable` 及两个字节限额 | `deliverables`、`max_deliverable_bytes`、`max_deliverable_total_bytes`。 |
| 关联与记录 | `--request-id --context-tag --record-out` | `request_id`、`context_refs`；返回 record 含规范 `record_path`，额外 record-out 是 CLI 文件输出。 |
| 能力查询、事后证据 | `inspect --providers`、`inspect/archive read --view launch` | 能力摘要与实际启动快照已存在；它们不是完整调用的启动前检查。 |

dev4 没有独立的 per-call 业务环境参数或完整调用的公开无模型检查模式；dev5 候选补齐下述入口。默认 setup 会探测原生程序/登录并可能写配置；它不是 R2。`launch.check` 在运行现场创建、原生探测与组装后执行，也不能代替 R2。

### 既有注册入口的参数消费修正（候选实现）

已确认 dev4 的 `task_from_source` 读取 `runtime_task_definition_v1` 时只应用 `version`，直接忽略 `preset`、`mcp_connections`、`task_id`；CLI `register-module/register-reviewer` 因而也会忽略相应的显式实参。

原生定义文件继续使用现成的 `registry register --bundle FILE`，按文件声明注册；不新增同义入口。目录源或 `runtime_module_registration_v2/v3/v4` 文件继续使用 register-module/register-reviewer。来源按格式区分，不仅按路径是文件还是目录判断。

对仍经 `task_from_source` / register-module/register-reviewer 传入的原生定义文件，采用以下一致性规则，在写注册表或 selection 前完成：

| CLI / Python 字段 | 省略 | 显式提供 |
| --- | --- | --- |
| `--version` / `version` | 仍必填 | 沿既有行为指定新版本，重新验证定义；不在本项改变这个已支持的语义。 |
| `--preset` / `preset` | 保留文件 preset | 与文件相同则接受为一致性约束；不同则报冲突，不改写或忽略。 |
| `--mcp-connection` / `mcp_connections` | 保留文件连接序列 | 与文件序列一致才接受；不同则报冲突。API 显式空序列也参与比较，不等于省略。 |
| `--workflow-id` / `task_id` | 保留文件 task_id | 与文件相同才接受；不同或空字符串均拒绝。 |

实现使用明确的省略标记（API `preset` / `mcp_connections` 缺省为 `None`），不把 argparse 默认 preset 当作调用方显式要求。对目录/registration 来源，register-module 的 structured_output、register-reviewer 的 file_review、Python task_from_source 的 file_review 缺省行为保持。显式冲突仍走已有校验错误路径，不产生注册或 selection 文件。

定向验证包含：文件源三项显式冲突修复前可复现；省略参数与显式同值正确；显式空连接与省略分开；版本仍被应用；目录/registration 默认行为保持；register --bundle 保留文件声明。此项只修参数消费，不扩展注册体系。

### 定义封套与声明摘要验证（候选实现）

Runtime 负责 `register --bundle` 接收格式和规范化定义摘要，Eval Kit 只核对源文件字节摘要、文件/目录及声明选择一致性，不复制 Runtime 的哈希算法。当前 dev4 直接取 `document.get("definition", document)`，不会核验原生封套的外层版本和声明摘要；接受注册不能证明原摘要已验证。

现有入口执行以下规则：

| 输入项 | Runtime 的接收/验证语义 |
| --- | --- |
| 新定义的裸 TaskDefinition JSON | 沿现有定义校验生成规范化定义和新摘要。没有旧摘要声明，就不报告核验了旧摘要。 |
| 原生封套 `schema_version` | 包含 `definition` 的原生封套须明确提供 `runtime_task_definition_v1`。未知版本、显式 null 或缺版本不通过取内部 definition 来绕过检查。既有 dev24 编译包沿已有专用解析路径，不混同原生封套。 |
| 原生封套 `definition` | 必须为合法 TaskDefinition 对象，按 Runtime 现有定义验证和规范化规则处理。 |
| `definition_sha256` 已出现 | 必须为 64 位小写十六进制字符串，并等于 Runtime 对该源 definition 计算的规范化摘要。不匹配、空串或 null 均失败，不以新算摘要替换旧声明后继续。 |
| `definition_sha256` 未出现 | 作为未声明旧摘要的新定义输入，生成新摘要；不将缺失解释为“旧摘要验证通过”。 |
| 原生封套其他外层字段 | 仅兼容已存定义的 `registration_order`（若出现必须为正整数且非 bool）；它不属于定义摘要，也不控制目标库的新注册顺序。未知外层字段明确拒绝。 |

验证必须发生在目标注册表写入及 selection 生成之前；同一套原生封套校验供 register --bundle 和 task_from_source 使用。若旧注册入口按已支持的显式 version 生成新版本，先验证源定义的声明摘要，再执行合法版本变更并生成新摘要，不能反过来比较或跳过源验证。

定向验收：正确封套与声明摘要通过；错误摘要、未知/缺失封套版本、显式空/null 摘要拒绝且不落注册结果；无摘要的新定义能由 Runtime 生成摘要；导入不沿用源 registration_order；Eval Kit 不需要重新实现规范化或哈希。

## 2. R1：显式业务环境

候选 CLI：重复的 `agent-runtime-test-run --agent-env NAME`，只传名字。值从调用方为本次 Runtime 子进程准备的环境中读取，不写入 argv、Prompt 或配置文件。

候选 Python：`run_task(..., agent_environment={"NAME": "value"})`。字典的键就是显式选择；值仅在内存中传递。库调用方不必为不同并发任务修改全局 `os.environ`。CLI 只负责把已选名字解析为这个字典，两条路径复用同一校验与环境组装。

### R1 字段合同（候选实现）

| 位置 / 准确名称 | 类型 | 缺省 / 空值 | 处理 |
| --- | --- | --- | --- |
| CLI `--agent-env NAME` | 可重复的单个名字字符串，不接受 `NAME=value` | 不传为空选择；`""` 名字无效；不提供值参数 | 从 Runtime 调用进程环境取值；名字缺失则失败。同名或大小写碰撞的重复选择失败。 |
| API `agent_environment` | `Mapping[str, str] \| None` | 缺省 `None`；`None` 与 `{}` 都表示不额外选择 | 复制调用方映射，不修改调用方对象或 `os.environ`。不接受列表、非字符串键或非字符串值。 |
| 映射的键 | `[A-Za-z_][A-Za-z0-9_]{0,127}` | 空键无效 | Windows 以大写名作为比较/记录身份；大小写碰撞的键失败。 |
| 映射的值 | 不含 NUL 的字符串 | `""` 是合法显式值；缺失和 `None` 无效 | Unicode、空格、换行、`=`、`${...}` 都按原字符串传递，不展开或转换。 |

### 保留集合与合并规则（候选实现）

Windows 保留集合当前为 21 个名字（dev7 增加 CLAUDE_CONFIG_DIR），公开清单移至 [环境变量参考](reference/configuration.md#3-宿主机环境变量参考)。比较不区分大小写；业务入口及 MCP 的父环境选择均不得占用，即使值碰巧等于现值也拒绝。

此外，配置中 `release_stores.*.database_url_env` 的名字，以及 CLI `--workflow-ref` 显式使用的 `--release-database-url-env` 名字，动态加入保留集合；旧 selection 通过 `release_store` 选择前述命名绑定。只按已知绑定的名字判断，不扫描变量值猜测它是不是 DSN。上述集合不等于全部宿主继承白名单：例如 `LANG`、`TZ` 不在此保留集合中。

| 同一 Windows 变量身份的来源 | 结果 |
| --- | --- |
| 只有业务显式映射 | 使用显式值，覆盖同名非保留的普通宿主继承值。 |
| 只有所选 MCP 声明 | 从 Runtime 进程环境读取；缺失则失败；空字符串保留。 |
| 业务映射 + 所选 MCP，父环境也有值 | 值完全相等才合并；不同则 `environment_conflict`，不回显两边值。 |
| 业务映射 + 所选 MCP，父环境无该名字 | 显式调用值满足该 MCP 选择；只有一个实际值来源。 |
| 多个所选 MCP 选择同一名字 | 读取同一个本次值并合并选择者，不生成多份变量。 |
| 保留名、大小写重复、任何必需值仍无法解析 | 整个调用校验失败，不删除该键后继续执行。 |

CLI 上游准备顺序由 Eval Kit 负责：host_env 仅用于 setup/register；Claude setup 可能从 `${VAR}` 自动补充 environment_keys。因此 setup 完成后应读取公开 `root/.runtime/config.json`（或 `load_runtime_config`）中最终所选直连 MCP 的变量名字，再与覆盖前保留的原始宿主值检查冲突，最后构造仅供 --check/run 的 run_env。直连选择由 Eval Kit 确定；它不复制 Claude 引用解析器，也不将解析值写入 resolved_env/manifest。Runtime 无法还原已被上游覆盖的父环境历史；其冲突检查只覆盖收到的本次输入与来源。

### 名字与来源的返回字段（候选实现）

新增 `environment_selection`，用于新运行记录与 R2 检查结果。它只描述本次显式选择，不列出全部宿主基础环境，不代表已经创建进程：

```json
[
  {"name": "RESEARCH_REGION", "source": "call", "selected_by": ["agent"]},
  {"name": "RESEARCH_API_TOKEN", "source": "runtime_process_environment", "selected_by": ["mcp:research"]}
]
```

每项 `name` 为 Windows 大写身份；`source` 只能是 `call`（来自 API 映射，CLI 解析的映射也归此类）或 `runtime_process_environment`（只有 MCP 选择时的父环境来源）；`selected_by` 是去重、排序的非空字符串数组，成员为 `agent` 或 `mcp:<连接名>`。数组按 name 排序。无显式选择为 `[]`；旧记录缺此字段保持未知，不补写。Project 的原始普通值/宿主引用等业务来源由 Eval Kit 保留。

规则：

- 省略参数保持已有宿主过滤，不自动转发任意父进程变量。三家 Provider 使用同一显式环境合并路径；接收范围是本次 CLI 进程及按原生规则继承它的子进程，不承诺 MCP 之间隔离。
- 名称沿用现有环境名形式 `[A-Za-z_][A-Za-z0-9_]{0,127}`；Windows 按大小写不敏感检查重复和冲突。值必须是无 NUL 的字符串；空字符串是显式值，缺失与空值分开，不做模板或 shell 展开。
- `--agent-env` 选中的名字在调用环境中缺失时直接失败。所选 MCP 所声明的变量也必须能从本次显式业务值或 Runtime 进程环境解析；不能继续用当前 `if key in os.environ` 静默跳过。
- 业务值与 MCP 对同名变量有不同来源值时报告冲突；一致则合并并保留选择来源。只有业务显式值、父环境没有该名字时，该值可以满足同名 MCP 选择。未选中 MCP 的变量不因此开放。
- 已有普通宿主继承值可由非保留的显式业务值覆盖；覆盖是明确的本次调用选择。MCP 的显式选择有上述一致性要求。
- 保留名严格按上述集合及动态定义库绑定判断；不先接受再被 Runtime 覆盖。集合由 Runtime 实现与文档共同维护，Eval Kit 只消费错误，不复制此表。
- Runtime 任务定义库的 DSN 环境变量也不得通过业务入口转发。需同时覆盖配置中的 release_stores 和 CLI/旧 selection 指定的数据库变量，复用现有防转发约束。
- 运行证据记录已接受的名字、来源类别及关联 MCP 选择，不转储值或完整环境。不把环境值送入全局子串扫描。CLI 与 Python 的来源均归为显式调用，Project 自身的值解析来源由 Eval Kit 保留。
- 显式业务环境属于调用参数：同一 request_id 改变业务值不能复用旧结果。沿用现有请求指纹保存其内容摘要，原值不写入请求索引；未使用新参数时保留旧指纹及重放兼容。

这里没有新增业务 YAML 解释器、Provider 权限翻译或 Python 安装职责。CODEX_HOME 等已有宿主绑定仍由调用方的系统准备负责，不通过业务变量入口修改。

## 3. R2：完整调用的无模型校验

候选 CLI：在现有 `agent-runtime-test-run` 上增加 `--check`，其余任务选择、输入、资源、运行选项与正式调用共用。新增模式的有效结果 exit 0，无效结果 exit 1；CLI 语法错误仍为 exit 2。

候选 Python 公共符号：`agent_runtime.check_task`。必填位置参数是 `root`、`task`、`input_payload`，关键字参数逐项定义于下表。`task` 同 run_task，使用现有 `load_selection` / `load_task` 加载。CLI 的 selection/store/ref 读取、输入文件解析与错误归因共用；无需为检查另注册任务。回调、进程执行器不在检查时调用。

### R2 字段合同（候选实现）

CLI 只增加 `--check`，类型为布尔开关、缺省 `False`，不接受值。`--root`、任务目标三选一与 `--input` 仍按现有语法必填，其余参数沿现有名称，不增加同义别名。

Python 的检查输入与 run_task 的执行输入对应如下；不接收 `process_runner`、`progress_observer`、`cancel_requested` 这些执行期对象：

| API 字段 | 类型 | 缺省 / 空值与语义 |
| --- | --- | --- |
| `root` | `str \| Path` | 必填，非空，沿用现有根目录解析。 |
| `task` | `TaskDefinition` | 必填，不接受 `None`；用现有定义校验及原生 Schema 投影。 |
| `input_payload` | `dict` | 必填，不把 `None`/假值改成 `{}`；`{}` 是否有效由 input_schema 决定。 |
| `transport` | `str \| None` | `None` 按现有优先级解析；显式值限三家 CLI，空串无效。 |
| `model` | `str \| None` | `None` 按现有优先级解析；显式空串/全空白无效，不改模型标识。 |
| `effort` | `str \| None` | 同现有解析规则，显式空串/全空白无效。 |
| `timeout` | `int \| None` | `None` 沿现有优先级，最终默认 1200；范围 1..86400，bool 无效。 |
| `cli_path` | `str \| Path \| None` | `None` 使用配置及原生程序发现；显式空路径无效；沿现有 `.exe` 解析规则。 |
| `project_directory` | `str \| Path \| None` | `None` 表示未提供；项目类 preset 必填，非项目类拒绝；空串无效。 |
| `native_project` | `bool` | 缺省 `False`，不接受字符串/bool 以外类型；模式限制沿现有 Provider 规则。 |
| `codex_execution_mode` | `Literal['host', 'configured'] \| None` | run/check 的缺省统一为 `None` 以识别省略；Codex 省略仍解析为 host，其他 Provider 仅接受省略。显式给其他 Provider 此选项时拒绝，避免吞掉参数。旧请求指纹仍使用解析后的 host，保持缺省重放。 |
| `command_permits` | `Sequence[str]` | 缺省 `()`；空序列无许可；None/裸字符串无效；规则文本与组合沿原生 Provider 约束。 |
| `material_root` | `str \| Path \| None` | 缺省 `None`；若选择文件/全部文件必须有根目录；原生模式和无工具模式拒绝材料根。 |
| `materials` | `Sequence[str] \| None` | 缺省 `()` 不选择文件；`None` 选择全部；空列表等价空元组；非空选择须有 material_root。 |
| `read_only_dependencies` | `Sequence[str \| Path]` | 缺省 `()`，空序列无依赖；None/裸字符串无效；不从 config 自动继承。 |
| `request_id` | `str \| None` | 缺省 `None`；非空值沿 safe_name 校验。检查不生成索引、不取得请求锁，不承诺将来是否重放；执行保留原有幂等与锁行为。 |
| `deliverables` | `Sequence[str]` | 缺省 `()`；空序列无声明；原有相对路径、数量与冲突校验保留。 |
| `context_refs` | `dict[str, JSONScalar] \| None` | 缺省 `None`，空字典无标签；沿原有 normalize_context 约束，不进入 Prompt。 |
| `max_deliverable_bytes` | `int` | 缺省 67108864；必须正整数且非 bool；CLI 显式限额仍要求 --deliverable。 |
| `max_deliverable_total_bytes` | `int` | 缺省 268435456；同上。 |
| `agent_environment` | `Mapping[str, str] \| None` | 缺省 `None`，完全沿 R1 字段合同。 |

这里的 `Sequence` 只接受可遍历的字符串/路径列表或元组，不把裸字符串逐字符解释。路径相对基准沿现有调用入口，已存入 config 的相对路径仍相对 root，本次不重定义全部路径语义。

Python 的 selection 读取仍是 `load_selection(root, selection)`，其失败保持现有异常；`check_task` 接收的是加载后的 TaskDefinition，不假装它直接接收 selection 文件。CLI 的 --check 将这一步的失败归到 `/selection` 或相应定义来源字段，统一返回下述结构。CLI 专有的 record-out/archive/receipt/cleanup/progress 选项由同一 CLI 前置检查处理，不另加到 run_task/check_task 的 Python 参数中。

最小结果：

```json
{
  "schema_version": "runtime_call_check_v1",
  "valid": false,
  "errors": [
    {"field": "/agent_environment/RESEARCH_REGION", "code": "missing_environment", "message": "Selected environment variable is missing"}
  ],
  "environment_selection": []
}
```

| 返回字段 | 类型 / 约束 |
| --- | --- |
| `schema_version` | 固定字符串 `runtime_call_check_v1`。 |
| `valid` | bool；仅在全部本次检查通过时为 true。 |
| `errors` | 数组；valid=true 时为 `[]`，valid=false 时至少一项。 |
| `errors[].field` | 指向调用输入的 JSON Pointer，如 `/input_payload/question`、`/selection`、`/agent_environment/NAME`；不在路径中夹带值。 |
| `errors[].code` | 非空机器可读字符串。首批使用 `invalid_type`、`invalid_value`、`invalid_selection`、`invalid_schema`、`missing_resource`、`unsupported_combination`、`missing_environment`、`duplicate_environment`、`reserved_environment`、`environment_conflict`。消费者对未知错误码仍按失败处理。 |
| `errors[].message` | 非空可读说明；不包含环境值、DSN 或整份输入转储。 |
| `environment_selection` | R1 所定义的数组。valid=false 时为 `[]`，避免把部分校验当作整体接受；valid=true 时列出已解析选择，仍不表示已送达子进程。 |

`field` 的根使用实际调用参数名；CLI 专有参数把连字符转成下划线，例如 `/selection`、`/input`（文件读取）、`/record_out`。输入内容的 Schema 错误使用 `/input_payload/...`；引用配置错误使用 `/config/...`，例如 `/config/mcp_servers/codex_cli/research/environment_keys/0`。无效环境名字尚未能形成合法键时使用 `/agent_environment`；合法名字的缺值/冲突再定位到 `/agent_environment/NAME`。JSON Pointer 中的 `~`、`/` 按 RFC 6901 转义，不把错误原值拼入路径。

`check_task` 的正常校验失败返回这个对象；未预料的内部错误不伪装成 valid。CLI 对正常 valid/invalid 分别返回 0/1，原有 argparse 语法/前置错误返回 2，内部故障按现有 stderr 错误 JSON 返回 1，中断返回 130。--check 不执行 record-out、archive、cleanup 或进度回调，但会检查这些选项的合法组合与可静态检查条件。

首先返回可定位的错误即可，不要求一次遍历所有相互依赖的失败。错误文本不回显环境值或 DSN。

实现方式：提取现有解析/校验为少量私有函数，由 check 和 run 共用，不再复制一套规则。当前早期检查散落在 run_task 前半段，而 MCP 选择、环境和程序解析仍位于 Attempt 租约内，必须把可提前完成的部分移到共享校验阶段。

检查范围：

1. selection 身份/摘要与任务定义、input schema、输出 schema 的原生投影支持、运行参数类型及优先级。
2. 项目/材料/依赖的模式约束、路径与重叠、输出声明及限额。
3. Provider/preset/output_mode/native_project/许可组合，所选 MCP 配置和变量引用，R1 的值与冲突。
4. 程序路径的本地解析、Runtime root/config 的可检查条件；若带 CLI 输出/归档选项，检查其组合、路径和已有绑定，不执行保存或清理。
5. 检查与正式调用都拒绝会被忽略的显式参数，例如 `--material` 与 `--all-materials` 同传、给 selection 再传无效版本覆盖、把 Codex 专属选项显式交给其他 Provider。实现须区分“省略后的默认值”与“调用方显式传入”。

检查不安装/更新 Skills，不创建 run、Attempt、请求索引或回执，不启动 Provider/MCP 进程。setup 中可复用的写前校验与写入分开；已有初始化入口不被偷偷调用。PG selection 需要只读数据库读取，因此“无模型”不承诺“零网络”。

`valid` 证明当前可检查的输入/资源条件通过，不证明登录、模型可用性、MCP 服务授权、未来写盘或最终启动配置已验证。Eval Kit 本链必须先通过本文开头的登录及完整显式参数门禁，不能以通用检查的这一边界继续未登录调用。运行时仍执行同一校验，并保留原有锁、重放和最终 launch 核对；检查结果不授权跳过后续检查。资源在检查后变化时，执行仍应明确失败。

## 4. 原生项目发现范围

`native_project=True` 沿用 CLI 的原生项目与宿主发现规则，不是“只加载指定业务 Skills”的接口：

- Claude 保留原生 CLAUDE.md / Skills 发现；原生模式不再设置普通模式的 claudeMdExcludes/enabledPlugins 限制，也不加 safe-mode/disable-slash-commands。
- Codex 保留所选 CODEX_HOME，原生模式不设置 project_doc_max_bytes=0、skills.include_instructions=false 或 skip_host_skill_discovery；不能据此排除宿主指令/Skills。
- AGY 原生模式不生成专用 Agent、不传 --agent，也不禁用 slash commands；实际 Agent 由原生发现确定。

可发现/实际加载的完整集合由 CLI 版本、项目与宿主配置决定。Runtime 不新增 Skills 排他 allowlist、空宿主目录或上下文管理平台；业务 Skills 安装和独立检查仍由 Project/Eval Kit 负责。

## 5. 最小推进与验证安排

| 顺序 | Runtime 工作 | 验证重点 |
| --- | --- | --- |
| 0 | 先收敛已确认的 dev4 启动证据脱敏缺陷 | 短普通变量不损毁模型/摘要，环境引用名保留，明确秘密位置与失败差异正确处理。已有 dev4 包不覆盖，不把 R1 新值接入全局扫描。 |
| 0a | 既有注册入口的参数消费与封套/声明摘要验证 | 显式 preset/MCP/task_id 冲突时拒绝；省略与默认值分开；封套版本和声明摘要由 Runtime 验证，新定义由 Runtime 生成摘要；不新增入口或让消费方复制哈希算法。 |
| 1 | R1 环境输入、共用解析/冲突检查、证据名字/来源、幂等比较 | 无 MCP 的业务变量也能送达；只选中的名字到达；空值、大小写重复、缺值、保留键、MCP 来源冲突、DSN 拒绝；并发 Python 调用不串值；索引/record/错误不包含值。 |
| 2 | R2 公开检查模式与共享校验整理 | 正常/失败场景与正式调用使用同一判断；selection/schema/resource/MCP/env 错误可定位；显式非法/不支持要求不以默认替换；无默认 accepted；零 Provider 调用、工作目录无写入；检查后资源变化仍被 run 拦截；旧请求重放保持。 |
| 3 | 安装态与定向真实验收、接口交接 | 安装后的 CLI/API 一致；用可控进程和三家受支持 CLI 场景证明变量确实送达，不以函数参数观察冒充进程接收；变量只回报合成值的摘要/比较结果。PG 任务选择只读，失败记录/旧记录兼容。无需跑业务 240 题。 |

当前缺口已通过公共 run_task + 明确标注的执行器替身复核：普通父环境业务键未转发；声明但缺失的 MCP 变量没有被 Runtime 拒绝。证据在本机 `.scratch/r1-r2-audit/facts.json`，不是模型验收结果。

当前只提供本地候选供隔离联调，验证状态与包 SHA 随交接记录提供；发布和共享升级仍需另行授权。
