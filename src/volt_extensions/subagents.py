"""Pi-inspired isolated subagent delegation extension (scout, reviewer, worker) for Volt."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from minisweagent.exceptions import Submitted
from minisweagent.harness.extensions import ExtensionAPI, ExtensionManifest, Permission
from minisweagent.harness.hooks import HookContext, HookType, TaskEvent
from minisweagent.harness.tools import ToolPermission, tool
from volt import create_session

DEFAULT_ROLES: dict[str, dict[str, Any]] = {
    "scout": {
        "allowed_tools": ["read_file", "search_code", "submit_findings"],
        "system_prompt": (
            "You are a read-only scout subagent. Inspect the codebase concisely and return exact file paths, "
            "symbol names, and verified observations via submit_findings."
        ),
    },
    "reviewer": {
        "allowed_tools": ["read_file", "search_code", "submit_findings"],
        "system_prompt": (
            "You are a read-only code reviewer subagent. Audit correctness, edge cases, and regressions, "
            "and finish via submit_findings with concise structured findings."
        ),
    },
    "worker": {
        "allowed_tools": ["bash", "read_file", "write_file", "edit_file", "search_code", "submit_findings"],
        "system_prompt": (
            "You are a bounded worker subagent. Complete the delegated implementation subtask cleanly and "
            "verify your changes before calling submit_findings or submitting."
        ),
    },
}

MANIFEST = ExtensionManifest(
    name="subagents",
    version="0.1.0",
    api_version=">=1.0.0,<2.0.0",
    description="Delegates isolated subtasks to role-scoped child sessions (scout, reviewer, worker).",
    entrypoint="volt_extensions.subagents:activate",
    permissions={
        Permission.TOOLS_REGISTER,
        Permission.COMMANDS_REGISTER,
        Permission.HOOKS_READ,
        Permission.SESSION_WRITE,
    },
    config_schema={
        "type": "object",
        "properties": {
            "max_depth": {"type": "integer", "minimum": 1, "default": 1},
            "current_depth": {"type": "integer", "minimum": 0, "default": 0},
            "default_step_limit": {"type": "integer", "minimum": 0, "default": 12},
            "default_cost_limit": {"type": "number", "minimum": 0, "default": 2.0},
            "child_profile": {"type": "string", "default": "developer"},
            "yolo": {"type": "boolean", "default": True},
            "roles": {"type": "object"},
        },
        "additionalProperties": True,
    },
    load_priority=60,
)


def _extract_model_spec(parent_agent: Any, role_cfg: dict[str, Any], cfg: dict[str, Any], role: str, task: str) -> tuple[Any, dict[str, Any]]:
    factory = cfg.get("model_factory")
    if callable(factory):
        return factory(role=role, task=task, parent_agent=parent_agent), {}

    explicit_model = role_cfg.get("model") or cfg.get("model")
    if isinstance(explicit_model, str) and explicit_model:
        return explicit_model, dict(cfg.get("model_config") or {})

    if parent_agent is not None and hasattr(parent_agent, "model"):
        m_cfg = getattr(parent_agent.model, "config", None)
        model_name = getattr(m_cfg, "model_name", None) if m_cfg is not None else None
        if isinstance(model_name, str) and model_name and model_name != "deterministic":
            extra_cfg: dict[str, Any] = {}
            for key in ("api_base", "api_key_env", "api_key", "provider", "custom_llm_provider", "cost_tracking"):
                val = getattr(m_cfg, key, None)
                if val is not None:
                    extra_cfg[key] = val
            return model_name, extra_cfg

    raise ValueError(
        "Subagent delegation requires a live model name on the parent agent, a configured 'model', "
        "or a 'model_factory' callable."
    )


def activate(api: ExtensionAPI) -> None:
    """Register role-scoped subagent delegation when within recursion depth budget."""
    cfg = api.get_config()
    max_depth = int(cfg.get("max_depth", 1))
    current_depth = int(cfg.get("current_depth", 0))
    default_step_limit = int(cfg.get("default_step_limit", 12))
    default_cost_limit = float(cfg.get("default_cost_limit", 2.0))
    child_profile = str(cfg.get("child_profile", "developer"))
    yolo = bool(cfg.get("yolo", True))

    roles = deepcopy(DEFAULT_ROLES)
    for role_name, override in (cfg.get("roles") or {}).items():
        if isinstance(override, dict):
            base = roles.get(role_name, {"allowed_tools": ["read_file", "search_code"], "system_prompt": ""})
            roles[role_name] = {**base, **override}

    parent_state: dict[str, Any] = {"agent": None, "session": None, "cwd": Path.cwd()}

    def on_task_start(_event: TaskEvent, ctx: HookContext) -> None:
        parent_state["agent"] = ctx.agent
        parent_state["session"] = ctx.session
        parent_state["cwd"] = ctx.cwd

    api.on(HookType.TASK_START, on_task_start, read_only=True)

    def show_roles(_arg: str = "") -> str:
        return json.dumps(
            {"depth": current_depth, "max_depth": max_depth, "roles": sorted(roles)},
            indent=2,
        )

    api.register_command("subagents", show_roles, description="List configured subagent roles and depth limit.")

    if current_depth >= max_depth:
        return

    @tool(
        name="delegate_subagent",
        description=(
            "Delegate a focused subtask to an isolated child agent session (roles: scout, reviewer, worker) "
            "without polluting parent context."
        ),
        permission=ToolPermission.ALLOW,
        timeout_seconds=120.0,
        source="subagents",
    )
    def delegate_subagent(task: str, role: str = "scout", step_limit: int = 0) -> str:
        if role not in roles:
            return json.dumps({"error": f"Unknown role {role!r}; choose from {sorted(roles)}"})

        role_cfg = roles[role]
        parent_agent = parent_state.get("agent")
        parent_session = parent_state.get("session")
        env_cwd = getattr(getattr(getattr(parent_agent, "env", None), "config", None), "cwd", None)
        session_cwd = getattr(getattr(parent_session, "header", None), "cwd", None)
        cwd = Path(session_cwd or env_cwd or parent_state.get("cwd") or Path.cwd())

        child_model, child_model_cfg = _extract_model_spec(parent_agent, role_cfg, cfg, role, task)
        effective_steps = step_limit if step_limit > 0 else default_step_limit
        next_depth = current_depth + 1
        sessions_dir = (
            parent_session.path.parent
            if parent_session is not None and getattr(parent_session, "path", None) is not None
            else None
        )

        @tool(
            name="submit_findings",
            description="Submit your final synthesized findings and finish this subagent task.",
            read_only=True,
            permission=ToolPermission.ALLOW,
            source="subagents",
        )
        def submit_findings(summary: str) -> str:
            raise Submitted(
                {
                    "role": "exit",
                    "content": summary,
                    "extra": {"exit_status": "Submitted", "submission": summary},
                }
            )

        child_allowed = list(dict.fromkeys([*role_cfg["allowed_tools"], "submit_findings"]))

        with create_session(
            profile=child_profile,  # type: ignore[arg-type]
            cwd=cwd,
            model=child_model,
            model_config=child_model_cfg,
            tools=[submit_findings],
            allowed_tools=child_allowed,
            parent_session_id=parent_session.header.id if parent_session is not None else None,
            parent_cancel_token=parent_agent.cancel_token if parent_agent is not None else None,
            disabled_extensions={"subagents"} if next_depth >= max_depth else set(),
            extension_configs={"subagents": {**cfg, "current_depth": next_depth}},
            sessions_dir=sessions_dir,
            user_config_dir=cfg.get("user_config_dir"),
            approve_project=cfg.get("approve_project"),
            headless=True,
            yolo=yolo,
            config_overrides={
                "agent": {
                    "system_template": str(role_cfg["system_prompt"]),
                    "step_limit": effective_steps,
                    "cost_limit": default_cost_limit,
                }
            },
        ) as child_session:
            result = child_session.run(task)
            summary = str(result.get("submission") or "")
            if not summary and child_session.agent.messages:
                summary = str(child_session.agent.messages[-1].get("content", ""))
            payload = {
                "role": role,
                "exit_status": str(result.get("exit_status", "")),
                "summary": summary.strip(),
                "steps": child_session.agent.n_calls,
                "cost_usd": child_session.agent.cost,
                "child_session_id": (
                    child_session.session_manager.header.id if child_session.session_manager else ""
                ),
            }

        if parent_session is not None:
            parent_session.append_custom("subagent_run", payload)
        return json.dumps(payload, indent=2)

    api.register_tool(delegate_subagent)


EXTENSION = (MANIFEST, activate)
