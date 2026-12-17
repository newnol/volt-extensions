"""Pi-inspired read-only planning guard extension (/plan toggle) for Volt."""

from __future__ import annotations

import re

from minisweagent.harness.extensions import ExtensionAPI, ExtensionManifest, Permission
from minisweagent.harness.hooks import HookType, ToolCallEvent, ToolDecision

_READ_ONLY_TOOLS = frozenset({"read_file", "search_code", "activate_skill", "delegate_subagent", "mcp_tool_search"})
_SHELL_META_RE = re.compile(r"(?:>>?|\|\||&&|;|\||\$\(|`)")
_ALLOWED_BASH_PREFIXES = (
    "ls",
    "pwd",
    "cat ",
    "head ",
    "tail ",
    "wc ",
    "rg ",
    "grep ",
    "find ",
    "git status",
    "git diff",
    "git log",
    "git show",
    "pytest --collect-only",
)

MANIFEST = ExtensionManifest(
    name="plan-guard",
    version="0.1.0",
    api_version=">=1.0.0,<2.0.0",
    description="Enforces read-only tool access when /plan mode is active (fail-closed TOOL_CALL gate).",
    entrypoint="volt_extensions.plan_guard:activate",
    permissions={Permission.HOOKS_MUTATE, Permission.COMMANDS_REGISTER},
    config_schema={
        "type": "object",
        "properties": {
            "active_by_default": {"type": "boolean", "default": False},
        },
        "additionalProperties": False,
    },
    fail_closed_gates=True,
    load_priority=12,
)


def _is_read_only_bash(cmd: str) -> bool:
    stripped = cmd.strip()
    if not stripped or _SHELL_META_RE.search(stripped):
        return False
    return any(stripped == prefix.strip() or stripped.startswith(prefix) for prefix in _ALLOWED_BASH_PREFIXES)


def activate(api: ExtensionAPI) -> None:
    """Register /plan command and fail-closed read-only TOOL_CALL gate."""
    cfg = api.get_config()
    state = {"active": bool(cfg.get("active_by_default", False))}

    def toggle_plan(mode: str = "") -> str:
        arg = mode.strip().lower()
        if arg == "on":
            state["active"] = True
        elif arg == "off":
            state["active"] = False
        elif arg != "status":
            state["active"] = not state["active"]
        return "plan-guard: ACTIVE (read-only)" if state["active"] else "plan-guard: INACTIVE"

    def guard_plan_mode(event: ToolCallEvent) -> ToolDecision:
        if not state["active"]:
            return ToolDecision(allow=True)
        tool_name = str(event.action.get("tool_name") or ("bash" if "command" in event.action else ""))
        if tool_name in _READ_ONLY_TOOLS:
            return ToolDecision(allow=True)
        if tool_name == "bash":
            args = event.action.get("arguments", {})
            cmd = str(event.action.get("command") or (args.get("command") if isinstance(args, dict) else "") or "")
            if _is_read_only_bash(cmd):
                return ToolDecision(allow=True)
            return ToolDecision(allow=False, reason=f"Blocked non-read-only bash while /plan mode is active: {cmd[:120]}")
        return ToolDecision(allow=False, reason=f"Blocked mutating tool '{tool_name}' while /plan mode is active.")

    api.register_command("plan", toggle_plan, description="Toggle or inspect read-only planning guard.")
    api.on(HookType.TOOL_CALL, guard_plan_mode, priority=12, fail_closed=True)


EXTENSION = (MANIFEST, activate)
