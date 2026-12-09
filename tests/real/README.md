# Real native CLI acceptance

These tests call installed, signed-in native Claude/Codex/Antigravity CLIs. They do
not replace the provider runner. Model calls can consume the account's normal usage.
All input data, project files, MCP servers and database schemas are synthetic and
scoped to the test. The regular pytest default remains tests/runtime.

```powershell
python -B -m pytest -v -rs tests/real -m real_smoke
python -B -m pytest -v -rs tests/real
```

There are 26 test functions / 53 parameterized cases: 23 smoke and 30 full.
For a subset, set AGENT_RUNTIME_REAL_PROVIDERS to comma-separated transport names.
AGENT_RUNTIME_REAL_EVIDENCE_DIR saves run records and real_summary.json.
Optional native executable overrides are AGENT_RUNTIME_CLAUDE_BIN,
AGENT_RUNTIME_CODEX_BIN and AGENT_RUNTIME_ANTIGRAVITY_BIN. Model/effort overrides are
listed in conftest.py. Use a complete test venv with the project test extras.
The Antigravity fixture now selects gemini-4-carbon-low / low, verified from this
host's current `agy models` catalogue; the former gemini-3.8-flash-low selection
was rejected during Batch 1 acceptance. Override the model explicitly when your
native catalogue differs. Runtime itself does not silently substitute models.

R-17 installs the built wheel and its declared dependencies in a fresh isolated venv
and runs the installed setup --smoke entry from outside the checkout for each CLI.
R-02 checks that real task progress is on stderr while stdout stays JSON.
R-18 runs a real file task while repeatedly querying the public local run list,
then checks final sealing, strict file/output proof and native tool evidence for
all three providers. Runtime tests separately exercise concurrent readers,
kernel lock release after a killed holder and unchanged records/lease files.
R-13 now deletes the local archive receipt, finds its run through PG metadata, and
uses archive_id for verified restore and owned-Attempt cleanup. This uses a real
native model and the public Python PostgreSQL store; CLI archive composition and
role/failure recovery are tested separately in tests/runtime/test_postgres_index.py.
R-19 uses the installed native-project CLI to generate and capture a declared file with
caller context, then uses the real PG store API to archive, lose the receipt, locate the
archive, clean the Attempt and restore the original snapshot after the project file changed.
R-22 checks explicit business environment delivery through both the Python API and
installed console entrypoint for Claude/Codex. It confirms native login first, calls
the public static check, and observes the actual CLI PID's OS environment during a
nonce run. Set AGENT_RUNTIME_EXPECT_PACKAGE_ROOT to the candidate venv's
`Lib/site-packages` and run pytest with that venv's Python; without that binding,
the console-entrypoint cases are explicitly unverified. Use the same package root
for the auth probe and execution. Values are never copied into the observation proof.
R-23 requires explicit `CLAUDE_CONFIG_DIR` and `CLAUDE_CODE_GIT_BASH_PATH` host
bindings and an installed package root. It checks setup login, actual CLI process
environment, the native init tool list and one permitted Bash script's output.
It does not switch accounts or attest an authenticated account identity.

Completed-run assertions now require saved `runtime_tool_trace_v2` and identical
public inspection. Claude initialization/modelUsage are compared to raw native
events inside the test harness; R-06 also checks the projected MCP server/tool,
request and status against the known task and the independently audited service.
The consumer product does not need to decode raw streams to use these facts.

The PostgreSQL cases require AGENT_RUNTIME_TEST_DATABASE_URL pointing to a dedicated
isolated test instance. They create and drop uniquely named schemas. They must not
be pointed at a business database. Missing prerequisites are UNVERIFIED, not passed.

All ordinary calls exercise the product's default: no OS sandbox. Native project
context is independently selected. No test switches to host mode merely to repair
a failed default call; host is the API/CLI default for every preset.

The process-tree tests capture native creation times and only clean the exact
observed processes. A timeout that never reaches the grandchild is UNVERIFIED.
An invalid-model call that only times out is not counted as a fast-exit pass.
Teardown failures override a call-phase pass in the summary.

Antigravity command-permit coverage uses a native regex matching one exact command;
it does not assume shell wildcard syntax. Nonce, script execution, file content,
MCP server audit and structured output assertions remain strict.

For the command-policy regression, run:

```powershell
python -B -m pytest -v -rs tests/real -k 'r03 or r04 or r05 or r06 or r07 or r12 or r15 or r16'
```

This selects 23 cases, including file-only tasks, explicitly permitted commands,
native project defaults and environment handling. It does not rerun the 15 other
cases from the original full acceptance run.

See RESULTS.md for the tested commit, environment and latest results. Raw private
records are retained under the explicitly selected evidence directory, not shipped
in the Runtime wheel.
