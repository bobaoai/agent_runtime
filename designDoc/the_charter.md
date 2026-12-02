# Agent Runtime product boundary

This product runs versioned tasks through native Windows CLIs and keeps their results and evidence.

It owns task registration/version identity, invocation preparation and lifetime, output-schema
validation, local run records, inspection and optional PostgreSQL run archives. It supports native
projects with their own instructions, Skills, Python environment and selected MCP connections.

Task owners supply business instructions, input/output meaning and acceptance criteria. Providers
own model execution, internal tools, login and service authorization. Projects own their files and
business database schemas. Runtime cleanup applies only to its own recorded execution folders.

Internal code passes ordinary objects and IDs. Hashes identify immutable task definitions and
content bytes; internal authority, receipt and claim hash chains are not part of this product.
Timestamps record observations and execution time. Repeated requests reuse recorded outcomes;
a new wall-clock reading does not create a new execution identity.

A call has one selected definition and one CLI invocation. Timeout, cancellation, exit, valid
output, record persistence and archive verification remain distinct observable facts. Unknown
external effects are not automatically repeated. There is no distributed scheduler or product
authorization policy in the core.

Common CLI operations and old task/archive readability are covered by behavior tests. Historical
platform design contracts and retired APIs are available at the pre-rewrite Git snapshot. Current
commands, migration boundaries and implementation verification are documented in README.md,
MIGRATION.md and REWRITE.md.
