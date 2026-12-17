"""Claude Code (.claude/, CLAUDE.md, .claude-plugin/, .mcp.json) adapter for Volt."""

from __future__ import annotations

import json
import re
from pathlib import Path

from minisweagent.harness.adapters import (
    AdaptedRule,
    AdaptedSkill,
    AgentSkillsAdapter,
    ConversionDiagnostic,
    MCPJsonAdapter,
    VoltBundle,
    normalize_slug,
)
from minisweagent.harness.skills import parse_skill_frontmatter


def _parse_allowed_tools(raw: object) -> list[str]:
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    if isinstance(raw, str):
        return [t.strip() for t in re.split(r"[\s,]+", raw) if t.strip()]
    return []


class ClaudeCodeAdapter:
    """Converts Claude Code projects/plugins (.claude/, CLAUDE.md, commands, agents, MCP) into Volt."""

    name = "claude-code"
    description = "Claude Code skills, slash commands, subagent prompts, CLAUDE.md, and MCP"
    priority = 40

    def detect(self, source: Path) -> bool:
        resolved = source.resolve()
        if resolved.is_file():
            return resolved.name == "CLAUDE.md"
        if not resolved.is_dir():
            return False
        markers = (
            resolved / ".claude",
            resolved / ".claude-plugin" / "plugin.json",
            resolved / "CLAUDE.md",
        )
        return any(m.exists() for m in markers)

    def convert(self, source: Path) -> VoltBundle:
        resolved = source.resolve()
        bundle = VoltBundle(source_format=self.name, source_path=str(resolved))
        if resolved.is_file():
            if resolved.name == "CLAUDE.md":
                text = resolved.read_text(encoding="utf-8", errors="replace").strip()
                if text:
                    bundle.rules.append(
                        AdaptedRule(
                            name="claude-project-instructions",
                            description="Project instructions imported from CLAUDE.md",
                            instructions=text,
                            always_apply=True,
                            source=str(resolved),
                        )
                    )
            return bundle

        claude_dir = resolved if resolved.name == ".claude" else resolved / ".claude"
        root_dir = resolved.parent if resolved.name == ".claude" else resolved

        # 1. Skills under .claude/skills/
        skills_dir = claude_dir / "skills"
        if skills_dir.is_dir():
            bundle.merge(AgentSkillsAdapter().convert(skills_dir))

        # 2. Slash commands under .claude/commands/*.md
        commands_dir = claude_dir / "commands"
        if commands_dir.is_dir():
            for md_file in sorted(commands_dir.glob("*.md")):
                raw = md_file.read_text(encoding="utf-8", errors="replace")
                fm, body = parse_skill_frontmatter(raw)
                slug = normalize_slug(f"cmd-{md_file.stem}")
                desc = str(fm.get("description") or f"Claude Code command /{md_file.stem}")
                bundle.skills.append(
                    AdaptedSkill(
                        name=slug,
                        description=desc,
                        instructions=body.strip() or raw.strip(),
                        allowed_tools=_parse_allowed_tools(fm.get("allowed-tools") or fm.get("tools")),
                        metadata={"source_kind": "claude-command"},
                        source=str(md_file),
                    )
                )

        # 3. Subagent definitions under .claude/agents/*.md
        agents_dir = claude_dir / "agents"
        if agents_dir.is_dir():
            for agent_md in sorted(agents_dir.glob("*.md")):
                raw = agent_md.read_text(encoding="utf-8", errors="replace")
                fm, body = parse_skill_frontmatter(raw)
                slug = normalize_slug(f"agent-{fm.get('name') or agent_md.stem}")
                desc = str(fm.get("description") or f"Claude Code agent definition {agent_md.stem}")
                meta: dict[str, object] = {"source_kind": "claude-agent"}
                if fm.get("model"):
                    meta["preferred_model"] = str(fm["model"])
                bundle.skills.append(
                    AdaptedSkill(
                        name=slug,
                        description=desc,
                        instructions=body.strip() or raw.strip(),
                        allowed_tools=_parse_allowed_tools(fm.get("tools") or fm.get("allowed-tools")),
                        metadata=meta,
                        source=str(agent_md),
                    )
                )

        # 4. CLAUDE.md project instructions
        claude_md = root_dir / "CLAUDE.md"
        if claude_md.is_file():
            text = claude_md.read_text(encoding="utf-8", errors="replace").strip()
            if text:
                bundle.rules.append(
                    AdaptedRule(
                        name="claude-project-instructions",
                        description="Project instructions imported from CLAUDE.md",
                        instructions=text,
                        always_apply=True,
                        source=str(claude_md),
                    )
                )

        # 5. MCP configurations (.claude/mcp.json and .mcp.json)
        mcp_adapter = MCPJsonAdapter()
        for mcp_file in (claude_dir / "mcp.json", root_dir / ".mcp.json"):
            if mcp_file.is_file():
                bundle.merge(mcp_adapter.convert(mcp_file))

        # 6. Warn with Volt hook equivalents if .claude/settings*.json declares shell hooks
        for settings_name in ("settings.json", "settings.local.json"):
            settings_file = claude_dir / settings_name
            if settings_file.is_file():
                try:
                    data = json.loads(settings_file.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if isinstance(data, dict) and isinstance(data.get("hooks"), dict) and data["hooks"]:
                    hook_keys = ", ".join(sorted(str(k) for k in data["hooks"]))
                    bundle.diagnostics.append(
                        ConversionDiagnostic(
                            severity="warning",
                            code="claude_hooks_migration",
                            message=(
                                f"Found Claude Code hooks ({hook_keys}) in '{settings_file.name}'. "
                                "Map them to Volt ExtensionAPI hooks (HookType.TOOL_CALL, TOOL_RESULT, TURN_END, TASK_START)."
                            ),
                            source=str(settings_file),
                        )
                    )
        return bundle
