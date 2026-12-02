---
name: agent-runtime-test-run
description: 运行指定的 Agent Runtime 任务，保留并检查输出、日志和停止事实；按用户请求保存或读取已有 PostgreSQL 运行归档。
metadata:
  skill_class: primary_agent_development
  primary_agent_entry_role: operator
  runtime_distribution: agent-runtime-core
---

# 执行和检查任务

用已注册定义和用户提供的 JSON 输入执行：
`agent-runtime-test-run --root ROOT --selection SELECTION --input INPUT --transport TRANSPORT
--model MODEL --effort EFFORT --run-timeout-seconds SECONDS --record-out RECORD`

已有调用可继续用 `--workflow NAME --version VERSION`。需要业务文件时传
`--material-root DIR --material FILE`，或明确选择 `--all-materials`。
项目预设传 `--project-directory PROJECT`；原生项目上下文另加 `--native-project`，
所有 preset 默认使用无 OS sandbox 的宿主权限；Codex 默认 host，无需额外切换。
仅调用者明确传入 `--codex-execution-mode configured` 才选择 Codex sandbox。

长任务可加 `--progress`，向 stderr 显示 PID、耗时和输出字节数；stdout 仍是结果 JSON。
进度不包含工具参数或原始日志正文，未显示更新不代表模型没有推进；以最终记录为准。

项目任务要保留交付文件时，明确重复 `--deliverable 项目内相对路径`；默认最多 64 个文件，
单文件 64 MiB、合计 256 MiB。`--context-tag KEY=VALUE` 只记录调用方声明的非秘密标签。
检查 deliverables 中每项状态；采集失败不覆盖模型结果，但 CLI 返回非零并阻止自动清理。
快照在停止后逐文件采集，复用现有 archive；不复制整个项目，不把恢复文件写回项目原件。

`--request-id ID` 对同一请求复用已保存的终态；改变输入或配置时不能复用该 ID。
已有运行结果未知或停止未确认时，Runtime 会拒绝自动再执行。先用记录检查，
只有用户意图明确需要重新执行时才用新请求，不能为了让命令成功而换 ID。

检查：`agent-runtime-inspect --test-run-record RECORD --view output` 或 `--view log`。
找已有运行：`agent-runtime-inspect --list --root ROOT --task TASK --limit 20`。
看原生工具调用：`agent-runtime-inspect --record RECORD --view tools`；归档 read 也支持 `--view tools`。
列表不修改状态。`lease_held` 只表示租约被占用；`lease_available_unknown_outcome` 仍是结果未知，
不能据此重跑。旧记录不探测租约。工具错误不等于权限拒绝，缺失或截断证据按视图标记报告。
报告实际技术状态、输出和已知日志缺口，业务质量按任务所属标准判断。
Windows 调用自己的后台进程随调用结束，持久服务应由项目的宿主设施维护。

根目录已配置 run_archive 时，可按请求执行：
- `agent-runtime-archive save --root ROOT --record RECORD --receipt-out RECEIPT`
- `agent-runtime-archive read --root ROOT --receipt RECEIPT --view log`
- 清理请求先用 `cleanup --root ROOT --receipt RECEIPT --query` 核对集合，再执行已获授权的清理。

历史查找用 `agent-runtime-archive list --root ROOT --task TASK --latest-per-run`；
拿到 archive_id 后，read/cleanup 可用 `--archive-id ID`，不依赖本地 receipt 文件。
新查询列需要数据库 owner 执行 `run_archive_upgrade_ddl`；普通命令不执行 DDL。
用户要求执行后归档时，在 test-run 加 `--archive`，需要清理再加 `--archive-cleanup`。
静态 run_archive 配置缺失会在模型调用前拒绝。取消运行不自动归档或清理；要保存取消记录，
使用 recovery 给出的独立 archive save 命令。receipt_path 为 null 时不要假定回执已落盘。
返回的 run、archive、cleanup 分别报告，不把归档失败说成模型失败。按 recovery 中的
纯存储命令核查；readback_failed 先读原 receipt，未知提交先按 run_id/ archive_id 查询，
不要为了补归档重新调用模型。`--latest-per-run` 仅对已知 run_id 去重，老记录不猜身份。

归档和任务结果分别报告。清理仅限核验归属、停止和归档读回的 Runtime 现场；
不删除业务项目、业务数据库或别人的运行文件。用户已明确授权的操作不重复索取确认。

调用方明确接受本地现场到期丢弃时，可使用 `agent-runtime-inspect --discard-local --root ROOT
--retention-seconds SECONDS` 预览，执行加 `--apply`，可选 `--task TASK` / `--hold`。
此政策不查 PG、不证明已归档；只删除已停止、封存且过期的自有 Attempt，保留运行记录和项目。
需要先验证归档时继续用 archive cleanup。Runtime 不创建后台定时任务。
AGY 日志若有 usage_diagnostics，相关 null 输入计数表示无法可靠换算，不视为零 token。
