"""OpenAI Codex & Gemini CLI (.codex/, .gemini/, .agent/skills/, GEMINI.md) adapter for Volt."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

from minisweagent.harness.adapters import (
    AdaptedRule,
    AgentSkillsAdapter,
    ConversionDiagnostic,
    VoltBundle,
)
from minisweagent.harness.mcp.config import MCPServerConfig
from minisweagent.harness.security import REDACTED_MARKER, SecretRedactor

try:
    import tomllib  # type: ignore[import-not-found]
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback tested explicitly
    tomllib = None  # type: ignore[assignment]

_SECTION_RE = re.compile(r"^\[([A-Za-z0-9_.-]+)\]$")


def parse_toml_with_fallback(text: str) -> dict[str, Any]:
    """Parse TOML config natively on Python 3.11+ or via lightweight fallback on Python 3.10."""
    if tomllib is not None:
        return dict(tomllib.loads(text))
    return _parse_simple_toml(text)


def _parse_toml_value(raw: str) -> Any:
    val = raw.strip()
    if val in ("true", "false"):
        return val == "true"
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        return ast.literal_eval(val)
    if val.startswith("[") and val.endswith("]"):
        return ast.literal_eval(val)
    if re.fullmatch(r"-?\d+", val):
        return int(val)
    if re.fullmatch(r"-?\d+\.\d+", val):
        return float(val)
    return val


def _parse_simple_toml(text: str) -> dict[str, Any]:
    """Minimal TOML subset parser for Python 3.10 covering [mcp_servers.<name>] and env subsections."""
    root: dict[str, Any] = {}
    cursor = root
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        sec_match = _SECTION_RE.match(line)
        if sec_match:
            cursor = root
            for part in sec_match.group(1).split("."):
                cursor = cursor.setdefault(part, {})
            continue
        if "=" in line:
            key, val = line.split("=", 1)
            cursor[key.strip()] = _parse_toml_value(val)
    return root


class CodexGeminiAdapter:
    """Converts Codex (.codex/skills, config.toml) & Gemini (.gemini/skills, .agent/skills, GEMINI.md)."""

    name = "codex-gemini"
    description = "OpenAI Codex & Gemini CLI skills, GEMINI.md, and .codex/config.toml MCP servers"
    priority = 45

    def detect(self, source: Path) -> bool:
        resolved = source.resolve()
        if resolved.is_file():
            return resolved.name in ("GEMINI.md", "config.toml")
        if not resolved.is_dir():
            return False
        markers = (
            resolved / ".codex",
            resolved / ".gemini",
            resolved / ".agent" / "skills",
            resolved / "GEMINI.md",
        )
        return any(m.exists() for m in markers)

    def convert(self, source: Path) -> VoltBundle:
        resolved = source.resolve()
        bundle = VoltBundle(source_format=self.name, source_path=str(resolved))
        if resolved.is_file():
            if resolved.name == "GEMINI.md":
                text = resolved.read_text(encoding="utf-8", errors="replace").strip()
                if text:
                    bundle.rules.append(
                        AdaptedRule(
                            name="gemini-instructions",
                            description="Workspace instructions imported from GEMINI.md",
                            instructions=text,
                            always_apply=True,
                            source=str(resolved),
                        )
                    )
            elif resolved.name == "config.toml":
                self._extract_codex_mcp(resolved, bundle)
            return bundle

        skill_adapter = AgentSkillsAdapter()
        for rel in (".codex/skills", ".gemini/skills", ".agent/skills"):
            s_dir = resolved / rel
            if s_dir.is_dir():
                bundle.merge(skill_adapter.convert(s_dir))

        gemini_md = resolved / "GEMINI.md"
        if gemini_md.is_file():
            text = gemini_md.read_text(encoding="utf-8", errors="replace").strip()
            if text:
                bundle.rules.append(
                    AdaptedRule(
                        name="gemini-instructions",
                        description="Workspace instructions imported from GEMINI.md",
                        instructions=text,
                        always_apply=True,
                        source=str(gemini_md),
                    )
                )

        codex_toml = (resolved / "config.toml") if resolved.name == ".codex" else (resolved / ".codex" / "config.toml")
        if codex_toml.is_file():
            self._extract_codex_mcp(codex_toml, bundle)
        return bundle

    def _extract_codex_mcp(self, toml_file: Path, bundle: VoltBundle) -> None:
        try:
            data = parse_toml_with_fallback(toml_file.read_text(encoding="utf-8"))
        except Exception as exc:
            bundle.diagnostics.append(
                ConversionDiagnostic(
                    severity="error",
                    code="invalid_codex_toml",
                    message=f"Failed to parse '{toml_file}': {exc}",
                    source=str(toml_file),
                )
            )
            return
        servers = data.get("mcp_servers", {})
        if not isinstance(servers, dict):
            return
        redactor = SecretRedactor(redact_env_values=False)
        for name, entry in servers.items():
            if not isinstance(entry, dict):
                continue
            cleaned = dict(entry)
            for field_name in ("env", "headers"):
                if isinstance(cleaned.get(field_name), dict):
                    sanitized: dict[str, str] = {}
                    for k, v in cleaned[field_name].items():
                        val = str(v)
                        if val.startswith("${"):
                            sanitized[str(k)] = val
                            continue
                        scrubbed = redactor.redact_text(val)
                        if scrubbed == val and re.search(r"(KEY|TOKEN|SECRET|PASSWORD)", str(k), re.IGNORECASE) and val:
                            scrubbed = REDACTED_MARKER
                        if scrubbed != val:
                            bundle.diagnostics.append(
                                ConversionDiagnostic(
                                    severity="warning",
                                    code="secret_redacted",
                                    message=f"Redacted literal credential for '{k}' in mcp_servers.{name}.{field_name}.",
                                    source=str(toml_file),
                                )
                            )
                        sanitized[str(k)] = scrubbed
                    cleaned[field_name] = sanitized
            try:
                bundle.mcp_servers.append(MCPServerConfig(name=str(name), source_scope="project", **cleaned))
            except Exception as exc:
                bundle.diagnostics.append(
                    ConversionDiagnostic(
                        severity="error",
                        code="invalid_mcp_server",
                        message=f"Skipped Codex MCP server '{name}': {exc}",
                        source=str(toml_file),
                    )
                )
