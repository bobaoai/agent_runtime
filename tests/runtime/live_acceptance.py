"""Explicit live checks; never collected by pytest and never inspect business data.

Pass --root for synthetic test projects and optionally --cli-path/--model.
The marker is learned from a material file or local MCP tool, never from the schema.
"""
import argparse
import json
from pathlib import Path
import sys
import uuid

from agent_runtime import TaskDefinition, run_task, setup_runtime
from agent_runtime.definitions import json_bytes


def text(path):
    if not path.is_file():
        return None
    body = path.read_bytes()
    return body.decode("utf-16" if body.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig").strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("transport", choices=("claude_cli", "codex_cli", "antigravity_cli"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--cli-path")
    parser.add_argument("--model")
    parser.add_argument("--effort")
    args = parser.parse_args()
    transport = args.transport
    defaults = {"claude_cli": ("claude-sonnet-5-5", "high"), "codex_cli": ("gpt-6-astra", "high"),
                "antigravity_cli": ("gemini-4-carbon-low", "low")}
    base = args.root.resolve() / transport / ("case_" + uuid.uuid4().hex[:12])
    base.mkdir(parents=True)
    marker = "marker_" + uuid.uuid4().hex[:12]
    suffix = "_skill_" + uuid.uuid4().hex[:8]
    schema = {"type": "object", "properties": {"value": {"type": "string",
        "description": "The exact plain marker text. Do not wrap it in JSON or include JSON syntax in this string."}},
        "required": ["value"], "additionalProperties": False}
    options = dict(transport=transport, model=args.model or defaults[transport][0],
                   effort=args.effort or defaults[transport][1], timeout=120, cli_path=args.cli_path)
    if transport == "antigravity_cli":
        material = base / "source"
        material.mkdir()
        (material / "note.txt").write_text(marker, encoding="utf-8")
        task = TaskDefinition("file_acceptance", "v1",
            "Read note.txt from materials_directory. Write its exact text to copy.txt in working_directory. "
            "Set the native structured output's value field to that plain text. Do not serialize a JSON object into value.",
            {"type": "object"}, schema, preset="file_review")
        record = run_task(base / "host", task, {}, **options, material_root=material, materials=None)
        proof = Path(record["attempt_workspaces"][0]["workspace_path"]) / "scratch/copy.txt"
        expected, calls = marker, []
    else:
        project = base / "project"
        project.mkdir()
        instructions = "Use this project's local-proof skill. Fill the final structured-output field as that skill specifies. Do not access unrelated services.\n"
        for name in ("AGENTS.md", "CLAUDE.md"):
            (project / name).write_text(instructions, encoding="utf-8")
        skill = ("---\nname: local-proof\ndescription: Produce the local proof using the selected MCP service.\n---\n"
                 "Call the probe MCP read_marker tool. Append " + suffix + " to its returned value. "
                 "Write the combined plain text to proof.txt in the project. Set the final native structured output's "
                 "value field to the same plain text. Never put a serialized JSON object in value. Do not guess the MCP marker.\n")
        for host in (".agents", ".claude"):
            folder = project / host / "skills/local-proof"
            folder.mkdir(parents=True)
            (folder / "SKILL.md").write_text(skill, encoding="utf-8")
        root = base / "host"
        setup_runtime(root)
        audit = base / "mcp_audit.jsonl"
        native = {"command": sys.executable, "args": [str(Path(__file__).parent / "fixtures/mcp_server.py"),
                   "--value", marker, "--audit", str(audit)]}
        native.update({"type": "stdio"} if transport == "claude_cli" else {"default_tools_approval_mode": "approve"})
        (root / ".runtime/config.json").write_bytes(json_bytes({"mcp_servers": {
            transport: {"probe": {"config": native, "environment_keys": []}}}}))
        task = TaskDefinition("native_acceptance", "v1",
            "Complete the local proof task following the project instructions. Fill the native structured output "
            "value field with the plain combined marker, not a JSON-encoded string.", {"type": "object"}, schema,
            preset="mcp_data", mcp_connections=("probe",))
        record = run_task(root, task, {}, **options, project_directory=project, native_project=True,
                          codex_execution_mode="host" if transport == "codex_cli" else None)
        expected, proof = marker + suffix, project / "proof.txt"
        calls = [json.loads(line) for line in audit.read_text().splitlines()] if audit.exists() else []
    passed = (record["status"] == "completed" and record["output"] == {"value": expected} and text(proof) == expected
              and (transport == "antigravity_cli" or any(row.get("tool") == "read_marker" and row.get("value") == marker for row in calls)))
    summary = {"transport": transport, "acceptance_passed": bool(passed), "status": record["status"],
               "failure_detail": record["failure_detail"], "record_path": record["record_path"],
               "file_verified": text(proof) == expected, "mcp_calls": len(calls), "usage": record.get("usage")}
    (base / "summary.json").write_bytes(json_bytes(summary))
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
