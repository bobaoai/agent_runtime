# dev24 Review：执行合同收敛与首批修复

基线：`d6db556616301006108ef96e61edff3e37b8966e`，`agent-runtime-core 0.2.0.dev24`。
日期：2026-11-30（Asia/Shanghai）。

本文是本次改造的实施记录和后续决策输入。已实施部分与后续目标分开列出；后续目标不改变当前发布合同。
产品职责继续采用 `designDoc/the_charter.md` 和 `agent_runtime_00_execution_charter.md` 的六职责划分。
不新增同层服务、授权权威、日志权威或资源管理平台。

## 本批：Track 0

| 不变量 | 本批变更 | 验证入口 |
| --- | --- | --- |
| 同一内容引用的哈希不能因遍历顺序改变 | 保留已有哈希；识别 Prompt 与 entitlement 的历史字段名；拒绝相互冲突的哈希 | `test_agent_runtime_review_regressions.py`：顺序、Prompt、冲突和真实 PG 内容写入 |
| 重放授权不增加实际调用数量 | Host 的观察闭包按操作幂等键去重；Recorder 按已提交 grant 去重并拒绝证据变化 | 同一 Gateway 调用分别在 Host 与 Recorder 边界重放，仍只提交一条 ToolCall |
| 无模型操作的 Module 可通过公共入口执行 | 过滤不存在的 Prompt artifact；保留 Workflow 上下文准入，但不给无操作模块传入模型操作 authority | 确定性 Module 完成并从 Ledger 重放，执行器只调用一次 |
| Registry 读取是一份一致的定义集合 | 只读事务使用 `REPEATABLE READ READ ONLY`；写事务仍使用既有写方锁和隔离策略 | 真实 PG 两个连接交错发布依赖与 active pointer |
| 日志字节与协议事件不能混淆 | 原始字节完整保留；非 UTF-8 行不进入协议回调；显示文本才做替换解码 | 含非法字节的 JSON 形状不会被替换成可接受的协议事件 |
| 异常不能跳过资源释放 | stdin 再次 flush 的 OSError 不逃逸线程；结果交接阶段的中断也经过 Job 释放和 progress finish | KeyboardInterrupt / SystemExit 受控注入及既有 Windows 原生测试 |
| 输出模式不能静默切换 | Claude 选择 native structured output 后，缺失该字段不回退到文本 result | 缺失字段且文本 JSON 有效时仍失败；原有 prompt-only 测试继续通过 |
| 导出与注释应表达实际合同 | 移除悬空 `__all__` 名称；修正 Claude preflight 收容说明 | 导出检查及既有适配器回归 |

本批不改变 Adapter revision、历史记录格式、停止范围、自然完成后的后代进程行为、归档存储绑定或 Ledger 写入模型。
快速退出时入 Job 失败的 C-4 属于下表的停止合同调整，不混入纯缺陷修复。
剩余四个批次仍需按以下端到端验收条件实施；本文不宣称它们已经完成。

## 决策表一：停止范围与启动顺序（Batch 1）

负责合同：`agent_runtime_08_agent_execution_adapter_contract.md` §3.5.6；实现归属 Invocation / Windows host。

| 场景 | 当前发布语义 | 下一批目标与验收 |
| --- | --- | --- |
| Windows Claude 主调用 | 启动后、发送任务前加入本次 Job | 保留既有停止范围；受收容启动改为任务代码运行前完成入 Job。候选为挂起创建或原生原子 Job 绑定，先以原生探针验证线程句柄、嵌套 Job、启动失败和中断处理 |
| 快速正常或错误退出 | 入 Job 失败会报告启动失败并丢弃输出 | 捕获必须覆盖创建到交接全过程。已观察到的退出码与 stderr 不被收容错误覆盖；同时保留收容未建立的独立事实，不谎称后代已停止 |
| Runtime 主动结束已收容调用 | 停止 Job，确认根进程退出和 Job 清空 | 保留；停止不确定禁止自动重试和自动清理。Job 归属通过句柄确定，不按进程名或全机枚举猜测 |
| CLI 自然完成 | 释放 Job，不额外终止后代 | 本轮保留此契约。`KILL_ON_JOB_CLOSE` 不作为常规修复开启；若未来要求后台进程不得存活，单独调整自然完成与宿主崩溃语义及对应兼容测试 |
| Codex / Antigravity / preflight | Windows 停止根进程；POSIX 停止进程组 | 原子启动能力证明后，将默认原生 runner 的主动停止范围收敛到本次 Job；逐个 Adapter 和 preflight 接入，公开能力与停止范围，更新合同后才能发布 |
| 注入的第三方 runner | 调用者提供实际进程行为 | 继续按显式接口接受返回事实；不因为接口参数存在就宣称已获得 Job 保证。无法实现所需保证时明确拒绝该组合 |
| 日志 EOF、调用取消、进程停止 | 是独立事实 | 即使原生 CLI 没有完整日志，也不得编造未发生的进程状态；中断、启动失败及后台持有 pipe 均须保留已有诊断 |

AR08 原有“启动后加入 Job”的条款将在原生实现和回归共同交付时替换为行为要求：
受收容调用在运行任务代码之前绑定本次容器，无法建立时不开始任务；创建之后的任何失败仍保留已捕获的诊断及真实的创建、退出、停止范围。
具体 Win32 调用顺序由宿主实现承担，设计合同不绑定 CPython 的私有线程句柄实现。

验收：正常退出、错误快速退出、preflight 失败、创建后守卫失败、输出超限、取消、超时、晚到 observer 故障、Job 分配失败、原生父子进程以及所有资源释放顺序。

## 决策表二：结果产生后提交失败（Batch 2）

负责合同：Execution / Ledger / Durability；存储绑定由宿主明确提供。
当前 artifact host 可以是内存实现；当前 run archive 不能充当崩溃恢复提交队列。

| 已知事实 | 持久载体与恢复动作（下一批目标） | 是否可以重新执行外部调用 |
| --- | --- | --- |
| 尚未进入执行器 | 依照既有 Attempt claim 和 admission 继续或终止 | 由既有准入和重试合同决定 |
| 执行器已进入，但结果未取得或未能持久暂存 | Ledger 的 Attempt start 保留；标记效果未知，由恢复方确认。不能仅因租约到期把 unknown 推导成无效果 | 默认不自动重做可能有外部效果的调用 |
| 结果已观察、完整待提交包已持久保存 | 按 execution / attempt / 确定的 transaction id 寻址；验证绑定、内容字节和全部哈希，再查权威提交 | 补交或查询，不再次调用执行器 |
| 提交返回超时，是否成功未知 | 新连接按同一 transaction id 查询；已存在则核对原事务哈希并重建结果；不存在则提交原包；内容冲突拒绝 | 不重新执行 |
| Ledger 已确认，调用方未收到结果 | 从权威记录重建；清理待提交材料前再次核对提交与保留条件 | 重放既有结果 |
| 仅归档写入或读回失败 | 报告归档失败，保留现场，不修改执行结果 | 不因归档失败重跑任务 |

待提交包使用宿主明确选择的持久内容存储及既有不可变内容机制，新增能力仅限精确 Attempt 的保存、寻址和核对。
包保存冻结的事务内容、原始 observed time、release / request 身份与必要内容；重试不能重取当前时间改变 transaction hash。
不得保存明文 claim secret 或把暂存包视为已提交的执行事实；Inspection 的公开可见性仍由 Ledger 引用控制。
普通本地入口未选择持久能力时，必须诚实报告不能跨进程恢复，不能声称本地内存已经持久化。

持久暂存仍有“外部效果已发生、暂存尚未完成”的窗口。方案不承诺外部服务 exactly-once；需要外部效果幂等键或明确的宿主恢复裁决。
不能仅凭 preset 名称决定安全重试：代码/MCP 模式通常可能有副作用，无工具模型调用也有费用和不确定输出。
重试资格应消费已声明、可验证的能力与效果事实。`orphan_attempt` 不等同于证明外部未执行。

先核定本包与现有 `stage_content` 的权限和事务接口，再实现恢复路径；不建立平行的权威状态库。
验收须覆盖暂存失败、暂存成功后崩溃、DB 已提交但响应丢失、同一事务补交、不同内容碰撞、完整重启后的查询，以及 unknown effect 阻止自动重跑。

## 决策表三：Adapter 组合边界（Batch 1）

| 共同实现的责任 | 复用 / 收敛方向 | 保留在 Adapter 的差异 |
| --- | --- | --- |
| 资源取得与释放顺序 | 优先统一现有 ExitStack / lease 的嵌套关系；确有重复再抽取窄 scope helper，lease 在本次资源完成收尾后释放 | work / scratch 布局、控制文件名称、实际 Provider 私有目录 |
| 外层进程运行 | 继续使用 `run_cli_process` 和 HOST_PLATFORM，返回真实进程、流与停止事实 | CLI argv、preflight 参数、原生事件格式 |
| 材料准备与完整性检查 | 复用现有材料生成和宿主路径校验；Windows 名称规范在写入前校验 | 各模式要求哪些材料和可写位置 |
| 结果和故障证据 | 复用现有结果装配、原始 bytes 与有界显示 helper；不把截断显示当作原始日志 | Provider 错误映射、usage 字段、schema 转换与 native output 提取 |

不新增含大量 Provider 开关的基类；不强制三种 CLI 采用相同工作区、相同工具集合或相同原生协议。
默认 Module、native project、显式扩展分别验证能力，不把配置意图写成操作系统强制隔离事实。
原生 MCP 登录和服务端授权继续由 CLI / 服务拥有，不增加 Runtime 逐工具代理或凭据扫描服务。

## 决策表四：唯一写入模型与兼容退出（Batch 2 / 4）

以下是对基线源码的静态写入入口清点，不是动态覆盖率证明。构造器同名必须按 import 来源区分。

| 现有对象 | 当前接线情况 | 目标及退出条件 |
| --- | --- | --- |
| `WorkflowAttemptStartedRecord`、`WorkflowAttemptRecord`、`InvocationCommitRecord`、output / call / usage | 当前 Recorder 的活跃事实写入 | 保留其执行事实身份；为提交恢复补全事务衔接，不另建一组同义终态 |
| `LegacyAttemptBeginBatch`、`LegacyOperationGrantBatch`、`LegacyModuleCapabilityGrant` | 当前 Recorder 仍直接使用 | 逐接口转换到明确的目标授权证据关系后停用旧写入口；先保留历史 decoder 与重放测试，不用改名冒充迁移 |
| `ExecutionAuthorizationBindingRecord`、`ExecutionStartAdmissionRecord`、`ModuleDispatchAdmissionRecord`、`ExecutionAuthorizationInvalidationRecord` | 本次未找到生产模块对这些 Ledger 类型的直接构造 / build 调用 | 对应到既有 context binding、admission、fence 的唯一事实来源；需要持久化的语义接入现有事务，不复制授权决策权威 |
| `OperationAuthorizationRequestRecord`、`OperationAuthorizationBindingRecord`、Ledger 的 `OperationGrantBindingRecord` | 本次未找到生产写入；execution 中同名 Grant 类来自另一 contracts 文件 | 核对 AR09 与当前 Gateway authorization evidence 的字段和语义；建立明确映射后选唯一写类型，不能同时写两种同名 grant |
| `GatewayOperationEffectRecord`、`InvocationGatewayEffectBindingRecord` | 本次未找到生产直接写入 | 仅在真实 Gateway 返回可验证效果证据的路径接线；普通 CLI 日志不伪造逐次授权或效果回执 |
| `UsageMeterOutboxRecord`、`UsageMeterDeliveryRecord` | 本次未找到生产直接写入 | 当前不增加用量投递功能；保留既有 codec 兼容，是否移出当前公开面须结合真实消费者和格式版本决定 |

目标是每种事实只有一个新写入入口，旧格式由边界 decoder 承接；不是同时开启所有尚未接线的类。
切换前必须完成按模块限定名称的字段映射、真实消费者清点、历史样本往返测试、事务原子性与恢复验收。
停用门禁检查当前生产路径不再构造已退役批次；历史读取、显式迁移和 fixtures 可保留具名兼容入口。
如字段含义无法无损映射，明确保留旧读取语义，不重写历史 bytes / hashes，也不静默升级记录。

## Batch 3 的范围补充

- Live Inspector 的 content 元数据和 body 权限分别验收；异常响应保留统一安全头；轮询必须防重入。
- 引入线程化 HTTP 服务前确认共享游标、授权回调和存储客户端的线程安全，不直接替换 server 类。
- 中央留档使用现有 `PostgresTestRunArchiveStore(connection_factory)` 作为可移植接口；本机 wscred 默认绑定应明确为宿主集成。
  若公开 CLI 要支持其他凭据来源，以可注入 connection factory / 明确配置扩展，不把本机绝对安装路径推广为产品前提。
- 不合并 Test Run、生产 Ledger、run archive 与业务库的权威；归档成功只说明被选内容保存并读回验证。
- 清理只接受真实停止、资源归属、完整留档和宿主保留事实；结果成功不能自动推导允许删除。

## 交付次序与验收证据

Track 0 的失败回归与修复先交付；上述四表为 Track 1 提供具体实现输入，不阻塞本批缺陷修复。
后续按 Attempt 生命周期 → 提交恢复 → 查询/归档/清理 → 结构及性能收敛交付。
每批同时更新所属合同、公开行为、实现和能在旧实现上失败的回归，不以文档变更代替执行证据。

验证命令与结果记录在同目录 `VALIDATION.md`。真实 Provider 和 Temporal 没有运行时必须明确标为未验证。
