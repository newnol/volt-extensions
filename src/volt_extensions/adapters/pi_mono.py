"""Pi Agent (badlogic/pi-mono .pi/ and package.json `pi` manifest) adapter for Volt."""

from __future__ import annotations

import json
from pathlib import Path

from minisweagent.harness.adapters import (
    AdaptedExtensionStub,
    AdaptedSkill,
    AgentSkillsAdapter,
    ConversionDiagnostic,
    VoltBundle,
    normalize_slug,
)
from minisweagent.harness.skills import parse_skill_frontmatter


def _build_pi_extension_stub(slug: str, ts_path: Path) -> AdaptedExtensionStub:
    manifest = {
        "name": slug,
        "version": "0.1.0",
        "api_version": ">=1.0.0,<2.0.0",
        "description": f"Ported stub for Pi extension '{ts_path.name}'",
        "entrypoint": "__init__.py:activate",
        "permissions": ["hooks:read", "session:write"],
    }
    init_py = (
        f'"""Converted stub from Pi TypeScript extension `{ts_path.name}`."""\n\n'
        "from __future__ import annotations\n\n"
        "from minisweagent.harness.extensions import ExtensionAPI\n"
        "from minisweagent.harness.hooks import HookType\n\n\n"
        "def activate(api: ExtensionAPI) -> None:\n"
        f'    """Port TypeScript handlers from `{ts_path.name}` into Volt hooks here."""\n'
        "    def _on_task_start(ev: object) -> None:\n"
        f'        api.append_session_entry("pi_extension_stub", {{"extension": {slug!r}, "source": {ts_path.name!r}}})\n\n'
        "    api.on(HookType.TASK_START, _on_task_start, read_only=True)\n"
    )
    return AdaptedExtensionStub(
        name=slug,
        description=manifest["description"],
        files={
            "manifest.json": json.dumps(manifest, indent=2) + "\n",
            "__init__.py": init_py,
        },
        source=str(ts_path),
    )


class PiMonoAdapter:
    """Converts Pi Agent (.pi/ skills, prompts, TS extensions, package.json `pi`) into Volt."""

    name = "pi-mono"
    description = "Pi Agent (.pi/skills, .pi/prompts, .pi/extensions, and package.json pi packages)"
    priority = 40

    @staticmethod
    def _has_pi_package_json(pkg_file: Path) -> bool:
        if not pkg_file.is_file():
            return False
        try:
            data = json.loads(pkg_file.read_text(encoding="utf-8"))
        except Exception:
            return False
        return isinstance(data, dict) and isinstance(data.get("pi"), dict)

    def detect(self, source: Path) -> bool:
        resolved = source.resolve()
        if resolved.is_file():
            return resolved.name == "package.json" and self._has_pi_package_json(resolved)
        if not resolved.is_dir():
            return False
        if (resolved / ".pi").is_dir() or self._has_pi_package_json(resolved / "package.json"):
            return True
        return resolved.name == ".pi" and any((resolved / sub).is_dir() for sub in ("skills", "prompts", "extensions"))

    def convert(self, source: Path) -> VoltBundle:
        resolved = source.resolve()
        bundle = VoltBundle(source_format=self.name, source_path=str(resolved))
        root_dir = resolved.parent if resolved.is_file() or resolved.name == ".pi" else resolved
        pi_dir = resolved if resolved.is_dir() and resolved.name == ".pi" else root_dir / ".pi"

        skill_roots: list[Path] = []
        prompt_paths: list[Path] = []
        ext_paths: list[Path] = []

        pkg_file = root_dir / "package.json"
        if self._has_pi_package_json(pkg_file):
            pkg = json.loads(pkg_file.read_text(encoding="utf-8"))
            pi_cfg = pkg.get("pi", {})
            for entry in pi_cfg.get("skills", []):
                skill_roots.append((root_dir / str(entry)).resolve())
            for entry in pi_cfg.get("prompts", []):
                prompt_paths.append((root_dir / str(entry)).resolve())
            for entry in pi_cfg.get("extensions", []):
                ext_paths.append((root_dir / str(entry)).resolve())

        if (pi_dir / "skills").is_dir():
            skill_roots.append((pi_dir / "skills").resolve())
        if (pi_dir / "prompts").is_dir():
            prompt_paths.append((pi_dir / "prompts").resolve())
        if (pi_dir / "extensions").is_dir():
            ext_paths.append((pi_dir / "extensions").resolve())

        skill_adapter = AgentSkillsAdapter()
        for skill_root in skill_roots:
            if skill_root.exists():
                bundle.merge(skill_adapter.convert(skill_root))

        seen_prompts: set[Path] = set()
        for prompt_target in prompt_paths:
            md_files = sorted(prompt_target.glob("*.md")) if prompt_target.is_dir() else ([prompt_target] if prompt_target.is_file() else [])
            for md_file in md_files:
                resolved_md = md_file.resolve()
                if resolved_md in seen_prompts:
                    continue
                seen_prompts.add(resolved_md)
                raw = resolved_md.read_text(encoding="utf-8", errors="replace")
                fm, body = parse_skill_frontmatter(raw)
                bundle.skills.append(
                    AdaptedSkill(
                        name=normalize_slug(f"prompt-{resolved_md.stem}"),
                        description=str(fm.get("description") or f"Pi prompt template '{resolved_md.stem}'"),
                        instructions=body.strip() or raw.strip(),
                        metadata={"source_kind": "pi-prompt"},
                        source=str(resolved_md),
                    )
                )

        seen_exts: set[Path] = set()
        for ext_target in ext_paths:
            ts_files = (
                sorted(p for p in ext_target.iterdir() if p.is_file() and p.suffix in (".ts", ".js"))
                if ext_target.is_dir()
                else ([ext_target] if ext_target.is_file() else [])
            )
            for ext_file in ts_files:
                resolved_ext = ext_file.resolve()
                if resolved_ext in seen_exts:
                    continue
                seen_exts.add(resolved_ext)
                slug = normalize_slug(f"pi-{resolved_ext.stem}", fallback="pi-ext")
                bundle.extensions.append(_build_pi_extension_stub(slug, resolved_ext))
                bundle.diagnostics.append(
                    ConversionDiagnostic(
                        severity="warning",
                        code="pi_ts_extension_stub",
                        message=(
                            f"Generated Python stub extension '{slug}' for Pi extension '{resolved_ext.name}'. "
                            "Port TypeScript event handlers manually before relying on runtime behavior."
                        ),
                        source=str(resolved_ext),
                    )
                )
        return bundle
