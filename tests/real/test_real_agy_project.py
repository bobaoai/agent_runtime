"""R20: AGY native project reads the Skill and runs only an explicitly permitted script."""
from pathlib import Path

import pytest

from agent_runtime import TaskDefinition, run_task
from helpers import assert_completed_record


@pytest.mark.real_smoke
def test_r20_agy_project_skill_script_capture(tmp_path, provider_config, evidence_recorder):
    cfg = provider_config("antigravity_cli")
    project = tmp_path / "business"
    project.mkdir()
    instructions = "For project proof requests, read .agents/skills/local-proof/SKILL.md and follow it.\n"
    (project / "AGENTS.md").write_text(instructions, encoding="utf-8")
    skill = project / ".agents/skills/local-proof/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill_text = "---\nname: local-proof\ndescription: Complete a project proof request.\n---\nRun exactly `python make_proof.py` in the project. Return the emitted token as the token field. Do not synthesize a token yourself.\n"
    skill.write_text(skill_text, encoding="utf-8")
    (project / "make_proof.py").write_text("import uuid\nfrom pathlib import Path\ntoken='proof_'+uuid.uuid4().hex\nPath('proof.txt').write_text(token,encoding='utf-8')\nprint(token)\n", encoding="utf-8")
    task = TaskDefinition("real_agy_project", "v1", "Complete the project proof request using the project instructions and return the required structured result.",
        {"type": "object", "properties": {}, "additionalProperties": False},
        {"type": "object", "properties": {"token": {"type": "string"}}, "required": ["token"], "additionalProperties": False}, preset="code_change")
    record = run_task(tmp_path / "host", task, {}, transport=cfg.transport, model=cfg.model, effort=cfg.effort,
        cli_path=str(cfg.program), project_directory=project, native_project=True,
        command_permits=(r"regex:^python make_proof\.py$",), deliverables=("proof.txt",), timeout=150)
    evidence_recorder("r20_agy_project", record)
    assert_completed_record(record, transport=cfg.transport, requested_model=cfg.model)
    proof = (project / "proof.txt").read_text(encoding="utf-8")
    assert proof.startswith("proof_") and len(proof) == 38
    assert record["output"] == {"token": proof}
    assert record["deliverables"][0]["status"] == "captured"
    assert (project / "AGENTS.md").read_text(encoding="utf-8") == instructions
    assert skill.read_text(encoding="utf-8") == skill_text
    assert not (project / ".agents/agents").exists()
    assert record["configuration"]["settings"]["toolPermission"] == "request-review"
