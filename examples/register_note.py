"""Register a small task; execute it separately with agent-runtime-test-run."""
import argparse
from pathlib import Path

from agent_runtime import TaskDefinition, register_task


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    args = parser.parse_args()
    task = TaskDefinition("summarize_note", "v1", "Summarize the supplied text in one sentence.",
        {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"], "additionalProperties": False},
        {"type": "object", "properties": {"summary": {"type": "string"}}, "required": ["summary"], "additionalProperties": False})
    print(register_task(args.root, task)["selection"])


if __name__ == "__main__":
    main()
