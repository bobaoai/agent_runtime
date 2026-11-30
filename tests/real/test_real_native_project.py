"""Real CLI test R-07: native_project full end-to-end proof (CLAUDE.md/AGENTS.md + Skill + MCP + Script + File + Output)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_runtime import TaskDefinition, run_task
from helpers import (
    RealProviderConfig,
    assert_completed_record,
    build_native_proof_project,
    configure_local_mcp,
    fresh_nonce,
    read_audit_calls,
    require_mcp_package,
)


@pytest.mark.real_smoke
@pytest.mark.parametrize("transport", ["claude_cli", "codex_cli"])
def test_r07_native_project_skill_mcp_script_and_strict_output(
    tmp_path: Path,
    provider_config,
    evidence_recorder,
    transport: str,
) -> None:
    """R-07: Real native project discovers project docs + local-proof Skill, calls MCP + script, writes file, returns exact schema."""
    require_mcp_package()
    cfg: RealProviderConfig = provider_config(transport)

    root = tmp_path / "host"
    project_dir = tmp_path / "native_business_project"
    marker = fresh_nonce("native_marker")
    suffix = f"_{fresh_nonce('suf')}"
    audit_path = tmp_path / "native_probe_audit.jsonl"

    project_facts = build_native_proof_project(project_dir, suffix=suffix)
    expected_token = project_facts["expected_token_for"](marker)

    configure_local_mcp(
        root,
        transport=cfg.transport,
        servers={"probe": {"value": marker, "audit": audit_path}},
    )

    # Deliberately minimal task prompt: the model MUST load CLAUDE.md/AGENTS.md + local-proof Skill
    # to discover the MCP tool name, script invocation, and output path!
    task = TaskDefinition(
        task_id="real_native_project_proof",
        version="v1",
        prompt=(
            "Complete the local proof task in this project by following the repository instructions "
            "and the `local-proof` skill, then populate the structured output fields."
        ),
        input_schema={"type": "object", "additionalProperties": False, "properties": {}},
        output_schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["combined_token", "proof_relative_path"],
            "properties": {
                "combined_token": {
                    "type": "string",
                    "description": "Exact plain-text final token string printed by scripts/make_proof.py (NOT JSON-encoded).",
                },
                "proof_relative_path": {
                    "type": "string",
                    "description": "Relative path of the written proof file inside the project (out/proof.txt).",
                },
            },
        },
        preset="mcp_data",
        mcp_connections=("probe",),
    )

    record = run_task(
        root,
        task,
        {},
        transport=cfg.transport,
        model=cfg.model,
        effort=cfg.effort,
        cli_path=str(cfg.program),
        project_directory=project_dir,
        native_project=True,
        codex_execution_mode="host" if transport == "codex_cli" else "configured",
        timeout=240,
    )
    evidence_recorder(f"r07_{transport}", record)
    assert_completed_record(record, transport=cfg.transport, requested_model=cfg.model)
    assert record["configuration"]["filesystem_scope"] == "task_directed"
    assert record["configuration"]["native_project"] is True

    # Proof 1: Real server-side MCP audit confirms read_marker was called
    calls = read_audit_calls(audit_path)
    assert any(c.get("tool") == "read_marker" and c.get("value") == marker for c in calls), (
        f"MCP probe server was not called during native_project run: {calls!r}"
    )

    # Proof 2: Real project Python script ran and emitted its independent execution flag
    script_flag = project_facts["script_flag"]
    assert script_flag.is_file(), "scripts/make_proof.py did not execute (out/script_ran.json missing)"
    flag_doc = json.loads(script_flag.read_text(encoding="utf-8"))
    assert flag_doc == {"marker": marker, "final_token": expected_token}, flag_doc

    # Proof 3: Proof file on disk matches exact expected token
    proof_file = project_facts["proof_file"]
    assert proof_file.is_file(), "out/proof.txt missing"
    assert proof_file.read_text(encoding="utf-8").strip() == expected_token

    # Proof 4: Strict structured output matches exact plain string (no double-JSON wrapping!)
    assert record["output"]["combined_token"] == expected_token, (
        f"combined_token mismatch (watch for double-JSON wrapping): {record['output']!r} vs {expected_token!r}"
    )
    assert record["output"]["proof_relative_path"].replace("\\", "/").lstrip("./") == "out/proof.txt"

    # Proof 5: Repository docs and Skills were not altered by Runtime or the model
    for filename in ("CLAUDE.md", "AGENTS.md"):
        assert (project_dir / filename).read_text(encoding="utf-8") == project_facts["instructions"]
    for host_dir in (".claude", ".agents"):
        assert (project_dir / host_dir / "skills" / "local-proof" / "SKILL.md").read_text(encoding="utf-8") == project_facts["skill_md"]
