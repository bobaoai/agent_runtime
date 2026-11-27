---
name: agent-runtime-task-data
description: Read and write this task's business data in the PostgreSQL database and schema the host assigned to it, through the agent-runtime-task-db command named in the prompt's "Runtime Task Database" section. Use for task tables and rows the task asks you to store or query; not for Runtime run logs or archives, credentials, database roles or other schemas.
metadata:
  skill_class: primary_agent_development
  primary_agent_entry_role: task_agent
  primary_agent_entry_subject: runtime_task_database
  first_authority_ref: agent_runtime/design_contract/agent_runtime_08_agent_execution_adapter_contract.md
  runtime_distribution: agent-runtime-core
---

# Task data in PostgreSQL

The prompt's **Runtime Task Database** section gives `command` (an exact argv prefix), `database` and
`schema`. The host owns that schema and your database role's privileges; Runtime adds no permission. If
the section is absent, this call has no task database; do not look for connection details elsewhere.

## Run SQL

1. Write the SQL to a UTF-8 file, for example in your temporary folder (`TMPDIR`/`TEMP`).
2. Run `command` followed by `--sql-file FILE`, plus `--params-file FILE` when the statement has
   placeholders. Quote each argv element for your shell (in PowerShell start with `&`).
3. Read the JSON it prints. Exit 0 means everything was committed.

Each run is one new connection and one transaction: every statement succeeds and is committed, or the
whole file is rolled back. The command manages that transaction, so the file needs no `BEGIN`, `COMMIT` or
`ROLLBACK`. Data you commit stays after this call; nothing is cleaned up for you.

- Name tables `schema.table` (the schema from the section). Unqualified names also resolve to that schema.
- Create only the tables the task asks for, with `CREATE TABLE IF NOT EXISTS` when a later run may repeat it.
- Without a parameter file, a file may hold several statements separated by `;`.
- With a parameter file, the file holds one statement. A JSON array fills `%s` placeholders in order; a
  JSON object fills `%(name)s` placeholders. Values are bound by the database driver, never pasted into the
  SQL text, so put data (including text from MCP results) in the parameter file. Write a literal `%` as `%%`.
- A JSON object value, or an array holding objects, is sent as `jsonb`; an array of plain values as a
  PostgreSQL array. Add a cast such as `%s::numeric` or `%s::date` where the column type needs it.
- For many rows, pass them as one array of objects and expand it in SQL, for example
  `INSERT INTO schema.prices (symbol, close) SELECT symbol, close FROM jsonb_to_recordset(%(rows)s) AS r(symbol text, close numeric)`
  with the parameter file `{"rows": [{"symbol": "...", "close": 1.5}, ...]}`.

## Read the result

`results` has one entry per statement: `status` (the server's command tag, such as `INSERT 0 3`),
`rowcount`, and for statements that return rows `columns` and `rows` (lists of values). Numeric values come
back as exact text, dates and times as ISO 8601 text, `bytea` as `{"base64": ...}`, `json`/`jsonb` as JSON.

To confirm a write, run a separate `SELECT` afterwards (a new call, so a new connection) and report what
that readback returned.

## Errors

Exit 1 prints one JSON object on stderr and commits nothing:

- `TaskDatabaseCredentialError` with `error_code` (for example `LOGIN_REQUIRED`): the host's credential
  service needs attention. Stop and report it; you cannot fix it.
- `TaskDatabaseConnectionError` with `sqlstate` (`28P01`/`28000` login refused, `3D000` database missing,
  none: server unreachable): report it; do not retry in a loop.
- A statement error has `sqlstate`, `message`, `detail` and `hint` from the server. `42P01` (missing table)
  and `42703` (missing column) are usually your SQL; `42501` (permission denied) means the host did not
  grant that action in this schema: do not try other schemas, roles or connection methods.
