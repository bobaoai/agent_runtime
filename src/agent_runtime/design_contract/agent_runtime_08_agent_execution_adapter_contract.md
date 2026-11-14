---
title: Agent Runtime Environment, Execution Profile and Provider Adaptation
layer: T2
canonical_owner: designDoc/agent_runtime_08_agent_execution_adapter_contract.md
parent: designDoc/agent_runtime_00_execution_charter.md
owned_system_object: provider-neutral Attempt invocation
language: zh-CN
reader_persona:
  - Runtime Maintainer
  - Provider Adapter Maintainer
  - Runtime Module Owner
  - Host Integrator
---

# Agent Runtime Environment, Execution Profile and Provider Adaptation

本文是 Runtime 运行环境、Execution Profile 和 Provider 适配的统一设计入口。它说明一次调用的
参数从哪里来、怎样成为 Claude 或 Codex 的实际配置，以及执行结果和日志怎样返回 Runtime。
实际接口、默认值、支持组合和验证结果由发布代码及其随包文档提供；设计中描述一种能力不表示所有
Adapter 都已经实现它。

## 0. Intent Capsule

Invocation 消费已解析的 Module、Execution Profile、本次输入和宿主资源，准备环境并执行一次
Provider invocation，处理基本运行信息与最终结果，并归档原始公开日志和实际资源执行记录。
Execution 拥有 Attempt 生命周期与最终提交，Registry 拥有不可变定义，宿主提供程序、认证来源和
资源，Provider 执行所配置的工具限制。详细工具日志由 Inspection 按需解析；行为评价由明确的
Evaluation 承担，不是普通模型运行的隐含步骤。

本合同同时适用于普通 Module 和 ModuleReviewer。后者只在定义端提供默认运行要求。本文不决定
业务审核结论、Workflow 路由、生产授权政策、数据库内容或软件发布，也不建立 Profile 选择服务、
第二套日志服务或底层系统调用监控。

## 1. Primary System Flow

```mermaid
flowchart TD
    M["已注册 Module<br/>任务定义与通用运行要求"] --> E["Execution 准备本次调用"]
    C["模型与同步运行时间预算<br/>按 §5.1 四层来源取值"] --> E
    H["宿主 root 与安装配置<br/>程序、认证来源、材料、存储<br/>workspace 与 Workflow 执行参数文件"] --> E
    H -->|执行参数文件| C
    I["本次输入及适用外部决定"] --> E
    E --> P["固定本次 Execution Profile<br/>输入、资源和 Attempt 身份"]
    E --> B["Execution 持有本次总预算<br/>受管理子调用受父级剩余时间约束"]
    B --> A
    P --> A["Invocation 解析 Adapter<br/>核对要求能否实际表达"]
    A -->|可表达| S["Adapter 准备工作区和实际参数"]
    A -->|缺少支持或资源| F["调用前返回具体错误"]
    S --> CLI["Claude / Codex CLI<br/>或显式选择的 SDK / API"]
    CLI --> T["Provider 执行或拒绝工具<br/>Agent 可在原边界内继续"]
    T --> CLI
    CLI --> R["Adapter 解析基本 metadata 与最终结果<br/>归档原始日志和实际资源记录"]
    R --> L["Execution 校验并提交<br/>Ledger 保存事实"]
    L -->|明确查询| Q["Inspection 按需解析详细日志"]
    Q -->|明确评价| V["Evaluation 判断所测行为"]
```

工具执行期间的循环属于同一次 Provider invocation。它不自动创建 Runtime Attempt，也不改变已经
确定的权限。Runtime 在启动前准备边界；运行中的工具拒绝由 Provider 或实际资源执行方处理。

## 2. User Intent

调用者通过 Runtime 的同一公共入口运行已注册 Module，无需为 Claude、Codex 或不同 Reviewer
分别拼装启动脚本。调用者可以为一次同步运行选择时间预算，无需为每次延长运行重新定义 Reviewer。
模型选择、时间预算、工具能力和宿主资源分别说明，并在调用前成为可追溯的实际配置。
配置要反映 Provider 与宿主真实能够执行的限制；一次被正确阻止的工具操作可以由 Agent 处理，
不因这个正常拒绝就让整个 Attempt 失去输出资格。

## 3. Reader Gain

- Module Owner 能区分任务定义、默认运行要求、模型选择和一次任务的资源。
- Host Integrator 能知道 root 与 `.runtime` 提供什么，以及什么时候需要认证或持久存储。
- Adapter Maintainer 能沿同一条配置转换路径实现不同参数组合，并准确表达两种 CLI 的差异。
- Runtime Maintainer 能区分工具结果、Provider 终态、有效输出与业务结论，并从同一入口取回真实日志。

## 4. Capability and Operation

| 处理对象 | 负责人 | 交接结果 |
| --- | --- | --- |
| 任务 instruction、完整输入输出 schema、语义完成条件 | Module / domain owner | 已注册定义；不携带 Provider 启动参数 |
| 通用 Module 运行要求与 Reviewer 默认环境 | Runtime 定义端 | 固定能力与 Policy 依赖；下游消费同一通用合同 |
| 本次模型、时间预算、Profile、Variant 与 Attempt | Execution，Registry 保存已确定的 release | 完整执行配置、身份与活跃预算；Invocation 执行其剩余期限，不再次选择 |
| 程序、依赖、认证来源、材料和可用存储 | 宿主与对应资源 owner | 明确安装配置及本次可用资源 |
| 配置转换、进程调用、基本运行信息与最终结果解析 | Invocation / Provider Adapter | 实际请求、最终结果、原始日志和实际资源记录 |
| 详细日志解析、请求与结果关联、完整性说明 | Inspection | 按需返回只读统一视图，不改变执行结果 |
| 所测行为是否符合明确要求 | Evaluation / 任务 owner | 消费所需日志或探针事实，给出评价结果 |
| 工具权限与资源限制的执行 | 所选 Provider、沙箱或资源 Gateway | 操作结果或拒绝；不把拒绝改成许可 |
| 最终提交、恢复、事实保存与读取 | Execution、Durability、Ledger、Inspection | 按原职责提交和展示结果 |

Provider Adapter 是技术绑定，不是新的 Agent 角色。Runtime core 不 import 宿主业务、Reviewer
实现或领域数据库；领域操作通过已经提供的公开资源接口执行。真实外部许可、grant 和执行 fence
仍由授权集成合同及其所属 owner 决定。

## 5. Configuration Sources and Execution Profile

### 5.1 输入与参数归属

| 参数类别 | 来源与默认规则 | 进入哪里 |
| --- | --- | --- |
| instruction、输入输出 schema、任务完成条件 | Module 的固定定义 | Prompt 和结果校验；Profile 不改写其含义 |
| execution mode、工具、输入交付、workspace、工具网络、上下文 | 通用 Module 固定能力要求；ModuleReviewer 构造时提供 Runtime 默认 | Profile 能力校验和实际资源准备 |
| max_attempts | Module 与其准确 Retry Policy | 限制已有重试调度的次数，不因值大于一自动启动重试 |
| transport、model、effort 与同步调用的 run_timeout_seconds | 按四层逐项取第一个写了值的来源：本次显式参数；该 Workflow 的参数文件；workspace 参数文件；Runtime 公开默认 | 模型选择和名义 Attempt 上限进入本次 Profile；总预算交给 Execution 的活跃运行上下文；记录每项来源及参数文件哈希 |
| root、CLI executable、认证来源、依赖、运行目录、可用 stores | 宿主安装配置；明确的本次资源参数按公共接口覆盖对应宿主项 | 宿主资源解析与实际调用记录 |
| 本次任务正文、材料和已提供的逻辑请求身份 | 本次请求 | 固定输入与执行记录；任务正文不能作为配置覆盖 |

Runtime 公开参数必须说明省略值、显式空值、允许覆盖的范围和失败行为。这里不规定一个“所有字段
后写覆盖前写”的通用合并器：模型覆盖不能修改工具，材料路径不能变成授权，存储配置不能进入模型。
同一语义参数在准备阶段解析一次，后续阶段消费同一结果。

### 5.2 Profile 的含义

Execution Profile 是已经解析的执行配置快照，保存模型、Adapter、工具、网络、工作区、上下文、
名义 Attempt 时间上限和输出方式。Module 运行要求回答需要什么能力；Profile 回答这一次选择了什么
执行组合；宿主资源回答这个组合使用哪些程序、文件和连接。Execution 的活跃总预算另外约束实际
剩余时间。Profile 是不可变选择，不随时间流逝反复改变 hash。

普通 Module 显式声明自己的运行要求。ModuleReviewer 继承相同构造与执行合同，只提供一套
Runtime 发布的默认环境。Portable Reviewer source 提供任务身份、归属、prompt、schema 与相关
任务文件，不声明 transport、模型或工具配置。定义导出不检查本机 CLI，也不选择本次 Profile。

新的调用准备按 §5.1 的四层来源取得模型选择与同步运行时间预算。root 下的 workspace 与 Workflow 执行参数文件是项目明确写下的
选择，属于合法来源；root 的其他内容、环境名称、相邻项目或历史保存的 Profile 不当作模型选择规则。
参数不能扩展 Module 固定能力。文件不可读、格式无效或参数不受支持时，在 Provider 前失败，不将
错误当成该层未写值。低层 exact-Profile 接口继续消费准确 Profile / Variant，不隐式获得高层总预算。
其新 Attempt 仍遵守 Registry 的定义版本准入；历史读取和已提交结果重放保留原内容，不补入当前默认。

执行选择与能力分别变化：更换模型或同步调用的时间预算不修改 Module；更改固定能力形成新定义。Profile 或
其他影响执行行为的配置改变，按 Registry 和 Execution 的既有版本及 Variant 规则记录，不能覆盖
旧记录或在正在运行的 Attempt 内切换。实际 CLI 安装版本和 Adapter revision 分别记录。

### 5.3 同步调用时间预算与受管理子调用

`run_local_workflow_test` 的本地定义与只读 PG 定义路径，以及 `run_agent_example`，共同提供一次
同步调用的总工作时间预算。默认 1200 秒，`run_timeout_seconds` 为 1 至 86400 的整数秒；
`--run-timeout-seconds 3600` 只为本次调用选择一小时。Python 的 None 或省略 CLI 参数向较低层取值；
参数文件中的 null、布尔值、浮点数、越界值和未知键均拒绝。`runtime_execution_parameters_v1`
保留原三字段含义，`runtime_execution_parameters_v2` 在同一解析器增加运行时间字段；旧格式不接受新键。

四层解析决定请求的预算，父子约束决定实际可用预算。Execution 从同步 API 进入时读取本地 monotonic
clock，定义解析、输入检查和资源准备消耗同一预算。Provider 前检查若已过期，就停止新工作。
Provider 预检和进程调用、声明命令、同一次调用中的图节点、实际重试和受管理子调用均受其剩余时间
约束；等待子调用会消耗父调用时间，重试不会重置总期限。资源准备中的不可中断 I/O 和有界清理
可能使 API 返回晚于工作期限，因此该参数不保证函数在精确秒数内返回。

Profile 的 `timeout_seconds` 保留单 Attempt 名义上限的含义。新定义经高层准备时，以解析出的总预算
填充该上限；Invocation 同时遵守 Execution 的活跃 deadline，不得通过重新启动进程、预检或向上
取整剩余秒数延长期限。声明命令还受自己的 timeout 限制。Execution 在提交前拒绝预算已耗尽后的
迟到结果；运行中不修改冻结 Profile，也不另建一套日志或超时状态机。

受管理子调用通过可信 Python 接口取得 Runtime 签发的活跃父上下文。父上下文必须属于当前进程与
准确父 Attempt；关闭、跨进程或不匹配的上下文被拒绝。子调用仍独立解析自己的配置，其实际 deadline
取本地请求期限与父 deadline 中的较早者。父只剩两分钟时，子请求一小时仍受两分钟限制；子先完成
不会终止父。并行子调用共享同一个父期限，不累加墙钟时长。父过期或取消会停止其受管理子工作并
等待必要清理，不把已放弃的子工作报告为完成。

父上下文不来自 prompt、模型工具参数、CLI JSON 或环境变量，不是第五层配置，也不授予额外能力。
普通 Shell 中自行启动的 Runtime、远程 worker 和跨进程调用不自动获得此传递保证。跨同步 API
调用的 durable WAIT、恢复及完整 Workflow 寿命继续由原 Durability 合同决定，不默认变成二十分钟。

### 5.4 独立的能力维度

工具清单、工具网络、文件可读范围、可写范围和输入交付分别表达。允许 Shell 不等于允许联网，
允许读取不等于允许写入，agent mode 不等于启用全部工具。空工具清单表示明确关闭任务工具。
Provider 用于完成结构化响应的技术输出机制与访问文件、网络的任务工具分别识别。

| 维度 | 本合同的含义 |
| --- | --- |
| tool_free | 完整输入内联；不向模型开放文件、Shell、搜索、应用、额外网络或可写工作区 |
| agent | 在明确的工具与资源范围内自主执行；工具集合可以为空 |
| workspace none | 不提供模型可写任务目录；Provider 自身必要运行缓存另行隔离 |
| 私有草稿 | 只写本次允许的草稿与临时结果；材料和依赖保持只读 |
| 显式项目工作区 | 读取或修改本次明确提供的项目范围；不由宿主 root 隐含授予 |
| network denied | 工具不能使用额外网络；Provider 自身完成模型调用的连接另行配置 |
| gateway_only | 网络操作仅经明确的受控接口；原生 Shell 不因此拥有通用网络 |
| direct_sandboxed | 按明确的目标及协议范围配置工具网络；所选实现须能表达这些限制 |

这些是可组合的语义维度，不是要求 Adapter 只实现几个固定套餐。具体类型、枚举和值域由代码
合同定义。组合不受支持时指出不能表达的要求，保留其余合法组合；不自动开放权限、换模型或换 Provider。

## 6. Host Environment and Preparation

### 6.1 root 与 .runtime

宿主 root 是 Runtime 配置与本地注册内容的定位入口。基于 root 的公开操作先复用轻量 setup：
`.runtime` 不存在时创建，存在时读取和使用其中的 Runtime 内容；随包操作 Skill 通过同一 setup
接入宿主发现位置。已准备环境只做必要本地检查，不额外运行模型、扫描整个项目或连接生产数据库。
CLI 帮助和纯定义构造不初始化环境。

`.runtime` 可保存可复用的宿主参数、已注册定义，以及 workspace 与各 Workflow 的执行参数文件；执行参数文件
与已注册定义分开存放，只保存执行参数，不选择定义版本；注册新版本不改写它们。Module 与 Workflow 分开保存；单节点 Workflow
仍属于 Workflow。定义的版本存取与执行目标选择由 Registry 和 Execution 各自的公共合同处理，
不在环境准备或 Adapter 中另定规则。Invocation 消费 Execution 已经按本次用途选定的准确目标；
Profile 准备和实际调用固定同一结果，不重新从 root、latest 或其他指针选择版本。

宿主配置保存程序、依赖、运行资源和可用存储的定位信息；凭据通过对应可信接口或明确的私有位置
提供。Provider 认证只交给 Provider 的认证机制，PG 凭据只交给对应存储接口。秘密不进入 Profile
正文、prompt、argv 或共享日志。root 不自动授权建库、迁移 schema、保存执行数据或读取项目全集。

§5.3 决定本能力的预算含义；其他配置文件名、键、schema / table、默认目录与 CLI 选项由公开代码
和帮助导出。本文不创造
一个新的环境配置服务，也不要求为目录、临时文件和凭据建立跨资源的通用管理框架。

### 6.2 实际资源与上下文来源

调用准备区分宿主配置目录、Provider 私有状态、本次模型可见材料、可写工作区和日志目的地。
它们可以由同一个 Runtime 进程管理，但读写用途不能混用。模型看不到 Provider 登录状态、Runtime
私有 Ledger、其他 Attempt 的材料或未授权凭据；只读材料的全文可能被模型读取，准入时按此处理。

项目指令、Skills、Plugins、hooks、MCP、环境变量和历史会话都可能改变模型行为。准备时明确本次
是否加载以及允许的来源，Adapter 使用 Provider 实际支持的开关和隔离方式实现。默认独立审核
不加载 ambient 项目和个人上下文；明确要求项目工作的普通 Agent 可以读取已授权项目入口和 Skills。
关闭自动发现不等于禁止读取已明确交付的 Skill 文件。

MCP 必须绑定本次明确提供的服务与权限。Provider 的 MCP 配置语法不等于 Runtime 已具备对应
跨进程桥，也不能把 SDK 的内存 callback 直接当成 CLI 服务。缺少所需桥接能力时准确报告；已有
不需要 MCP 的合法路径继续可用，不为调用它们先建设额外服务。

### 6.3 轻量检查与能力验证

每次调用检查实际程序可解析、必要资源存在、Profile 与 Adapter 的参数及能力相容，并准备本次
工作区和配置。认证失败保留 Provider 环境错误，不变成缺少生产授权。检查只针对本次需要的资源，
不在每次请求前重复完整模型 smoke、全仓扫描或全组合验证。

Adapter 开发、发布或依赖兼容性改变时，通过对应测试核对参数是否真正生效，包括初始化内容与
允许、拒绝的代表性操作。一次 help 或退出码检查只能说明对应事实，不能证明隔离效果。
若 Provider 的管理设置或实际环境与请求冲突，保留冲突，不静默覆盖成更宽配置。

### 6.4 限制执行与观测的边界

Runtime 将已声明限制配置到可信的 Provider、沙箱或资源接口，运行中的拒绝由这些实际执行方
负责。工具被拒绝说明这次操作未获准进入或未能执行；它可以作为工具结果交回 Agent。Runtime
不要求 CLI 暴露全部内部判断或每一次 OS 拒绝，也不从 stderr 文本推断未经证明的原因。

可写目录限制不自动构成读取隔离；关闭 Web 工具不自动限制 Shell 的联网。若任务明确要求的
某项隔离无法通过已交付机制实现，调用前报告不支持。实际资源接口的授权、身份、生命周期和
冻结材料完整性检查仍按原合同执行。普通运行不扫描工具日志来推断越界效果，也不根据初始化
事件的工具清单重新裁决本次权限。配置是否真正生效由明确的能力测试验证，不将测试嵌入每次调用。

### 6.5 Codex 的宿主凭据挂载与清理

Invocation 为每次 Codex 调用创建独立的 Provider 私有状态，使用宿主选定的单一文件认证来源。
来源定位、Provider 状态和模型工作目录分别保留；认证内容由 Codex 解释，Runtime 不解析登录
材料，也不把材料放入任务输入、命令参数、环境变量或共享日志。

POSIX 宿主在私有状态中建立指向该来源的引用，沿用现有清理约定。Windows 宿主将所选普通文件
的内容作为不透明字节复制到本次已受保护的 Provider 状态，复制前后核对来源和目标的文件身份，
拒绝链接、重解析点及复制期间变化的来源。复制失败时本次调用不能开始，不请求额外系统权限，
也不改用另一个认证来源。

Windows 上的复制件只属于本次调用。Provider 进程及其受管理子进程停止后，Invocation 在正常结束、
失败、超时或取消时删除该复制件及本次私有状态。Codex 在复制件中刷新认证时，刷新结果也随本次
状态清理，不回写原来源。POSIX 上由 Provider 替换引用所形成的刷新状态，继续按照原有约定保留并
报告待恢复的私有位置；Windows 的复制清理规则不改变该行为。

来源位置由可信准备阶段单独保留，供本次权限配置保护原认证目录，不能从复制后的文件反推来源。
私有状态被替换成无法确认归属的目录或链接、清理失败，或者 Provider 进程尚未确认停止时，Invocation
保留相关私有位置并报告环境清理失败，不能把材料删除或认证可复用当作成功事实。目录访问控制只
保护不同操作系统用户之间的访问；模型可见范围仍由本次 Adapter 的实际隔离机制和能力检查决定。


## 7. Request, Input and Context

### 7.1 公共请求

Adapter 的公共 execute 接口消费已经准备好的请求与 request-bound host，返回 AgentExecutionResult。
请求使用既有 Execution 身份、准确 Module / Profile / Adapter、完整输入与 Prompt Envelope、输出
schema、本次资源，以及所需的执行边界信息。具体签名与字段由公开类型和 docstring 定义。
不向调用者另开放一条原始 CLI flags 或 settings 的任意透传入口。

Execution 在调用前产生真实 Attempt-start 记录；临时自测也使用同一执行身份和日志合同。外部
受保护操作按授权集成合同携带真实决定；普通自测使用明确测试资源，不伪造生产批准、grant 或
allow-all 服务。Provider 登录、宿主调用资格和业务资源授权分别处理。

### 7.2 输入交付和输出约束

Runtime 固定完整任务输入和实际发送的 Prompt 内容，Adapter 不在记录后私自追加任务语义。
模型可见任务材料与 Runtime 控制信息分开。允许模型探索一个目录，不等于已经把该目录全文作为
冻结输入交付；实际读取内容按 Provider 可取得的事件记录。

inline、Gateway、attachment、hybrid 和显式 workspace 按实际资源与任务完整性要求选择。
必须完整交付的内容不静默截断、摘要或替换为模型自行挑选的片段；分页 Gateway 还须按所属合同
核对完整分页覆盖。Provider context limit 无法满足任务时，返回输入不足或预算问题，由任务 owner
决定分块或其他方案；Adapter 不设计业务工作流。

原生结构化输出由 Adapter 转换 schema，返回后仍验证 Module 的完整 canonical schema。
prompt_only_json 和 native_structured_output 显式选择，不因其中一种不可用自动切换。
生产用途保留 native_structured_output 默认；prompt_only_json 作为明确选择的 Evaluation Variant
使用，不自动推广为生产配置。原生输出与 prompt 中的重复 schema 约束须按公开编译规则处理。
Provider 特有的 schema 转换不产生新的业务 Module，转换行为随 Adapter 版本记录。

### 7.3 Context 与重复执行

stateless、create、resume 和 reconstruct 使用既有 Context 合同。新请求不从 CLI 的“最近会话”
或宿主历史自动续接。Native resume 需要同一任务与执行配置的兼容依据；跨模型、Provider 或隔离
范围的继续工作，从允许的输入、已解析输出和连续性材料重建，不复制不透明会话目录。

已提交请求的重放读取原日志与结果，不再选择模型或启动 Provider。模型或输入改变按既有规则
形成新的执行身份。无持久存储的自测可以返回完整内存记录，但不承诺进程退出后的恢复。
工具内部重试、Runtime 新 Attempt 和同一请求的结果重放分别记录。

## 8. Tools, Domain Operations and Provider Bindings

### 8.1 原生工具与普通 Module

read、search、shell 是逻辑能力，Adapter 将它们映射为所选 Provider 实际提供的工具。
不同 Provider 不必暴露相同工具名称，也不能只因名称相似就宣称能力等价。Shell 中的常用读取、
差异和测试命令复用 Shell，不逐条建立 Runtime 工具；子进程仍受已经配置的资源边界约束。

标准 Reviewer 的 Runtime 默认环境允许读取、搜索和受限 Shell，审核材料只读，临时工作区可写，
工具网络关闭，上下文独立。普通 Module 也可以明确使用这些能力和自己的非审核输出 schema。
Engineering 的合法本地操作要求通过 Runtime 统一解释，不能因非模型 operation ID 或工具名不同
而排除，也不能为了执行成功删除原有操作要求。

### 8.2 必做命令、限制命令与领域许可

必做命令属于任务完成要求，真实命令结果交给所属 validator 判断。只允许某些命令则是额外权限
限制，需要实际可执行的约束。二者分别表达；通用 Reviewer 默认不附加固定命令白名单。
以 commit 为审核对象时，仍提供准确冻结文件树、只读源文件、必要依赖与临时测试目录，并核对
被审源内容一致。材料被实际修改与修改尝试被拒绝分别处理。

真实领域或 Gateway operation 保留原 Module 声明、请求身份和外部权限。受控资源在必要许可
成立前不进入 callable。拒绝保留原 owner 与原因，按所属 Workflow 合同成为工具结果或执行失败；
它本身不使所有 Runtime Attempt 自动失效。执行授权被撤销、fence 关闭或调用身份错误仍会阻止
对应执行继续。原生工具 trace 不伪装成逐次授权 receipt。

### 8.3 SDK / API 与 Provider Skill

SDK / API 通过同一请求和结果合同表达自身能力。可用的 before-tool callback 或 hook 可以实现
逐次约束，但不成为 CLI 必须模拟的共同接口。Callback 正常拒绝工具与整体执行失效同样分开；
需要双向控制流的 SDK 必须保持它自己的实际生命周期。

Provider Skill packaging 只将准确的已提供 Skill 内容转换为 Provider 输入，不改变其语义。
这与项目 Agent 读取明确授权的项目 Skill 是不同输入方式。无对应 packaging 或操作桥接时明确
报告缺失能力；Adapter 不自动退回另一种 transport。

## 9. Claude CLI Adaptation

ClaudeAdapter 按规范化字段和已准备资源组合 `claude -p`，而不是按 Reviewer 名称选择脚本。
下表是参数转换的设计对应关系；准确参数、settings 结构和支持版本由同一 Adapter 的代码与测试
维护，运行前以所选安装版本为准。

| Runtime 要求 | Claude CLI 转换位置 | 必须保留的区别 |
| --- | --- | --- |
| 模型与推理 | `--model`、`--effort` | 独立于工具与资源；记录请求值及可得的实际响应身份 |
| 任务工具集合 | `--tools`；空集合显式传空值；read/search/shell 映射 Read/Grep/Bash | `--allowedTools` 表达免询问许可，不等于限定可用工具全集 |
| 文件范围与 Shell | permissions 与 sandbox filesystem 配置、cwd 和明确目录 | 文件工具和 Bash 子进程分别落实对应限制；允许目录不证明材料只读 |
| 工具网络 | sandbox network 配置及关闭未选的网络工具 | Provider 自身连接另行处理；不允许隐式 unsandboxed 逃逸 |
| 项目与个人上下文 | 明确的 settings sources、Skill / plugin / hook / MCP 开关和私有状态 | 独立审核关闭 ambient 来源；项目工作只加载明确范围 |
| 输出模式 | `--json-schema` 或显式 prompt JSON；事件使用 stream-json | 原生输出返回后仍做 canonical schema 校验 |
| 一次性运行与恢复 | `-p`、会话持久化选项、明确的兼容 resume 输入 | 不用最近会话自动续接；会话记录不替代 Runtime 日志 |

工具选择与文件、网络隔离要一起落实。Claude CLI 的工具可用性参数和 sandbox 参数分别承担
相应限制；安全模式与 MCP 等组合可能互相影响，只有实际支持的组合才能由 Adapter 声明。
代表性语法依据是 [Claude CLI reference](https://code.claude.com/docs/en/cli-usage)、
[settings](https://code.claude.com/docs/en/configuration) 和
[sandboxing](https://code.claude.com/docs/en/sandboxing)。

Adapter 保存 stdout、stderr 及可取得的公开事件，提取实际模型、用量和最终 result。工具请求、
结果与错误保留在日志中，普通运行不逐条配对或评价。非结果日志格式未知不等于最终输出无效；
缺失、重复或无效的最终结果仍按整体结果合同处理。若 CLI 自身终止或返回执行失败，则按实际
终态处理。Inspection 读取日志时才解释工具事件，未知的权限原因不从 Bash 错误文字补造。

宿主明确请求 Claude CLI 的实时观察时，Invocation 可在调用期间交付易失的安全摘要，让调用者区分
进程存活、已收到的输出量、初始化、工具请求和工具返回。返回事件本身不能确定工具类别时，只能在
本次调用的有界内存中关联实际收到的结构化请求与返回；已声明命令的 `command_id` 还须与冻结命令
计划及实际资源调用相符。摘要不含思考、正文、工具参数或输出，不保存逐次历史，不形成详细工具
视图，也不参与权限、失败、重试或业务结论判断。未请求观察的普通运行保持原有处理。

## 10. Codex CLI Adaptation

Codex 通过相同规范化请求进入其 Adapter，实际转换为 `codex exec`。它可以采用与 Claude 不同
的工具实现、配置和事件格式；共同部分是请求意义和结果合同，而非相同的 CLI flags。

| Runtime 要求 | Codex CLI 转换位置 | 必须保留的区别 |
| --- | --- | --- |
| 模型与推理 | `--model` / `-m` 与 `model_reasoning_effort` | 按已选模型语法转换；不通过模型选择增加权限 |
| 任务工具集合 | 所选版本的工具 feature、MCP 与其他能力配置 | 关闭 Shell 不等于关闭所有其他工具；Read/Grep 名称不直接移植 |
| 文件范围 | cwd、sandbox / permission 配置与明确可写目录 | read-only 与 workspace-write 不能单独证明只可读取本次材料 |
| 工具网络 | sandbox 网络配置，并分别限制 web、apps、MCP 等额外入口 | 某一类工具的网络开关不代表所有工具都被限制 |
| 非交互权限处理 | approval 配置与实际资源限制 | 不等待无人响应的确认；禁止自动扩大本次既定权限 |
| 项目及个人上下文 | 独立状态与明确 config、项目指令、Skills、plugins、hooks 来源 | 仅跳过 user config 或 rules 不证明所有 ambient 内容已消失 |
| 输出与日志 | `--json`、`--output-schema`、最终响应输出及 stderr | 提取基本终态、用量与结果，详细事件保存后按需读取；最终内容仍验证原 schema |
| 一次性运行与恢复 | `--ephemeral` 或明确的兼容 resume | 不从 `--last` 自动选择历史；完整执行重试归 Execution |

这些参数分工参见 [Codex exec](https://learn.chatgpt.com/docs/developer-commands#codex-exec) 与
[Configuration Reference](https://learn.chatgpt.com/docs/config-file/config-reference)。官方提供参数
不等于当前 Runtime Adapter 已经接通或验证该能力。对于严格材料读取隔离、受控 MCP 等请求，
代码必须如实说明当前支持范围；不能仅因 CLI 提供 workspace-write 就宣称满足整个 Profile。

Codex 的命令失败、工具错误、turn failure、进程退出和最终响应分别记录。Agent 处理一个工具
错误后继续形成有效输出，仍可完成本次 Attempt；CLI 未形成合法终态、执行中断或输出无效则按
§13 处理。Adapter 不依赖 Provider 私有内部状态推导未返回的信息。

### 10.1 Reviewer 默认环境在 Codex 上的实现

按 §8.1 Reviewer 默认环境注册的 Module 可经 codex_cli 执行。read、search、shell 由 Codex 的 shell
工具承担；Codex 没有与 Read、Grep 对应的独立工具，因此只有同时允许 shell 的组合能够映射，只允许
read 或 search 的组合在调用前报告不支持。

每个 Attempt 只有一个主文件夹，即本次私有草稿目录。它是 Codex 的工作目录，临时文件也写在其中。
给 Agent 的说明写明当前工作目录是唯一可以修改的位置，执行记录保存它的绝对路径。文件权限按每次
调用生成：主文件夹之外任何位置都不可修改；冻结材料、只读依赖和 Codex 程序本身可读；用户目录树、
外接卷、共享临时目录和系统临时目录中的其他内容不可读；工具网络关闭。Runtime 本地命令经本次私有的
stdio MCP 服务提供，命令结果进入同一执行日志。Web、apps、plugins、hooks、项目指令与个人配置不加载。

所用 Codex 版本的权限配置以其内置只读基线为起点，不能把读取收紧为逐项白名单：上述排除之外的
系统目录仍可读、不可写。这是在册缺口，随包能力说明与每次执行记录如实写明。能力测试固定当前
边界；Codex 提供更严格的读取限制时随之收紧，不因这一缺口宣称与 Claude 路径的读取隔离等价。

## 11. Output and Execution Records

### 11.1 四种结果分别判断

| 结果层次 | Runtime 保存和判断什么 |
| --- | --- |
| 单次工具调用 | 运行时保存原始记录；Inspection 按需解释，Evaluation 按明确要求判断；失败后可在同一 invocation 内继续 |
| Provider invocation | 实际程序、配置、进程及 Provider 终态；退出 0 不代替其他检查 |
| Runtime Attempt | 合法返回、原 schema 与必要的结构性完成检查、执行身份和结果提交条件 |
| 业务任务 | Module / Workflow owner 定义的结论；有效 non_pass 或 blocked 不等于技术故障 |

Adapter 返回 infrastructure result，不自行批准业务结果、选择 Workflow edge 或选择 A/B winner。
输出只有经 Execution 的校验与提交后才成为 Runtime 结果；多 Variant 的 Evaluation、Selection
和 Resolution 保持原职责。文件修改、Provider 成功与产物被业务接受不互相替代。

### 11.2 原始日志与统一工具记录

Runtime 通过同一日志接口提供实际 stdout、stderr、已收到的公开 Provider 事件，以及标准化的
逐次工具请求和结果。标准化记录关联准确 Attempt、Provider 调用 ID 和原始事件位置；并行或乱序
结果不能互相覆盖。工具失败与后续重试分别保留，不由模型补写审计记录。

采集、查询与评价各有用途。Invocation 归档原始内容，不为普通运行生成详细工具视图或从中决定
失败与重试。Inspection 在调用者请求详细日志时生成视图，解析缺口只影响该视图的完整性；旧版
Invocation 已保存在 trace 中的 `tool_log` 按 [Inspection §7](agent_runtime_06_standalone_package_and_lifecycle_contract.md#7-execution-inspection)
保留原解释，不产生新的视图存储。Evaluation 可以调用同一读取接口并使用明确提供的测试工具，验证任务需要的
行为或证据。模型运行成功不证明行为测试通过，日志解析失败也不能改写已取得的模型运行结果。
§9 的实时摘要只在显式请求的调用中即时交付，不是归档或 Inspection 的详细视图；没有收到或无法
关联的事件类别保持未知，不由模型文字补造。

未知的内部退出码、时间、权限原因、token 分量或工具结果明确保持未知。Provider 未返回的信息
不从模型描述或普通错误文本补造。CLI 总体输出、Runtime 实际发送的请求、已交付材料和工具
实际读取是不同观察；不把它们合称为 Provider 全部隐藏上下文或完整内部推理。

用量按 Provider 口径归一：input_tokens 包含缓存输入总量，cache_read_tokens 和
cache_creation_tokens 是可空子集，不再次累加。未提供的用量保持未知，不作为零或估算账单。

日志清理前保存已采集内容；超时、取消、解析失败与工具拒绝也返回这些记录。流中断、截断、缺失、
记录失败和脱敏造成的差异明确标注。原始受保护内容仅供有访问资格的调用者读取；共享记录保留
身份、引用、用量和有界分类，凭据等秘密脱敏。原始日志与脱敏展示分别标明，不能同时声称字节
完全一致。必要归档写入失败按存储接口报告，不能冒充保存成功；日志内容缺口由 Inspection 明示，
是否影响评价结论由本次明确的证据要求决定，不能用摘要冒充完整记录。

### 11.3 存储、恢复与版本

有明确授权的持久存储时，由 Ledger 和对应内容存储保存记录；没有持久存储时，自测可返回内存
结果和日志。注册定义持久化与执行日志持久化是两件事。显式要求持久化而保存失败时报告该失败，
不把内存结果称为已经保存。PG schema 与 table 由存储实现定义，Invocation 不维护另一套数据库。

实际 Provider、模型、CLI 版本、Adapter revision、执行配置和输入随调用记录。同步结果在原记录中
保留请求预算、受父级约束后的实际预算、观测耗时、限制来自本次调用还是父级，以及适用的准确父
Attempt 身份；每项配置来源继续使用 execution_parameter_sources。时长使用有限非负 JSON 秒数，
保留小数且不人为向上取整；实际执法只使用活跃时钟，不重新消费显示值。monotonic instant 不持久化，
旧记录缺少这些观测时不补造。兼容的 CLI 安装
升级供后续调用使用，不改写旧 Profile 或旧日志。参数转换行为改变时更新 Adapter 版本及对应
绑定；运行中的 Attempt 不自动切换。只保留会话文件或模型摘要不能替代已提交执行记录的重放。

## 12. Public Interface and Effects

以下接口沿用当前职责名称。准确 Python 签名、字段、默认值和返回类型由公开代码与 docstring
定义并自动导出，Design 不维护另一套可执行接口定义。

| 接口 | 输入和输出 | 可观察影响与失败 |
| --- | --- | --- |
| resolve_execution_adapter | 已解析的准确 Profile / Adapter 和所需能力，返回适用实现 | 不调用模型；缺绑定或能力时返回具体缺口 |
| probe_execution_adapter | 已选 Adapter 和宿主依赖，返回检查结果 | 只执行明确的依赖检查；模型 smoke 单独授权 |
| prepare_registered_invocation_context | 固定定义、输入、Profile、Attempt 与本次资源，返回准备结果 | 加载和验证本次内容；不另选模型或历史 Profile |
| execute_agent_attempt | 同一准备结果及 request-bound host，返回 AgentExecutionResult | 启动所选 Provider，保留输出、用量、工具与失败 |
| read_authorized_input / authorize_operation | 准确输入 handle 或操作请求，返回允许内容或真实许可结果 | 拒绝未获准操作；保留原 owner；不自动推导整次失败 |
| stage_output_bytes | 声明的输出及 bytes，返回暂存引用 | 不提交权威结果；存储失败保留所属错误 |
| normalize_provider_result | Provider 实际结果和 canonical schema，返回规范化输出或失败 | 不形成业务判断，不补造缺失事实 |
| prepare_provider_skill_package | 准确 Skill 内容与显式 packaging 选择，返回 Provider 输入 | 确定性转换；缺支持时明确拒绝 |

宿主入口与 Skill 只消费这些 Runtime 能力，不另维护模型启动器或日志解析器。操作手册引用自动
导出的 CLI / API 文档；Runtime CLI 与 Portable CLI 保留各自用途。代码库的
`docs/agent_runtime_reviewer_api.md` 提供公开 API，`docs/agent_runtime_claude_native_tools.md`
说明原生工具入口；这两个现有名称不限制通用 Module 的适用范围。它们与本文件分开随软件交付，
不复制进独立 Design bundle；生成内容必须和代码一致。

## 13. Completion, Failure, and Recovery

### 13.1 正常拒绝与执行失败

| 观察到的情况 | 本次处理 |
| --- | --- |
| 工具报错、路径无权访问、网络被拒绝或 Provider 正常拒绝一次操作 | 保存真实工具结果；Agent 可在相同边界内继续；不自动使 Attempt failed |
| 调用前无法表达所需工具或隔离，或必要资源缺失 | 不启动 Provider，返回能力或环境错误 |
| 同步预算在 Attempt 创建前已经耗尽 | 返回 TimeoutError，说明工作期限已过，不编造执行身份或成功结果 |
| 已启动的工作耗尽本地或父级预算 | 以既有 timeout 原因停止新工作，取消受管理子调用并清理；保留各 Attempt 已取得的输出和原始失败 |
| CLI / Provider 整体失败、超时、取消或无合法最终输出 | 返回对应 failed / cancelled 结果，保留已有日志与用量 |
| 实际资源接口报告授权、执行身份或资源边界失效，或冻结材料完整性检查失败 | 按所属接口拒绝接受输出并保存实际失败，不从工具日志另行推断 |
| 外部授权失效、fence 关闭或资源 owner 要求终止 | 按原授权合同停止或隔离结果，保留真正的失败 owner |
| 输出通过技术校验，但业务结论是 non_pass / blocked | 保留有效业务结果，不用技术重试追求通过 |

因此，“拒绝一次工具”与“Runtime 无法继续接受本次结果”没有自动等价关系。明确的
permission_denied 事件在普通运行中归档；Provider 宣布整个 invocation 失败时才按其整体终态处理。
Runtime 不新增工具行为巡检或全量 OS 拒绝检测承诺，不把 Bash 错误作为安全违规。

### 13.2 错误含义与后续动作

| 既有错误族 / 错误码 | 含义 | 调用者动作 |
| --- | --- | --- |
| ADAPTER_BINDING_UNAVAILABLE | 程序、Adapter 或必要依赖不可用 | 修复明确依赖，不自动替换 Provider |
| ADAPTER_CAPABILITY_UNSUPPORTED | 所选实现不能表达请求的能力或 schema | 调整被授权的执行选择，或交给 Adapter owner 实现 |
| ADAPTER_REQUEST_INVALID / input_too_large | 输入、绑定或预算无法形成合法请求 | 修正准确输入或由任务 owner 决定交付方案；不静默裁剪 |
| ADAPTER_POLICY_VIOLATION | 实际资源边界检查失败或受保护对象漂移 | 拒收本次输出并保留事实；不根据工具日志推导，正常工具拒绝不归入此整次失败 |
| ADAPTER_OUTPUT_INVALID | 最终输出无法解析或不满足原 schema / 必要结构性完成条件 | 保存失败及 Provider 用量，交由既有 repair policy 决定后续 |
| ADAPTER_CONFORMANCE_FAILED | Adapter 违反调用、结果或必要记录合同 | 返回实现 owner；不把故障包装为业务结论 |
| authentication、quota、rate_limit、transport、provider、timeout、cancelled | Provider 或进程的实际失败类别 | 保留实际作用范围及可得重试依据，不从包装异常猜测 |

操作级拒绝可继续使用该资源接口已有错误码，其作用范围仍是当前操作。外层 execute 只有在
整次执行条件失效时才形成 terminal failed result。未知原因保持 unknown；调用前的配置错误、
运行中工具错误、Ledger 保存失败与外部授权结果不混为一种错误。

### 13.3 Retry 与最终提交

Adapter 管理一次 Provider invocation，不暗中重新启动完整 Module。CLI 内部的工具调整和重试
保留在同一 Attempt；Execution 按既有 Retry Policy 决定是否增加新的 Attempt，次数包括首次。
新 Attempt 保持原配置和任务，使用独立工作资源；同一同步调用内的实际重试继续消耗原预算。
更换模型、输入、权限或延长已开始运行的总期限，均不能作为重试的隐式动作。新的明确调用可另选预算。

Execution 在最终提交时验证身份、必要输出条件及适用 fence。已提交结果通过原记录重放；
进程崩溃后尚未确认的效果不假定为未发生。Durability 与 Ledger 保留既有恢复职责，Invocation
不另建请求回执、全局恢复服务或并行日志。

Provider 退出并完成资源清理后，Adapter 使用已经取得的结果和失败事实完成一次交接。运行中的
正常取消仍由进程控制处理；保存诊断期间不进行取消查询或重复分类循环。归档中保留已发生的
错误，不能为了覆盖极晚到达的信号反复改写同一结果或增加诊断身份机制。

## 14. Dependencies and Verification

本合同消费 Runtime T1 的职责、Registry 的准确定义、授权集成的真实边界、Ledger 的记录接口及
任务 owner 的完成条件。它不重新定义这些相邻系统。设计重整保持原 release/hash、Context 隔离、
输出 Resolution 和外部授权含义；新的执行语义通过后续代码及版本化交付落实，不改写历史结果。

验证按实际支持的参数和资源组合进行，并区分代码检查、模拟执行与真实 Provider 证据：

1. 普通无工具 Module 能经公共入口执行，且无隐含工具、网络或 ambient 上下文；普通 Agent
   使用允许的工具与自己的输出 schema。ModuleReviewer 最后验证同一路径上的默认环境。
2. 四层来源分别验证：本次显式选择、Workflow 执行参数文件、workspace 执行参数文件与 Runtime 默认
   各自生效，高优先层写了值时覆盖低优先层；记录写明每项来源层与参数文件哈希；参数文件的值超出 Module 能力时拒绝，文件无效时在准备阶段失败；
   更换模型不改变工具能力；root 的其他内容与历史 Profile 不决定新调用模型。准备结果和实际执行消费
   同一份已解析配置。同步预算另外验证整数类型、默认、无效值与版本边界；一次覆盖不写回参数文件。
   父短于子、子短于父、并行子调用及重试均不能延长所属总期限；过期前的准备成本被计入，过期后
   不启动新 Provider。实际命令、Provider 和支持的 callback 子调用分别验证终止、清理与原始记录。
   PG 准确定义模式在隔离测试库以只读身份验证 ref/hash、预算生效和执行阶段零写入，不能以本地模式替代。
3. 工具集合、只读材料、可写目录、网络、输出模式与允许的上下文组合，均核对真实转换；未知或
   不支持组合在 Provider 前返回具体缺口，不以 Provider 身份或 Reviewer 名称一概拒绝。
4. 正例证明允许的读取、搜索、Shell 命令和临时写入能执行；负例证明被禁止的效果被阻止。
   工具拒绝后允许 Agent 继续形成有效输出，并在日志中保留那次失败。Codex 路径另外证明主文件夹之外
   不可修改，并核对在册缺口的实际范围与随包说明一致。
5. 普通命令错误不被解析成权限原因；结构化工具拒绝不自动使整次失败；实际材料漂移、边界失效、
   Provider 终止和外部 fence 关闭分别证明正确的停止或拒收行为。
6. 验证任务必需命令的真实结果、对应候选和覆盖情况；另有命令白名单要求时独立验证其限制。
   日志缺少必要内部结果时明确未能证明，不用模型自报替代。
7. Invocation 在工具并发、乱序、错误、重试、超时和取消时保留已收到的原始事件与实际资源记录，
   供 Inspection 按需派生统一视图；视图的配对、完整性和只读验证归 Inspection §11。
   未知信息不补造，脱敏与捕获缺口明确标记，存储失败不冒充持久化成功。
8. 相同请求重放不调用 Provider；配置改变不覆盖旧记录。无 PG 自测、明确持久化和真实外部
   资源分别验证，不为普通自测要求生产授权。
9. CLI 安装或 Adapter 转换升级后，检查实际输入、初始化、代表性工具和输出；正式支持范围来自
   相应测试与文档。unsupported、unavailable、not_run 和 failed 保留原义。

本设计的独立审查只判断目标、职责和可实施性；文稿通过不证明尚未实现的 CLI 组合已经通过测试，
也不替代代码审核或部署。具体实现顺序由后续 CodeDesign 拆分，现有可用能力与待交付能力在随包
文档中清楚区分。

## 15. References

- [Runtime Domain Root](agent_runtime_00_execution_charter.md)
- [Runtime Registry](agent_runtime_01_module_contract_and_assembly.md)
- [Agent Runtime](the_agent_runtime.md)
- [External Authority Integration](agent_runtime_09_authorization_integration_contract.md)
- [Execution Inspection](agent_runtime_06_standalone_package_and_lifecycle_contract.md)
- [Durability](agent_runtime_07_temporal_durable_adapter_contract.md)
- [Agent Capability Verification](agent_runtime_11_agent_capability_verification.md)
- [Design Doc Management](the_design_doc_management.md)
- [Timestamp Semantics](the_timestamp_semantic.md)
- [Claude CLI reference](https://code.claude.com/docs/en/cli-usage)
- [Claude settings](https://code.claude.com/docs/en/configuration)
- [Claude sandboxing](https://code.claude.com/docs/en/sandboxing)
- [Codex developer commands](https://learn.chatgpt.com/docs/developer-commands#codex-exec)
- [Codex configuration](https://learn.chatgpt.com/docs/config-file/config-reference)
