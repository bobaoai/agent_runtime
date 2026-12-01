"""Read frozen dev24 definitions as data, without restoring its execution model."""
from __future__ import annotations
import json
import os
import re

from .definitions import TaskDefinition, digest, json_bytes


def read_legacy_task(document: dict) -> TaskDefinition:
    """Convert a frozen dev24 ``local_runtime_registration_v1`` bundle into a validated ``TaskDefinition``.

    Verifies every referenced release hash (workflow, module, prompt body, input/output
    schemas) and refuses multi-node Workflows. Read-only; performs no migration.
    """
    if document.get("schema_version") != "local_runtime_registration_v1":
        raise ValueError("unsupported legacy registration format")
    bundle = document["bundle"]

    def release(family, ref, expected=None):
        rows = [row for row in bundle.get(family, []) if row.get("release_ref") == ref]
        if len(rows) != 1:
            raise ValueError(f"legacy definition has no unique {family} dependency")
        row = rows[0]
        actual = digest(json_bytes({k: v for k, v in row.items() if k != "release_sha256"}))
        if actual != row["release_sha256"] or (expected is not None and expected != actual):
            raise ValueError("legacy release content hash mismatch")
        return row

    metadata = {"legacy_format": document["schema_version"]}
    if document["kind"] == "workflow":
        workflow = release("workflows", document["release_ref"], document["release_sha256"])
        nodes = workflow["nodes"]
        if len(nodes) != 1 or not nodes[0].get("module_release_ref"):
            raise ValueError("this definition is a multi-node Workflow; the task runner executes one Module")
        module = release("modules", nodes[0]["module_release_ref"], nodes[0]["module_release_sha256"])
        metadata.update(workflow_release_ref=workflow["release_ref"], workflow_release_sha256=workflow["release_sha256"])
    elif document["kind"] == "module":
        module = release("modules", document["release_ref"], document["release_sha256"])
    else:
        raise ValueError("legacy definition kind must be module or workflow")
    metadata.update(module_id=module["module_id"], module_release_ref=module["release_ref"], module_release_sha256=module["release_sha256"])
    prompt = release("prompt_bundles", module["prompt_bundle_ref"], module["prompt_bundle_sha256"])
    text = prompt["compiled_static_body"]
    if digest(text.encode("utf-8")) != prompt["compiled_static_body_sha256"]:
        raise ValueError("legacy prompt bytes differ from their declared hash")

    def schema(direction):
        rows = [row for row in bundle["schema_assets"] if row["release_ref"] == module[direction + "_schema_ref"]]
        if len(rows) != 1:
            raise ValueError("legacy schema dependency is absent or duplicated")
        row = release("schema_assets", rows[0]["release_ref"])
        raw = row["canonical_schema_json"].encode("utf-8")
        if digest(raw) != row["schema_sha256"] or row["schema_sha256"] != module[direction + "_schema_sha256"]:
            raise ValueError("legacy schema content hash mismatch")
        return json.loads(raw)

    req = module.get("execution_requirements") or module.get("reviewer_defaults") or {}
    if not req:
        profiles = bundle.get("execution_profiles", [])
        if len(profiles) != 1:
            raise ValueError("legacy task has no unambiguous execution requirements")
        req = profiles[0]
    workspace = req.get("attempt_workspace_policy", "none")
    connections = tuple(name[5:] for name in req.get("tool_policy", []) if name.startswith("mcp__"))
    preset = "mcp_data" if connections else "code_change" if workspace == "explicit_project_read_write" else "file_review" if workspace == "own_draft_read_write" else "structured_output"
    metadata["legacy_requirements"] = req
    task = TaskDefinition(document["subject_id"], document["version"], text, schema("input"), schema("output"),
                          preset, connections, req.get("output_constraint_mode", "native_structured_output"), metadata)
    task.validate()
    return task


def load_postgres_task(root, selection, *, database_url_env=None, schema=None):
    """Read a legacy dependency set in one read-only snapshot; never migrate it."""
    from .foundation.foundation_environment_setup import load_runtime_config
    config = load_runtime_config(root)
    if selection.get("release_store"):
        binding = config["release_stores"][selection["release_store"]]
        database_url_env, schema = binding["database_url_env"], binding["schema"]
    if not schema or not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", schema):
        raise ValueError("invalid PostgreSQL release schema")
    if not database_url_env or database_url_env not in os.environ:
        raise ValueError("release database environment variable is not configured")
    from .providers import ENVIRONMENT_KEYS
    from .invocation.invocation_host_platform_selection import HOST_PLATFORM
    forwarded = HOST_PLATFORM.provider_environment(os.environ, ENVIRONMENT_KEYS | {"CODEX_HOME", "CODEX_CA_CERTIFICATE"})
    forwarded_names = {key.upper() for key in forwarded}
    forwarded_names.update(key.upper() for entries in config.get("mcp_servers", {}).values()
                           for entry in entries.values() for key in entry["environment_keys"])
    if database_url_env.upper() in forwarded_names:
        raise ValueError("release database variable must not be forwarded to Provider processes")
    if not selection.get("workflow_release_sha256"):
        raise ValueError("PostgreSQL selection requires an exact Workflow content hash")
    import psycopg
    families = {"modules": "runtime_module_release", "workflows": "workflow_release", "schema_assets": "schema_asset_release",
                "prompt_bundles": "prompt_bundle_release", "execution_profiles": "execution_profile_release"}
    with psycopg.connect(os.environ[database_url_env], connect_timeout=8,
                         options="-c client_encoding=UTF8 -c timezone=UTC") as connection:
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            bundle = {}
            for family, table in families.items():
                cursor.execute(f"SELECT payload FROM {schema}.{table}")
                bundle[family] = [row[0] for row in cursor.fetchall()]
    workflow = next((row for row in bundle["workflows"] if row["release_ref"] == selection["workflow_release_ref"]), None)
    if workflow is None:
        raise KeyError("selected Workflow release was not found")
    return read_legacy_task({"schema_version": "local_runtime_registration_v1", "kind": "workflow", "bundle": bundle,
        "subject_id": workflow["workflow_id"], "version": workflow["workflow_version"],
        "release_ref": selection["workflow_release_ref"], "release_sha256": selection["workflow_release_sha256"]})
