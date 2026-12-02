# Batch 5：按需扩展与使用入口

基线 `5bd2a7c`。本批保持现有工具许可范围，不新增许可引擎、后台服务、注册镜像或授权链。

| 项目 | 本次结果 | 边界 |
| --- | --- | --- |
| 本地到期丢弃 | `inspect --discard-local`，默认预览、显式 apply | Windows 自有 Attempt 文件；保留 canonical record、任务定义、业务项目 |
| PG 任务定义 | 一张 `task_definition` 表；registry / test-run / selection 可用 | DDL 由 owner 执行；应用角色 SELECT/INSERT；旧 dev24 读取不迁移 |
| AGY 原生项目 | `code_change --native-project`，真实 Skill→脚本→输出→快照通过 | 命令仍需原生 permit；不创建/覆盖项目 agent、MCP 配置 |
| 工具许可使用方式 | `inspect --providers`；统一前置校验与参数入口 | 不翻译三家规则，不改变默认许可；OS sandbox 仍默认关闭 |
| AGY MCP | 未开放 `mcp_data` | 当前没有验证通过的单次调用 MCP 选择/配置入口；不宣称整项完成 |

## 本地保留期

```powershell
# 预览：封存后保留七天，可选 --task TASK
agent-runtime-inspect --discard-local --root ROOT --retention-seconds 604800
# 调用方明确采用到期丢弃政策后执行
agent-runtime-inspect --discard-local --root ROOT --retention-seconds 604800 --apply
```

这是**不检查归档的到期丢弃**，返回 `archive_check=not_performed`。适用于接受原始现场、
材料及交付物快照到期消失的使用者。需要先确认归档的场景继续使用 `archive cleanup`。
命令本身不安排定时运行；已有调度器可以按调用方指定周期运行这条命令。

预览只读，不拿排他锁、不写租约文件。实际删除复用已有 Windows 句柄绑定清理：核验根目录、
Attempt 标识、运行归属、停止事实、封存时间、保留期，再在排他租约内删除。运行中、停止未确认、
缺 seal、活跃/不可观察租约、`--hold` 均保留。损坏记录单独报告，无法读取或删除失败返回非零。
没有 record 的目录只报告；不会凭目录年龄清理。canonical record 中内嵌日志仍保留，旧文件路径
会指向已不存在的现场。再次使用相同 request_id 仍复用记录，不重新调用模型。

## 新任务定义存入 PostgreSQL

复用 `.runtime/config.json` 现有的命名 `release_stores` 绑定：

```json
{"release_stores":{"shared":{"database_url_env":"RUNTIME_TASK_DSN","schema":"runtime_definitions"}}}
```

DSN 只来自宿主环境，不写进定义/selection；绑定变量不得透传给 Provider 或声明的 MCP。
先由数据库 owner 执行 `task_definition_ddl("runtime_definitions", grant_role="runtime_app")`
返回的 SQL，放在同一个数据库事务中。运行命令不创建表、不扩大数据库权限。

```powershell
agent-runtime-registry register --root ROOT --store shared --bundle task.json --selection-out selection.json
agent-runtime-registry load --root ROOT --store shared --id TASK --version v1
agent-runtime-registry select --root ROOT --store shared --id TASK --version v1 --selection-out selection.json
agent-runtime-test-run --root ROOT --selection selection.json --input input.json --transport TRANSPORT --model MODEL --effort EFFORT
# 也可直接按命名 store 取定义
agent-runtime-test-run --root ROOT --task TASK --definition-store shared --version v1 --input input.json --transport TRANSPORT --model MODEL --effort EFFORT
```

`register-module` / `register-reviewer` 同样接受 `--store`。不传该参数时继续本地注册。
新 selection 包含 store 名称、任务名、版本和内容摘要，不绑定本机 root；另一个项目有同名绑定
即可读取，但必须匹配内容摘要。读不到或不匹配会报错，不回退到本地/旧版 PG 定义。

同版本同内容幂等，内容变化拒绝；并发冲突由主键处理。latest 指数据库当前可见记录中最大的
自增 registration_order，不按版本字符串排序，也不承诺事务提交先后。重新注册原版本不改变
latest。应用角色没有 UPDATE/DELETE/DDL 权限；owner 的维护权限不受 Runtime 管理。

## Provider 使用方式

`agent-runtime-inspect --providers` 无模型、无配置写入，返回 Runtime 支持的组合与原生命令规则。

| Provider | 原生项目 | command-permit | 默认 OS sandbox |
| --- | --- | --- | --- |
| Claude | code_change / mcp_data | 普通任务用 Claude Bash 规则，如 `python *`；native_project 沿用项目模式，不混入 per-call permit | 关闭 |
| Codex | code_change / mcp_data，host | 沿用宿主 execpolicy，不支持 per-call permit | 关闭；configured 是显式选择 |
| Antigravity | code_change，必须 native_project | 原生规则，如 `regex:^python make_proof\.py$`；未给 permit 时 command(*) 被拒绝 | 关闭 |

AGY 示例：`--project-directory PROJECT --native-project --command-permit 'regex:^python make_proof\.py$'`。
任务须为 code_change；模型与 effort 由调用方选择。该路径使用原生默认 agent，允许发现项目指令和
Skills；Runtime 不写项目的 `.agents/agents`，MCP/网络的现有限制继续保留。支持范围不代表三家
安全隔离等价；命令规则是原生语法，Runtime 不将 shell glob 改写成正则。

AGY 1.5.21 真测曾返回 `cache_read_tokens=16164 > input_tokens=14507`。原始 usage 保存在日志，
`usage_diagnostics` 指明矛盾；相关归一化输入计数留 null，输出计数仍保留，不把成功模型输出改判
为失败。官方只说明原生 usage 的计数及会话累计范围，不能据此猜测异常值的真实收费含义。
参见 [AGY headless 格式](https://antigravity.google/docs/cli/headless/)。

AGY MCP 的独立探测：1.5.21 直接拒绝 `--settings` 中的 `mcpServers`（unknown setting）。
本机 CLI help 没有单次 `--mcp-config`/strict inventory 参数。官方列出的配置来自全局、项目及
插件，见 [AGY 配置说明](https://antigravity.google/docs/settings)。本批不修改这些配置来模拟
单次连接选择，也不添加配置覆盖/恢复框架；`mcp_data` 仍在调用前明确拒绝。

## 验证证据

### dev3 候选：消费方需要的运行期证据

Samaya/elsai-eval 的实际验收要求促成以下小补充，当前尚未发布：

- `record.execution_parameter_sources`：四项 `transport_kind` / `model_id` /
  `reasoning_profile` / `run_timeout_seconds` 各自的 `{layer, file}`，layer 为
  `call`、`workflow`、`workspace` 或 `default`。在本次参数解析时生成，文件来源携带实际路径，
  call/default 的 file 为 null。值仍从 record 的 transport/model/effort 读取；超时上限新增
  `record.run_timeout_seconds`，表示解析出的本次调用预算，不是观测到的实际耗时。
- `record.configuration.mcp_connection_sha256`：连接名到 SHA-256 的映射，只包含本次选中的连接。
  摘要对象是 Runtime 最终交给 CLI 的**单个连接配置对象**，使用 UTF-8、ensure_ascii=False、
  sort_keys=True、separators=(",", ":") 的规范 JSON。Claude 对应 mcp.json 中该服务器的对象；
  Codex 对应最终 mcp_servers.NAME 对象，**包括 Runtime 强制的 enabled=true**。
  不包含 environment_keys 列表或其环境变量值；配置中的变量引用按声明字符串参与摘要。
  这证明 Runtime 传出的配置，不声称取得了 Provider 内部默认值或服务端完整配置。

普通 CLI 结果、canonical record、inspect 和归档 read 均保留这些字段；没有额外查询服务。
旧记录缺失时保持未知，重放不会追填证据。新字段不进入既有 request_id 请求指纹，
同一已完成请求仍返回其首次运行的原始事实。公共治理 runner 的适配属于治理调用方维护面，
Runtime 不恢复旧 Workflow Python API。

常规测试、隔离 PostgreSQL、真实 Provider 结果分别记在 `tests/real/RESULTS.md`。
首次 R20 暴露的计量失败与修复后的复测分别保留，不把历史失败改写成通过。
本批不更新共享安装，不更改中央 PG；部署门禁沿用 Batch 1–4 的要求。
