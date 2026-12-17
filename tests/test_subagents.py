"""Integration tests for volt_extensions.subagents (isolation, depth caps, cancellation, session lineage)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from minisweagent.harness.sessions import SessionManager
from minisweagent.models.test_models import DeterministicToolcallModel, make_toolcall_output
from volt import CancelToken, create_session

from volt_extensions.subagents import EXTENSION as SUBAGENTS_EXT


def test_subagent_scout_isolation_lineage_and_summary(tmp_path: Path):
    target_file = tmp_path / "module.py"
    target_file.write_text("VOLTAGE = 42\n", encoding="utf-8")
    sessions_dir = tmp_path / "sessions"
    observed_calls: list[str] = []

    def model_factory(*, role: str, task: str, parent_agent: Any) -> DeterministicToolcallModel:
        assert role == "scout"
        assert "VOLTAGE" in task or "module.py" in task
        observed_calls.append(role)
        return DeterministicToolcallModel(
            outputs=[
                make_toolcall_output(
                    "inspect module",
                    [{"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}],
                    [{"tool_name": "read_file", "arguments": {"path": "module.py"}, "tool_call_id": "c1"}],
                ),
                # Disallowed mutating write_file in read-only scout role
                make_toolcall_output(
                    "disallowed write",
                    [{"id": "c2", "type": "function", "function": {"name": "write_file", "arguments": "{}"}}],
                    [{"tool_name": "write_file", "arguments": {"path": "bad.txt", "content": "x"}, "tool_call_id": "c2"}],
                ),
                # Disallowed bash in read-only scout role
                make_toolcall_output(
                    "disallowed bash",
                    [{"id": "c3", "type": "function", "function": {"name": "bash", "arguments": "{}"}}],
                    [{"tool_name": "bash", "command": "touch bad2.txt", "tool_call_id": "c3"}],
                ),
                # Clean read-only termination via submit_findings
                make_toolcall_output(
                    "submit findings",
                    [{"id": "c4", "type": "function", "function": {"name": "submit_findings", "arguments": "{}"}}],
                    [
                        {
                            "tool_name": "submit_findings",
                            "arguments": {"summary": "FOUND_VOLTAGE_42 in module.py"},
                            "tool_call_id": "c4",
                        }
                    ],
                ),
            ]
        )

    parent_outputs = [
        make_toolcall_output(
            "delegate to scout",
            [{"id": "p1", "type": "function", "function": {"name": "delegate_subagent", "arguments": "{}"}}],
            [
                {
                    "tool_name": "delegate_subagent",
                    "arguments": {"role": "scout", "task": "Read module.py and find VOLTAGE"},
                    "tool_call_id": "p1",
                }
            ],
        ),
        make_toolcall_output(
            "finish parent",
            [{"id": "p2", "type": "function", "function": {"name": "bash", "arguments": "{}"}}],
            [
                {
                    "tool_name": "bash",
                    "command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'\necho PARENT_DONE",
                    "tool_call_id": "p2",
                }
            ],
        ),
    ]

    with create_session(
        profile="developer",
        cwd=tmp_path,
        user_config_dir=tmp_path / "cfg",
        sessions_dir=sessions_dir,
        extensions=[SUBAGENTS_EXT],
        extension_configs={
            "subagents": {
                "max_depth": 1,
                "default_cost_limit": 5.0,
                "user_config_dir": tmp_path / "cfg",
                "model_factory": model_factory,
            }
        },
        yolo=True,
        model=DeterministicToolcallModel(outputs=parent_outputs),
    ) as session:
        res = session.run("Inspect codebase safely")
        assert res["exit_status"] == "Submitted"
        assert "PARENT_DONE" in res["submission"]
        assert observed_calls == ["scout"]

        tool_msg = next(m for m in session.agent.messages if m.get("role") == "tool")
        subagent_payload = json.loads(tool_msg["extra"]["raw_output"])
        assert subagent_payload["role"] == "scout"
        assert subagent_payload["exit_status"] == "Submitted"
        assert subagent_payload["summary"] == "FOUND_VOLTAGE_42 in module.py"

        # Parent context contains only the concise summary, not raw child read_file output or child errors
        parent_text = "\n".join(str(m.get("content", "")) for m in session.agent.messages)
        assert "VOLTAGE = 42" not in parent_text

        # Parent session recorded subagent_run custom entry pointing to persisted child session
        assert session.session_manager is not None
        runs = [e for e in session.session_manager.entries if getattr(e, "custom_type", "") == "subagent_run"]
        assert len(runs) == 1
        child_id = runs[0].data["child_session_id"]  # type: ignore[attr-defined]
        assert child_id == subagent_payload["child_session_id"]

        child_loaded = SessionManager.resume(child_id, sessions_dir=sessions_dir)
        assert child_loaded.header.parent_session == session.session_manager.header.id
        child_msgs = "\n".join(str(m.get("content", "")) for m in child_loaded.reconstruct_messages())
        assert "VOLTAGE = 42" in child_msgs
        assert "Unknown or disallowed tool 'write_file'" in child_msgs
        assert "Unknown or disallowed tool 'bash'" in child_msgs
        assert not (tmp_path / "bad.txt").exists()
        assert not (tmp_path / "bad2.txt").exists()


def test_subagent_worker_completes_edit_and_respects_cancel_propagation(tmp_path: Path):
    target = tmp_path / "value.txt"
    target.write_text("before\n", encoding="utf-8")

    def worker_factory(*, role: str, task: str, parent_agent: Any) -> DeterministicToolcallModel:
        assert role == "worker"
        return DeterministicToolcallModel(
            outputs=[
                make_toolcall_output(
                    "write update",
                    [{"id": "w1", "type": "function", "function": {"name": "write_file", "arguments": "{}"}}],
                    [{"tool_name": "write_file", "arguments": {"path": "value.txt", "content": "after\n"}, "tool_call_id": "w1"}],
                ),
                make_toolcall_output(
                    "submit worker",
                    [{"id": "w2", "type": "function", "function": {"name": "submit_findings", "arguments": "{}"}}],
                    [{"tool_name": "submit_findings", "arguments": {"summary": "UPDATED"}, "tool_call_id": "w2"}],
                ),
            ]
        )

    with create_session(
        profile="developer",
        cwd=tmp_path,
        user_config_dir=tmp_path / "cfg",
        sessions_dir=tmp_path / "sessions",
        extensions=[SUBAGENTS_EXT],
        extension_configs={
            "subagents": {
                "max_depth": 1,
                "default_cost_limit": 5.0,
                "user_config_dir": tmp_path / "cfg",
                "model_factory": worker_factory,
            }
        },
        yolo=True,
        model=DeterministicToolcallModel(
            outputs=[
                make_toolcall_output(
                    "run worker",
                    [{"id": "p1", "type": "function", "function": {"name": "delegate_subagent", "arguments": "{}"}}],
                    [{"tool_name": "delegate_subagent", "arguments": {"role": "worker", "task": "update value.txt"}, "tool_call_id": "p1"}],
                ),
                make_toolcall_output(
                    "done",
                    [{"id": "p2", "type": "function", "function": {"name": "bash", "arguments": "{}"}}],
                    [{"tool_name": "bash", "command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'\necho OK", "tool_call_id": "p2"}],
                ),
            ]
        ),
    ) as session:
        res = session.run("Update value.txt via worker")
        assert res["exit_status"] == "Submitted"
        assert target.read_text(encoding="utf-8") == "after\n"
        tool_msg = next(m for m in session.agent.messages if m.get("role") == "tool")
        tool_obs = json.loads(tool_msg["extra"]["raw_output"])
        assert tool_obs["role"] == "worker"
        assert tool_obs["exit_status"] == "Submitted"
        assert tool_obs["summary"] == "UPDATED"

    # Depth limit stops registering delegate_subagent when current_depth >= max_depth
    depth_capped = create_session(
        profile="developer",
        cwd=tmp_path,
        user_config_dir=tmp_path / "cfg2",
        extensions=[SUBAGENTS_EXT],
        extension_configs={"subagents": {"max_depth": 1, "current_depth": 1}},
        model=DeterministicToolcallModel(outputs=[]),
    )
    assert depth_capped.tool_registry is not None
    assert depth_capped.tool_registry.get("delegate_subagent") is None
    depth_capped.close()

    # CancelToken parent propagation check
    root_cancel = CancelToken()
    child_cancel = root_cancel.create_child()
    root_cancel.cancel("parent stop")
    assert child_cancel.is_cancelled is True
