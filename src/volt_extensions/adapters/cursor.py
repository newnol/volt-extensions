"""Cursor (.cursor/rules/*.mdc, .cursorrules, .cursor/mcp.json) adapter for Volt."""

from __future__ import annotations

from pathlib import Path

from minisweagent.harness.adapters import (
    AdaptedRule,
    MCPJsonAdapter,
    VoltBundle,
    normalize_slug,
)
from minisweagent.harness.skills import parse_skill_frontmatter


def _parse_globs(raw: object) -> list[str]:
    if isinstance(raw, list):
        return [str(g).strip() for g in raw if str(g).strip()]
    if isinstance(raw, str):
        return [g.strip() for g in raw.split(",") if g.strip()]
    return []


class CursorAdapter:
    """Converts Cursor rules (.cursor/rules/*.mdc, .cursorrules) and .cursor/mcp.json into Volt."""

    name = "cursor"
    description = "Cursor .mdc rules, .cursorrules, and .cursor/mcp.json"
    priority = 40

    def detect(self, source: Path) -> bool:
        resolved = source.resolve()
        if resolved.is_file():
            return resolved.suffix == ".mdc" or resolved.name == ".cursorrules"
        if not resolved.is_dir():
            return False
        if (resolved / ".cursorrules").is_file():
            return True
        cursor_dir = resolved if resolved.name == ".cursor" else resolved / ".cursor"
        return (cursor_dir / "rules").is_dir() or (cursor_dir / "mcp.json").is_file()

    def _rule_from_mdc(self, mdc_file: Path) -> AdaptedRule:
        raw = mdc_file.read_text(encoding="utf-8", errors="replace")
        fm, body = parse_skill_frontmatter(raw)
        globs = _parse_globs(fm.get("globs"))
        always_apply = bool(fm.get("alwaysApply", False))
        desc = str(fm.get("description") or "").strip()
        if not desc:
            scope = "always" if always_apply else (", ".join(globs) or "project")
            desc = f"Cursor rule '{mdc_file.stem}' ({scope})"
        return AdaptedRule(
            name=normalize_slug(f"cursor-{mdc_file.stem}"),
            description=desc,
            instructions=body.strip() or raw.strip(),
            globs=globs,
            always_apply=always_apply,
            source=str(mdc_file),
        )

    def convert(self, source: Path) -> VoltBundle:
        resolved = source.resolve()
        bundle = VoltBundle(source_format=self.name, source_path=str(resolved))
        if resolved.is_file():
            if resolved.suffix == ".mdc":
                bundle.rules.append(self._rule_from_mdc(resolved))
            elif resolved.name == ".cursorrules":
                text = resolved.read_text(encoding="utf-8", errors="replace").strip()
                if text:
                    bundle.rules.append(
                        AdaptedRule(
                            name="cursor-rules",
                            description="Legacy workspace instructions imported from .cursorrules",
                            instructions=text,
                            always_apply=True,
                            source=str(resolved),
                        )
                    )
            return bundle

        cursor_dir = resolved if resolved.name == ".cursor" else resolved / ".cursor"
        root_dir = resolved.parent if resolved.name == ".cursor" else resolved

        rules_dir = cursor_dir / "rules"
        if rules_dir.is_dir():
            for mdc_file in sorted(rules_dir.rglob("*.mdc")):
                bundle.rules.append(self._rule_from_mdc(mdc_file))

        legacy_rules = root_dir / ".cursorrules"
        if legacy_rules.is_file():
            text = legacy_rules.read_text(encoding="utf-8", errors="replace").strip()
            if text:
                bundle.rules.append(
                    AdaptedRule(
                        name="cursor-rules",
                        description="Workspace instructions imported from .cursorrules",
                        instructions=text,
                        always_apply=True,
                        source=str(legacy_rules),
                    )
                )

        cursor_mcp = cursor_dir / "mcp.json"
        if cursor_mcp.is_file():
            bundle.merge(MCPJsonAdapter().convert(cursor_mcp))
        return bundle
