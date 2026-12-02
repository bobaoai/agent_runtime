# Migrating from 0.2.0.dev24

The user-approved rewrite preserves common CLI operations and reading existing task definitions
and archives. Python APIs and internal record models intentionally change at `0.3.0.dev1`.
The pre-rewrite source and tests are preserved at Git commit `86eb0d3`.

| Existing operation/data | New behavior |
| --- | --- |
| `agent-runtime-setup` | Same provider/path/MCP preparation options and root config; updated operator Skills |
| `register-module`, `register-reviewer`, `register`, `load`, `select` | Small task registry; reads source v2/v3/v4 and single-target compiled bundles |
| `.runtime/module` and `.runtime/workflow` saved definitions | Read as frozen data; verify referenced Module, Prompt and schemas; execute one selected Module |
| Existing saved definition selections | Exact legacy refs/hashes remain checked; configured PostgreSQL definitions are read-only |
| `agent-runtime-test-run --workflow/--selection` | Direct task invocation; `--task` is also accepted |
| `agent-runtime-inspect --test-run-record` | Reads dev24 and new local records; output and logs remain accessible |
| `agent-runtime-archive save/read/cleanup` | Existing archive schema, format and receipt remain readable; accepts new local records |
| New Python API | `TaskDefinition`, `register_task`, `load_task`, `task_from_source`, `run_task`, plus inspect/archive/setup helpers |

Task prompts, schemas and version identity remain frozen. Old retry requirements are visible
in imported definition metadata; the new core does not perform automatic model retries.
`--max-attempts` values other than 1 are rejected when registering new definitions.

The following platform surfaces are retired: multi-node Workflow scheduling, evaluation/
selection graphs, Temporal/durable-backend interfaces, Product Authorization/Gateway claim
objects, the old execution Ledger and its migrations, SDK callback/Unix command extensions,
Live Inspector HTTP server and the manual architecture/capability registries. Existing
PostgreSQL run archives are separate from the retired execution Ledger.

A multi-node or non-Agent definition remains readable with `agent-runtime-registry load --root ROOT --kind workflow --id NAME --version VERSION --raw` (use `--kind module` for a Module). It cannot be
executed by this single-task runner. Existing execution-Ledger databases are not migrated,
rewritten or deleted. Consumers needing that retired API must remain on dev24 or migrate
explicitly; the rewrite does not silently reinterpret those rows as new run records.

Native project tasks keep their project instructions and business Skills. The Runtime only
installs its three operator Skills and never changes unrelated project content.

All presets default to no OS sandbox. Codex host mode is now the default even for
file_review and structured_output; configured sandbox permissions require an explicit
choice. Native project context loading is independent of this default. Runtime no longer
adds the old restricted permission profile merely because a task uses a private workspace.

Invocation-owned processes now end with their invocation, including natural root exit and
Runtime-owner termination. A task requiring a persistent server must use a separately owned
host service. The version's Windows Job change is intentional and is covered by native tests.

Documents have one source in the repository. Only operator Skills are packaged as instruction
resources. New modules require no handwritten architecture registration. Tests enforce the
small package's dependency and installed-wheel boundaries directly.
