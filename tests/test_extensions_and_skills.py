"""Tests for plan-guard, security gates, git-checkpoint, cost-telemetry, entry points, and skills."""

from __future__ import annotations

import importlib.metadata
import subprocess
from pathlib import Path

from minisweagent.harness.extensions import ExtensionRuntime
from minisweagent.harness.skills import SkillManager
from minisweagent.models.test_models import DeterministicToolcallModel, make_toolcall_output
from volt import create_session

from volt_extensions import (
    COST_TELEMETRY_EXTENSION,
    GIT_CHECKPOINT_EXTENSION,
    PERMISSION_GATE_EXTENSION,
    PLAN_GUARD_EXTENSION,
    PROTECTED_PATHS_EXTENSION,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_entrypoint_discovery_loads_all_seven_extensions(tmp_path: Path):
    rt = ExtensionRuntime()
    rt.discover(discover_entry_points=True)
    ep_names = {ep.name for ep in importlib.metadata.entry_points(group="volt.extensions")}
    expected = {
        "subagents",
        "plan-guard",
        "permission-gate",
        "protected-paths",
        "git-checkpoint",
        "cost-telemetry",
        "compat-bridge",
    }
    assert expected <= ep_names
    assert expected <= set(rt.extensions)
    activated = rt.activate_all()
    assert expected <= set(activated)


def test_plan_guard_blocks_mutations_when_active_and_allows_after_off(tmp_path: Path):
    target = tmp_path / "draft.txt"
    with create_session(
        profile="developer",
        cwd=tmp_path,
        user_config_dir=tmp_path / "cfg",
        sessions_dir=tmp_path / "sessions",
        extensions=[PLAN_GUARD_EXTENSION],
        extension_configs={"plan-guard": {"active_by_default": True}},
        yolo=True,
        model=DeterministicToolcallModel(
            outputs=[
                make_toolcall_output(
                    "try write in plan",
                    [{"id": "w1", "type": "function", "function": {"name": "write_file", "arguments": "{}"}}],
                    [{"tool_name": "write_file", "arguments": {"path": "draft.txt", "content": "nope"}, "tool_call_id": "w1"}],
                ),
                make_toolcall_output(
                    "try mutating bash in plan",
                    [{"id": "b1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}],
                    [{"tool_name": "bash", "command": "touch disallowed.txt", "tool_call_id": "b1"}],
                ),
                make_toolcall_output(
                    "read-only ls allowed",
                    [{"id": "b2", "type": "function", "function": {"name": "bash", "arguments": "{}"}}],
                    [{"tool_name": "bash", "command": "ls", "tool_call_id": "b2"}],
                ),
                make_toolcall_output(
                    "finish",
                    [{"id": "b3", "type": "function", "function": {"name": "bash", "arguments": "{}"}}],
                    [{"tool_name": "bash", "command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'\necho ok", "tool_call_id": "b3"}],
                ),
            ]
        ),
    ) as session:
        assert session.extension_runtime is not None
        assert "ACTIVE" in session.extension_runtime.commands["plan"].handler("status")
        res = session.run("Inspect plan constraints")
        assert res["exit_status"] == "LimitsExceeded" or res["exit_status"] == "Submitted"
        assert not target.exists()
        assert not (tmp_path / "disallowed.txt").exists()
        obs = "\n".join(str(m.get("content", "")) for m in session.agent.messages if m.get("role") == "tool")
        assert "Blocked mutating tool 'write_file'" in obs
        assert "Blocked non-read-only bash" in obs

        assert "INACTIVE" in session.extension_runtime.commands["plan"].handler("off")


def test_security_telemetry_git_extensions_and_skill_package(tmp_path: Path):
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.name", "t"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.email", "t@example.com"], check=True, capture_output=True)
    (tmp_path / "a.txt").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "a.txt"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "init"], check=True, capture_output=True)

    outputs = [
        make_toolcall_output(
            "dangerous rm",
            [{"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}],
            [{"tool_name": "bash", "command": "rm -rf /", "tool_call_id": "c1"}],
        ),
        make_toolcall_output(
            "protected .env write",
            [{"id": "c2", "type": "function", "function": {"name": "write_file", "arguments": "{}"}}],
            [{"tool_name": "write_file", "arguments": {"path": ".env", "content": "x"}, "tool_call_id": "c2"}],
        ),
        make_toolcall_output(
            "submit",
            [{"id": "c3", "type": "function", "function": {"name": "bash", "arguments": "{}"}}],
            [{"tool_name": "bash", "command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'\necho safe", "tool_call_id": "c3"}],
        ),
    ]
    for out in outputs:
        out["extra"]["usage"] = {"input_tokens": 30, "output_tokens": 10, "total_tokens": 40}

    with create_session(
        profile="developer",
        cwd=tmp_path,
        user_config_dir=tmp_path / "cfg",
        sessions_dir=tmp_path / "sessions",
        extensions=[
            PERMISSION_GATE_EXTENSION,
            PROTECTED_PATHS_EXTENSION,
            GIT_CHECKPOINT_EXTENSION,
            COST_TELEMETRY_EXTENSION,
        ],
        skills_dirs=[REPO_ROOT / "skills"],
        yolo=True,
        model=DeterministicToolcallModel(outputs=outputs),
    ) as session:
        res = session.run("Verify safety and telemetry extensions")
        assert res["exit_status"] == "Submitted"
        msgs = "\n".join(str(m.get("content", "")) for m in session.agent.messages)
        assert "permission-gate" in msgs
        assert "protected path" in msgs
        assert session.session_manager is not None
        customs = [getattr(e, "custom_type", "") for e in session.session_manager.entries if e.type == "custom"]
        assert "git_checkpoint_start" in customs
        assert "cost_telemetry_summary" in customs

    sm = SkillManager()
    sm.discover_directory(REPO_ROOT / "skills")
    assert {"systematic-debugging", "empirical-ablation", "subagent-delegation"} <= set(sm.skills)
