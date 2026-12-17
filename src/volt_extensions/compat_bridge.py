"""Live compatibility bridge injecting external workspace rules (.cursor/rules, .cursorrules, GEMINI.md) cleanly."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from minisweagent.harness.context import ContextContribution
from minisweagent.harness.extensions import ExtensionAPI, ExtensionManifest, Permission
from minisweagent.harness.hooks import HookContext, HookType

from volt_extensions.adapters.codex_gemini import CodexGeminiAdapter
from volt_extensions.adapters.cursor import CursorAdapter

MANIFEST = ExtensionManifest(
    name="compat-bridge",
    version="0.1.0",
    description="Live zero-bloat ContextProvider bridging .cursor/rules/*.mdc, .cursorrules, and GEMINI.md.",
    permissions={Permission.CONTEXT_PROVIDE, Permission.HOOKS_READ},
    config_schema={
        "type": "object",
        "properties": {
            "max_chars": {"type": "integer", "minimum": 256, "default": 3000},
        },
    },
)


def _resolve_cwd(agent: Any, fallback_cwd: Path | None) -> Path:
    env_cwd = getattr(getattr(agent, "env", None), "config", None)
    raw = getattr(env_cwd, "cwd", None)
    if raw:
        return Path(str(raw)).resolve()
    sess_header = getattr(getattr(agent, "session_manager", None), "header", None)
    header_cwd = getattr(sess_header, "cwd", None)
    if header_cwd:
        return Path(str(header_cwd)).resolve()
    if fallback_cwd is not None:
        return fallback_cwd.resolve()
    return Path.cwd().resolve()


class CompatRuleProvider:
    """Budget-capped ContextProvider reading external Cursor/Gemini rules only when present."""

    name = "compat_bridge"

    def __init__(self, *, max_chars: int = 3000) -> None:
        self.max_chars = max_chars
        self.last_cwd: Path | None = None
        self._cursor = CursorAdapter()
        self._codex_gemini = CodexGeminiAdapter()

    def provide(self, messages: list[dict[str, Any]], *, agent: Any = None) -> list[ContextContribution]:
        del messages
        cwd = _resolve_cwd(agent, self.last_cwd)
        rules = []
        for adapter in (self._cursor, self._codex_gemini):
            if adapter.detect(cwd):
                rules.extend(adapter.convert(cwd).rules)
        if not rules:
            return []

        always_blocks: list[str] = []
        scoped_index: list[str] = []
        for rule in rules:
            if rule.always_apply:
                always_blocks.append(f'<external_rule name="{rule.name}">\n{rule.instructions}\n</external_rule>')
            else:
                globs_text = ", ".join(rule.globs) or "on-demand"
                scoped_index.append(f"- {rule.name} ({globs_text}): {rule.description}")

        parts: list[str] = []
        if always_blocks:
            parts.append("\n\n".join(always_blocks))
        if scoped_index:
            parts.append("<external_scoped_rules>\n" + "\n".join(scoped_index) + "\n</external_scoped_rules>")
        content = "\n\n".join(parts).strip()
        if not content:
            return []
        if len(content) > self.max_chars:
            content = content[: self.max_chars - 16].rstrip() + "\n... [truncated]"
        return [
            ContextContribution(
                provider_name=self.name,
                role="system",
                content=content,
                priority=70,
                cacheable=True,
                metadata={"cwd": str(cwd), "rule_count": len(rules)},
            )
        ]


def activate(api: ExtensionAPI) -> None:
    cfg = api.get_config()
    provider = CompatRuleProvider(max_chars=int(cfg.get("max_chars", 3000)))

    def _capture_cwd(ev: HookContext) -> None:
        if ev.cwd is not None:
            provider.last_cwd = ev.cwd

    api.on(HookType.TASK_START, _capture_cwd, read_only=True)
    api.register_context_provider(provider)


EXTENSION = (MANIFEST, activate)
