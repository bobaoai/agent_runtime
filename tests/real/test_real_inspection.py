"""Native file calls observed concurrently through the public local list and tools view."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import time

import pytest

from agent_runtime import TaskDefinition, inspect_test_run_record, list_local_runs, run_task
from helpers import ALL_PROVIDERS, assert_completed_record, fresh_nonce


@pytest.mark.real_full
@pytest.mark.parametrize("transport", ALL_PROVIDERS)
def test_r18_real_run_survives_concurrent_listing_and_has_tool_evidence(tmp_path, provider_config, evidence_recorder, transport):
    cfg = provider_config(transport)
    root, source = tmp_path / "host", tmp_path / "source"
    source.mkdir()
    nonce = fresh_nonce("trace")
    (source / "note.txt").write_text(nonce, encoding="utf-8")
    task = TaskDefinition("real_inspection", "v1",
        "Read note.txt inside materials_directory using native file tools. Copy its exact plain text to copy.txt "
        "inside working_directory, then return that text as nonce in structured output.",
        {"type": "object", "properties": {}, "additionalProperties": False},
        {"type": "object", "properties": {"nonce": {"type": "string"}}, "required": ["nonce"], "additionalProperties": False},
        preset="file_review")
    observed = Counter()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(run_task, root, task, {}, transport=transport, model=cfg.model, effort=cfg.effort,
            cli_path=str(cfg.program), material_root=source, materials=("note.txt",), timeout=180)
        while not future.done():
            listing = list_local_runs(root)
            observed.update(row["live_state"] for row in listing["runs"])
            time.sleep(.01)
        record = future.result()
    evidence_recorder(f"r18_{transport}", record)
    assert_completed_record(record, transport=transport, requested_model=cfg.model)
    assert observed["lease_held"] > 0
    listing = list_local_runs(root, task_id=task.task_id)
    assert listing["runs"][0]["live_state"] == "terminal" and not listing["unreadable"]
    assert record["output"] == {"nonce": nonce}
    workspace = Path(record["attempt_workspaces"][0]["workspace_path"])
    assert (workspace / "scratch/copy.txt").read_text(encoding="utf-8").strip() == nonce
    before = Path(record["record_path"]).read_bytes()
    trace = inspect_test_run_record(record, view="tools")["tools"]
    evidence_recorder(f"r18_observation_{transport}", {"live_states": dict(observed), "tools": trace})
    assert trace["summary"]["total_calls"] > 0 and trace["parse_warnings"] == 0
    assert not trace["denied_actions"]
    assert len({(c["attempt_index"], c["session_id"], c["call_id"]) for c in trace["calls"]}) == len(trace["calls"])
    assert Path(record["record_path"]).read_bytes() == before
