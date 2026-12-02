请使用原生文件工具阅读 `materials_directory` 中的 `release_notes.md`，然后完成以下两件事：

1. 在 `working_directory`（即 scratch 目录）写入一份名为 `review_checklist.md` 的 UTF-8（无 BOM）中文核查清单，列出这份发布说明中的版本编号与所有风险项。
2. 返回严格符合输出 Schema 的结构化 JSON：
   - `release_tag`：必须与材料中的版本编号完全一致（纯文本）；
   - `risk_count`：材料中列出的风险项数量（整数）；
   - `checklist_file`：写入的文件名，固定为 `"review_checklist.md"`；
   - `verdict`：若存在阻断风险返回 `"needs_action"`，否则返回 `"ready"`。

请直接使用原生文件读写工具，不要执行 shell 命令。
